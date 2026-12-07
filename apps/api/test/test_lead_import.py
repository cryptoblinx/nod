"""The sheet importer's rules: what the preview says of each row, the leads a save creates, what
the panel shows of a sheet afterwards, and the contact a row brings once nod has taken its
lead."""

from dataclasses import replace
from uuid import UUID

import pytest
from fixtures.contacts_world import DISABLED
from fixtures.pipeline import (
    BASE_URL,
    make_campaign,
    make_contact,
    make_footer,
    make_lead,
    make_mailbox,
)
from sqlalchemy import func, select

from nod.db.engine import make_session_factory
from nod.db.models import (
    AuditEvent,
    Campaign,
    Contact,
    Lead,
    LeadImport,
    LeadImportRow,
    Suppression,
)
from nod.domain import lead_import_contacts
from nod.domain.drafting.compose import draft_due
from nod.domain.drafting.drafter import DryRunDrafter
from nod.domain.intake import take_leads
from nod.domain.lead_import import NEW_LEAD, ImportRefused, judge_rows, save_import
from nod.domain.lead_import_contacts import apply_sheet_contacts
from nod.domain.lead_import_status import import_rows, list_imports
from nod.domain.leads import dedupe_key, discard_lead

pytestmark = pytest.mark.usefixtures("us_only_policy")


CAMPAIGN = "consulting-us-test"
ALREADY = "already_a_lead"


def row(sheet_row: int = 2, **changes) -> dict:
    base = {
        "sheet_row": sheet_row,
        "company": "Northwind Tax",
        "state": "tx",
        "reason": "Hiring a tax admin for the season",
        "link": f"https://jobs.example.com/northwind/{sheet_row}",
        "posting_title": "Tax Administrative Assistant",
        "website": None,
        "city": "Austin",
        "person": None,
        "job_title": None,
        "email": None,
    }
    return {**base, **changes}


def verdicts(db, *rows) -> list[tuple[str, str | None]]:
    return [(judged.verdict, judged.detail) for judged in judge_rows(db, list(rows))]


def as_new(judged_rows):
    """Rows judged as they were before another sheet landed: they still say `new_lead`."""
    return [replace(judged, verdict=NEW_LEAD) for judged in judged_rows]


def saved(db, frozen_clock, *rows, filename: str = "leads.xlsx") -> LeadImport:
    return save_import(
        db,
        campaign_id=campaign_id_of(db),
        filename=filename,
        judged=judge_rows(db, list(rows)),
        actor="user:admin",
        now=frozen_clock.now(),
    )


def save_judged(db, frozen_clock, judged, filename: str = "b.csv") -> LeadImport:
    return save_import(
        db,
        campaign_id=campaign_id_of(db),
        filename=filename,
        judged=judged,
        actor="user:admin",
        now=frozen_clock.now(),
    )


def nod_campaign(db):
    return make_campaign(db, mailbox=make_mailbox(db), name=CAMPAIGN)


def campaign_id_of(db) -> int:
    return db.scalar(select(Campaign.id).where(Campaign.name == CAMPAIGN))


def lead_count(db) -> int:
    return db.scalar(select(func.count()).select_from(Lead))


# --- the preview ---------------------------------------------------------------------------------


def test_a_complete_row_enters_normalized(db) -> None:
    [judged] = judge_rows(
        db,
        [
            row(
                website="WWW.Northwind.example.com/about",
                person="Ana",
                email=" Ana@Northwind.example.com ",
            )
        ],
    )
    assert judged.verdict == NEW_LEAD == "new_lead"
    assert (judged.us_state, judged.website, judged.email) == (
        "TX",
        "https://WWW.Northwind.example.com/about",
        "ana@northwind.example.com",
    )


@pytest.mark.parametrize(
    ("changes", "verdict"),
    [
        ({"company": None}, "no_company"),
        ({"state": None}, "no_region"),
        ({"state": "Texas"}, "outside_us"),
        ({"state": "ON"}, "outside_us"),
        ({"reason": None}, "no_reason"),
        ({"link": None}, "no_link"),
        ({"link": "jobs.example.com/1"}, "invalid_link"),
        ({"link": "https://nodot/1"}, "invalid_link"),
        ({"website": "not a site"}, "invalid_website"),
        ({"email": "ana@northwind.example.com"}, "email_without_person"),
        ({"person": "Ana", "email": "ana at northwind"}, "invalid_email"),
        ({"person": "Ana", "email": "ana@northwind.de"}, "eu_email"),
        ({"reason": "x" * 1001}, "too_long"),
        ({"company": "x" * 201}, "too_long"),
    ],
)
def test_a_row_is_refused_for_its_first_broken_rule(db, changes, verdict) -> None:
    assert verdicts(db, row(**changes))[0][0] == verdict


