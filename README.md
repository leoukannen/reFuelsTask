# Project Overview

The purpose of this project is to build a data pipeline for acquiring, processing, and persisting operator licence data from https://www.data.gov.uk/dataset/2a67d1ee-8f1b-43a3-8bc6-e8772d162a3c/traffic-commissioners-goods-and-public-service-vehicle-operator-licence-records

Scope: operator licence data only.

### Source CSV columns

```
GeographicRegion,LicenceNumber,LicenceType,OperatorName,OperatorType,CorrespondenceAddress,OCAddress,TransportManager,NumberOfVehiclesAuthorised,NumberOfTrailersAuthorised,VehiclesSpecified,TrailersSpecified,DirectorOrPartner,LicenceStatus,ContinuationDate,CompanyRegNumber
```

## Architecture

The project consists of two primary Dockerized services, orchestrated with Docker Compose.

### 0. Foreword
- Idempotency all around. The only unskippable step on the Python runtime (sections 2 and 5) is checking the update date of every CSV published on the dataset, on every execution.
- The data.gov.uk CKAN API (`package_show`) lists the dataset's CSV files, using plain HTTP (`requests`). No Selenium or HTML scraping is used.
- CKAN's own `last_modified` field is empty for this dataset, so each file's update date comes from its HTTP `Last-Modified` and `ETag` headers (a `HEAD` request to the file host).
- A CSV is downloaded only if those headers changed since the last run. After download, a SHA-256 of the content confirms the change; if the content is identical, the file is skipped too.
- All application state (last-seen update dates, Snowflake send tracking, quarantine, etc.) is persisted in PostgreSQL.
- Script and command names (A/`intake`, C/`snowflake-setup`, B/`upload`) are defined in section 2.

### 1. PostgreSQL
- PostgreSQL is the persistent data store.
- It runs in its own Docker container, using the official image. It is not rebuilt by CI/CD.
- Data persists between runs in a named Docker volume.
- All collected and processed licensing data must be persisted in PostgreSQL.
- Database schema and migrations are version-controlled. Migrations are applied by the Python runtime at startup (Alembic).

