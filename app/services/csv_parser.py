"""CSV parsing and validation.

Rules
-----
Errors (block processing):
  * file empty / not UTF-8 / not parseable as CSV
  * missing required header ``name`` or ``address``
  * a row with empty ``name`` or ``address``
  * field longer than ``MAX_FIELD_LENGTH``
  * more than ``max_rows`` data rows
Warnings (processing allowed):
  * unknown extra columns (ignored)
  * duplicate name+address within the file
  * phone containing unusual characters
"""
import csv
import io
import re
from typing import Dict, List, Optional, Tuple

from app.models import CSVValidationResult, HospitalInput, ValidationIssue

REQUIRED_COLUMNS = ("name", "address")
OPTIONAL_COLUMNS = ("phone",)
KNOWN_COLUMNS = REQUIRED_COLUMNS + OPTIONAL_COLUMNS
MAX_FIELD_LENGTH = 255
PHONE_RE = re.compile(r"^[0-9+()\-.\s xX]{3,32}$")


def _decode(raw: bytes) -> Tuple[Optional[str], Optional[str]]:
    for encoding in ("utf-8-sig",):
        try:
            return raw.decode(encoding), None
        except UnicodeDecodeError:
            pass
    return None, "File is not valid UTF-8 text"


def parse_and_validate(raw: bytes, max_rows: int, preview_limit: int = 50) -> Tuple[CSVValidationResult, List[HospitalInput]]:
    errors: List[ValidationIssue] = []
    warnings: List[ValidationIssue] = []
    hospitals: List[HospitalInput] = []

    def result() -> CSVValidationResult:
        return CSVValidationResult(
            valid=not errors,
            total_rows=len(hospitals),
            max_rows=max_rows,
            errors=errors,
            warnings=warnings,
            preview=hospitals[:preview_limit],
        )

    if not raw or not raw.strip():
        errors.append(ValidationIssue(message="File is empty"))
        return result(), hospitals

    text, decode_err = _decode(raw)
    if decode_err or text is None:
        errors.append(ValidationIssue(message=decode_err or "Unable to decode file"))
        return result(), hospitals

    try:
        reader = csv.reader(io.StringIO(text))
        rows = [r for r in reader]
    except csv.Error as exc:
        errors.append(ValidationIssue(message="Malformed CSV: {}".format(exc)))
        return result(), hospitals

    # Drop fully-blank lines
    rows = [r for r in rows if any(cell.strip() for cell in r)]
    if not rows:
        errors.append(ValidationIssue(message="File is empty"))
        return result(), hospitals

    header = [h.strip().lower() for h in rows[0]]
    has_header = "name" in header or "address" in header
    if not has_header:
        # Headerless CSV: assume positional name,address,phone
        if len(header) < 2:
            errors.append(
                ValidationIssue(message="Missing header row. Expected columns: name,address,phone")
            )
            return result(), hospitals
        warnings.append(
            ValidationIssue(message="No header row detected; assuming column order name,address,phone")
        )
        header = list(KNOWN_COLUMNS[: len(header)]) + [
            "extra_{}".format(i) for i in range(max(0, len(header) - 3))
        ]
        data_rows = rows
    else:
        data_rows = rows[1:]

    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        errors.append(
            ValidationIssue(message="Missing required column(s): {}".format(", ".join(missing)))
        )
        return result(), hospitals

    extra = [h for h in header if h and h not in KNOWN_COLUMNS and not h.startswith("extra_")]
    if extra:
        warnings.append(
            ValidationIssue(message="Ignoring unknown column(s): {}".format(", ".join(extra)))
        )

    idx: Dict[str, int] = {}
    for i, col in enumerate(header):
        if col in KNOWN_COLUMNS and col not in idx:
            idx[col] = i

    if not data_rows:
        errors.append(ValidationIssue(message="CSV contains a header but no hospital rows"))
        return result(), hospitals

    if len(data_rows) > max_rows:
        errors.append(
            ValidationIssue(
                message="Too many hospitals: {} rows found, maximum is {}".format(len(data_rows), max_rows)
            )
        )

    seen: Dict[Tuple[str, str], int] = {}
    for n, row in enumerate(data_rows, start=1):
        def cell(col: str) -> str:
            i = idx.get(col)
            if i is None or i >= len(row):
                return ""
            return row[i].strip()

        name, address, phone = cell("name"), cell("address"), cell("phone")
        row_ok = True
        for col, val in (("name", name), ("address", address)):
            if not val:
                errors.append(ValidationIssue(row=n, field=col, message="'{}' is required".format(col)))
                row_ok = False
        for col, val in (("name", name), ("address", address), ("phone", phone)):
            if len(val) > MAX_FIELD_LENGTH:
                errors.append(
                    ValidationIssue(
                        row=n, field=col,
                        message="'{}' exceeds {} characters".format(col, MAX_FIELD_LENGTH),
                    )
                )
                row_ok = False
        if phone and not PHONE_RE.match(phone):
            warnings.append(
                ValidationIssue(row=n, field="phone", message="Phone '{}' looks unusual".format(phone))
            )
        key = (name.lower(), address.lower())
        if row_ok and key in seen:
            warnings.append(
                ValidationIssue(
                    row=n, message="Duplicate of row {} (same name and address)".format(seen[key])
                )
            )
        elif row_ok:
            seen[key] = n

        if row_ok:
            hospitals.append(HospitalInput(row=n, name=name, address=address, phone=phone or None))

    res = result()
    res.total_rows = len(data_rows)
    return res, hospitals
