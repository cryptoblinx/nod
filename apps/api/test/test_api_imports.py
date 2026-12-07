"""The sheet importer over HTTP: the template, the preview that saves nothing, the save, and what
the panel shows of a sheet. And Contacts: a removed contact leaves the list but keeps its record."""

import io

from fixtures.pipeline import make_contact, make_lead
from openpyxl import Workbook
from sqlalchemy import func, select

from nod.db.models import AuditEvent, Lead, LeadImport, LeadImportRow
from nod.domain.leads import dedupe_key
from nod.domain.sheets import MAX_BYTES, read_sheet

CAMPAIGN = "consulting-us-test"
HEADER = "company,state,reason,link,posting_title,person,email"
GOOD = (
    "Northwind Tax,TX,Hiring a tax admin,https://jobs.example.com/n/1,Tax Admin,Ana,"
    "ana@n.example.com"
)
NO_LINK = "No Link Co,TX,Hiring,,,,"
NO_REASON = "No Reason Co,FL,,https://jobs.example.com/x/1,,,"


def csv_bytes(*lines: str) -> bytes:
    return ("\r\n".join((HEADER, *lines)) + "\r\n").encode()


def upload(client, path: str, content: bytes, *, campaign_id=None, name="mis leads.csv"):
    """Post a sheet; by default to the one campaign of the world."""
    if campaign_id is None:
        listed = client.get("/api/campaigns")
        campaign_id = listed.json()[0]["id"] if listed.status_code == 200 else 1
    return client.post(
        path,
        params={"campaign_id": campaign_id},
        content=content,
        headers={"Content-Type": "application/octet-stream", "X-Filename": name},
    )


def _rows(db) -> int:
    db.rollback()
    return db.scalar(select(func.count()).select_from(LeadImportRow))


def _leads(db) -> int:
    db.rollback()
    return db.scalar(select(func.count()).select_from(Lead))


def test_import_routes_need_sign_in(client, api_world) -> None:
    assert client.get("/api/imports").status_code == 401
    assert client.get("/api/imports/1/rows").status_code == 401
    assert client.get("/api/imports/template").status_code == 401
    assert upload(client, "/api/imports/preview", csv_bytes(GOOD)).status_code == 401
    assert upload(client, "/api/imports", csv_bytes(GOOD)).status_code == 401


def test_the_template_downloads_as_excel_or_csv_and_reads_back(api_world, signed_in) -> None:
    excel = signed_in.get("/api/imports/template")
    assert excel.status_code == 200
    assert "spreadsheetml" in excel.headers["content-type"]
    assert excel.headers["content-disposition"] == 'attachment; filename="outreach-leads.xlsx"'
    assert len(read_sheet(excel.content, "t.xlsx")) == 1
    plain = signed_in.get("/api/imports/template", params={"format": "csv"})
    assert plain.headers["content-type"].startswith("text/csv")
    assert plain.headers["content-disposition"] == 'attachment; filename="outreach-leads.csv"'
    assert len(read_sheet(plain.content, "t.csv")) == 1
    assert signed_in.get("/api/imports/template", params={"format": "pdf"}).status_code == 422


def test_the_preview_groups_the_rows_by_verdict_and_saves_nothing(api_world, signed_in) -> None:
    make_lead(
        api_world.db,
        campaign=api_world.campaign,
        dedupe_key=dedupe_key("Brandco Accounting", "TX", None),
        website=None,
    )
    api_world.db.commit()
    in_office = "Brandco Accounting,TX,Hiring,https://jobs.example.com/b/1,,,"

    response = upload(
        signed_in, "/api/imports/preview", csv_bytes(GOOD, NO_LINK, NO_REASON, in_office)
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["filename"], body["campaign_name"], body["row_count"], body["entering"]) == (
        "mis leads.csv",
        CAMPAIGN,
        4,
        1,
    )
    groups = {group["verdict"]: group for group in body["groups"]}
    assert [group["verdict"] for group in body["groups"]][0] == "new_lead"  # what enters first
    assert {name: group["count"] for name, group in groups.items()} == {
        "new_lead": 1,
        "no_link": 1,
        "no_reason": 1,
        "already_a_lead": 1,
    }
    assert groups["new_lead"]["rows"] == [
        {
            "sheet_row": 2,
            "company": "Northwind Tax",
            "us_state": "TX",
            "country": "US",
            "link": "https://jobs.example.com/n/1",
            "person": "Ana",
            "email": "ana@n.example.com",
            "detail": None,
        }
    ]
    assert groups["already_a_lead"]["rows"][0]["detail"] == "qualified"
    assert (_rows(api_world.db), _leads(api_world.db)) == (0, 1)  # nothing was saved


