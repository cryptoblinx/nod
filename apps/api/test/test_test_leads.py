"""Test leads: a made-up company in one of nod's campaigns, mailable only at the owner's test
addresses. The domain rules, the send guard (`test_lead`) and the `/api/test-leads` route."""

import pytest
from fixtures.outreach_world import NOW
from fixtures.pipeline import make_campaign, make_lead, make_mailbox
from fixtures.send_world import ScriptedSender
from sqlalchemy import func, select, text

from nod.adapters import sender as sender_module
from nod.adapters.sender import Accepted
from nod.db.models import AuditEvent, Contact, Lead
from nod.domain.intake import take_leads
from nod.domain.test_leads import (
    DEFAULT_TEST_COMPANY,
    RefusedTestLead,
    create_test_lead,
    is_test_lead,
)

LISTED = "alex@test.example.com"
CONTACT = {
    "name": "Alex Example",
    "job_title": "Owner",
    "email": LISTED,
    "source_detail": "Test lead, by hand",
}


def _lead_count(db) -> int:
    db.rollback()
    return db.scalar(select(func.count(Lead.id)))


def _with(signed_in, **changes) -> None:
    signed_in.app.state.settings = signed_in.app.state.settings.model_copy(update=changes)


# --- the domain ---------------------------------------------------------------------------------


def test_create_test_lead_is_refused_without_test_recipients(db) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))

    with pytest.raises(RefusedTestLead, match="NOD_TEST_RECIPIENTS"):
        create_test_lead(db, campaign.id, None, actor="user:admin", now=NOW, test_recipients=())

    assert _lead_count(db) == 0


def test_create_test_lead_marks_origin_test(db) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))

    lead = create_test_lead(
        db, campaign.id, "  Prueba Uno LLC ", actor="user:admin", now=NOW, test_recipients=(LISTED,)
    )
    db.commit()

    assert (lead.origin, lead.status, lead.company, lead.campaign_id) == (
        "test",
        "qualified",
        "Prueba Uno LLC",
        campaign.id,
    )
    assert (lead.country, lead.region, lead.website) == ("US", "TX", None)
    assert lead.signal_title == "Staff accountant (test posting)"
    assert is_test_lead(lead)
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "test_lead.created")).one()
    assert event.details == {"lead_id": str(lead.id), "campaign_id": campaign.id}


def test_a_test_lead_gets_a_default_company_and_a_real_lead_is_not_one(db) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    real = make_lead(db, campaign=campaign)

    lead = create_test_lead(
        db, campaign.id, "   ", actor="user:admin", now=NOW, test_recipients=(LISTED,)
    )

    assert lead.company == DEFAULT_TEST_COMPANY
    assert is_test_lead(real) is False
    assert is_test_lead(None) is False


def test_create_test_lead_needs_a_campaign_of_nod(db) -> None:
    with pytest.raises(LookupError):
        create_test_lead(db, 9999, None, actor="user:admin", now=NOW, test_recipients=(LISTED,))

    assert _lead_count(db) == 0


# --- the send guard -----------------------------------------------------------------------------


def _live(world, *, listed: tuple[str, ...]) -> None:
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live', ramp_start = NULL")
    world.settings = world.settings.model_copy(update={"test_recipients": listed})


def _test_lead(world) -> Lead:
    return create_test_lead(
        world.db,
        world.campaign.id,
        None,
        actor="user:admin",
        now=NOW,
        test_recipients=(LISTED,),
    )


def _message_to(world, lead: Lead, address: str):
    """A due, approved message for `address` at the given lead (the world's own, re-pointed)."""
    message = world.message()
    contact = world.contact_of(message)
    contact.lead_id = lead.id
    contact.email = address
    world.db.commit()
    return message


def test_a_test_lead_only_sends_to_test_recipients(world, monkeypatch) -> None:
    """The leads come from `create_test_lead`: once the gate is complete, mail to an unlisted
    address is discarded and mail to a listed one goes."""
    recorded = ScriptedSender(Accepted(provider_id=None))
    monkeypatch.setattr(
        sender_module, "_provider_sender", lambda _settings, _http, _mailbox=None: recorded
    )
    _live(world, listed=(LISTED,))
    world.open_gate()
    unlisted = _message_to(world, _test_lead(world), "someone@else.example.com")
    listed = _message_to(world, _test_lead(world), LISTED)

    counts = world.tick()

    assert counts["sent"] == 1
    assert recorded.sent == 1
    stored = world.stored(unlisted)
    assert (stored.status, stored.reason) == ("discarded", "test_lead")
    assert world.stored(listed).status == "sent"


