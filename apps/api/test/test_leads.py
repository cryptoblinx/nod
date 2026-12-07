import pytest
from fixtures.pipeline import make_campaign, make_contact, make_lead, make_mailbox
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from nod.db.models import Contact, Lead
from nod.domain.intake import take_leads
from nod.domain.leads import (
    MAILABLE,
    REPLYABLE,
    advance_lead,
    dedupe_key,
    discard_lead,
    is_mailable,
    lead_context,
    lead_state,
)


def status_of(db, lead: Lead) -> tuple[str, str | None]:
    db.refresh(lead)
    return lead.status, lead.status_reason


def test_a_new_lead_starts_qualified_and_is_mailable(db) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead = make_lead(db, campaign=campaign)
    db.refresh(lead)

    assert lead.status == "qualified"
    assert lead.country == "US"
    assert lead_state(db, lead.id) == "qualified"
    assert is_mailable(lead_state(db, lead.id))
    assert MAILABLE == {"qualified", "contacted"}
    assert REPLYABLE == {"qualified", "contacted", "replied"}


@pytest.mark.parametrize(
    ("start", "to", "moves"),
    [
        ("qualified", "contacted", True),
        ("qualified", "replied", False),  # no jumping over contacted
        ("qualified", "meeting", False),
        ("contacted", "contacted", False),  # not sideways
        ("contacted", "replied", True),
        ("contacted", "meeting", True),
        ("replied", "meeting", True),
        ("replied", "contacted", False),  # not backwards
        ("meeting", "replied", False),
        ("discarded", "contacted", False),  # a discarded lead is never revived
        ("discarded", "replied", False),
        ("discarded", "meeting", False),
    ],
)
def test_advance_follows_the_forward_rules(db, start: str, to: str, moves: bool) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead = make_lead(db, campaign=campaign, status=start)

    assert advance_lead(db, lead.id, to) is moves

    assert status_of(db, lead)[0] == (to if moves else start)


def test_advance_walks_the_whole_way_and_stamps_the_time(db, frozen_clock) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead = make_lead(db, campaign=campaign)
    for step in ("contacted", "replied", "meeting"):
        assert advance_lead(db, lead.id, step)
    db.refresh(lead)
    assert (lead.status, lead.updated_at) == ("meeting", frozen_clock.now())


@pytest.mark.parametrize(("start", "allowed"), [
    ("qualified", True),
    ("contacted", True),
    ("replied", True),
    ("meeting", False),
    ("discarded", False),
])  # fmt: skip
def test_discard_from_every_open_state_and_never_from_meeting(
    db, start: str, allowed: bool
) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead = make_lead(db, campaign=campaign, status=start)

    assert discard_lead(db, lead.id, "no_fit") is allowed

    expected = ("discarded", "no_fit") if allowed else (start, None)
    assert status_of(db, lead) == expected


def test_a_missing_lead_moves_nowhere(db) -> None:
    from uuid import uuid4

    assert not advance_lead(db, uuid4(), "contacted")
    assert not discard_lead(db, uuid4(), "no_fit")
    assert lead_state(db, uuid4()) is None
    assert lead_context(db, uuid4()) is None


def test_lead_context_carries_the_inline_signal(db) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead = make_lead(
        db,
        campaign=campaign,
        signal_title="Controller",
        signal_summary="Month-end close",
        person_hint="Owner",
    )

    context = lead_context(db, lead.id)

    assert context is not None
    assert (context.lead_id, context.company, context.region, context.country) == (
        lead.id,
        "Brandco Accounting",
        "TX",
        "US",
    )
    assert (context.signal_title, context.signal_summary, context.person_hint) == (
        "Controller",
        "Month-end close",
        "Owner",
    )
    assert context.campaign == campaign.name


def test_dedupe_key_prefers_the_website_domain() -> None:
    assert dedupe_key("Firm LLC", "TX", "https://www.Firm.com/about") == dedupe_key(
        "Other Name", None, "firm.com"
    )
    assert dedupe_key("Firm LLC", "TX", "http://firm.com:8080") == dedupe_key("X", None, "FIRM.COM")


def test_dedupe_key_falls_back_to_company_and_region() -> None:
    assert dedupe_key("  Acme   CPAs ", "tx", None) == dedupe_key("acme cpas", "TX", "  ")
    assert dedupe_key("Acme CPAs", "TX", None) != dedupe_key("Acme CPAs", "CA", None)
    assert dedupe_key("Acme CPAs", "TX", None) != dedupe_key("Acme CPAs", "TX", "acme.com")


