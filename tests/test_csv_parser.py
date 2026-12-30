from app.services.csv_parser import parse_and_validate
from tests.conftest import make_csv


def test_valid_csv():
    res, rows = parse_and_validate(make_csv(3), max_rows=20)
    assert res.valid and res.total_rows == 3 and len(rows) == 3
    assert rows[0].name == "Hospital 1" and rows[0].phone == "555-0001" and rows[0].row == 1


def test_phone_optional_and_missing_column():
    raw = b"name,address\nA,1 St\nB,2 St\n"
    res, rows = parse_and_validate(raw, 20)
    assert res.valid and [r.phone for r in rows] == [None, None]


def test_empty_phone_becomes_none():
    res, rows = parse_and_validate(b"name,address,phone\nA,1 St,\n", 20)
    assert res.valid and rows[0].phone is None


def test_utf8_bom_and_header_case_whitespace():
    raw = "﻿ Name , ADDRESS ,Phone\nA,1 St,555\n".encode("utf-8")
    res, rows = parse_and_validate(raw, 20)
    assert res.valid and rows[0].name == "A"


def test_empty_file():
    res, _ = parse_and_validate(b"", 20)
    assert not res.valid and "empty" in res.errors[0].message.lower()


def test_header_only():
    res, _ = parse_and_validate(b"name,address,phone\n", 20)
    assert not res.valid and "no hospital rows" in res.errors[0].message


def test_missing_required_column():
    res, _ = parse_and_validate(b"name,phone\nA,555\n", 20)
    assert not res.valid and "address" in res.errors[0].message


def test_too_many_rows():
    res, _ = parse_and_validate(make_csv(21), 20)
    assert not res.valid and any("Too many" in e.message for e in res.errors)


def test_exactly_max_rows_ok():
    res, rows = parse_and_validate(make_csv(20), 20)
    assert res.valid and len(rows) == 20


def test_row_level_errors_reported_with_row_numbers():
    raw = b"name,address,phone\nA,1 St,\n,2 St,\nC,,\n"
    res, rows = parse_and_validate(raw, 20)
    assert not res.valid
    assert {(e.row, e.field) for e in res.errors} == {(2, "name"), (3, "address")}
    assert len(rows) == 1


def test_duplicates_and_unknown_columns_are_warnings():
    raw = b"name,address,phone,notes\nA,1 St,555,x\nA,1 St,555,y\n"
    res, rows = parse_and_validate(raw, 20)
    assert res.valid and len(rows) == 2
    msgs = " ".join(w.message for w in res.warnings)
    assert "Duplicate of row 1" in msgs and "notes" in msgs


def test_unusual_phone_warning():
    res, _ = parse_and_validate(b"name,address,phone\nA,1 St,call me\n", 20)
    assert res.valid and res.warnings[0].field == "phone"


def test_field_too_long():
    raw = "name,address\n{},1 St\n".format("x" * 300).encode()
    res, _ = parse_and_validate(raw, 20)
    assert not res.valid and "exceeds" in res.errors[0].message


def test_non_utf8():
    res, _ = parse_and_validate(b"name,address\n\xff\xfe,1\n", 20)
    assert not res.valid and "UTF-8" in res.errors[0].message


def test_headerless_csv_assumes_order():
    res, rows = parse_and_validate(b"A,1 St,555\nB,2 St,\n", 20)
    assert res.valid and len(rows) == 2 and rows[1].address == "2 St"
    assert any("No header" in w.message for w in res.warnings)


def test_quoted_fields_with_commas():
    res, rows = parse_and_validate(b'name,address,phone\n"Mercy, Inc","1 St, Suite 2",555\n', 20)
    assert res.valid and rows[0].name == "Mercy, Inc" and rows[0].address == "1 St, Suite 2"


def test_blank_lines_ignored():
    res, rows = parse_and_validate(b"name,address\n\nA,1 St\n\n,\nB,2 St\n", 20)
    assert res.valid and len(rows) == 2
