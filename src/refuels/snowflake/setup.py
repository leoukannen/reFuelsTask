"""Script C (snowflake-setup): make sure Snowflake can receive the data.

Inspects the warehouse, database, schema and the tables generated from the SQLAlchemy models
(tables marked {"snowflake": True}) and the reporting views (refuels.db.views). If everything exists it exits early without changing
anything; otherwise it creates only what is missing (idempotent).
"""

from __future__ import annotations

import logging

from refuels.config import SnowflakeSettings
from refuels.db.models import snowflake_tables
from refuels.db.views import VIEWS
from refuels.snowflake.destination import (
    add_column_sql, connect, create_table_sql, create_view_sql, inspect, view_name,
)

logger = logging.getLogger(__name__)


def run_snowflake_setup(sf: SnowflakeSettings) -> bool:
    with connect(sf) as conn, conn.cursor() as cur:
        state = inspect(cur, sf)
        if state.ready:
            logger.info("Snowflake destination %s.%s is ready; nothing to do.", sf.database, sf.schema)
            return True

        logger.info("Snowflake destination is incomplete (%s). Creating what is missing.", state.describe(sf))
        statements: list[str] = []
        if not state.warehouse_exists:
            statements.append(
                f"CREATE WAREHOUSE IF NOT EXISTS {sf.warehouse} WITH WAREHOUSE_SIZE = 'XSMALL' "
                f"AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE")
        if not state.database_exists:
            statements.append(f"CREATE DATABASE IF NOT EXISTS {sf.database}")
        if not state.schema_exists:
            statements.append(f"CREATE SCHEMA IF NOT EXISTS {sf.database}.{sf.schema}")
        for table in snowflake_tables():
            if table.name.upper() in state.missing_tables:
                statements.append(create_table_sql(sf, table))
            for column in state.missing_columns.get(table.name.upper(), []):
                statements.append(add_column_sql(sf, table, column))
        for view in VIEWS:  # after the tables they read from
            if view_name(view) in state.missing_views:
                statements.append(create_view_sql(sf, view))

        for sql in statements:
            logger.info("Snowflake: %s", sql.splitlines()[0])
            cur.execute(sql)

        state = inspect(cur, sf)
        if not state.ready:
            logger.error("Snowflake destination is still incomplete after setup (%s). "
                         "Check the privileges of role %s.", state.describe(sf), sf.role)
            return False
        logger.info("Snowflake destination %s.%s is ready (%d statement(s) executed).",
                    sf.database, sf.schema, len(statements))
        return True
