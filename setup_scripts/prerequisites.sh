#!/usr/bin/env bash
# Sets up and verifies everything needed before the pipeline can run (Linux / macOS).
# Same steps as prerequisites.bat. Each step first tries what is already available
# and only prompts when something is missing or a check fails:
#   1. Docker engine running and Docker Compose v2 available.
#   2. ghcr.io login with the classic token in ./ghcr.token (the GitHub user is looked up from the token).
#      Without the file, a working token already stored by Docker is saved there; prompts only if none works.
#   3. .env: keeps every existing value; prompts only for keys from .env.example that are missing or empty.
#   4. Snowflake: authenticates with ./snowflake.token and the .env settings (SQL API query);
#      prompts for a new token / account / role / warehouse only for what fails.
#   5. Creates the logs/ and reports/ folders.
# Safe to re-run at any time: with everything in place, it asks nothing and just verifies.
# Exit code 0 = all steps passed, 1 = at least one failed.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/.env"
EXAMPLE_FILE="$ROOT/.env.example"
TOKEN_FILE="$ROOT/snowflake.token"
GHCR_TOKEN_FILE="$ROOT/ghcr.token"
IMAGE="${REFUELS_IMAGE:-ghcr.io/leoukannen/refuelstask:latest}"
MAX_ATTEMPTS=3

TMP_DIR="$(mktemp -d)"
chmod 700 "$TMP_DIR"
trap 'rm -rf "$TMP_DIR"' EXIT

FAILURES=0
pass()  { echo "  [PASS] $1"; }
warn()  { echo "  [WARN] $1"; }
fail()  { echo "  [FAIL] $1"; FAILURES=$((FAILURES + 1)); }
abort() { echo "  [FAIL] $1 Aborting." >&2; exit 1; } # input ended: never loop forever

# prompt_value VAR LABEL [DEFAULT] [HIDDEN=0|1]  -> sets VAR; at most MAX_ATTEMPTS tries
prompt_value() {
    local __var="$1" __label="$2" __default="${3:-}" __hidden="${4:-0}" __value="" __attempt=0
    while [ -z "$__value" ]; do
        __attempt=$((__attempt + 1))
        [ "$__attempt" -gt "$MAX_ATTEMPTS" ] && abort "No value for $__label after $MAX_ATTEMPTS attempts."
        if [ "$__hidden" = "1" ]; then
            read -r -s -p "  $__label (hidden): " __value || abort "No input available."
            echo
        elif [ -n "$__default" ]; then
            read -r -p "  $__label [$__default]: " __value || abort "No input available."
            __value="${__value:-$__default}"
        else
            read -r -p "  $__label: " __value || abort "No input available."
        fi
        [ -z "$__value" ] && echo "  A value is required."
    done
    printf -v "$__var" '%s' "$__value"
}

is_secret_key() { [[ "$1" =~ PASSWORD|TOKEN|SECRET ]]; }

env_get() { # KEY -> value from .env (empty if missing)
    [ -f "$ENV_FILE" ] || return 0
    grep -m1 "^$1=" "$ENV_FILE" | cut -d= -f2- | tr -d '\r'
}

env_set() { # KEY VALUE -> replaces the key's line in .env, or appends it
    local key="$1" value="$2" line found=0 tmp="$ENV_FILE.tmp"
    (umask 077 && : > "$tmp")
    if [ -f "$ENV_FILE" ]; then
        while IFS= read -r line || [ -n "$line" ]; do
            line="${line%$'\r'}"
            if [[ "$line" == "$key="* ]]; then
                [ "$found" -eq 0 ] && printf '%s=%s\n' "$key" "$value" >> "$tmp"
                found=1
            else
                printf '%s\n' "$line" >> "$tmp"
            fi
        done < "$ENV_FILE"
    fi
    [ "$found" -eq 0 ] && printf '%s=%s\n' "$key" "$value" >> "$tmp"
    mv "$tmp" "$ENV_FILE"
    if [[ "$value" == *'$'* ]]; then
        warn "$key contains '\$', which Docker Compose may interpolate."
    fi
}

