# Prerequisites

Do this once per machine before running the pipeline. Running it again is safe.

## Quick start (automated)

From the project root, run the script for your OS:

| OS | Command |
|---|---|
| Windows (cmd or PowerShell) | `setup_scripts\prerequisites.bat` |
| Linux / macOS | `./setup_scripts/prerequisites.sh` |

The same script sets up **and** verifies. Every step first tries what is already available, and only asks you for input when something is missing or doesn't work. Once everything is in place, re-running it asks nothing and just confirms that everything still works. Run it again whenever something changes, for example after a token expires.

| Step | Uses what's already there | Asks you only when |
|---|---|---|
| 1. **Docker** | Checks the engine is running and Docker Compose v2 is available. | Docker isn't running. You start it and press Enter to retry. |
| 2. **GHCR** | Logs in to `ghcr.io` with the token in `ghcr.token`, and checks it can actually pull the runtime image. If the file is missing but Docker already has a working `ghcr.io` login, that token is saved to `ghcr.token`. | Neither works. It asks for a **classic** GitHub token (`ghp_...`) with `read:packages` (typed hidden) and saves it to `ghcr.token`. Your GitHub username is looked up from the token. |
| 3. **`.env`** | Keeps every value already in `.env`. | A key from `.env.example` is missing or empty. Press Enter to accept the default in `[brackets]`. Keys containing `PASSWORD`, `TOKEN` or `SECRET` are typed hidden. |
| 4. **Snowflake** | Authenticates with `snowflake.token` and the `.env` settings. | It depends on what fails (see the table below). |
| 5. **Folders** | Creates `logs/` and `reports/` if they're missing. | Never. |

Snowflake is checked by running `SELECT CURRENT_USER(), CURRENT_ROLE(), CURRENT_WAREHOUSE()` through the Snowflake SQL API. The token goes only in a request header and is never printed or passed on a command line. When something fails, the script asks only for what's needed to fix it, then tries again:

| Result | Likely cause | The script asks for |
|---|---|---|
| No token file / empty token | First run | A token |
| HTTP 401 / 403 | The token is wrong or expired, or the user needs a network policy | A new token |
| HTTP 422 | `SNOWFLAKE_ROLE` or `SNOWFLAKE_WAREHOUSE` is wrong or not granted | Role and warehouse (Enter keeps the current value) |
| Could not reach host | `SNOWFLAKE_ACCOUNT` is wrong (use `orgname-accountname`), or there's a network problem | The account identifier |

If authentication succeeds, the script also reads the token owner's `LOGIN_NAME` and updates `SNOWFLAKE_USER` in `.env` if it differs. The pipeline's Snowflake driver logs in with that name, and rejects the token as "invalid" if the name is wrong.

Each step prints `[PASS]`, `[WARN]` or `[FAIL]`. The exit code is `0` when nothing failed and `1` otherwise. A warning that the runtime image isn't reachable is expected until the first release tag is published.

Every prompt allows at most 3 attempts. If the input ends (for example, the script runs with no terminal attached), the script stops with an error instead of waiting forever.

To change a value that already works, edit `.env` or replace `snowflake.token` or `ghcr.token` directly. To have the script ask again, delete the value from `.env` or delete the file, then re-run.

The `.sh` needs `curl`. The `.bat` runs Windows PowerShell code embedded in the same file (PowerShell ships with Windows).

## Manual setup

If you'd rather not use the scripts:

