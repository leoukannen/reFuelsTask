"""Reporting views, defined once in SQL that runs unchanged on PostgreSQL and Snowflake.

PostgreSQL: created by an Alembic migration (which freezes a copy of the SQL; a test checks
the copy still matches). Snowflake: created by script C over the LICENCE_RECORD table that
script B fills, so both databases report the same numbers once B has run.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class View:
    name: str
    comment: str
    template: str  # {licence_record} = the fully qualified licence_record table

    def select_sql(self, licence_record: str) -> str:
        return self.template.format(licence_record=licence_record)


# One row per metric:
#   total_rows           every row in licence_record (all versions, current and closed)
#   active_hgv_vehicles  heavy goods vehicles on licences that are currently valid. Each licence
#                        appears once per transport manager x director, all rows repeating the
#                        same vehicle count, so it is counted once per licence. Uses
#                        VehiclesSpecified (vehicles actually on the licence), not the
#                        authorised maximum.
LICENCE_SUMMARY = View(
    name="licence_summary",
    comment="Totals: rows in licence_record, and vehicles specified on currently valid licences.",
    template="""SELECT 'total_rows' AS metric, CAST(COUNT(*) AS BIGINT) AS total
FROM {licence_record}
UNION ALL
SELECT 'active_hgv_vehicles' AS metric, CAST(COALESCE(SUM(vehicles), 0) AS BIGINT) AS total
FROM (
    SELECT licence_number, MAX(vehicles_specified) AS vehicles
    FROM {licence_record}
    WHERE is_current AND licence_status = 'lsts_valid'
    GROUP BY licence_number
) AS valid_licences""",
)

VIEWS = [LICENCE_SUMMARY]