prompt_env() { # KEY -> prompts (default = current value or .env.example default) and saves
    local key="$1" default hidden=0 new
    default="$(env_get "$key")"
    [ -z "$default" ] && default="$(grep -m1 "^$key=" "$EXAMPLE_FILE" | cut -d= -f2- | tr -d '\r')"
    is_secret_key "$key" && { hidden=1; default=""; }
    prompt_value new "$key" "$default" "$hidden"
    env_set "$key" "$new"
}

save_token() { # prompts for the Snowflake token and writes it (owner-only, no newline)
    local token
    echo "  Generate one in Snowsight: your profile > Settings > Authentication > Programmatic access tokens."
    prompt_value token "Snowflake programmatic access token" "" 1
    (umask 077 && printf '%s' "$token" > "$TOKEN_FILE")
    echo "  Token saved to snowflake.token (gitignored)."
}

echo "== ReFuels prerequisites =="
echo "Project root: $ROOT"
echo

# --- 1. Docker ---------------------------------------------------------------
echo "[1/5] Docker"
DOCKER_OK=0
if ! command -v docker >/dev/null 2>&1; then
    fail "Docker is not installed. Install it from https://docs.docker.com/get-docker/ and re-run."
else
    attempt=0
    until docker info >/dev/null 2>&1; do
        attempt=$((attempt + 1))
        if [ "$attempt" -gt "$MAX_ATTEMPTS" ]; then
            fail "Docker is still not running after $MAX_ATTEMPTS retries."
            break
        fi
        read -r -p "  Docker is installed but not running. Start it, then press Enter to retry..." _ \
            || abort "No input available."
    done
    if docker info >/dev/null 2>&1; then
        pass "Docker engine is running."
        if docker compose version >/dev/null 2>&1; then
            pass "Docker Compose v2 is available."
            DOCKER_OK=1
        else
            fail "Docker Compose v2 ('docker compose') is not available. Install the Compose plugin."
        fi
    fi
fi
echo

# --- 2. GHCR -----------------------------------------------------------------
echo "[2/5] GitHub Container Registry (ghcr.io)"
if [ "$DOCKER_OK" -ne 1 ]; then
    fail "Skipped: Docker is not available."