def test_a_person_without_an_email_is_kept_as_a_hint(db) -> None:
    [judged] = judge_rows(db, [row(person="Ana Brandt", job_title="Owner")])
    assert (judged.verdict, judged.person, judged.email) == (NEW_LEAD, "Ana Brandt", None)


def test_a_suppressed_or_already_used_address_is_refused(db) -> None:
    db.add(Suppression(kind="domain", value="blocked.example.com", reason="manual"))
    campaign = nod_campaign(db)
    taken_lead = make_lead(db, campaign=campaign)
    make_contact(db, campaign=campaign, lead_id=taken_lead.id, email="taken@brandco.example.com")
    assert verdicts(
        db,
        row(2, person="A", email="a@blocked.example.com"),
        row(3, person="B", email="Taken@brandco.example.com"),
        row(4, company="Other Co", person="C", email="c@other.example.com"),
        row(5, company="Third Co", person="D", email="c@other.example.com"),
    ) == [
        ("suppressed_email", None),
        ("duplicate_email", None),
        (NEW_LEAD, None),
        ("duplicate_email", None),
    ]


def test_the_same_company_or_posting_twice_in_a_sheet_enters_once(db) -> None:
    sheet = (
        row(2),
        row(3, company="Northwind Tax, LLC"),  # the same name and state
        row(4, company="Other name", link="https://jobs.example.com/northwind/2"),  # same posting
        row(5, company="Acme CPAs", website="https://acme.example.com"),
        row(6, company="Acme Group", website="www.acme.example.com/careers"),  # the same website
        row(7, company="Northwind Tax", state="FL"),  # another state: another company
    )
    repeated = "repeated_in_sheet"
    expected = [NEW_LEAD, repeated, repeated, NEW_LEAD, repeated, NEW_LEAD]
    assert [v for v, _ in verdicts(db, *sheet)] == expected


def test_a_company_that_is_already_a_lead_does_not_enter_and_shows_its_state(db) -> None:
    campaign = nod_campaign(db)
    brandco = dedupe_key("Brandco Accounting", "TX", "https://brandco.example.com")
    make_lead(db, campaign=campaign, dedupe_key=brandco)
    make_lead(
        db,
        campaign=campaign,
        company="Northwind Tax",
        website=None,
        status="discarded",
        status_reason="hard_bounce",
        dedupe_key=dedupe_key("Northwind Tax", "TX", None),
    )
    make_lead(
        db,
        campaign=campaign,
        company="Posting Co",
        website=None,
        region="FL",
        status="contacted",
        signal_url="https://jobs.example.com/posted",
        dedupe_key=dedupe_key("Posting Co", "FL", None),
    )
    assert verdicts(
        db,
        row(2, company="Brandco", website="brandco.example.com"),
        row(3),
        row(4, company="Anything", link="https://jobs.example.com/posted"),
        row(5, company="Northwind Tax", state="FL"),
    ) == [
        (ALREADY, "qualified"),
        (ALREADY, "discarded: hard_bounce"),
        (ALREADY, "contacted"),
        (NEW_LEAD, None),
    ]


def test_a_posting_of_an_earlier_sheet_without_a_lead_is_not_imported_again(db) -> None:
    nod_campaign(db)
    sheet = LeadImport(
        campaign_id=campaign_id_of(db),
        filename="old.csv",
        sheet_rows=1,
        saved_rows=1,
        created_by="x",
    )
    db.add(sheet)
    db.flush()
    db.add(
        LeadImportRow(
            import_id=sheet.id,
            sheet_row=2,
            company="Gone Co",
            us_state="TX",
            reason="Hiring",
            link="https://jobs.example.com/gone",
        )
    )
    db.flush()
    again = row(9, company="Renamed Co", link="https://jobs.example.com/gone")
    fresh = row(10, company="Fresh Co", link="https://jobs.example.com/fresh")
    assert verdicts(db, again, fresh) == [("already_imported", None), (NEW_LEAD, None)]


# --- saving --------------------------------------------------------------------------------------