def test_saving_stores_only_the_rows_that_enter_and_the_sheet_shows_up(
    api_world, signed_in
) -> None:
    response = upload(signed_in, "/api/imports", csv_bytes(GOOD, NO_LINK))

    assert response.status_code == 201
    created = response.json()
    assert (created["filename"], created["sheet_rows"], created["saved_rows"]) == (
        "mis leads.csv",
        2,
        1,
    )
    assert (_rows(api_world.db), _leads(api_world.db)) == (1, 1)
    lead = api_world.db.scalars(select(Lead)).one()
    assert (lead.company, lead.status, lead.origin, lead.campaign_id) == (
        "Northwind Tax", "qualified", "import", api_world.campaign.id,
    )  # fmt: skip
    event = api_world.db.scalars(
        select(AuditEvent).where(AuditEvent.action == "import.created")
    ).one()
    assert event.actor == "user:admin"

    [sheet] = signed_in.get("/api/imports").json()
    assert (sheet["id"], sheet["campaign_id"], sheet["created_by"]) == (
        created["id"],
        api_world.campaign.id,
        "user:admin",
    )
    assert sheet["row_states"] == {"lead_created": 1}
    assert created["row_states"] == {"lead_created": 1}
    rows = signed_in.get(f"/api/imports/{created['id']}/rows").json()
    assert rows == [
        {
            "id": rows[0]["id"],
            "sheet_row": 2,
            "company": "Northwind Tax",
            "us_state": "TX",
            "country": "US",
            "link": "https://jobs.example.com/n/1",
            "person": "Ana",
            "email": "ana@n.example.com",
            "status": "lead_created",
            "detail": None,
            "contact_result": None,
        }
    ]
    assert signed_in.get("/api/imports/999/rows").status_code == 404
    # The same sheet again: its only good row is a lead already, and no second lead appears.
    assert upload(signed_in, "/api/imports", csv_bytes(GOOD, NO_LINK)).status_code == 422
    assert _leads(api_world.db) == 1


def test_an_excel_sheet_is_read_too(api_world, signed_in) -> None:
    book = Workbook()
    book.active.append(HEADER.split(","))
    book.active.append(GOOD.split(","))
    out = io.BytesIO()
    book.save(out)
    response = upload(signed_in, "/api/imports/preview", out.getvalue(), name="leads.xlsx")
    assert response.status_code == 200 and response.json()["entering"] == 1


def test_what_cannot_be_read_or_saved_is_refused_in_words(api_world, signed_in) -> None:
    good = csv_bytes(GOOD)
    cases = (
        (upload(signed_in, "/api/imports/preview", b"\x00\x01 not a sheet"), 422, "Excel"),
        (upload(signed_in, "/api/imports", csv_bytes(NO_LINK)), 422, "No row"),
        (upload(signed_in, "/api/imports/preview", b"x" * (MAX_BYTES + 1)), 413, "5 MB"),
        (upload(signed_in, "/api/imports", good, campaign_id=999_999), 404, "Unknown"),
        (upload(signed_in, "/api/imports/preview", good, campaign_id=999_999), 404, "Unknown"),
        (upload(signed_in, "/api/imports", good, name=""), 422, "name"),
    )
    for response, status, words in cases:
        assert response.status_code == status, response.text
        assert words in response.json()["detail"]
    assert upload(signed_in, "/api/imports", good, campaign_id=0).status_code == 422
    api_world.db.rollback()
    assert api_world.db.scalars(select(LeadImport)).all() == []


def test_a_file_name_with_accents_arrives_whole(api_world, signed_in) -> None:
    response = upload(signed_in, "/api/imports", csv_bytes(GOOD), name="le%C3%B3n%20leads.csv")
    assert response.json()["filename"] == "león leads.csv"


# --- Contacts: a removed contact --------------------------------------------------------------


def test_a_removed_contact_leaves_the_list_and_shows_under_removed(api_world, signed_in) -> None:
    db = api_world.db
    kept = make_contact(
        db,
        campaign=api_world.campaign,
        lead_id=make_lead(db, campaign=api_world.campaign, company="Kept Co").id,
    )
    gone = make_contact(
        db,
        campaign=api_world.campaign,
        lead_id=make_lead(db, campaign=api_world.campaign, company="Gone Co").id,
        email="bo@gone.example.com",
    )
    db.commit()
    assert signed_in.post(f"/api/contacts/{gone.id}/reject").status_code == 200

    listed = signed_in.get("/api/contacts").json()
    assert [item["contact_id"] for item in listed["items"]] == [kept.id]
    assert listed["total"] == 1
    assert listed["items"][0]["removed_at"] is None

    removed = signed_in.get("/api/contacts", params={"status": "rejected"}).json()
    assert [item["contact_id"] for item in removed["items"]] == [gone.id]
    assert removed["items"][0]["removed_by"] == "user:admin"
    assert removed["items"][0]["removed_at"] is not None
