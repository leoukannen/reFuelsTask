from datetime import date, datetime, timezone

from refuels.config import SnowflakeSettings
from refuels.db.models import LicenceRecord, snowflake_tables
from refuels.snowflake.destination import create_table_sql, snowflake_type
from refuels.snowflake.upload import _csv_value, _merge_sql

SF = SnowflakeSettings("acct", "user", "ROLE", "WH", "DB", "SCH", "token")
T = LicenceRecord.__table__


def test_only_licence_record_is_forwarded():
    assert [t.name for t in snowflake_tables()] == ["licence_record"]


def test_type_mapping():
    assert snowflake_type(T.c.id) == "NUMBER(38,0)"
    assert snowflake_type(T.c.operator_name) == "VARCHAR(255)"
    assert snowflake_type(T.c.oc_address) == "VARCHAR"
    assert snowflake_type(T.c.continuation_date) == "DATE"
    assert snowflake_type(T.c.valid_from) == "TIMESTAMP_TZ"
    assert snowflake_type(T.c.is_current) == "BOOLEAN"


def test_create_table_has_every_column_and_primary_key():
    sql = create_table_sql(SF, T)
    assert sql.startswith("CREATE TABLE IF NOT EXISTS DB.SCH.LICENCE_RECORD (")
    for c in T.columns:
        assert f"    {c.name.upper()} " in sql
    assert "PRIMARY KEY (ID)" in sql
    assert "OPERATOR_TYPE VARCHAR(100)," in sql          # nullable
    assert "LICENCE_NUMBER VARCHAR(20) NOT NULL" in sql  # not null


def test_csv_values():
    assert _csv_value(None) == r"\N"
    assert _csv_value(True) == "TRUE"
    assert _csv_value(date(2031, 9, 30)) == "2031-09-30"
    assert _csv_value(datetime(2026, 12, 3, 13, 0, tzinfo=timezone.utc)) == "2026-12-03 13:00:00.000000 +0000"


def test_merge_matches_on_id():
    sql = _merge_sql("DB.SCH.LICENCE_RECORD", "DB.SCH.LICENCE_RECORD__UPLOAD")
    assert "ON t.ID = s.ID" in sql and "t.ID = s.ID," not in sql


def test_token_never_in_repr():
    assert "token" not in repr(SF).replace("token=***", "")
