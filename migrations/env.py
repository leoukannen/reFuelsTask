"""Alembic environment: online migrations only, URL from environment variables."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine

from refuels.config import PostgresSettings
from refuels.db.models import Base

target_metadata = Base.metadata


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, include_schemas=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:  # called from the runtime with an open connection
        _run(connection)
        return
    engine = create_engine(PostgresSettings.from_env().sqlalchemy_url())
    with engine.connect() as conn:
        _run(conn)


if context.is_offline_mode():
    raise SystemExit("Offline migrations are not supported; run against a database.")
run_migrations_online()