else
    # A login can be accepted and still be unable to pull: GHCR only honours classic tokens
    # (ghp_...) with read:packages. So "working" means: login accepted AND pulls not denied.
    pull_state() { # -> ok | missing (not published yet) | denied | error
        if docker manifest inspect "$IMAGE" >/dev/null 2>"$TMP_DIR/manifest.err"; then echo ok
        elif grep -qiE "denied|unauthorized|forbidden" "$TMP_DIR/manifest.err"; then echo denied
        elif grep -qiE "manifest unknown|not found" "$TMP_DIR/manifest.err"; then echo missing
        else echo error; fi
    }
    GHCR_HINT="GHCR needs a classic GitHub token (ghp_...) with read:packages; fine-grained tokens (github_pat_...) are not supported."

    ghcr_try() { # TOKEN -> 0 if it logs in and can pull; sets GHCR_USER, PULL_STATE or GHCR_ERR
        local token="$1"
        if [[ "$token" == github_pat_* ]]; then
            GHCR_ERR="it is a fine-grained token. $GHCR_HINT"; return 1
        fi
        # The GitHub user is looked up from the token; the token goes in a header file, never argv.
        (umask 077 && printf 'Authorization: Bearer %s\n' "$token" > "$TMP_DIR/gh.hdr")
        GHCR_USER="$(curl -sS --max-time 30 -H @"$TMP_DIR/gh.hdr" -H 'Accept: application/vnd.github+json' \
            https://api.github.com/user 2>/dev/null | tr -d '\r\n' | sed -n 's/.*"login" *: *"\([^"]*\)".*/\1/p')"
        rm -f "$TMP_DIR/gh.hdr"
        if [ -z "$GHCR_USER" ]; then
            GHCR_ERR="GitHub did not accept the token (wrong or expired)."; return 1
        fi
        if ! printf '%s' "$token" | docker login ghcr.io -u "$GHCR_USER" --password-stdin >"$TMP_DIR/login.out" 2>&1; then
            GHCR_ERR="docker login failed: $(tail -1 "$TMP_DIR/login.out")"; return 1
        fi
        PULL_STATE="$(pull_state)"
        if [ "$PULL_STATE" = "denied" ]; then
            GHCR_ERR="logged in as $GHCR_USER, but pulling $IMAGE is denied. The token needs read:packages and access to the repository."
            return 1
        fi
        return 0
    }

    save_ghcr_token() { (umask 077 && printf '%s' "$1" > "$GHCR_TOKEN_FILE"); }

    docker_stored_token() { # prints the ghcr.io secret Docker's credential helper holds, if any
        local cfg="${DOCKER_CONFIG:-$HOME/.docker}/config.json" store
        [ -f "$cfg" ] || return 0
        store="$(tr -d '\r\n' < "$cfg" | sed -n 's/.*"credsStore" *: *"\([^"]*\)".*/\1/p')"
        [ -n "$store" ] && command -v "docker-credential-$store" >/dev/null 2>&1 || return 0
        printf 'ghcr.io' | "docker-credential-$store" get 2>/dev/null \
            | sed -n 's/.*"Secret" *: *"\([^"]*\)".*/\1/p'
    }

    GHCR_OK=0
    if [ -s "$GHCR_TOKEN_FILE" ]; then
        if ghcr_try "$(tr -d '\r\n' < "$GHCR_TOKEN_FILE")"; then
            pass "ghcr.token works (logged in to ghcr.io as $GHCR_USER)."
            GHCR_OK=1
        else
            echo "  ghcr.token does not work: $GHCR_ERR"
        fi
    else
        stored="$(docker_stored_token)"
        if [ -n "$stored" ] && ghcr_try "$stored"; then
            save_ghcr_token "$stored"
            pass "Saved the working ghcr.io token from Docker's credential store to ghcr.token (user $GHCR_USER)."
            GHCR_OK=1
        elif [ -n "$stored" ]; then
            echo "  No ghcr.token found, and the token Docker has stored does not work: $GHCR_ERR"
        else
            echo "  No ghcr.token found. $GHCR_HINT"
        fi
        unset stored
    fi
    if [ "$GHCR_OK" -ne 1 ]; then
        for ((attempt = 1; attempt <= MAX_ATTEMPTS; attempt++)); do
            prompt_value gh_token "GitHub classic token with read:packages" "" 1
            if ghcr_try "$gh_token"; then
                save_ghcr_token "$gh_token"
                pass "Token saved to ghcr.token (gitignored); logged in to ghcr.io as $GHCR_USER."
                GHCR_OK=1
                break
            fi
            echo "  That token does not work: $GHCR_ERR"
        done
        unset gh_token
        [ "$GHCR_OK" -eq 1 ] || fail "Could not get a working ghcr.io token after $MAX_ATTEMPTS attempts."
    fi
    if [ "$GHCR_OK" -eq 1 ]; then
        case "$PULL_STATE" in
            ok)      pass "Runtime image $IMAGE is reachable." ;;
            missing) warn "Runtime image $IMAGE is not published yet (no release tag pushed)." ;;
            *)       warn "Could not check runtime image $IMAGE: $(head -1 "$TMP_DIR/manifest.err")" ;;
        esac
    fi
fi
echo

# --- 3. .env -----------------------------------------------------------------
echo "[3/5] Environment file (.env)"
if [ ! -f "$EXAMPLE_FILE" ]; then
    fail "Missing $EXAMPLE_FILE"
else
    [ -f "$ENV_FILE" ] || (umask 077 && : > "$ENV_FILE")
    kept=0
    entered=0
    # Read .env.example on fd 3 so prompts can still read from the terminal.
    while IFS= read -r -u 3 line || [ -n "$line" ]; do
        line="${line%$'\r'}"
        case "$line" in ''|'#'*) continue ;; esac
        key="${line%%=*}"
        if [ -n "$(env_get "$key")" ]; then
            kept=$((kept + 1))
        else
            prompt_env "$key"
            entered=$((entered + 1))
        fi
    done 3< "$EXAMPLE_FILE"
    pass ".env is complete ($kept kept, $entered entered)."
    if grep -q '^SNOWFLAKE_PASSWORD=' "$ENV_FILE"; then
        warn ".env still contains SNOWFLAKE_PASSWORD. It is no longer used; remove it."
    fi
