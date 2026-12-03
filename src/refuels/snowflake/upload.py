"""Script B (upload): PostgreSQL -> Snowflake, idempotent, tracked per row.

Assumes script C has prepared the destination; if anything is missing it logs an error and
sends nothing. Unsent rows are those with no entry in refuels.snowflake_upload, or whose state
changed since they were sent (fingerprint mismatch, e.g. a version that was closed later).

Per batch: rows -> CSV -> PUT to the stage of a session-scoped TEMPORARY table -> COPY ->
MERGE on ID into the target table -> mark the rows as sent in PostgreSQL. A failure stops the
run; rows not yet marked are simply re-sent next time (MERGE makes that safe).
"""

from __future__ import annotations

import csv
import json
import logging
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine

from refuels.config import REPORT_DIR, UPLOAD_BATCH_SIZE, MissingCredentialsError, SnowflakeSettings
from refuels.db.models import LicenceRecord, SnowflakeUpload
from refuels.snowflake.destination import connect, fq_name, inspect

logger = logging.getLogger(__name__)

TABLE = LicenceRecord.__table__
COLUMNS = [c.name for c in TABLE.columns]
SF_COLUMNS = [c.upper() for c in COLUMNS]

# Covers everything that can change on a stored row: its data, its closing, and its key
# (re-computed by a migration when the record identity changes).
_FINGERPRINT = "md5(lr.record_key || '|' || lr.row_hash || '|' || coalesce(lr.valid_to::text, ''))"
_UNSENT_WHERE = f"su.record_id IS NULL OR su.fingerprint <> {_FINGERPRINT}"
_SELECT_UNSENT = text(f"""
    SELECT {', '.join('lr.' + c for c in COLUMNS)}, {_FINGERPRINT} AS fingerprint
      FROM refuels.licence_record lr
      LEFT JOIN refuels.snowflake_upload su ON su.record_id = lr.id
     WHERE {_UNSENT_WHERE}
     ORDER BY lr.id
     LIMIT :limit
""")
_COUNT_UNSENT = text(f"""
    SELECT count(*) FROM refuels.licence_record lr
      LEFT JOIN refuels.snowflake_upload su ON su.record_id = lr.id
     WHERE {_UNSENT_WHERE}
""")

_NULL = r"\N"
_TIMESTAMP_FORMAT = "YYYY-MM-DD HH24:MI:SS.FF6 TZHTZM"
_FILE_FORMAT = (
    "TYPE = CSV FIELD_DELIMITER = ',' FIELD_OPTIONALLY_ENCLOSED_BY = '\"' "
    "ESCAPE_UNENCLOSED_FIELD = NONE NULL_IF = ('\\\\N') EMPTY_FIELD_AS_NULL = FALSE "
    f"ENCODING = 'UTF8' DATE_FORMAT = 'YYYY-MM-DD' TIMESTAMP_FORMAT = '{_TIMESTAMP_FORMAT}'"
)


@dataclass
class UploadResult:
    ok: bool = True
    sent: int = 0
    total_sent: int = 0
    pending: int = 0


def _csv_value(value):
    if value is None:
        return _NULL
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S.%f %z")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def count_unsent(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(_COUNT_UNSENT).scalar_one()


def _total_sent(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(SnowflakeUpload)).scalar_one()


def write_missing_credentials_report(engine: Engine, error: MissingCredentialsError) -> Path:
    pending = count_unsent(engine)
    now = datetime.now(timezone.utc)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f"snowflake_upload_{now:%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps({
        "generated_at": now.isoformat(),
        "status": "not sent: Snowflake credentials are not available",
        "missing": error.missing,
        "rows_that_would_be_sent": {TABLE.name: pending},
    }, indent=2), encoding="utf-8")
    logger.info("Report written to %s: %d row(s) would be sent to Snowflake.", path, pending)
    return path


def _merge_sql(target: str, stage_table: str) -> str:
    updates = ", ".join(f"t.{c} = s.{c}" for c in SF_COLUMNS if c != "ID")
    cols = ", ".join(SF_COLUMNS)
    vals = ", ".join(f"s.{c}" for c in SF_COLUMNS)
    return (f"MERGE INTO {target} t USING {stage_table} s ON t.ID = s.ID "
            f"WHEN MATCHED THEN UPDATE SET {updates} "
            f"WHEN NOT MATCHED THEN INSERT ({cols}) VALUES ({vals})")


def run_upload(engine: Engine, sf: SnowflakeSettings) -> UploadResult:
    result = UploadResult()
    target = fq_name(sf, TABLE)
    stage_table = fq_name(sf, TABLE, "__UPLOAD")
    table_stage = f"@{sf.database}.{sf.schema}.%{TABLE.name.upper()}__UPLOAD"

    with connect(sf) as conn, conn.cursor() as cur, tempfile.TemporaryDirectory(prefix="refuels_upload_") as tmp:
        state = inspect(cur, sf)
        if not state.tables_ready:
            logger.error("Snowflake destination is not ready (%s); nothing was sent. "
                         "Run snowflake-setup (script C) first.", state.describe(sf))
            result.ok = False
            result.pending = count_unsent(engine)
            return result

        result.pending = count_unsent(engine)
        if result.pending == 0:
            logger.info("No unsent rows; nothing to upload.")
            result.total_sent = _total_sent(engine)
            return result
        logger.info("%d row(s) to send to %s.", result.pending, target)

        # Session-scoped: dropped automatically when the connection closes.
        cur.execute(f"CREATE TEMPORARY TABLE IF NOT EXISTS {stage_table} LIKE {target}")
        csv_path = Path(tmp) / "batch.csv"

        while True:
            with engine.connect() as pg:
                rows = pg.execute(_SELECT_UNSENT, {"limit": UPLOAD_BATCH_SIZE}).mappings().all()
            if not rows:
                break

            with csv_path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh, lineterminator="\n")
                for row in rows:
                    writer.writerow([_csv_value(row[c]) for c in COLUMNS])

            cur.execute(f"TRUNCATE TABLE {stage_table}")
            cur.execute(f"PUT 'file://{csv_path.as_posix()}' {table_stage} AUTO_COMPRESS = TRUE OVERWRITE = TRUE")
            cur.execute(f"COPY INTO {stage_table} ({', '.join(SF_COLUMNS)}) FROM {table_stage} "
                        f"FILE_FORMAT = ({_FILE_FORMAT}) ON_ERROR = ABORT_STATEMENT PURGE = TRUE")
            loaded = sum(int(r[3]) for r in cur.fetchall() if str(r[1]).upper() == "LOADED")
            if loaded != len(rows):
                raise RuntimeError(f"COPY loaded {loaded} row(s) but {len(rows)} were staged.")
            cur.execute(_merge_sql(target, stage_table))

            now = datetime.now(timezone.utc)
            with engine.begin() as pg:
                stmt = pg_insert(SnowflakeUpload).values(
                    [{"record_id": r["id"], "fingerprint": r["fingerprint"], "sent_at": now} for r in rows])
                pg.execute(stmt.on_conflict_do_update(
                    index_elements=[SnowflakeUpload.record_id],
                    set_={"fingerprint": stmt.excluded.fingerprint, "sent_at": stmt.excluded.sent_at}))
            result.sent += len(rows)
            logger.info("Sent %d/%d row(s).", result.sent, result.pending)

    result.total_sent = _total_sent(engine)
    return result
