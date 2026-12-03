"""Validation, typing and de-duplication of one operator licence CSV.

Rows that fail validation are returned as `QuarantinedRow`s (stored in refuels.quarantine and
logged to warnings.log by the caller). Nothing here touches the network or the database.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from sqlalchemy import String

from refuels.db.models import LicenceRecord

# CSV header -> column name in refuels.licence_record
COLUMN_MAP: dict[str, str] = {
    "GeographicRegion": "geographic_region",
    "LicenceNumber": "licence_number",
    "LicenceType": "licence_type",
    "OperatorName": "operator_name",
    "OperatorType": "operator_type",
    "CorrespondenceAddress": "correspondence_address",
    "OCAddress": "oc_address",
    "TransportManager": "transport_manager",
    "NumberOfVehiclesAuthorised": "number_of_vehicles_authorised",
    "NumberOfTrailersAuthorised": "number_of_trailers_authorised",
    "VehiclesSpecified": "vehicles_specified",
    "TrailersSpecified": "trailers_specified",
    "DirectorOrPartner": "director_or_partner",
    "LicenceStatus": "licence_status",
    "ContinuationDate": "continuation_date",
    "CompanyRegNumber": "company_reg_number",
}
EXPECTED_HEADER = list(COLUMN_MAP)

# The record identity agreed for this project (README, "Data model").
# OCAddress is optional: an empty one is part of the key as an empty value.
# Changing this needs a migration that re-keys stored rows (see migrations/versions/0003).
KEY_FIELDS = ("LicenceNumber", "OCAddress", "TransportManager", "DirectorOrPartner")

INT_FIELDS = {"NumberOfVehiclesAuthorised", "NumberOfTrailersAuthorised", "VehiclesSpecified", "TrailersSpecified"}
DATE_FIELDS = {"ContinuationDate"}
LICENCE_NUMBER_RE = re.compile(r"^[A-Z]{2}\d{5,8}$")

# Required = NOT NULL in the model; max lengths = String(n) in the model.
_TABLE = LicenceRecord.__table__
REQUIRED_FIELDS = {src for src, col in COLUMN_MAP.items() if not _TABLE.c[col].nullable}
MAX_LENGTHS = {
    src: _TABLE.c[col].type.length
    for src, col in COLUMN_MAP.items()
    if isinstance(_TABLE.c[col].type, String) and _TABLE.c[col].type.length
}

_SEP = "\x1f"


class HeaderError(ValueError):
    """The file's columns are not the expected ones: the whole file is rejected."""


@dataclass
class ValidRow:
    line_number: int
    values: dict  # column name -> typed value
    record_key: str
    row_hash: str


@dataclass
class QuarantinedRow:
    line_number: int
    raw: dict
    reasons: list[str]


@dataclass
class FileValidation:
    valid: list[ValidRow] = field(default_factory=list)
    quarantined: list[QuarantinedRow] = field(default_factory=list)
    exact_duplicates: int = 0
    encoding: str = "utf-8"


def _sha256(parts) -> str:
    return hashlib.sha256(_SEP.join(parts).encode("utf-8")).hexdigest()


def check_header(header: list[str] | None) -> None:
    if header is None:
        raise HeaderError("File is empty (no header row).")
    cleaned = [h.strip() for h in header]
    if cleaned != EXPECTED_HEADER:
        missing = [c for c in EXPECTED_HEADER if c not in cleaned]
        unexpected = [c for c in cleaned if c not in EXPECTED_HEADER]
        raise HeaderError(
            f"Unexpected CSV header. Missing: {missing or 'none'}; unexpected: {unexpected or 'none'}; "
            f"order differs: {not missing and not unexpected}."
        )


def validate_row(raw: dict, line_number: int) -> ValidRow | QuarantinedRow:
    reasons: list[str] = []
    if raw.get(None):  # csv.DictReader puts surplus fields under the None key
        reasons.append(f"{len(raw[None])} unexpected extra field(s)")
    stripped: dict[str, str] = {}
    for src in EXPECTED_HEADER:
        value = raw.get(src)
        if value is None:
            reasons.append(f"{src}: missing field (row too short)")
            value = ""
        stripped[src] = value.strip()

    values: dict = {}
    for src, col in COLUMN_MAP.items():
        value = stripped[src]
        if value == "":
            if src in REQUIRED_FIELDS:
                reasons.append(f"{src}: required value is empty")
            values[col] = None
            continue
        if src in MAX_LENGTHS and len(value) > MAX_LENGTHS[src]:
            reasons.append(f"{src}: longer than {MAX_LENGTHS[src]} characters")
        if src in INT_FIELDS:
            if not value.isdigit():
                reasons.append(f"{src}: not a non-negative integer ({value!r})")
                continue
            values[col] = int(value)
        elif src in DATE_FIELDS:
            try:
                values[col] = date.fromisoformat(value)
            except ValueError:
                reasons.append(f"{src}: not a valid YYYY-MM-DD date ({value!r})")
        else:
            values[col] = value

    if stripped["LicenceNumber"] and not LICENCE_NUMBER_RE.match(stripped["LicenceNumber"]):
        reasons.append(f"LicenceNumber: unexpected format ({stripped['LicenceNumber']!r})")

    if reasons:
        clean_raw = {k: v for k, v in raw.items() if k is not None}
        if raw.get(None):
            clean_raw["__extra_fields__"] = raw[None]
        return QuarantinedRow(line_number, clean_raw, reasons)

    return ValidRow(
        line_number=line_number,
        values=values,
        record_key=_sha256(stripped[f] for f in KEY_FIELDS),
        row_hash=_sha256(stripped[f] for f in EXPECTED_HEADER),
    )


def _decode(data: bytes) -> tuple[str, str]:
    try:
        return data.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace"), "cp1252"


def validate_file(path: Path) -> FileValidation:
    text, encoding = _decode(path.read_bytes())
    reader = csv.DictReader(io.StringIO(text, newline=""))
    check_header(reader.fieldnames)
    reader.fieldnames = [h.strip() for h in reader.fieldnames]

    result = FileValidation(encoding=encoding)
    by_key: dict[str, list[ValidRow]] = defaultdict(list)
    for row in reader:
        line_number = reader.line_num
        outcome = validate_row(row, line_number)
        if isinstance(outcome, QuarantinedRow):
            result.quarantined.append(outcome)
        else:
            by_key[outcome.record_key].append(outcome)

    # De-duplication within the file:
    #   identical rows for the same key -> keep one (counted, logged as a warning by the caller)
    #   differing rows for the same key -> ambiguous, all quarantined
    for rows in by_key.values():
        if len(rows) == 1:
            result.valid.append(rows[0])
        elif len({r.row_hash for r in rows}) == 1:
            result.valid.append(rows[0])
            result.exact_duplicates += len(rows) - 1
        else:
            lines = ", ".join(str(r.line_number) for r in rows)
            for r in rows:
                raw = {src: ("" if r.values[col] is None else str(r.values[col]))
                       for src, col in COLUMN_MAP.items()}
                result.quarantined.append(QuarantinedRow(
                    r.line_number, raw,
                    [f"conflicting rows for the same record key "
                     f"({', '.join(KEY_FIELDS)}) on lines {lines}"],
                ))
    result.valid.sort(key=lambda r: r.line_number)
    result.quarantined.sort(key=lambda r: r.line_number)
    return result
