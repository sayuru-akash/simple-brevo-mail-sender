"""CSV parsing, validation, and template variable resolution for bulk email sending."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from src.brevo_client import is_valid_email

MAX_CSV_FILE_SIZE = 5 * 1024 * 1024       # 5 MB
MAX_BULK_RECIPIENTS = 5000                 # per batch

_VARIABLE_RE = re.compile(r"\{\{(\w+)\}\}")


@dataclass
class CSVValidationResult:
    valid: bool = False
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    headers: list[str] = field(default_factory=list)
    valid_rows: list[dict[str, str]] = field(default_factory=list)
    invalid_rows: list[int] = field(default_factory=list)
    duplicate_emails: list[str] = field(default_factory=list)
    total_rows: int = 0
    total_valid: int = 0


def parse_csv(file_content: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Parse CSV content into headers and a list of row dicts.

    Handles UTF-8 with optional BOM, quoted fields with embedded commas and
    newlines, and mixed line endings.
    """
    text = file_content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    headers = [h.strip() for h in reader.fieldnames] if reader.fieldnames else []

    rows: list[dict[str, str]] = []
    for row in reader:
        stripped = {k.strip(): v.strip() if isinstance(v, str) else v for k, v in row.items()}
        if any(v for v in stripped.values()):
            rows.append(stripped)

    return headers, rows


def validate_csv(headers: list[str], rows: list[dict[str, str]]) -> CSVValidationResult:
    """Validate parsed CSV data and return a structured result.

    Checks for:
    - Non-empty CSV with at least one data row
    - ``email`` column present (case-insensitive)
    - Row count under ``MAX_BULK_RECIPIENTS``
    - Each row's email passes ``is_valid_email()``
    - Duplicate emails (first occurrence kept)
    """
    result = CSVValidationResult(headers=headers, total_rows=len(rows))

    if not headers:
        result.errors.append("CSV file has no headers.")
        return result
    if not rows:
        result.errors.append("CSV file contains no data rows.")
        return result
    if len(rows) > MAX_BULK_RECIPIENTS:
        result.errors.append(
            f"Too many recipients ({len(rows)}). Maximum is {MAX_BULK_RECIPIENTS:,} per batch."
        )
        return result

    email_col = _find_email_column(headers)
    if email_col is None:
        result.errors.append(
            "No 'email' column found in the CSV. "
            "The CSV must have a column named 'email' (case-insensitive)."
        )
        return result

    seen: set[str] = set()
    for i, row in enumerate(rows, start=1):
        email = row.get(email_col, "").strip()
        if not email or not is_valid_email(email):
            result.invalid_rows.append(i)
            continue
        lower = email.lower()
        if lower in seen:
            result.duplicate_emails.append(email)
            continue
        seen.add(lower)
        result.valid_rows.append(row)

    if not result.valid_rows:
        result.errors.append("No valid email addresses found in the CSV.")
    if result.invalid_rows:
        rows_list = ", ".join(str(r) for r in result.invalid_rows)
        result.warnings.append(f"Invalid email addresses skipped at row(s): {rows_list}.")
    if result.duplicate_emails:
        result.warnings.append(
            f"{len(result.duplicate_emails)} duplicate email(s) removed "
            f"(keeping first occurrence)."
        )

    result.total_valid = len(result.valid_rows)
    result.valid = bool(result.valid_rows) and not result.errors
    return result


def _find_email_column(headers: list[str]) -> str | None:
    """Find the email column name, case-insensitive."""
    for h in headers:
        if h.lower() == "email":
            return h
    return None


def resolve_template(template: str, variables: dict[str, str]) -> str:
    """Replace ``{{variable}}`` placeholders with corresponding values.

    Unmatched placeholders are left as-is in the output.
    Empty values replace the placeholder with an empty string.
    """
    def _replacer(match: re.Match) -> str:
        key = match.group(1)
        return variables.get(key, match.group(0))

    return _VARIABLE_RE.sub(_replacer, template)


def extract_variables(template: str) -> list[str]:
    """Extract and deduplicate ``{{variable}}`` names from a template string."""
    seen: set[str] = set()
    result: list[str] = []
    for key in _VARIABLE_RE.findall(template):
        if key not in seen:
            seen.add(key)
            result.append(key)
    return result


def generate_sample_csv() -> bytes:
    """Generate a sample CSV file with common columns and example data.

    Returns UTF-8 with BOM for Excel compatibility.
    """
    headers = ["email", "first_name", "last_name", "company"]
    rows = [
        ["john@example.com", "John", "Doe", "Acme Corp"],
        ["jane@example.com", "Jane", "Smith", "Globex Inc"],
        ["bob@example.com", "Bob", "Johnson", "Initech"],
    ]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    content = buf.getvalue()
    return "\ufeff".encode("utf-8") + content.encode("utf-8")
