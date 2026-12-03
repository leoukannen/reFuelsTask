"""Initial schema: source files, licence records (history), quarantine, Snowflake upload tracking.

Revision ID: 0001
Revises:
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = "refuels"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")

    op.create_table(
        "source_file",
        sa.Column("resource_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("last_modified", sa.String(64), nullable=True),
        sa.Column("etag", sa.String(255), nullable=True),
        sa.Column("content_sha256", sa.String(64), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=True),
        sa.Column("quarantined_count", sa.Integer(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_loaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("resource_id", name="pk_source_file"),
        schema=SCHEMA,
    )

    op.create_table(
        "licence_record",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("record_key", sa.String(64), nullable=False),
        sa.Column("row_hash", sa.String(64), nullable=False),
        sa.Column("geographic_region", sa.String(100), nullable=False),
        sa.Column("licence_number", sa.String(20), nullable=False),
        sa.Column("licence_type", sa.String(50), nullable=False),
        sa.Column("operator_name", sa.String(255), nullable=False),
        sa.Column("operator_type", sa.String(100), nullable=True),
        sa.Column("correspondence_address", sa.Text(), nullable=True),
        sa.Column("oc_address", sa.Text(), nullable=True),
        sa.Column("transport_manager", sa.String(255), nullable=False),
        sa.Column("number_of_vehicles_authorised", sa.Integer(), nullable=False),
        sa.Column("number_of_trailers_authorised", sa.Integer(), nullable=True),
        sa.Column("vehicles_specified", sa.Integer(), nullable=False),
        sa.Column("trailers_specified", sa.Integer(), nullable=False),
        sa.Column("director_or_partner", sa.String(255), nullable=False),
        sa.Column("licence_status", sa.String(50), nullable=False),
        sa.Column("continuation_date", sa.Date(), nullable=True),
        sa.Column("company_reg_number", sa.String(20), nullable=True),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("source_resource_id", sa.String(64), nullable=False),
        sa.Column("load_id", sa.String(32), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_licence_record"),
        schema=SCHEMA,
    )
    op.create_index("uq_licence_record_current_key", "licence_record", ["record_key"], unique=True,
                    schema=SCHEMA, postgresql_where=sa.text("is_current"))
    op.create_index("ix_licence_record_current_source", "licence_record", ["source_resource_id"],
                    schema=SCHEMA, postgresql_where=sa.text("is_current"))

    op.create_table(
        "quarantine",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source_resource_id", sa.String(64), nullable=False),
        sa.Column("load_id", sa.String(32), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("raw_row", postgresql.JSONB(), nullable=False),
        sa.Column("reasons", sa.Text(), nullable=False),
        sa.Column("quarantined_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_quarantine"),
        schema=SCHEMA,
    )

    op.create_table(
        "snowflake_upload",
        sa.Column("record_id", sa.BigInteger(), nullable=False),
        sa.Column("fingerprint", sa.String(32), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["record_id"], [f"{SCHEMA}.licence_record.id"], ondelete="CASCADE",
                                name="fk_snowflake_upload_record_id_licence_record"),
        sa.PrimaryKeyConstraint("record_id", name="pk_snowflake_upload"),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("snowflake_upload", schema=SCHEMA)
    op.drop_table("quarantine", schema=SCHEMA)
    op.drop_index("ix_licence_record_current_source", table_name="licence_record", schema=SCHEMA)
    op.drop_index("uq_licence_record_current_key", table_name="licence_record", schema=SCHEMA)
    op.drop_table("licence_record", schema=SCHEMA)
    op.drop_table("source_file", schema=SCHEMA)