def test_take_leads_creates_one_awaiting_contact_per_qualified_lead(db, frozen_clock) -> None:
    campaign = make_campaign(
        db, mailbox=make_mailbox(db), steps=((1, "A", 0), (1, "B", 0), (2, "A", 3))
    )
    leads = [make_lead(db, campaign=campaign, company=f"Brandco {n}") for n in range(3)]
    contacted = make_lead(db, campaign=campaign, company="Already written", status="contacted")

    counts = take_leads(db, frozen_clock.now())
    again = take_leads(db, frozen_clock.now())

    assert counts == {
        "created": 3,
        "skipped_existing": 0,
        "skipped_no_campaign": 0,
        "skipped_region": 0,
    }
    assert (again["created"], again["skipped_existing"]) == (0, 3)
    contacts = db.scalars(select(Contact)).all()
    assert {c.lead_id for c in contacts} == {lead.id for lead in leads}
    assert contacted.id not in {c.lead_id for c in contacts}
    for contact in contacts:
        assert contact.status == "awaiting_person"  # renamed in a later task
        assert contact.campaign_id == campaign.id
        assert (contact.country, contact.us_state) == ("US", "TX")
        assert contact.variant == ("A", "B")[int(contact.lead_id.hex, 16) % 2]
        assert contact.email is None
        assert contact.created_at == frozen_clock.now()
    assert len({c.unsubscribe_token for c in contacts}) == 3


def test_take_leads_skips_a_lead_that_already_has_any_contact(db, frozen_clock) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead = make_lead(db, campaign=campaign)
    make_contact(
        db, campaign=campaign, lead_id=lead.id, email=None, source=None,
        source_detail=None, status="rejected", rejection_reason="manual",
    )  # fmt: skip

    counts = take_leads(db, frozen_clock.now())

    assert (counts["created"], counts["skipped_existing"]) == (0, 1)
    assert db.scalar(select(func.count()).select_from(Contact)) == 1


def test_take_leads_skips_paused_campaigns(db, frozen_clock) -> None:
    mailbox = make_mailbox(db)
    paused = make_campaign(db, mailbox=mailbox)
    paused.status = "paused"
    active = make_campaign(db, mailbox=mailbox, name="consulting-other")
    make_lead(db, campaign=paused, company="Paused")
    make_lead(db, campaign=active, company="Active")
    db.flush()

    counts = take_leads(db, frozen_clock.now())

    assert (counts["created"], counts["skipped_no_campaign"]) == (1, 1)
    [contact] = db.scalars(select(Contact)).all()
    assert contact.campaign_id == active.id


def test_take_leads_skips_a_campaign_without_first_step_variants(db, frozen_clock) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db), steps=((2, "A", 3),))
    make_lead(db, campaign=campaign)

    counts = take_leads(db, frozen_clock.now())

    assert (counts["created"], counts["skipped_no_campaign"]) == (0, 1)


@pytest.mark.usefixtures("us_only_policy")
def test_take_leads_counts_a_lead_outside_the_united_states_as_region(db, frozen_clock) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    make_lead(db, campaign=campaign, company="Berlin", country="DE", region=None)
    make_lead(db, campaign=campaign, company="Austin")

    counts = take_leads(db, frozen_clock.now())

    assert (counts["created"], counts["skipped_region"]) == (1, 1)
    assert db.scalar(select(func.count()).select_from(Contact)) == 1


def test_take_leads_on_no_leads_changes_nothing(db, frozen_clock) -> None:
    assert take_leads(db, frozen_clock.now()) == {
        "created": 0,
        "skipped_existing": 0,
        "skipped_no_campaign": 0,
        "skipped_region": 0,
    }


def test_a_lead_with_a_contact_cannot_be_deleted(db) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead = make_lead(db, campaign=campaign)
    make_contact(db, campaign=campaign, lead_id=lead.id)

    with pytest.raises(IntegrityError):
        db.execute(delete(Lead).where(Lead.id == lead.id))
    db.rollback()


def test_two_leads_cannot_share_a_dedupe_key(db) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    key = dedupe_key("Firm LLC", "TX", "firm.com")
    make_lead(db, campaign=campaign, dedupe_key=key)

    with pytest.raises(IntegrityError):
        make_lead(db, campaign=campaign, company="Firm again", dedupe_key=key)
    db.rollback()
