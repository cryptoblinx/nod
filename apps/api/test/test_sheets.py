"""Reading the owner's sheet of leads: an .xlsx or a .csv becomes rows keyed by our column names."""

import io

import pytest
from openpyxl import Workbook, load_workbook

from nod.domain import sheets
from nod.domain.sheets import (
    COLUMNS,
    MAX_ROWS,
    REQUIRED,
    SheetInvalid,
    read_sheet,
    template_csv,
    template_xlsx,
)

HEADER = [
    "company",
    "state",
    "reason",
    "link",
    "posting_title",
    "website",
    "city",
    "person",
    "job_title",
]
ROW = ["Brandco Accounting", "TX", "Hiring a tax admin", "https://jobs.example.com/1"]


def xlsx(rows: list[list[object]]) -> bytes:
    book = Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_an_xlsx_becomes_rows_with_their_sheet_row_number() -> None:
    content = xlsx(
        [HEADER + ["email"], ROW + ["Tax Admin", None, " Austin ", "Ana", "Owner", "a@b.com"]]
    )
    rows = read_sheet(content, "leads.xlsx")
    assert rows == [
        {
            "sheet_row": 2,
            "company": "Brandco Accounting",
            "state": "TX",
            "reason": "Hiring a tax admin",
            "link": "https://jobs.example.com/1",
            "posting_title": "Tax Admin",
            "website": None,
            "city": "Austin",
            "country": None,
            "person": "Ana",
            "job_title": "Owner",
            "email": "a@b.com",
        }
    ]


def test_optional_columns_may_be_missing_and_empty_rows_are_skipped() -> None:
    rows = read_sheet(
        xlsx([HEADER[:4], ROW, [None, None, None, None], ["  ", "", None, ""], ROW]), "a.xlsx"
    )
    assert [row["sheet_row"] for row in rows] == [2, 5]
    assert rows[0]["email"] is None and rows[0]["website"] is None


def test_headers_are_read_without_case_accents_or_spaces_and_in_english() -> None:
    content = xlsx(
        [
            [" Company ", "STATE", "Reason", "Link", " Job Posting ", "Website"],
            ROW + ["Clerk", "x.com"],
        ]
    )
    assert read_sheet(content, "a.xlsx")[0]["posting_title"] == "Clerk"
    assert read_sheet(content, "a.xlsx")[0]["website"] == "x.com"


def test_a_number_cell_is_read_as_text() -> None:
    assert (
        read_sheet(xlsx([HEADER[:4], [2024, "TX", 7, "https://x.example.com"]]), "a.xlsx")[0][
            "company"
        ]
        == "2024"
    )


@pytest.mark.parametrize("separator", [",", ";", "\t"])
def test_a_csv_is_read_with_the_separator_excel_wrote(separator: str) -> None:
    text = separator.join(HEADER[:4]) + "\r\n" + separator.join(ROW) + "\r\n"
    rows = read_sheet(text.encode("utf-8-sig"), "leads.csv")
    assert rows[0]["company"] == "Brandco Accounting" and rows[0]["sheet_row"] == 2


def test_a_csv_with_quotes_and_a_windows_encoding() -> None:
    text = 'company,state,reason,link\r\n"Peña, Ruiz & Co",FL,"Says ""hiring""",https://x.example.com\r\n'
    rows = read_sheet(text.encode("cp1252"), "leads.csv")
    assert (rows[0]["company"], rows[0]["reason"]) == ("Peña, Ruiz & Co", 'Says "hiring"')


def test_missing_required_columns_are_named() -> None:
    with pytest.raises(SheetInvalid, match="link, reason"):
        read_sheet(xlsx([["company", "state"], ["A", "TX"]]), "a.xlsx")


def test_a_sheet_over_the_limit_is_refused_whole() -> None:
    body = [HEADER[:4]] + [ROW] * (MAX_ROWS + 1)
    with pytest.raises(SheetInvalid, match="2,000"):
        read_sheet(xlsx(body), "a.xlsx")


def test_an_empty_sheet_and_a_file_that_is_no_sheet_are_refused() -> None:
    with pytest.raises(SheetInvalid, match="no rows"):
        read_sheet(xlsx([HEADER[:4]]), "a.xlsx")
    with pytest.raises(SheetInvalid, match="Excel"):
        read_sheet(b"PK\x03\x04 not a workbook", "a.xlsx")
    with pytest.raises(SheetInvalid, match="Excel"):
        read_sheet(b"", "a.csv")
    with pytest.raises(SheetInvalid, match="Excel"):
        read_sheet(b"\x00\x01\x02 binary", "a.pdf")


def test_nul_characters_never_reach_a_row() -> None:
    text = "company,state,reason,link\r\nA\x00cme,TX,m,https://x.example.com\r\n"
    assert read_sheet(text.encode(), "a.csv")[0]["company"] == "Acme"


def test_the_templates_carry_every_column_and_read_back_as_one_example_row() -> None:
    book = load_workbook(io.BytesIO(template_xlsx()))
    header = [cell.value for cell in next(book.active.iter_rows())]
    assert header == list(COLUMNS)
    assert set(REQUIRED) <= set(header)
    for content, name in ((template_xlsx(), "t.xlsx"), (template_csv(), "t.csv")):
        rows = read_sheet(content, name)
        assert (
            len(rows) == 1 and rows[0]["state"] == "TX" and rows[0]["link"].startswith("https://")
        )


def test_a_sheet_far_wider_than_ours_is_read_by_our_columns_only() -> None:
    book = Workbook()
    sheet = book.active
    sheet.append(HEADER[:4])
    sheet.append(ROW)
    sheet.cell(row=2, column=5000, value="far away")  # Excel then declares 5,000 columns per row
    out = io.BytesIO()
    book.save(out)
    rows = read_sheet(out.getvalue(), "wide.xlsx")
    assert len(rows) == 1 and rows[0]["company"] == "Brandco Accounting"
    assert "far away" not in rows[0].values()


def test_a_workbook_that_unpacks_to_far_more_than_it_weighs_is_refused(monkeypatch) -> None:
    content = xlsx([HEADER[:4], ROW])
    monkeypatch.setattr(sheets, "MAX_UNPACKED_BYTES", 1000)
    with pytest.raises(SheetInvalid, match="Excel"):
        read_sheet(content, "bomb.xlsx")


def test_a_sheet_with_spanish_headers_is_still_read() -> None:
    text = "empresa,estado,motivo,enlace,puesto,web,ciudad,persona,cargo,correo\r\n"
    text += "Brandco,TX,Hiring,https://x.example.com/1,Tax Admin,x.com,Austin,Ana,Owner,a@x.com\r\n"

    [row] = read_sheet(text.encode(), "hoja.csv")

    assert (row["company"], row["state"], row["reason"], row["link"]) == (
        "Brandco",
        "TX",
        "Hiring",
        "https://x.example.com/1",
    )
    assert (row["posting_title"], row["website"], row["city"]) == ("Tax Admin", "x.com", "Austin")
    assert (row["person"], row["job_title"], row["email"]) == ("Ana", "Owner", "a@x.com")
