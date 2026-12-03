#!/usr/bin/env bash
# Sets up everything needed before the pipeline can run (Linux / macOS).
# Same steps as prerequisites.bat:
#   1. Check Docker and Docker Compose are installed and running.
#   2. Optionally log in to GHCR.
#   3. Create or complete .env from .env.example, prompting for values.
#   4. Store the Snowflake programmatic access token in ./snowflake.token.
#   5. Create the logs/ and reports/ folders.
# Safe to re-run: existing .env values and the token are kept unless you choose to replace them.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/.env"
EXAMPLE_FILE="$ROOT/.env.example"
TOKEN_FILE="$ROOT/snowflake.token"

MAX_ATTEMPTS=3

no_input() { # Input ended (stdin closed) or too many invalid answers: never loop forever.
    echo "$1 Aborting." >&2
    exit 1
}

ask_yes_no() { # $1 = question; returns 0 for yes
    local answer attempt
    for ((attempt = 1; attempt <= MAX_ATTEMPTS; attempt++)); do
        read -r -p "$1 [y/n]: " answer || no_input "No input available."
        case "$answer" in
            [Yy]*) return 0 ;;
            [Nn]*) return 1 ;;
        esac
    done
    no_input "No valid answer after $MAX_ATTEMPTS attempts."
}

echo "== ReFuels prerequisites =="
echo "Project root: $ROOT"
echo

# --- 1. Docker ---------------------------------------------------------------
echo "[1/5] Checking Docker..."
if ! command -v docker >/dev/null 2>&1; then
    echo "Docker is not installed. Install it from https://docs.docker.com/get-docker/ and re-run this script." >&2
    exit 1
fi
docker_attempt=0
until docker info >/dev/null 2>&1; do
    docker_attempt=$((docker_attempt + 1))
    [ "$docker_attempt" -gt "$MAX_ATTEMPTS" ] && no_input "Docker is still not running after $MAX_ATTEMPTS retries."
    read -r -p "Docker is installed but not running. Start it, then press Enter to retry (Ctrl+C to abort)..." _ \
        || no_input "No input available."
done
if ! docker compose version >/dev/null 2>&1; then
    echo "Docker Compose v2 ('docker compose') is not available. Install the Compose plugin and re-run." >&2
    exit 1
fi
echo "Docker and Docker Compose are ready."
echo

# --- 2. GHCR login -----------------------------------------------------------
echo "[2/5] GitHub Container Registry (ghcr.io)"
if ask_yes_no "Log in to ghcr.io now? (needed once per machine to pull the runtime image)"; then
    read -r -p "GitHub username: " gh_user || no_input "No input available."
    read -r -s -p "GitHub token with read:packages (hidden): " gh_token || no_input "No input available."
    echo
    if ! printf '%s' "$gh_token" | docker login ghcr.io -u "$gh_user" --password-stdin; then
        echo "GHCR login failed. Re-run this script to try again." >&2
        exit 1
    fi
    unset gh_token
fi
echo

# --- 3. .env -----------------------------------------------------------------
echo "[3/5] Environment file (.env)"
if [ ! -f "$EXAMPLE_FILE" ]; then
    echo "Missing $EXAMPLE_FILE" >&2
    exit 1
fi

if [ -f "$ENV_FILE" ]; then
    if ask_yes_no ".env already exists. Recreate it from scratch? (n = keep values, only fill in missing ones)"; then
        cp "$ENV_FILE" "$ENV_FILE.bak"
        echo "Old file backed up to .env.bak"
        : > "$ENV_FILE"
    fi
else
    : > "$ENV_FILE"
fi
chmod 600 "$ENV_FILE"

# Make sure appended lines start on a new line.
if [ -s "$ENV_FILE" ] && [ -n "$(tail -c1 "$ENV_FILE")" ]; then
    echo >> "$ENV_FILE"
fi

# Read .env.example on fd 3 so prompts can still read from the terminal.
while IFS= read -r -u 3 line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    case "$line" in ''|'#'*) continue ;; esac

    key="${line%%=*}"
    default="${line#*=}"

    # Skip keys that already have a value.
    if grep -Eq "^${key}=.+" "$ENV_FILE"; then
        echo "  $key: already set, keeping it"
        continue
    fi

    value=""
    attempt=0
    while [ -z "$value" ]; do
        attempt=$((attempt + 1))
        [ "$attempt" -gt "$MAX_ATTEMPTS" ] && no_input "No value for $key after $MAX_ATTEMPTS attempts."
        if [[ "$key" =~ PASSWORD|TOKEN|SECRET ]]; then
            read -r -s -p "  $key (hidden): " value || no_input "No input available."
            echo
        elif [ -n "$default" ]; then
            read -r -p "  $key [$default]: " value || no_input "No input available."
        else
            read -r -p "  $key: " value || no_input "No input available."
        fi
        value="${value:-$default}"
        [ -z "$value" ] && echo "  A value is required."
    done
    if [[ "$value" == *'$'* ]]; then
        echo "  Warning: the value contains '\$', which Docker Compose may interpolate."
    fi

    # Drop an existing empty "KEY=" line before writing the new value.
    if grep -q "^${key}=$" "$ENV_FILE"; then
        grep -v "^${key}=$" "$ENV_FILE" > "$ENV_FILE.tmp" || true
        mv "$ENV_FILE.tmp" "$ENV_FILE"
        chmod 600 "$ENV_FILE"
    fi
    printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
done 3< "$EXAMPLE_FILE"
echo ".env is complete."
if grep -q '^SNOWFLAKE_PASSWORD=' "$ENV_FILE"; then
    echo "  Warning: .env still contains SNOWFLAKE_PASSWORD. It is no longer used; remove it."
fi
echo

# --- 4. Snowflake programmatic access token ----------------------------------
echo "[4/5] Snowflake programmatic access token"
if [ -d "$TOKEN_FILE" ]; then
    echo "snowflake.token is a directory (Docker creates one when the file is missing at mount time). Delete it and re-run." >&2
    exit 1
fi
if [ -s "$TOKEN_FILE" ] && ! ask_yes_no "snowflake.token already exists. Replace it? (e.g. the token expired)"; then
    echo "Keeping the existing token."
else
    echo "Generate a token in Snowsight: your profile > Settings > Authentication > Programmatic access tokens."
    token=""
    attempt=0
    while [ -z "$token" ]; do
        attempt=$((attempt + 1))
        [ "$attempt" -gt "$MAX_ATTEMPTS" ] && no_input "No token after $MAX_ATTEMPTS attempts."
        read -r -s -p "  Snowflake programmatic access token (hidden): " token || no_input "No input available."
        echo
        [ -z "$token" ] && echo "  A token is required."
    done
    # Owner-only permissions; no trailing newline.
    (umask 077 && printf '%s' "$token" > "$TOKEN_FILE")
    unset token
    echo "Token saved to snowflake.token (gitignored)."
fi
echo

# --- 5. Host folders ---------------------------------------------------------
echo "[5/5] Creating logs/ and reports/..."
mkdir -p "$ROOT/logs" "$ROOT/reports"
echo

echo "All prerequisites are in place."
echo "Next: run the pipeline (see README, 'Usage')."
