"""PostgreSQL data model (schema `refuels`), versioned with Alembic (see migrations/).

Tables whose `info` contains {"snowflake": True} are forwarded to Snowflake:
script C creates them there from these definitions, script B fills them.
Any change here needs a matching Alembic migration.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "refuels"

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA, naming_convention=NAMING_CONVENTION)


class SourceFile(Base):
    """State of each CSV published on data.gov.uk (drives skip-if-unmodified)."""

    __tablename__ = "source_file"

    resource_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text)
    last_modified: Mapped[str | None] = mapped_column(String(64))
    etag: Mapped[str | None] = mapped_column(String(255))
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    row_count: Mapped[int | None] = mapped_column(Integer)
    quarantined_count: Mapped[int | None] = mapped_column(Integer)
    last_checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_loaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LicenceRecord(Base):
    """Operator licence records with full change history (type-2 slowly changing dimension).

    Identity: LicenceNumber + OperatorName + TransportManager + DirectorOrPartner (`record_key`).
    A change to any column closes the current version (valid_to, is_current=false) and inserts
    a new one. Records that disappear from their source file are closed.
    """

    __tablename__ = "licence_record"
    __table_args__ = (
        Index("uq_licence_record_current_key", "record_key", unique=True,
              postgresql_where=text("is_current")),
        Index("ix_licence_record_current_source", "source_resource_id",
              postgresql_where=text("is_current")),
        {"info": {"snowflake": True}},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    record_key: Mapped[str] = mapped_column(String(64))
    row_hash: Mapped[str] = mapped_column(String(64))

    geographic_region: Mapped[str] = mapped_column(String(100))
    licence_number: Mapped[str] = mapped_column(String(20))
    licence_type: Mapped[str] = mapped_column(String(50))
    operator_name: Mapped[str] = mapped_column(String(255))
    operator_type: Mapped[str | None] = mapped_column(String(100))
    correspondence_address: Mapped[str | None] = mapped_column(Text)
    oc_address: Mapped[str | None] = mapped_column(Text)
    transport_manager: Mapped[str] = mapped_column(String(255))
    number_of_vehicles_authorised: Mapped[int] = mapped_column(Integer)
    number_of_trailers_authorised: Mapped[int | None] = mapped_column(Integer)
    vehicles_specified: Mapped[int] = mapped_column(Integer)
    trailers_specified: Mapped[int] = mapped_column(Integer)
    director_or_partner: Mapped[str] = mapped_column(String(255))
    licence_status: Mapped[str] = mapped_column(String(50))
    continuation_date: Mapped[date | None] = mapped_column(Date)
    company_reg_number: Mapped[str | None] = mapped_column(String(20))

    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_current: Mapped[bool] = mapped_column(Boolean)
    source_resource_id: Mapped[str] = mapped_column(String(64))
    load_id: Mapped[str] = mapped_column(String(32))


class Quarantine(Base):
    """Rows that failed validation (each one is also logged to warnings.log)."""

    __tablename__ = "quarantine"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_resource_id: Mapped[str] = mapped_column(String(64))
    load_id: Mapped[str] = mapped_column(String(32))
    line_number: Mapped[int] = mapped_column(Integer)
    raw_row: Mapped[dict] = mapped_column(JSONB)
    reasons: Mapped[str] = mapped_column(Text)
    quarantined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SnowflakeUpload(Base):
    """Per-row record of what script B sent to Snowflake.

    `fingerprint` captures the row state that was sent; when a sent row later changes
    (e.g. its version is closed), the fingerprint no longer matches and B re-sends it.
    """

    __tablename__ = "snowflake_upload"

    record_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.licence_record.id", ondelete="CASCADE"), primary_key=True
    )
    fingerprint: Mapped[str] = mapped_column(String(32))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def snowflake_tables():
    """Tables forwarded to Snowflake, in creation order."""
    return [t for t in Base.metadata.sorted_tables if t.info.get("snowflake")]