fi
echo

# --- 4. Snowflake --------------------------------------------------------------
echo "[4/5] Snowflake (programmatic access token)"

sf_query() { # [STATEMENT] -> sets SF_STATUS, SF_MESSAGE, SF_ROW, SF_HOST (full response in $TMP_DIR/sf.json)
    local statement="${1:-SELECT CURRENT_USER(), CURRENT_ROLE(), CURRENT_WAREHOUSE()}"
    local account role warehouse body token
    account="$(env_get SNOWFLAKE_ACCOUNT)"
    role="$(env_get SNOWFLAKE_ROLE)"
    warehouse="$(env_get SNOWFLAKE_WAREHOUSE)"
    # Account identifiers may use '_', which is not valid in hostnames.
    SF_HOST="$(printf '%s' "$account" | tr '[:upper:]' '[:lower:]' | tr '_' '-').snowflakecomputing.com"

    # Pass the token via a header file so it never appears in the process list.
    token="$(tr -d '\r\n' < "$TOKEN_FILE")"
    (umask 077 && printf 'Authorization: Bearer %s\n' "$token" > "$TMP_DIR/auth.hdr")
    unset token

    # JSON-escape backslashes and double quotes in the statement.
    statement="$(printf '%s' "$statement" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')"
    body="{\"statement\":\"$statement\",\"timeout\":60"
    [ -n "$role" ] && body="$body,\"role\":\"$role\""
    [ -n "$warehouse" ] && body="$body,\"warehouse\":\"$warehouse\""
    body="$body}"

    : > "$TMP_DIR/sf.json"
    SF_STATUS="$(curl -sS --max-time 60 -o "$TMP_DIR/sf.json" -w '%{http_code}' \
        -X POST "https://$SF_HOST/api/v2/statements" \
        -H @"$TMP_DIR/auth.hdr" \
        -H 'X-Snowflake-Authorization-Token-Type: PROGRAMMATIC_ACCESS_TOKEN' \
        -H 'Content-Type: application/json' \
        -H 'Accept: application/json' \
        -H 'User-Agent: refuels-prerequisites/1.0' \
        -d "$body" 2>"$TMP_DIR/curl.err")" || SF_STATUS="000"
    rm -f "$TMP_DIR/auth.hdr"
    SF_MESSAGE="$(sed -n 's/.*"message" *: *"\([^"]*\)".*/\1/p' "$TMP_DIR/sf.json" | head -1)"
    [ "$SF_STATUS" = "000" ] && SF_MESSAGE="$(head -1 "$TMP_DIR/curl.err")"
    # First data row, e.g. "data" : [ ["jdoe","SYSADMIN","COMPUTE_WH"] ] -> "jdoe","SYSADMIN","COMPUTE_WH"
    SF_ROW="$(tr -d '\r\n' < "$TMP_DIR/sf.json" | grep -o '"data" *: *\[ *\[[^]]*\]' | head -1 | sed 's/.*\[ *\[\(.*\)\]/\1/')"
}

if ! command -v curl >/dev/null 2>&1; then
    fail "curl is required for this step but is not installed."
elif [ -z "$(env_get SNOWFLAKE_ACCOUNT)" ] || [ -z "$(env_get SNOWFLAKE_USER)" ]; then
    fail "SNOWFLAKE_ACCOUNT and SNOWFLAKE_USER must be set in .env (step 3)."
else
    if [ -d "$TOKEN_FILE" ]; then
        # Docker creates a directory when the file is missing at mount time.
        if rmdir "$TOKEN_FILE" 2>/dev/null; then
            echo "  Removed an empty snowflake.token directory left by a Docker mount."
        else
            abort "snowflake.token is a non-empty directory. Delete it and re-run."
        fi
    fi
    if [ ! -s "$TOKEN_FILE" ]; then
        echo "  No token found in snowflake.token."
        save_token
    fi

    SF_OK=0
    for ((attempt = 1; attempt <= MAX_ATTEMPTS; attempt++)); do
        sf_query
        case "$SF_STATUS" in
            200|202)
                pass "Token authenticated against $SF_HOST${SF_ROW:+ (user, role, warehouse: $SF_ROW)}."
                SF_OK=1
                break
                ;;
            401|403)
                echo "  Snowflake rejected the token (HTTP $SF_STATUS${SF_MESSAGE:+: $SF_MESSAGE})."
                echo "  It may be wrong or expired, or the user may need a network policy."
                [ "$attempt" -lt "$MAX_ATTEMPTS" ] && save_token
                ;;
            422)
                echo "  The token works, but the session settings were rejected (HTTP 422${SF_MESSAGE:+: $SF_MESSAGE})."
                if [ "$attempt" -lt "$MAX_ATTEMPTS" ]; then
                    prompt_env SNOWFLAKE_ROLE
                    prompt_env SNOWFLAKE_WAREHOUSE
                fi
                ;;
            000)
                echo "  Could not reach $SF_HOST${SF_MESSAGE:+ ($SF_MESSAGE)}."
                echo "  Check the account identifier (orgname-accountname) and your network."
                [ "$attempt" -lt "$MAX_ATTEMPTS" ] && prompt_env SNOWFLAKE_ACCOUNT
                ;;
            *)
                echo "  Unexpected response from Snowflake (HTTP $SF_STATUS${SF_MESSAGE:+: $SF_MESSAGE})."
                break
                ;;
        esac
    done

    if [ "$SF_OK" -eq 1 ]; then
        # Drivers log in with the user's LOGIN_NAME, which can differ from its name (e.g. an
        # email address). Keep SNOWFLAKE_USER in sync with the token owner's login name.
        actual_user="$(printf '%s' "$SF_ROW" | cut -d, -f1 | tr -d '"')"
        configured_user="$(env_get SNOWFLAKE_USER)"
        login_name=""
        if [ -n "$actual_user" ] && [[ "$actual_user" != *'"'* ]]; then
            sf_query "DESCRIBE USER \"$actual_user\""
            if [ "$SF_STATUS" = "200" ]; then
                login_name="$(tr -d '\r\n' < "$TMP_DIR/sf.json" | grep -o '\[ *"LOGIN_NAME" *, *"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')"
            fi
        fi
        if [ -z "$login_name" ]; then
            warn "Could not read the token owner's login name; SNOWFLAKE_USER left unchanged. It must be the LOGIN_NAME."
        elif [ "$(printf '%s' "$login_name" | tr '[:lower:]' '[:upper:]')" != "$(printf '%s' "$configured_user" | tr '[:lower:]' '[:upper:]')" ]; then
            env_set SNOWFLAKE_USER "$login_name"
            warn "SNOWFLAKE_USER did not match the token owner's login name. Updated .env."
        else
            pass "SNOWFLAKE_USER matches the token owner's login name."
        fi
    else
        fail "Could not authenticate to Snowflake. Fix the issue above and re-run."
    fi
fi
echo

# --- 5. Host folders ---------------------------------------------------------
echo "[5/5] Host folders"
mkdir -p "$ROOT/logs" "$ROOT/reports" && pass "logs/ and reports/ exist."
echo

# --- Summary -----------------------------------------------------------------
if [ "$FAILURES" -eq 0 ]; then
    echo "All prerequisites are in place."
    echo "Next: run the pipeline (see README, 'Usage')."
    exit 0
fi
echo "$FAILURES step(s) failed (see above). Fix them and re-run setup_scripts/prerequisites.sh." >&2
exit 1
