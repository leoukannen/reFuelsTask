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
- The update dates are read from the data.gov.uk CKAN API using plain HTTP (`requests`). No Selenium or HTML scraping is used.
- A CSV is downloaded only if its update date has changed since the last run. Otherwise it is skipped.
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
- **Record identity / deduplication key:** `LicenceNumber` + `OperatorName` + `TransportManager` + `DirectorOrPartner`.
- **Validation:** rows that fail validation are written to a quarantine table in PostgreSQL. Every quarantined item is also logged to `warnings.log`.

### 3. CI/CD
- Via GitHub Actions. Publishing a tag matching `v[0-9]{1,2}.[0-9]{1,2}` (lowercase `v`, `v0.0` to `v99.99`) triggers the workflow.
- The workflow rebuilds the Python runtime image from scratch (Dockerfile) and pushes it to GHCR.
- The workflow YAML holds all required build information. The host only has to `docker pull` before every run.
- PostgreSQL is not rebuilt. Migrations are applied by the Python runtime when it starts.
- Any computer with access to the repository (and GHCR) should be able to run the pipeline.

### 4. Secrets
- Configuration is provided via environment variables in `.env`. All `.env` files must be gitignored.
- The Snowflake programmatic access token (PAT) is **not** kept in `.env`. It lives in `{project_root}/snowflake.token` (gitignored via `*.token`). It is mounted read-only into the container at `/run/secrets/snowflake_token`, as a Docker Compose secret or a `docker run -v` mount.
- `setup_scripts/prerequisites.*` prompt for both, with secrets typed hidden. See [PREREQUISITES.md](PREREQUISITES.md).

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
This is what the scheduled scripts in `setup_scripts/` do:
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