def test_saving_an_import_creates_qualified_leads_in_the_campaign(db, frozen_clock) -> None:
    campaign = nod_campaign(db)
    sheet = saved(
        db,
        frozen_clock,
        row(
            2,
            website="WWW.Northwind.example.com/about",
            person="Ana Brandt",
            job_title="Owner",
            email="ana@northwind.example.com",
        ),
        row(3, company="No Link Co", link=None),
        row(4, company="Acme CPAs", state="fl", city=None, website="acme.example.com"),
    )
    assert (sheet.campaign_id, sheet.filename, sheet.sheet_rows, sheet.saved_rows) == (
        campaign_id_of(db), "leads.xlsx", 3, 2,
    )  # fmt: skip
    assert sheet.created_by == "user:admin" and sheet.created_at == frozen_clock.now()

    acme, northwind = db.scalars(select(Lead).order_by(Lead.company)).all()
    assert (northwind.campaign_id, northwind.status, northwind.origin, northwind.country) == (
        campaign.id, "qualified", "import", "US",
    )  # fmt: skip
    assert (northwind.company, northwind.region, northwind.city) == (
        "Northwind Tax", "TX", "Austin",
    )  # fmt: skip
    assert northwind.website == "https://WWW.Northwind.example.com/about"
    assert northwind.dedupe_key == "site:northwind.example.com"
    assert northwind.signal_title == "Tax Administrative Assistant"
    assert northwind.signal_url == "https://jobs.example.com/northwind/2"
    assert northwind.signal_summary == "Hiring a tax admin for the season"
    assert (acme.region, acme.city, acme.website) == ("FL", None, "https://acme.example.com")
    assert northwind.created_at == frozen_clock.now()

    rows = db.scalars(select(LeadImportRow).order_by(LeadImportRow.sheet_row)).all()
    assert [(r.sheet_row, r.company, r.email, r.lead_id) for r in rows] == [
        (2, "Northwind Tax", "ana@northwind.example.com", northwind.id),
        (4, "Acme CPAs", None, acme.id),
    ]
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "import.created")).one()
    assert event.details == {
        "import_id": sheet.id, "campaign_id": campaign_id_of(db), "sheet_rows": 3, "saved_rows": 2,
        "leads_created": 2,
    }  # fmt: skip
    assert "Northwind" not in str(event.details)


def test_reimporting_the_same_sheet_creates_no_duplicate_leads(db, frozen_clock) -> None:
    nod_campaign(db)
    person = {"person": "Ana", "email": "ana@northwind.example.com"}
    first = saved(db, frozen_clock, row(2, **person))
    assert lead_count(db) == 1

    # The preview of the same sheet says what the row is: a lead already.
    assert verdicts(db, row(2, **person)) == [(ALREADY, "qualified")]
    with pytest.raises(ImportRefused, match="No row"):
        saved(db, frozen_clock, row(2, **person))
    assert lead_count(db) == 1
    assert db.scalar(select(func.count()).select_from(LeadImport)) == 1

    # A save judged before the first one landed still creates nothing: its row is kept against
    # the lead that exists and shows as already a lead.
    judged = judge_rows(db, [row(7, link="https://jobs.example.com/northwind/other")])
    assert [item.verdict for item in judged] == [ALREADY]
    second = save_judged(db, frozen_clock, as_new(judged))
    assert lead_count(db) == 1
    lead = db.scalars(select(Lead)).one()
    assert db.scalars(select(LeadImportRow.lead_id).order_by(LeadImportRow.id)).all() == [
        lead.id,
        lead.id,
    ]
    assert [r.status for r in import_rows(db, first.id)] == ["lead_created"]
    assert [r.status for r in import_rows(db, second.id)] == [ALREADY]
    events = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "import.created").order_by(AuditEvent.id)
    ).all()
    assert [event.details["leads_created"] for event in events] == [1, 0]


def test_a_discarded_lead_in_a_new_sheet_stays_discarded(db, frozen_clock) -> None:
    nod_campaign(db)
    saved(db, frozen_clock, row(2, person="Ana", email="ana@northwind.example.com"))
    lead = db.scalars(select(Lead)).one()
    assert discard_lead(db, lead.id, "hard_bounce")
    again = row(8, person="Bo", email="bo@northwind.example.com")  # same company, new posting

    assert verdicts(db, again) == [(ALREADY, "discarded: hard_bounce")]
    with pytest.raises(ImportRefused):
        saved(db, frozen_clock, again)

    # Even a save judged before the discard cannot revive it or give it a new contact.
    sheet = save_judged(db, frozen_clock, as_new(judge_rows(db, [again])))
    db.refresh(lead)
    assert (lead.status, lead.status_reason, lead_count(db)) == ("discarded", "hard_bounce", 1)
    now = frozen_clock.now()
    assert take_leads(db, now)["created"] == 0
    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 0, "refused": 0}
    assert db.scalars(select(Contact)).all() == []
    assert [(r.status, r.detail) for r in import_rows(db, sheet.id)] == [
        ("discarded", "hard_bounce")
    ]