1. Install [Docker](https://docs.docker.com/get-docker/) (Docker Desktop on Windows and macOS) and make sure it's running. `docker compose version` must work.
2. Save a **classic** GitHub token (`ghp_...`) with `read:packages`, with nothing else in the file, as `ghcr.token` in the project root, then log in with it. GHCR doesn't accept fine-grained tokens (`github_pat_...`): `docker login` still succeeds with one, but every pull is denied.
   ```sh
   docker login ghcr.io -u <github-user> --password-stdin < ghcr.token
   ```
3. Copy `.env.example` to `.env` and fill in every value (see below).
4. Save your Snowflake programmatic access token, with nothing else in the file, as `snowflake.token` in the project root.
5. Create the `logs/` and `reports/` folders in the project root.
6. Run the setup script anyway. With everything in place, it just verifies it all works.

## Environment variables (`.env`)

`.env` is gitignored. Never commit it.

| Key | Default | Description |
|---|---|---|
| `POSTGRES_HOST` | `postgres` | PostgreSQL host. This is the Compose service name, so keep the default. |
| `POSTGRES_PORT` | `5432` | PostgreSQL port. |
| `POSTGRES_DB` | `refuels` | Database name. |
| `POSTGRES_USER` | `refuels` | Database user. |
| `POSTGRES_PASSWORD` | none | Database password. You choose it on the first run. |
| `SNOWFLAKE_ACCOUNT` | none | Snowflake account identifier (for example `orgname-accountname`). |
| `SNOWFLAKE_USER` | none | The user's Snowflake **login name** (`LOGIN_NAME`). This can be an email address and differ from the user name shown in Snowsight. The setup script corrects it automatically from the token. |
| `SNOWFLAKE_ROLE` | `ACCOUNTADMIN` | Role used by scripts C and B. |
| `SNOWFLAKE_WAREHOUSE` | `COMPUTE_WH` | Warehouse. `COMPUTE_WH` is the default on a trial account. |
| `SNOWFLAKE_DATABASE` | `REFUELS` | Destination database. Script C creates it if it's missing. |
| `SNOWFLAKE_SCHEMA` | `LICENCES` | Destination schema. Script C creates it if it's missing. |

Notes:
- Write values unquoted. `docker run --env-file` treats quotes as part of the value.
- Avoid `$` in values. Docker Compose may try to expand it as a variable, and the scripts warn you if a value contains one.
- There is no Snowflake password in `.env`. Authentication uses the token in `snowflake.token` (see below).
- If the Snowflake settings or the token are missing, scripts C and B log an error to `logs/errors.log` (see README, section 6).

## Snowflake programmatic access token

Scripts C and B authenticate to Snowflake with a programmatic access token (PAT) for `SNOWFLAKE_USER`.

- **Create one** in Snowsight: your user profile > **Settings** > **Authentication** > **Programmatic access tokens** > **Generate new token**. Restrict it to the role in `SNOWFLAKE_ROLE`. Snowflake shows the token only once, so copy it straight away.
- **Store it** by running the setup script, or by saving it as `snowflake.token` in the project root. `*.token` is gitignored. Never commit it, and never put it in `.env`.
- **Use in the container:** the file is mounted read-only at `/run/secrets/snowflake_token`.
- **When it expires** (PATs have an expiry date), re-run the setup script. Snowflake rejects the old token, so the script asks for a new one.
- **Network policy:** depending on your account settings, Snowflake may require the user to be covered by a network policy before a PAT can be used. If authentication is rejected, check this first.
- Create the file before the first `docker run`. If it's missing, Docker creates an empty *directory* named `snowflake.token` in its place. The setup script removes that empty directory automatically and asks for the token.

## GHCR token

The host pulls the runtime image from GHCR with a classic GitHub token.

- **Create one** on GitHub: **Settings** > **Developer settings** > **Personal access tokens** > **Tokens (classic)** > **Generate new token (classic)**, with the `read:packages` scope.
- **Store it** by running the setup script, or by saving it as `ghcr.token` in the project root. `*.token` is gitignored. Never commit it.
- It stays on the host. It's used only for `docker login ghcr.io` and is never mounted into the container.
- **When it expires or is revoked,** re-run the setup script. GitHub rejects the old token, so the script asks for a new one.

## Next step

Run the pipeline. See [README.md, Usage](README.md#usage).