### 2. Python Runtime
- Runs Python 3.12+ in a separate Docker container.
- Pipelines are built with [dlt](https://dlthub.com/) (data load tool).
- It is responsible for data acquisition, processing, validation, transformation, and persistence, and for setting up and loading the Snowflake destination.
- It communicates with PostgreSQL over the Docker network.
- It applies pending Alembic migrations on startup, whatever script it was asked to run.

#### Scripts
The runtime has three scripts. Each can be run on its own (see [Usage](#usage)).

| Script | Command | What it does |
|---|---|---|
| **A** | `intake` | Checks the data.gov.uk API for updated CSVs, downloads only modified ones, then validates them and stores them in PostgreSQL (schema managed by Alembic). |
| **C** | `snowflake-setup` | Checks that Snowflake has every resource needed to receive the data: database, schema, and one table per Alembic model. It creates whatever is missing, so it is idempotent. |
| **B** | `upload` | Sends unsent rows from PostgreSQL to Snowflake. It assumes the Snowflake setup is already in place (script C) and does not create anything. |

Without a command, the runtime runs the full sequence **A → C → B on every run**. Each script checks its own state and exits early when there is nothing to do:

| Script | How it knows it has nothing to do |
|---|---|
| **A** | The data.gov.uk API reports each CSV's last-modified date. Unmodified CSVs are not downloaded. |
| **C** | The Snowflake API reports whether the destination database, schema and tables already exist. If they all do, C exits without changing anything. |
| **B** | PostgreSQL tracks which rows have been sent. B queries for unsent rows and sends nothing if there are none. |

If A fails, C and B still run, so rows stored earlier can still be sent. If C fails, B is skipped, because its destination may not be ready.

#### Data model
- **Change tracking:** every change to a record is tracked (full history), not just the current state.
- **Record identity / deduplication key:** `LicenceNumber` + `OCAddress` + `TransportManager` + `DirectorOrPartner`. `OCAddress` (the operating centre) is optional; an empty one counts as an empty value in the key. Until migration `0003` the key used `OperatorName` in place of `OCAddress`; that migration re-computes the key of every stored row, so existing history carries on under the new identity.
- **Validation:** rows that fail validation are written to a quarantine table in PostgreSQL. Every quarantined item is also logged to `warnings.log`.

PostgreSQL tables (schema `refuels`, defined in `src/refuels/db/models.py`, migrations in `migrations/versions/`):

| Table | Contents |
|---|---|
| `source_file` | One row per CSV: URL, last seen `Last-Modified` / `ETag`, content SHA-256, row counts, last check and load times. |
| `licence_record` | Licence records with full history (type-2): each version has `valid_from`, `valid_to` and `is_current`. A changed record gets its current version closed and a new version inserted. A record that disappears from its file is closed. Only one current version per record key (enforced by a partial unique index). Forwarded to Snowflake. |
| `quarantine` | Rows that failed validation: the raw row (JSON), the reasons, file, line and load. |
| `snowflake_upload` | Per-row upload tracking owned by script B: what was sent (a fingerprint of the row's state) and when. |

Reporting view (defined once in `src/refuels/db/views.py`, in SQL that runs unchanged on both databases):

| View | Rows (`metric`, `total`) |
|---|---|
| `licence_summary` | `total_rows`: every row in `licence_record` (all versions, current and closed). `active_hgv_vehicles`: heavy goods vehicles on currently valid licences (`is_current` and `LicenceStatus = lsts_valid`). Counted from `VehiclesSpecified` (the vehicles actually on the licence, not the authorised maximum), once per licence, because every manager/director row of a licence repeats the same count. |

PostgreSQL gets it from migration `0002`. In Snowflake, script C creates it as `LICENCE_SUMMARY` over `LICENCE_RECORD`, so its numbers match PostgreSQL once B has sent the rows. A view holds no rows of its own, so it needs no upload tracking.

Validation rules, applied per row:
- Required columns: non-empty.
- Integer columns: whole numbers ≥ 0.
- `ContinuationDate`: `YYYY-MM-DD`.
- Lengths: within the column sizes.
- `LicenceNumber`: two letters followed by digits.
- Row shape: no missing or extra fields.

Within a file, identical rows for the same record key are de-duplicated, with a warning count. Differing rows for the same key are ambiguous, so they are all quarantined. A file whose header doesn't match the expected columns is rejected as a whole, logged to `errors.log`, and retried next run.

#### How the scripts work
- **A (intake):** for each changed file, a [dlt](https://dlthub.com/) pipeline loads the validated snapshot into the staging table `refuels_staging.licence_snapshot` (dlt-managed, replaced on each load). One PostgreSQL transaction then merges it into `licence_record` (close changed or removed versions, insert new ones), stores quarantined rows and updates `source_file`. Files are processed independently: one failing file doesn't block the others.
- **C (snowflake-setup):** inspects Snowflake with `SHOW` commands (warehouse, database, schema, columns). If everything exists it stops there. Otherwise it creates only what's missing: tables from the SQLAlchemy models marked `info={"snowflake": True}`, with types mapped from the models, and missing columns are added. It then creates the reporting views, or replaces any view whose definition has changed (checked with `SHOW VIEWS`). B needs only the tables, so a missing view never blocks an upload.
- **B (upload):** selects rows that are unsent or changed since sending, in batches of 50,000. Each batch goes to a CSV, then a `PUT` to a session-scoped temporary table, then `COPY`, then a `MERGE` on `ID` into the target table. Only then are the rows marked as sent in PostgreSQL. If a run is interrupted, the unmarked rows are re-sent next time, and the `MERGE` makes that safe.

### 3. CI/CD
- Via GitHub Actions. Publishing a tag matching `v[0-9]{1,2}.[0-9]{1,2}` (lowercase `v`, `v0.0` to `v99.99`) triggers the workflow.
- Workflow: `.github/workflows/release.yaml`. GitHub tag filters are globs, not regexes, so the pattern is written as four globs (`v[0-9].[0-9]`, `v[0-9].[0-9][0-9]`, `v[0-9][0-9].[0-9]`, `v[0-9][0-9].[0-9][0-9]`).
- It first runs the unit tests (`pytest`). It then rebuilds the Python runtime image from scratch (no cache, fresh base image) and pushes it to GHCR as `ghcr.io/leoukannen/refuelstask:<tag>` and `:latest`.
- The workflow YAML holds all required build information. The host only has to `docker pull` before every run.
- PostgreSQL is not rebuilt. Migrations are applied by the Python runtime when it starts.
- Any computer with access to the repository (and GHCR) should be able to run the pipeline.

### 4. Secrets
- Configuration is provided via environment variables in `.env`. All `.env` files must be gitignored.
- The Snowflake programmatic access token (PAT) is **not** kept in `.env`. It lives in `{project_root}/snowflake.token` (gitignored via `*.token`). It is mounted read-only into the container at `/run/secrets/snowflake_token`, as a Docker Compose secret or a `docker run -v` mount.
- The GHCR token (a classic GitHub token with `read:packages`) lives next to it in `{project_root}/ghcr.token`, also gitignored. Only the host uses it, to `docker login ghcr.io` before pulling; it never enters the container. The GitHub user name is looked up from the token, so nothing else is stored.
- `setup_scripts/prerequisites.*` prompt for these, with secrets typed hidden. See [PREREQUISITES.md](PREREQUISITES.md).

### 5. Scheduling - Data intake
- By default, the Python container runs the full sequence (A → C → B) when it starts and shuts down when it finishes.
- The PostgreSQL container starts before the Python container and shuts down after it exits (`docker compose run` followed by `docker compose down`, with data kept in the volume).
- Launch scripts live in `{project_root}/setup_scripts/`, one per OS:
  - Windows: a `.bat` file, scheduled hourly with Windows Task Scheduler.
  - Linux/macOS: a shell script, scheduled hourly with cron.
- Each launch script runs `docker pull` for the latest runtime image before starting the pipeline.
- This may later be replaced by a self-hosted GitHub runner.

### 6. Snowflake (scripts C and B)
- The target is a real Snowflake account (a free trial for this assignment). Connection settings (account, user, role, warehouse, database, schema) are environment variables in `.env`. Authentication uses a programmatic access token read from `/run/secrets/snowflake_token` (see section 4).
- `SNOWFLAKE_USER` must be the user's **login name** (`LOGIN_NAME`, which may be an email address), not its user name. Snowflake rejects the token at login otherwise. The prerequisites scripts keep it in sync automatically.
- Data persistence (A) and the Snowflake scripts (C, B) know nothing about each other. They only share the PostgreSQL tables.
- **Script C (setup)** creates the Snowflake database, schema and tables from the Alembic models. Running it again changes nothing if everything already exists.
- **Script B (upload)** assumes the setup is in place. If a required Snowflake object is missing, it logs an error to `errors.log`, sends nothing and marks nothing as sent.
- Sent data is tracked **per row** in PostgreSQL. B is idempotent: it sends only rows not yet sent, and sends nothing if nothing is unsent.
- Missing Snowflake credentials (no token file, an empty token, or missing account/user settings) are an **unexpected error**. An expired or rejected token is treated the same way. When they are missing, C and B:
  1. Log an error to `logs/errors.log` saying Snowflake credentials are not available.
  2. (B only) Write a report (in `{project_root}/reports/`) with the number of rows that *would* have been sent.
  3. Do **not** mark any rows as sent, so they are picked up by the next successful run.
- When an upload succeeds, the rows are marked as sent and the number of rows sent is logged to `info.log`.

### 7. Logging, faults, errors
- Logs live on the host under `{project_root}/logs/` (bind-mounted into the container).
- Each file holds only its own level:
  - `errors.log`: errors, high verbosity, including missing Snowflake credentials or Snowflake objects.
  - `warnings.log`: warnings, high verbosity, including every row that enters quarantine.
  - `info.log`: one timestamped entry per run, with:
    - new rows added this run (total rows all-time)
    - rows sent to Snowflake this run (total rows sent to Snowflake all-time)
- These files are the observability surface for now. Monitoring tools such as Grafana may be added later.

## Usage

### Prerequisites
Before the first run, follow **[PREREQUISITES.md](PREREQUISITES.md)**. It covers Docker, logging in to GHCR, `.env`, and the setup scripts that automate all of it.

### Run everything (A → C → B)
This is what the scheduled launch scripts will do (the launch scripts themselves aren't written yet):
```sh
docker compose pull
docker compose run --rm app
docker compose down
```

### Run one script with `docker run`
The runtime image takes the script as its first argument: `intake` (A), `snowflake-setup` (C), `upload` (B), or `all` (the default).

PostgreSQL must be running first, because every script applies migrations on startup. Docker Compose creates it on a network with a fixed name, `refuels_net`:
```sh
docker compose up -d postgres
```

Then run the script you need.

**Linux / macOS (bash):**
```sh
docker run --rm \
  --env-file .env \
  --network refuels_net \
  -v "$(pwd)/logs:/app/logs" \
  -v "$(pwd)/reports:/app/reports" \
  -v "$(pwd)/snowflake.token:/run/secrets/snowflake_token:ro" \
  ghcr.io/leoukannen/refuelstask:latest intake   # or snowflake-setup / upload / all
```

**Windows (PowerShell):**
```powershell
docker run --rm `
  --env-file .env `
  --network refuels_net `
  -v "${PWD}/logs:/app/logs" `
  -v "${PWD}/reports:/app/reports" `
  -v "${PWD}/snowflake.token:/run/secrets/snowflake_token:ro" `
  ghcr.io/leoukannen/refuelstask:latest intake   # or snowflake-setup / upload / all
```

To build the image locally instead of pulling it from GHCR, for example before the first release tag, run `docker compose build`.

To run the unit tests locally: `pip install -r requirements-dev.txt && pytest`.

Examples:
| Goal | Command argument |
|---|---|
| Fetch new data into PostgreSQL only | `intake` |
| Prepare a new or empty Snowflake account | `snowflake-setup` |
| Re-send unsent rows (for example after a Snowflake outage) | `upload` |
| Full pipeline | `all` (or no argument) |

When you're done, stop PostgreSQL. The data stays in the volume:
```sh
docker compose down
```

## Project layout

```
Dockerfile, docker-compose.yaml     runtime image and the two services
.github/workflows/release.yaml      CI/CD (tests, build, push to GHCR)
alembic.ini, migrations/            PostgreSQL schema migrations (Alembic)
requirements*.txt, pytest.ini       pinned dependencies, test config
src/refuels/
  __main__.py                       CLI: all | intake | snowflake-setup | upload
  config.py, logging_setup.py       environment configuration, log files
  db/models.py, db/engine.py        SQLAlchemy models, engine, migrations at startup
  db/views.py                       reporting views (PostgreSQL and Snowflake)
  intake/                           script A: ckan.py, validate.py, pipeline.py (dlt + merge)
  snowflake/                        scripts C and B: destination.py, setup.py, upload.py
tests/                              unit tests (validation, Snowflake DDL/CSV, views)
setup_scripts/                      prerequisites.bat / prerequisites.sh
```

## Development Principles

- Keep the application modular and maintainable.
- Separate data acquisition, processing, and persistence concerns.
- Ensure data quality through validation and deduplication.
- Make pipeline operations repeatable and safe to rerun.
- Use environment variables for configuration and secrets.
- Never hardcode credentials or connection strings.
- Prefer explicit error handling and structured logging.
- Keep Docker configuration reproducible.

## Repository

- Remote: https://github.com/leoukannen/reFuelsTask
- `PROMPTS.md` logs every prompt sent to Claude in this project, with a timestamp and Claude's answer (truncated to the last 400 characters).

## Instructions for Claude

- Avoid introducing additional infrastructure or dependencies without a clear justification and explicit requests from the user.
- Update documentation when architectural decisions or workflows change.