def test_a_sheet_with_nothing_to_save_or_for_no_campaign_is_refused(db, frozen_clock) -> None:
    nod_campaign(db)
    with pytest.raises(ImportRefused, match="No row"):
        saved(db, frozen_clock, row(2, link=None))
    with pytest.raises(LookupError):
        save_import(
            db,
            campaign_id=999_999,
            filename="a.csv",
            judged=judge_rows(db, [row(2)]),
            actor="user:admin",
            now=frozen_clock.now(),
        )
    assert db.scalars(select(LeadImport)).all() == []
    assert lead_count(db) == 0


# --- what the panel shows of a sheet -------------------------------------------------------------


def test_import_status_reads_nod_leads(db, frozen_clock) -> None:
    campaign = nod_campaign(db)
    sheet = saved(
        db,
        frozen_clock,
        row(2, company="Co 2"),
        row(3, company="Co 3"),
        row(4, company="Co 4", person="Ana Brandt", email="ana@co4.example.com"),
        row(5, company="Co 5"),
        row(6, company="Co 6"),
    )
    leads = {lead.company: lead for lead in db.scalars(select(Lead)).all()}
    assert discard_lead(db, leads["Co 3"].id, "hard_bounce")
    elsewhere = make_lead(db, campaign=campaign, company="Old Co", signal_url="https://x.example/1")
    by_fila = {r.sheet_row: r for r in db.scalars(select(LeadImportRow))}
    by_fila[5].lead_id = elsewhere.id  # a row whose company was a lead before the sheet
    by_fila[6].lead_id = None  # a row that never got a lead
    now = frozen_clock.now()
    take_leads(db, now)
    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 1, "refused": 0}

    rows = import_rows(db, sheet.id)

    assert [(r.sheet_row, r.status, r.detail) for r in rows] == [
        (2, "lead_created", None),
        (3, "discarded", "hard_bounce"),
        (4, "contact_ready", None),
        (5, ALREADY, None),
        (6, "rejected", None),
    ]
    [summary] = list_imports(db)
    assert (summary.id, summary.filename, summary.sheet_rows, summary.saved_rows) == (
        sheet.id, "leads.xlsx", 5, 5,
    )  # fmt: skip
    assert summary.row_states == {
        "lead_created": 1, "discarded": 1, "contact_ready": 1, ALREADY: 1, "rejected": 1,
    }  # fmt: skip
    with pytest.raises(LookupError):
        import_rows(db, sheet.id + 1)


# --- the contact a row brings --------------------------------------------------------------------


def _saved_with_person(db, frozen_clock, **row_changes) -> tuple[LeadImportRow, UUID]:
    """A sheet row with a person, saved as a lead of the campaign; nod has not taken it."""
    nod_campaign(db)
    person = {"person": "Ana Brandt", "job_title": "Owner", "email": "ana@northwind.example.com"}
    saved(db, frozen_clock, row(2, **{**person, **row_changes}), filename="mis leads.xlsx")
    return db.scalars(select(LeadImportRow)).one(), db.scalars(select(Lead)).one().id


def test_a_row_without_a_person_waits_for_contact_search(db, engine, frozen_clock) -> None:
    sheet_row, lead_id = _saved_with_person(
        db, frozen_clock, person=None, job_title=None, email=None
    )
    make_footer(db)
    now = frozen_clock.now()

    assert take_leads(db, now)["created"] == 1
    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 0, "refused": 0}

    contact = db.scalars(select(Contact).where(Contact.lead_id == lead_id)).one()
    assert (contact.status, contact.email, contact.name) == (
        "awaiting_person", None, None,
    )  # fmt: skip
    assert sheet_row.contact_result is None
    db.commit()
    counts = draft_due(
        make_session_factory(engine), DryRunDrafter(), now, unsubscribe_base_url=BASE_URL
    )
    assert counts["first"] == 0  # a contact that is not ready is never drafted


