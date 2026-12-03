"""Record identity: LicenceNumber + OCAddress + TransportManager + DirectorOrPartner.

The key used to be LicenceNumber + OperatorName + TransportManager + DirectorOrPartner.
This re-computes record_key on every stored row (current and closed versions) exactly as
refuels.intake.validate does: sha256 of the stripped values joined by U+001F, with an empty
value for a missing OCAddress. Stored values are already stripped, and empty ones are NULL.
Without it, the next changed file would close every record and insert it again under the
new key. The data and the history of each record are otherwise unchanged.

Script B notices the new keys through its fingerprint and re-sends the rows (MERGE on ID).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _key_sql(second_field: str) -> str:
    return (
        "encode(sha256(convert_to(concat_ws(chr(31), licence_number, "
        f"coalesce({second_field}, ''), transport_manager, director_or_partner), 'UTF8')), 'hex')"
    )


def _rekey(second_field: str) -> None:
    conn = op.get_bind()
    clashes = conn.execute(sa.text(f"""
        SELECT count(*) FROM (
            SELECT 1 FROM refuels.licence_record WHERE is_current
            GROUP BY {_key_sql(second_field)} HAVING count(*) > 1) AS c""")).scalar()
    if clashes:
        raise RuntimeError(
            f"Cannot change the record identity: {clashes} new key(s) would be shared by more than "
            f"one current record. Resolve those records first.")
    conn.execute(sa.text(f"UPDATE refuels.licence_record SET record_key = {_key_sql(second_field)}"))


def upgrade() -> None:
    _rekey("oc_address")


def downgrade() -> None:
    _rekey("operator_name")
