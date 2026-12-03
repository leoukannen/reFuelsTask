import importlib.util
from pathlib import Path

from refuels.config import SnowflakeSettings
from refuels.db.views import LICENCE_SUMMARY, VIEWS
from refuels.snowflake.destination import DestinationState, create_view_sql, view_select_sql

SF = SnowflakeSettings("acct", "user", "ROLE", "WH", "DB", "SCH", "token")
MIGRATION = Path(__file__).parents[1] / "migrations" / "versions" / "0002_licence_summary_view.py"


def _migration():
    spec = importlib.util.spec_from_file_location("m0002", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_postgres_migration_matches_view_definition():
    m = _migration()
    assert m.SELECT_SQL == LICENCE_SUMMARY.select_sql("refuels.licence_record")
    assert m.COMMENT == LICENCE_SUMMARY.comment


def test_snowflake_view_reads_the_uploaded_table():
    sql = create_view_sql(SF, LICENCE_SUMMARY)
    assert sql.startswith("CREATE OR REPLACE VIEW DB.SCH.LICENCE_SUMMARY\n")
    assert sql.count("FROM DB.SCH.LICENCE_RECORD") == 2
    assert view_select_sql(SF, LICENCE_SUMMARY) in sql


def test_view_does_not_block_uploads():
    state = DestinationState(True, True, True, missing_views=["LICENCE_SUMMARY"])
    assert state.tables_ready and not state.ready
    assert "view LICENCE_SUMMARY" in state.describe(SF)


def test_views_registered():
    assert [v.name for v in VIEWS] == ["licence_summary"]
