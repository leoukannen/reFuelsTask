"""PostgreSQL engine, readiness wait and Alembic migrations."""

from __future__ import annotations

import logging
import time

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from refuels.config import APP_DIR, PostgresSettings

logger = logging.getLogger(__name__)


def make_engine(settings: PostgresSettings) -> Engine:
    return create_engine(settings.sqlalchemy_url(), pool_pre_ping=True, future=True)


def wait_for_database(engine: Engine, timeout_seconds: int = 90) -> None:
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return
        except OperationalError:
            if time.monotonic() >= deadline:
                raise
            logger.info("Waiting for PostgreSQL to accept connections...")
            time.sleep(3)


def run_migrations(engine: Engine) -> None:
    """Applies pending Alembic migrations (runs on every startup, whatever the command)."""
    cfg = Config(str(APP_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(APP_DIR / "migrations"))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
