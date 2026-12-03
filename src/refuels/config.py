"""Configuration from environment variables (never hard-coded; see .env.example)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import URL

APP_DIR = Path(os.environ.get("REFUELS_APP_DIR", Path(__file__).resolve().parents[2]))
LOG_DIR = Path(os.environ.get("REFUELS_LOG_DIR", APP_DIR / "logs"))
REPORT_DIR = Path(os.environ.get("REFUELS_REPORT_DIR", APP_DIR / "reports"))

CKAN_PACKAGE_SHOW_URL = os.environ.get(
    "REFUELS_CKAN_URL", "https://data.gov.uk/api/action/package_show"
)
DATASET_ID = os.environ.get("REFUELS_DATASET_ID", "2a67d1ee-8f1b-43a3-8bc6-e8772d162a3c")
HTTP_TIMEOUT_SECONDS = int(os.environ.get("REFUELS_HTTP_TIMEOUT", "120"))
UPLOAD_BATCH_SIZE = int(os.environ.get("REFUELS_UPLOAD_BATCH_SIZE", "50000"))

DEFAULT_TOKEN_FILE = "/run/secrets/snowflake_token"

# Snowflake object names come from .env and are interpolated into SQL as identifiers,
# so only plain unquoted identifiers are accepted.
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,254}$")


class ConfigError(Exception):
    """Required configuration is missing or invalid."""


class MissingCredentialsError(ConfigError):
    """Snowflake credentials are not available (an unexpected error, see README section 6)."""

    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__("Snowflake credentials are not available. Missing: " + ", ".join(missing))


def _require(keys: list[str]) -> dict[str, str]:
    values = {k: os.environ.get(k, "").strip() for k in keys}
    missing = [k for k, v in values.items() if not v]
    if missing:
        raise ConfigError("Missing environment variables: " + ", ".join(missing))
    return values


@dataclass(frozen=True)
class PostgresSettings:
    host: str
    port: int
    database: str
    user: str
    password: str

    @classmethod
    def from_env(cls) -> "PostgresSettings":
        v = _require(["POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"])
        try:
            port = int(v["POSTGRES_PORT"])
        except ValueError as exc:
            raise ConfigError(f"POSTGRES_PORT must be an integer, got {v['POSTGRES_PORT']!r}") from exc
        return cls(v["POSTGRES_HOST"], port, v["POSTGRES_DB"], v["POSTGRES_USER"], v["POSTGRES_PASSWORD"])

    def sqlalchemy_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg2",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.database,
        )

    def dlt_credentials(self) -> dict:
        return {
            "database": self.database,
            "username": self.user,
            "password": self.password,
            "host": self.host,
            "port": self.port,
        }


@dataclass(frozen=True)
class SnowflakeSettings:
    account: str
    user: str
    role: str
    warehouse: str
    database: str
    schema: str
    token: str

    def __repr__(self) -> str:  # never print the token
        return (
            f"SnowflakeSettings(account={self.account!r}, user={self.user!r}, role={self.role!r}, "
            f"warehouse={self.warehouse!r}, database={self.database!r}, schema={self.schema!r}, token=***)"
        )

    @classmethod
    def from_env(cls) -> "SnowflakeSettings":
        keys = ["SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_ROLE", "SNOWFLAKE_WAREHOUSE",
                "SNOWFLAKE_DATABASE", "SNOWFLAKE_SCHEMA"]
        values = {k: os.environ.get(k, "").strip() for k in keys}
        missing = [k for k, v in values.items() if not v]

        token_path = Path(os.environ.get("SNOWFLAKE_TOKEN_FILE", DEFAULT_TOKEN_FILE))
        token = ""
        if token_path.is_file():
            token = token_path.read_text(encoding="utf-8").strip()
        if not token:
            missing.append(f"programmatic access token ({token_path})")
        if missing:
            raise MissingCredentialsError(missing)

        for key in ("SNOWFLAKE_ROLE", "SNOWFLAKE_WAREHOUSE", "SNOWFLAKE_DATABASE", "SNOWFLAKE_SCHEMA"):
            if not _IDENTIFIER_RE.match(values[key]):
                raise ConfigError(f"{key} must be a plain Snowflake identifier, got {values[key]!r}")

        return cls(
            account=values["SNOWFLAKE_ACCOUNT"],
            user=values["SNOWFLAKE_USER"],
            role=values["SNOWFLAKE_ROLE"].upper(),
            warehouse=values["SNOWFLAKE_WAREHOUSE"].upper(),
            database=values["SNOWFLAKE_DATABASE"].upper(),
            schema=values["SNOWFLAKE_SCHEMA"].upper(),
            token=token,
        )
