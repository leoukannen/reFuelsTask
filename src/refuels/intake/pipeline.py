"""Script A (intake): data.gov.uk -> PostgreSQL.

Per CSV file listed by CKAN:
  1. HEAD request: unchanged Last-Modified + ETag -> skip (the only unskippable step).
  2. Download; unchanged SHA-256 -> skip (headers changed, content didn't).
  3. Validate (refuels.intake.validate): invalid rows -> refuels.quarantine + warnings.log.
  4. dlt pipeline loads the valid snapshot into the staging table refuels_staging.licence_snapshot
     (write_disposition=replace).
  5. One transaction merges the snapshot into refuels.licence_record (type-2 history),
     stores the quarantined rows and records the file's new state in refuels.source_file.
Each file is processed independently: a failure in one file is logged and the others continue.
"""

from __future__ import annotations

import json
import logging
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import dlt
from sqlalchemy import func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, Engine

from refuels.config import PostgresSettings
from refuels.db.models import LicenceRecord, Quarantine, SourceFile
from refuels.intake import ckan
from refuels.intake.validate import COLUMN_MAP, FileValidation, HeaderError, validate_file

logger = logging.getLogger(__name__)

STAGING_DATASET = "refuels_staging"
STAGING_TABLE = "licence_snapshot"
_STG = f"{STAGING_DATASET}.{STAGING_TABLE}"

_DATA_COLUMNS = list(COLUMN_MAP.values())
_INT_COLUMNS = {"number_of_vehicles_authorised", "number_of_trailers_authorised",
                "vehicles_specified", "trailers_specified"}

# Explicit dlt column hints so the staging table always has every column with a fixed type
# (dlt would otherwise skip columns that are entirely empty in a file).
STAGING_COLUMNS: dict[str, dict] = {
    "resource_id": {"data_type": "text", "nullable": False},
    "line_number": {"data_type": "bigint", "nullable": False},
    "record_key": {"data_type": "text", "nullable": False},
    "row_hash": {"data_type": "text", "nullable": False},
    **{
        c: {"data_type": "bigint" if c in _INT_COLUMNS else "date" if c == "continuation_date" else "text",
            "nullable": True}
        for c in _DATA_COLUMNS
    },
}

_COLS = ", ".join(_DATA_COLUMNS)
_S_COLS = ", ".join(f"s.{c}" for c in _DATA_COLUMNS)

# Close current versions of this file's records that changed or disappeared.
_CLOSE_FROM_SAME_FILE = text(f"""
    UPDATE refuels.licence_record lr
       SET valid_to = :now, is_current = false
     WHERE lr.is_current
       AND lr.source_resource_id = :rid
       AND NOT EXISTS (SELECT 1 FROM {_STG} s
                        WHERE s.record_key = lr.record_key AND s.row_hash = lr.row_hash)
""")
# Close current versions held by another file when this file now carries the key with other data
# (e.g. a licence moving between traffic areas).
_CLOSE_FROM_OTHER_FILES = text(f"""
    UPDATE refuels.licence_record lr
       SET valid_to = :now, is_current = false
      FROM {_STG} s
     WHERE lr.is_current
       AND lr.source_resource_id <> :rid
       AND s.record_key = lr.record_key
       AND s.row_hash <> lr.row_hash
""")
_INSERT_NEW_VERSIONS = text(f"""
    INSERT INTO refuels.licence_record
           (record_key, row_hash, {_COLS}, valid_from, valid_to, is_current, source_resource_id, load_id)
    SELECT s.record_key, s.row_hash, {_S_COLS}, :now, NULL, true, :rid, :load_id
      FROM {_STG} s
     WHERE NOT EXISTS (SELECT 1 FROM refuels.licence_record lr
                        WHERE lr.is_current AND lr.record_key = s.record_key)
     ORDER BY s.line_number
""")


@dataclass
class IntakeResult:
    ok: bool = True
    files_seen: int = 0
    files_loaded: int = 0
    new_rows: int = 0
    closed_rows: int = 0
    quarantined_rows: int = 0
    total_rows: int = 0


def _make_pipeline(settings: PostgresSettings, work_dir: Path):
    return dlt.pipeline(
        pipeline_name="refuels_intake",
        destination=dlt.destinations.postgres(credentials=settings.dlt_credentials()),
        dataset_name=STAGING_DATASET,
        pipelines_dir=str(work_dir / "dlt"),
    )


def _load_staging(pipeline, resource: ckan.Resource, validation: FileValidation) -> None:
    @dlt.resource(name=STAGING_TABLE, write_disposition="replace", columns=STAGING_COLUMNS)
    def licence_snapshot():
        for row in validation.valid:
            yield {"resource_id": resource.id, "line_number": row.line_number,
                   "record_key": row.record_key, "row_hash": row.row_hash, **row.values}

    pipeline.run(licence_snapshot())


