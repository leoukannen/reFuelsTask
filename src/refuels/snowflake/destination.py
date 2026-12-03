"""Snowflake connection, DDL generated from the SQLAlchemy models, and destination inspection.

Shared by script C (creates what is missing) and script B (refuses to run unless ready).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Integer, String, Table

from refuels.config import SnowflakeSettings
from refuels.db.models import LicenceRecord, snowflake_tables
from refuels.db.views import VIEWS, View


def connect(sf: SnowflakeSettings):
    """Opens a session authenticated with the programmatic access token (PAT)."""
    import snowflake.connector  # imported lazily: only scripts B and C need it

    return snowflake.connector.connect(
        account=sf.account,
        user=sf.user,
        authenticator="PROGRAMMATIC_ACCESS_TOKEN",
        token=sf.token,
        role=sf.role,
        warehouse=sf.warehouse,
        login_timeout=60,
        application="refuels",
        client_out_of_band_telemetry_enabled=False,
        # No async queries are used: always log the session out on close.
        enable_server_session_keep_alive_auto_detection=False,
    )


# --- DDL from the models --------------------------------------------------------

def snowflake_type(column) -> str:
    t = column.type
    if isinstance(t, Boolean):
        return "BOOLEAN"
    if isinstance(t, DateTime):
        return "TIMESTAMP_TZ" if t.timezone else "TIMESTAMP_NTZ"
    if isinstance(t, Date):
        return "DATE"
    if isinstance(t, (BigInteger, Integer)):
        return "NUMBER(38,0)"
    if isinstance(t, String):  # includes Text (no length)
        return f"VARCHAR({t.length})" if t.length else "VARCHAR"
    raise TypeError(f"No Snowflake type mapping for {column.table.name}.{column.name}: {t!r}")


def table_name(table: Table) -> str:
    return table.name.upper()


def fq_name(sf: SnowflakeSettings, table: Table, suffix: str = "") -> str:
    return f"{sf.database}.{sf.schema}.{table_name(table)}{suffix}"


def expected_columns(table: Table) -> list[str]:
    return [c.name.upper() for c in table.columns]


def create_table_sql(sf: SnowflakeSettings, table: Table) -> str:
    lines = [f"    {c.name.upper()} {snowflake_type(c)}{'' if c.nullable else ' NOT NULL'}" for c in table.columns]
    pk = [c.name.upper() for c in table.primary_key.columns]
    if pk:
        lines.append(f"    CONSTRAINT PK_{table_name(table)} PRIMARY KEY ({', '.join(pk)})")
    comment = (table.comment or (table.info.get("doc") or "")).replace("'", "''")
    sql = f"CREATE TABLE IF NOT EXISTS {fq_name(sf, table)} (\n" + ",\n".join(lines) + "\n)"
    if comment:
        sql += f" COMMENT = '{comment}'"
    return sql


def add_column_sql(sf: SnowflakeSettings, table: Table, column_name: str) -> str:
    column = next(c for c in table.columns if c.name.upper() == column_name)
    # Added as nullable: NOT NULL cannot be added to a table that already has rows.
    return f"ALTER TABLE {fq_name(sf, table)} ADD COLUMN {column.name.upper()} {snowflake_type(column)}"


def view_name(view: View) -> str:
    return view.name.upper()


def view_select_sql(sf: SnowflakeSettings, view: View) -> str:
    return view.select_sql(fq_name(sf, LicenceRecord.__table__))


def create_view_sql(sf: SnowflakeSettings, view: View) -> str:
    comment = view.comment.replace("'", "''")
    return (f"CREATE OR REPLACE VIEW {sf.database}.{sf.schema}.{view_name(view)}\n"
            f"COMMENT = '{comment}'\nAS\n{view_select_sql(sf, view)}")


def _squash(sql: str) -> str:
    return " ".join(sql.split()).upper()


# --- Inspection -------------------------------------------------------------------

@dataclass
class DestinationState:
    warehouse_exists: bool = False
    database_exists: bool = False
    schema_exists: bool = False
    missing_tables: list[str] = field(default_factory=list)
    missing_columns: dict[str, list[str]] = field(default_factory=dict)
    missing_views: list[str] = field(default_factory=list)  # absent or with an outdated definition

    @property
    def tables_ready(self) -> bool:
        """What script B needs to send rows."""
        return (self.warehouse_exists and self.database_exists and self.schema_exists
                and not self.missing_tables and not self.missing_columns)

    @property
    def ready(self) -> bool:
        """Everything script C manages, views included."""
        return self.tables_ready and not self.missing_views

    def describe(self, sf: SnowflakeSettings) -> str:
        if self.ready:
            return "all objects present"
        missing = []
        if not self.warehouse_exists:
            missing.append(f"warehouse {sf.warehouse}")
        if not self.database_exists:
            missing.append(f"database {sf.database}")
        if not self.schema_exists:
            missing.append(f"schema {sf.database}.{sf.schema}")
        missing += [f"table {t}" for t in self.missing_tables]
        missing += [f"columns {t}({', '.join(cols)})" for t, cols in self.missing_columns.items()]
        missing += [f"view {v} (absent or outdated)" for v in self.missing_views]
        return "missing " + "; ".join(missing)


def _show_names(cur, sql: str) -> set[str]:
    cur.execute(sql)
    names = [d[0].lower() for d in cur.description]
    idx = names.index("name")
    return {row[idx].upper() for row in cur.fetchall()}


def inspect(cur, sf: SnowflakeSettings) -> DestinationState:
    """Reads what exists. Uses SHOW commands only, so it needs no running warehouse."""
    state = DestinationState()
    state.warehouse_exists = sf.warehouse in _show_names(cur, f"SHOW WAREHOUSES LIKE '{sf.warehouse}'")
    state.database_exists = sf.database in _show_names(cur, f"SHOW DATABASES LIKE '{sf.database}'")
    if state.database_exists:
        state.schema_exists = sf.schema in _show_names(
            cur, f"SHOW SCHEMAS LIKE '{sf.schema}' IN DATABASE {sf.database}")

    existing: dict[str, set[str]] = {}
    if state.schema_exists:
        cur.execute(f"SHOW COLUMNS IN SCHEMA {sf.database}.{sf.schema}")
        names = [d[0].lower() for d in cur.description]
        t_idx, c_idx = names.index("table_name"), names.index("column_name")
        for row in cur.fetchall():
            existing.setdefault(row[t_idx].upper(), set()).add(row[c_idx].upper())

    for table in snowflake_tables():
        name = table_name(table)
        if name not in existing:
            state.missing_tables.append(name)
            continue
        missing = [c for c in expected_columns(table) if c not in existing[name]]
        if missing:
            state.missing_columns[name] = missing

    view_text: dict[str, str] = {}
    if state.schema_exists:
        cur.execute(f"SHOW VIEWS IN SCHEMA {sf.database}.{sf.schema}")
        names = [d[0].lower() for d in cur.description]
        n_idx, t_idx = names.index("name"), names.index("text")
        view_text = {row[n_idx].upper(): row[t_idx] or "" for row in cur.fetchall()}
    for view in VIEWS:
        # SHOW VIEWS returns the CREATE statement as submitted: compare its query part.
        if _squash(view_select_sql(sf, view)) not in _squash(view_text.get(view_name(view), "")):
            state.missing_views.append(view_name(view))
    return state
