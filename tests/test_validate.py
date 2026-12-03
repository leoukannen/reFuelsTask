from datetime import date

import pytest

from refuels.intake.validate import (
    EXPECTED_HEADER,
    HeaderError,
    QuarantinedRow,
    ValidRow,
    check_header,
    validate_file,
    validate_row,
)

GOOD = {
    "GeographicRegion": "Wales", "LicenceNumber": "OG2094502", "LicenceType": "Restricted",
    "OperatorName": "ALLAN EDGAR HUGHES & PARTNERS", "OperatorType": "Partnership",
    "CorrespondenceAddress": "BERRIEW PLAS DWPA   WELSHPOOL  GB SY21 8PS",
    "OCAddress": "BERRIEW PLAS DWPA   WELSHPOOL  GB SY21 8PS", "TransportManager": "No Transport Manager",
    "NumberOfVehiclesAuthorised": "1", "NumberOfTrailersAuthorised": "", "VehiclesSpecified": "1",
    "TrailersSpecified": "0", "DirectorOrPartner": "ALLAN EDGAR HUGHES (Partner)",
    "LicenceStatus": "lsts_valid", "ContinuationDate": "2031-09-30", "CompanyRegNumber": "",
}


def _csv(tmp_path, rows, header=EXPECTED_HEADER):
    import csv
    path = tmp_path / "f.csv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow([r[h] for h in EXPECTED_HEADER])
    return path


def test_valid_row_is_typed():
    out = validate_row(dict(GOOD), 2)
    assert isinstance(out, ValidRow)
    assert out.values["number_of_vehicles_authorised"] == 1
    assert out.values["number_of_trailers_authorised"] is None
    assert out.values["continuation_date"] == date(2031, 9, 30)
    assert out.values["company_reg_number"] is None
    assert len(out.record_key) == 64 and len(out.row_hash) == 64


def test_record_key_ignores_non_key_columns_but_hash_does_not():
    a = validate_row(dict(GOOD), 2)
    b = validate_row({**GOOD, "VehiclesSpecified": "3"}, 3)
    assert a.record_key == b.record_key
    assert a.row_hash != b.row_hash


@pytest.mark.parametrize("field,value,reason", [
    ("LicenceNumber", "", "required value is empty"),
    ("LicenceNumber", "12345", "unexpected format"),
    ("NumberOfVehiclesAuthorised", "-1", "not a non-negative integer"),
    ("ContinuationDate", "31/12/2030", "not a valid YYYY-MM-DD date"),
    ("OperatorName", "X" * 300, "longer than 255"),
])
def test_invalid_rows_are_quarantined(field, value, reason):
    out = validate_row({**GOOD, field: value}, 7)
    assert isinstance(out, QuarantinedRow)
    assert out.line_number == 7
    assert any(reason in r for r in out.reasons)


def test_short_row_is_quarantined():
    row = dict(GOOD)
    row["CompanyRegNumber"] = None  # what csv.DictReader gives for a missing trailing field
    out = validate_row(row, 2)
    assert isinstance(out, QuarantinedRow)


def test_header_must_match():
    check_header(list(EXPECTED_HEADER))
    with pytest.raises(HeaderError):
        check_header(EXPECTED_HEADER[:-1])


def test_file_deduplication(tmp_path):
    other = {**GOOD, "DirectorOrPartner": "GILLIAN BARBARA HUGHES (Partner)"}
    conflict_a = {**GOOD, "LicenceNumber": "OG1000001"}
    conflict_b = {**conflict_a, "VehiclesSpecified": "5"}
    path = _csv(tmp_path, [GOOD, GOOD, other, conflict_a, conflict_b, {**GOOD, "LicenceNumber": "bad"}])
    result = validate_file(path)
    assert result.exact_duplicates == 1
    assert {r.values["director_or_partner"] for r in result.valid} == {
        "ALLAN EDGAR HUGHES (Partner)", "GILLIAN BARBARA HUGHES (Partner)"}
    reasons = [r.reasons[0] for r in result.quarantined]
    assert sum("conflicting rows" in r for r in reasons) == 2
    assert sum("unexpected format" in r for r in reasons) == 1


def test_bad_header_rejects_file(tmp_path):
    path = _csv(tmp_path, [GOOD], header=[h.upper() for h in EXPECTED_HEADER])
    with pytest.raises(HeaderError):
        validate_file(path)