def test_a_row_with_person_and_email_gets_a_ready_contact(db, frozen_clock) -> None:
    sheet_row, lead_id = _saved_with_person(db, frozen_clock)
    now = frozen_clock.now()
    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 0, "refused": 0}  # not taken yet
    assert take_leads(db, now)["created"] == 1

    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 1, "refused": 0}

    contact = db.scalars(select(Contact).where(Contact.lead_id == lead_id)).one()
    assert (contact.status, contact.source, contact.source_detail) == (
        "ready", "manual", "sheet mis leads.xlsx",
    )  # fmt: skip
    assert (contact.name, contact.job_title, contact.email, contact.verification) == (
        "Ana Brandt", "Owner", "ana@northwind.example.com", "unverified",
    )  # fmt: skip
    assert (sheet_row.contact_id, sheet_row.contact_result) == (contact.id, "ready")
    ready = db.scalars(select(AuditEvent).where(AuditEvent.action == "contact.ready")).one()
    assert ready.actor == "user:admin"
    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 0, "refused": 0}  # only once


def test_a_contact_the_rules_refuse_is_recorded_once_and_the_lead_keeps_waiting(
    db, frozen_clock
) -> None:
    sheet_row, lead_id = _saved_with_person(db, frozen_clock)
    now = frozen_clock.now()
    take_leads(db, now)
    db.add(Suppression(kind="email", value="ana@northwind.example.com", reason="manual"))
    db.flush()

    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 0, "refused": 1}

    assert (sheet_row.contact_id, sheet_row.contact_result) == (None, "suppressed")
    contact = db.scalars(select(Contact).where(Contact.lead_id == lead_id)).one()
    assert (contact.status, contact.email) == ("awaiting_person", None)
    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 0, "refused": 0}


def test_a_row_for_a_company_that_was_already_a_lead_never_gets_its_contact(
    db, frozen_clock
) -> None:
    campaign = nod_campaign(db)
    existing = make_lead(
        db,
        campaign=campaign,
        company="Northwind Tax",
        website=None,
        signal_url="https://jobs.example.com/earlier",
        dedupe_key=dedupe_key("Northwind Tax", "TX", None),
    )
    judged = judge_rows(db, [row(2, person="Ana", email="ana@northwind.example.com")])
    save_judged(db, frozen_clock, as_new(judged))
    take_leads(db, frozen_clock.now())

    assert apply_sheet_contacts(db, frozen_clock.now(), **DISABLED) == {"added": 0, "refused": 0}
    [contact] = db.scalars(select(Contact).where(Contact.lead_id == existing.id)).all()
    assert contact.email is None
    assert db.scalars(select(LeadImportRow.contact_result)).one() is None


# --- from the independent review -----------------------------------------------------------------


def test_a_link_typed_in_capitals_enters_and_is_saved(db, frozen_clock) -> None:
    nod_campaign(db)
    shouted = row(
        2, link="HTTPS://Jobs.Example.com/Northwind/1", website="HTTP://Northwind.example.com"
    )
    [judged] = judge_rows(db, [shouted])
    assert (judged.verdict, judged.link, judged.website) == (
        NEW_LEAD,
        "https://Jobs.Example.com/Northwind/1",
        "http://Northwind.example.com",
    )
    assert saved(db, frozen_clock, shouted).saved_rows == 1  # the CHECK asks for lower case


def test_companies_named_only_with_a_legal_suffix_are_not_taken_for_one_another(db) -> None:
    assert [v for v, _ in verdicts(db, row(2, company="LLC"), row(3, company="Inc."))] == [
        NEW_LEAD,
        NEW_LEAD,
    ]


def test_an_unexpected_failure_on_one_contact_is_recorded_and_the_next_still_gets_theirs(
    db, frozen_clock, monkeypatch
) -> None:
    nod_campaign(db)
    saved(
        db,
        frozen_clock,
        row(2, person="Ana Brandt", email="ana@northwind.example.com"),
        row(3, company="Acme CPAs", person="Bo Lin", email="bo@acme.example.com"),
    )
    now = frozen_clock.now()
    take_leads(db, now)
    real_add = lead_import_contacts.add_manual

    def broken_for_ana(db, **fields):
        if fields["name"] == "Ana Brandt":
            raise RuntimeError("provider exploded for ana@northwind.example.com")
        return real_add(db, **fields)

    monkeypatch.setattr(lead_import_contacts, "add_manual", broken_for_ana)

    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 1, "refused": 1}

    first, second = db.scalars(select(LeadImportRow).order_by(LeadImportRow.sheet_row)).all()
    assert (first.contact_id, first.contact_result) == (None, "error")
    assert second.contact_result == "ready"
    assert apply_sheet_contacts(db, now, **DISABLED) == {"added": 0, "refused": 0}  # not retried
