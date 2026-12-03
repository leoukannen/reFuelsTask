"""View refuels.licence_summary: total rows, and vehicles on currently valid licences.

The SQL is frozen here (migrations must not change when app code does);
tests/test_views.py checks it still matches refuels.db.views.LICENCE_SUMMARY.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SELECT_SQL = """SELECT 'total_rows' AS metric, CAST(COUNT(*) AS BIGINT) AS total
FROM refuels.licence_record
UNION ALL
SELECT 'active_hgv_vehicles' AS metric, CAST(COALESCE(SUM(vehicles), 0) AS BIGINT) AS total
FROM (
    SELECT licence_number, MAX(vehicles_specified) AS vehicles
    FROM refuels.licence_record
    WHERE is_current AND licence_status = 'lsts_valid'
    GROUP BY licence_number
) AS valid_licences"""

COMMENT = "Totals: rows in licence_record, and vehicles specified on currently valid licences."


def upgrade() -> None:
    op.execute(f"CREATE VIEW refuels.licence_summary AS\n{SELECT_SQL}")
    op.execute(f"COMMENT ON VIEW refuels.licence_summary IS '{COMMENT}'")


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS refuels.licence_summary")