# --- the route ----------------------------------------------------------------------------------


def test_the_test_lead_route_needs_sign_in(client, api_world) -> None:
    assert client.post("/api/test-leads", json={"campaign_id": 1}).status_code == 401


def test_a_test_lead_needs_the_test_addresses(api_world, signed_in) -> None:
    response = signed_in.post("/api/test-leads", json={"campaign_id": api_world.campaign.id})

    assert response.status_code == 409
    assert "NOD_TEST_RECIPIENTS" in response.json()["detail"]
    assert _lead_count(api_world.db) == 0


def test_a_test_lead_is_created_and_outreach_takes_it(api_world, signed_in) -> None:
    _with(signed_in, test_recipients=(LISTED,))

    response = signed_in.post(
        "/api/test-leads",
        json={"campaign_id": api_world.campaign.id, "company": "  Prueba Uno LLC "},
    )

    assert response.status_code == 201
    body = response.json()
    assert (body["company"], body["campaign_id"], body["queued"]) == (
        "Prueba Uno LLC",
        api_world.campaign.id,
        True,
    )
    db = api_world.db
    db.rollback()
    lead = db.execute(
        text(
            "SELECT status, country, region, origin, website, signal_title, campaign_id "
            "FROM outreach.leads WHERE id = :id"
        ),
        {"id": body["lead_id"]},
    ).one()
    assert tuple(lead) == (
        "qualified",
        "US",
        "TX",
        "test",
        None,
        "Staff accountant (test posting)",
        api_world.campaign.id,
    )

    counts = take_leads(db, NOW)
    db.commit()

    assert counts["created"] == 1


def test_a_test_lead_in_a_paused_campaign_waits(api_world, signed_in) -> None:
    signed_in.post(f"/api/campaigns/{api_world.campaign.id}/pause")
    _with(signed_in, test_recipients=(LISTED,))

    response = signed_in.post("/api/test-leads", json={"campaign_id": api_world.campaign.id})

    assert response.status_code == 201
    assert response.json()["queued"] is False
    assert response.json()["company"] == DEFAULT_TEST_COMPANY


def test_a_test_lead_of_an_unknown_campaign_is_404(api_world, signed_in) -> None:
    _with(signed_in, test_recipients=(LISTED,))

    assert signed_in.post("/api/test-leads", json={"campaign_id": 9999}).status_code == 404
    assert signed_in.post("/api/test-leads", json={"campaign_id": 0}).status_code == 422
    assert _lead_count(api_world.db) == 0


def test_a_test_lead_takes_only_a_test_address_as_its_contact(api_world, signed_in) -> None:
    _with(signed_in, test_recipients=(LISTED,))
    lead_id = signed_in.post("/api/test-leads", json={"campaign_id": api_world.campaign.id}).json()[
        "lead_id"
    ]
    take_leads(api_world.db, NOW)
    api_world.db.commit()

    stranger = signed_in.post(
        f"/api/leads/{lead_id}/contacts", json={**CONTACT, "email": "someone@else.example.com"}
    )
    listed = signed_in.post(f"/api/leads/{lead_id}/contacts", json=CONTACT)

    assert stranger.status_code == 422
    assert "test addresses" in stranger.json()["detail"]
    assert listed.status_code == 201
    api_world.db.rollback()
    contact = api_world.db.scalars(select(Contact).where(Contact.lead_id == lead_id)).one()
    assert (contact.email, contact.status) == (LISTED, "ready")


def test_a_real_lead_takes_any_address(api_world, signed_in) -> None:
    """The test-address rule is only for test leads: Ana's company is real."""
    message = api_world.message()
    lead_id = api_world.contact_of(message).lead_id

    response = signed_in.post(
        f"/api/leads/{lead_id}/contacts", json={**CONTACT, "email": "chris@brandco1.example.com"}
    )

    assert response.status_code == 201
