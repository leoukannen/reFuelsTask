# Prerequisites

Do this once per machine before running the pipeline. Running it again is safe.

## Quick start (automated)

From the project root, run the script for your OS:

| OS | Command |
|---|---|
| Windows (cmd or PowerShell) | `setup_scripts\prerequisites.bat` |
| Linux / macOS | `./setup_scripts/prerequisites.sh` |

Both scripts do the same five steps and ask you for input when they need it:

1. **Check Docker.** They confirm Docker and Docker Compose v2 are installed and the Docker engine is running. If Docker is installed but not running, they ask you to start it and retry, up to 3 times.
2. **Log in to GHCR (optional).** They ask whether to log in to `ghcr.io`. If you say yes, they ask for your GitHub username and a token with the `read:packages` scope. The token is typed hidden. You only need this once per machine.
3. **Create or complete `.env`.** They go through every key in `.env.example`:
   - Keys that already have a value in `.env` are kept.
   - For any other key you're asked for a value. Press Enter to accept the default shown in `[brackets]`.
   - Values for keys containing `PASSWORD`, `TOKEN` or `SECRET` are typed hidden.
   - If `.env` already exists, you can choose to recreate it from scratch. The old file is backed up to `.env.bak`.
4. **Store the Snowflake token.** They ask for your Snowflake [programmatic access token](#snowflake-programmatic-access-token) (typed hidden) and save it to `snowflake.token` in the project root. If the file already exists, they ask whether to replace it, for example when the token has expired.
5. **Create host folders.** They create `logs/` and `reports/` in the project root.

Every prompt allows at most 3 attempts. If the input ends (for example, the script runs with no terminal attached), the script stops with an error instead of waiting forever.

## Manual setup

If you'd rather not use the scripts:

1. Install [Docker](https://docs.docker.com/get-docker/) (Docker Desktop on Windows and macOS) and make sure it's running. `docker compose version` must work.
2. Log in to GHCR with a GitHub token that has `read:packages`:
   ```sh
   docker login ghcr.io
   ```
3. Copy `.env.example` to `.env` and fill in every value (see below).
4. Save your Snowflake programmatic access token, with nothing else in the file, as `snowflake.token` in the project root.
5. Create the `logs/` and `reports/` folders in the project root.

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
| `SNOWFLAKE_USER` | none | Snowflake user. |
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
- **When it expires** (PATs have an expiry date), generate a new one and re-run the setup script, answering **Y** to "Replace it?".
- **Network policy:** depending on your account settings, Snowflake may require the user to be covered by a network policy before a PAT can be used. If authentication is rejected, check this first.
- Create the file before the first `docker run`. If it's missing, Docker creates an empty *directory* named `snowflake.token` in its place. Delete that directory and run the setup script.

## Next step

Run the pipeline. See [README.md, Usage](README.md#usage).