def _merge(conn: Connection, resource: ckan.Resource, validation: FileValidation,
           version: ckan.RemoteVersion, sha256: str, load_id: str, now: datetime) -> tuple[int, int]:
    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_licence_snapshot_record_key ON {_STG} (record_key)"))
    conn.execute(text(f"ANALYZE {_STG}"))
    params = {"rid": resource.id, "now": now, "load_id": load_id}
    closed = conn.execute(_CLOSE_FROM_SAME_FILE, params).rowcount
    closed += conn.execute(_CLOSE_FROM_OTHER_FILES, params).rowcount
    inserted = conn.execute(_INSERT_NEW_VERSIONS, params).rowcount

    if validation.quarantined:
        conn.execute(insert(Quarantine), [
            {"source_resource_id": resource.id, "load_id": load_id, "line_number": q.line_number,
             "raw_row": q.raw, "reasons": "; ".join(q.reasons), "quarantined_at": now}
            for q in validation.quarantined
        ])
    _save_state(conn, resource, version, now, sha256=sha256, loaded=True,
                row_count=len(validation.valid), quarantined=len(validation.quarantined))
    return inserted, closed


def _save_state(conn: Connection, resource: ckan.Resource, version: ckan.RemoteVersion, now: datetime,
                sha256: str | None = None, loaded: bool = False,
                row_count: int | None = None, quarantined: int | None = None) -> None:
    values = {"resource_id": resource.id, "name": resource.name, "url": resource.url,
              "last_modified": version.last_modified, "etag": version.etag, "last_checked_at": now}
    if sha256 is not None:
        values["content_sha256"] = sha256
    if loaded:
        values.update(last_loaded_at=now, row_count=row_count, quarantined_count=quarantined)
    stmt = pg_insert(SourceFile).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[SourceFile.resource_id],
        set_={k: stmt.excluded[k] for k in values if k != "resource_id"},
    )
    conn.execute(stmt)


def _log_quarantine(resource: ckan.Resource, validation: FileValidation) -> None:
    for q in validation.quarantined:
        logger.warning("Quarantined row: file=%r line=%d reasons=[%s] row=%s",
                       resource.name, q.line_number, "; ".join(q.reasons),
                       json.dumps(q.raw, ensure_ascii=False))
    if validation.exact_duplicates:
        logger.warning("File %r: %d exact duplicate row(s) ignored (same record key, identical data).",
                       resource.name, validation.exact_duplicates)


def run_intake(engine: Engine, settings: PostgresSettings) -> IntakeResult:
    result = IntakeResult()
    load_id = uuid.uuid4().hex
    session = ckan.http_session()

    try:
        resources = ckan.list_csv_resources(session)
    except Exception:
        logger.exception("Could not list the dataset's files from the data.gov.uk API.")
        result.ok = False
        return result

    with tempfile.TemporaryDirectory(prefix="refuels_intake_") as tmp:
        work_dir = Path(tmp)
        pipeline = _make_pipeline(settings, work_dir)
        for resource in resources:
            result.files_seen += 1
            now = datetime.now(timezone.utc)
            try:
                version = ckan.remote_version(session, resource)
                with engine.connect() as conn:
                    state = conn.execute(
                        select(SourceFile).where(SourceFile.resource_id == resource.id)
                    ).mappings().first()

                if state and state["last_loaded_at"] and (state["last_modified"], state["etag"]) == (
                        version.last_modified, version.etag):
                    logger.info("%s: unchanged (Last-Modified %s), skipped.", resource.name, version.last_modified)
                    with engine.begin() as conn:
                        _save_state(conn, resource, version, now)
                    continue

                path = work_dir / f"{resource.id}.csv"
                sha256 = ckan.download(session, resource, path)
                if state and state["last_loaded_at"] and state["content_sha256"] == sha256:
                    logger.info("%s: headers changed but content is identical, skipped.", resource.name)
                    with engine.begin() as conn:
                        _save_state(conn, resource, version, now, sha256=sha256)
                    path.unlink(missing_ok=True)
                    continue

                validation = validate_file(path)
                path.unlink(missing_ok=True)
                if validation.encoding != "utf-8":
                    logger.warning("%s: not valid UTF-8, decoded as %s.", resource.name, validation.encoding)
                _log_quarantine(resource, validation)

                _load_staging(pipeline, resource, validation)
                with engine.begin() as conn:
                    inserted, closed = _merge(conn, resource, validation, version, sha256, load_id, now)

                result.files_loaded += 1
                result.new_rows += inserted
                result.closed_rows += closed
                result.quarantined_rows += len(validation.quarantined)
                logger.info("%s: %d valid rows, %d new version(s), %d closed, %d quarantined, %d duplicate(s).",
                            resource.name, len(validation.valid), inserted, closed,
                            len(validation.quarantined), validation.exact_duplicates)
            except HeaderError as exc:
                result.ok = False
                logger.error("%s (%s): file rejected: %s", resource.name, resource.url, exc)
            except Exception:
                result.ok = False
                logger.exception("%s (%s): processing failed; it will be retried on the next run.",
                                 resource.name, resource.url)

    with engine.connect() as conn:
        result.total_rows = conn.execute(select(func.count()).select_from(LicenceRecord)).scalar_one()
    return result
