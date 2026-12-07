"""Reading a sheet of leads that the owner uploads: an Excel .xlsx or a CSV, as plain rows.

Nothing here touches the database or judges a row (see `lead_import.py`). The file comes from the
panel, so it is read defensively: a size cap at the route, a row cap here, text only, no NUL. An
error names what is wrong with the sheet, never the content of a cell.
"""

import csv
import io
import unicodedata
import zipfile
from datetime import date, datetime
from typing import Any

from openpyxl import Workbook, load_workbook

MAX_ROWS = 2000
MAX_BYTES = 5 * 1024 * 1024
# A sheet with formatting far below its data makes Excel write those empty rows too.
MAX_SCANNED_ROWS = 50_000
# Our ten columns sit in the first ones; a sheet that declares thousands is read no further.
MAX_COLUMNS_READ = 64
# A workbook is a zip: 5 MB of upload must not unpack into gigabytes.
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
XLSX_MAGIC = b"PK"
CSV_SEPARATORS = (",", ";", "\t")

REQUIRED = ("company", "state", "reason", "link")
OPTIONAL = ("posting_title", "website", "city", "country", "person", "job_title", "email")
COLUMNS = (*REQUIRED, *OPTIONAL)
# Header as written in the sheet (lower case, no accents, `_` as a space) -> our column. The
# Spanish headers of the first sheets stay as aliases.
ALIASES = {
    "company": "company",
    "empresa": "company",
    "state": "state",
    "estado": "state",
    "reason": "reason",
    "motivo": "reason",
    "link": "link",
    "enlace": "link",
    "url": "link",
    "posting title": "posting_title",
    "job posting": "posting_title",
    "posting": "posting_title",
    "puesto": "posting_title",
    "title": "posting_title",
    "website": "website",
    "web": "website",
    "city": "city",
    "ciudad": "city",
    "country": "country",
    "pais": "country",
    "person": "person",
    "persona": "person",
    "contact": "person",
    "name": "person",
    "job title": "job_title",
    "role": "job_title",
    "cargo": "job_title",
    "email": "email",
    "correo": "email",
}
EXAMPLE_ROW = {
    "company": "Example Accounting LLC",
    "state": "TX",
    "reason": "Hiring a tax administrative assistant for the season",
    "link": "https://example.com/jobs/tax-admin",
    "posting_title": "Tax Administrative Assistant",
    "website": "https://example.com",
    "city": "Austin",
    "country": "US",
    "person": "Jane Doe",
    "job_title": "Owner",
    "email": "jane@example.com",
}

NOT_A_SHEET = "This file is not an Excel (.xlsx) or CSV sheet with a header row."
TOO_BIG_UNPACKED = "This Excel file is too large once unpacked. Save it again as a plain sheet."
NO_ROWS = "This sheet has no rows under the header."
TOO_MANY_ROWS = f"This sheet has more than {MAX_ROWS:,} rows. Split it and upload it in parts."

Row = dict[str, Any]


class SheetInvalid(ValueError):
    """The file cannot be read as a sheet of leads; the message is for the owner."""


def _header_name(value: Any) -> str | None:
    """Our column for a header cell, or None when it is not one of ours."""
    text = "".join(
        c for c in unicodedata.normalize("NFKD", str(value or "")) if not unicodedata.combining(c)
    )
    return ALIASES.get(" ".join(text.replace("_", " ").lower().split()))


def _cell_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime | date):
        value = value.isoformat()
    text = str(value).replace("\x00", "").strip()
    return text or None


def _xlsx_rows(content: bytes) -> list[list[Any]]:
    """The first sheet's rows, the header first. Any failure to open it is `NOT_A_SHEET`.

    Bounded on purpose: at most MAX_SCANNED_ROWS rows of MAX_COLUMNS_READ cells, whatever size
    the sheet declares.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            unpacked = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile as exc:
        raise SheetInvalid(NOT_A_SHEET) from exc
    if unpacked > MAX_UNPACKED_BYTES:
        raise SheetInvalid(TOO_BIG_UNPACKED)
    try:
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many classes for a broken or fake workbook
        raise SheetInvalid(NOT_A_SHEET) from exc
    try:
        cells_of_rows = book.worksheets[0].iter_rows(
            values_only=True, max_row=MAX_SCANNED_ROWS, max_col=MAX_COLUMNS_READ
        )
        return [list(cells) for cells in cells_of_rows]
    except Exception as exc:
        raise SheetInvalid(NOT_A_SHEET) from exc
    finally:
        book.close()


def _csv_rows(content: bytes) -> list[list[Any]]:
    text = None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise SheetInvalid(NOT_A_SHEET)
    text = text.replace("\x00", "")
    first_line = text.split("\n", 1)[0]
    separator = max(CSV_SEPARATORS, key=first_line.count)
    try:
        return [
            list(cells) for cells in csv.reader(io.StringIO(text, newline=""), delimiter=separator)
        ]
    except csv.Error as exc:
        raise SheetInvalid(NOT_A_SHEET) from exc


def read_sheet(content: bytes, filename: str) -> list[Row]:
    """The sheet's rows keyed by our column names, each with `sheet_row`, its number in the sheet.

    Empty rows are skipped. Raises SheetInvalid when the file is no sheet, lacks a required
    column, has no rows, or has more than MAX_ROWS.
    """
    raw = _xlsx_rows(content) if content.startswith(XLSX_MAGIC) else _csv_rows(content)
    if not raw:
        raise SheetInvalid(NOT_A_SHEET)
    positions: dict[str, int] = {}
    for index, cell in enumerate(raw[0]):
        name = _header_name(cell)
        if name is not None:
            positions.setdefault(name, index)
    missing = sorted(set(REQUIRED) - set(positions))
    if len(missing) == len(REQUIRED):
        raise SheetInvalid(NOT_A_SHEET)
    if missing:
        raise SheetInvalid("This sheet is missing columns: " + ", ".join(missing) + ".")
    rows: list[Row] = []
    for number, cells in enumerate(raw[1:], start=2):
        values = {
            name: _cell_text(cells[positions[name]])
            if name in positions and positions[name] < len(cells)
            else None
            for name in COLUMNS
        }
        if all(value is None for value in values.values()):
            continue
        if len(rows) == MAX_ROWS:
            raise SheetInvalid(TOO_MANY_ROWS)
        rows.append({"sheet_row": number, **values})
    if not rows:
        raise SheetInvalid(NO_ROWS)
    return rows


def template_xlsx() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Leads"
    sheet.append(list(COLUMNS))
    sheet.append([EXAMPLE_ROW[name] for name in COLUMNS])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def template_csv() -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    writer.writerow([EXAMPLE_ROW[name] for name in COLUMNS])
    return out.getvalue().encode("utf-8-sig")
