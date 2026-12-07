import pytest
from fixtures.pipeline import make_contact, make_lead
from sqlalchemy import select

from nod.adapters.verifier import DryRunVerifier
from nod.db.models import AgentCall, AuditEvent, Contact
from nod.domain.legal.suppression import suppress

PENDING = {
    "name": None,
    "job_title": None,
    "job_level": None,
    "email": None,
    "email_verified": False,
    "source": None,
    "source_detail": None,
    "status": "awaiting_person",
}
NEW_CONTACT = {
    "name": "Ana Brandco",
    "job_title": "Owner",
    "job_level": "business_owner",
    "email": "Ana@Brandco.example.com",
    "source_detail": "team page",
    "linkedin_url": "https://www.linkedin.com/in/ana-brandco",
}
ITEM_FIELDS = {
    "contact_id",
    "lead_id",
    "company",
    "website",
    "name",
    "job_title",
    "job_level",
    "email",
    "email_verified",
    "source",
    "source_detail",
    "status",
    "verification",
    "last_message_status",
    "last_message_dry_run",
    "linkedin_url",
    "removed_at",
    "removed_by",
}


def _pending_lead(api_world) -> str:
    lead_id = make_lead(api_world.db, campaign=api_world.campaign, company="Pending Co").id
    make_contact(api_world.db, campaign=api_world.campaign, lead_id=lead_id, **PENDING)
    api_world.db.commit()
    return str(lead_id)


def test_contacts_need_sign_in_and_csrf(client, admin_user, api_world) -> None:
    lead = _pending_lead(api_world)
    path = f"/api/leads/{lead}/contacts"
    assert client.get("/api/contacts").status_code == 401
    assert client.post(path, json=NEW_CONTACT).status_code == 401
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"}
    )
    assert login.status_code == 200  # signed in, but no X-CSRF-Token header
    assert client.post(path, json=NEW_CONTACT).status_code == 403
    assert client.get("/api/contacts").status_code == 200


def test_contacts_list_shows_the_state_of_the_latest_message(api_world, signed_in) -> None:
    message = api_world.message(status="scheduled", approved_by="owner")
    pending = _pending_lead(api_world)

    body = signed_in.get("/api/contacts").json()

    assert body["total"] == 2
    assert (body["limit"], body["offset"]) == (50, 0)
    assert all(set(item) == ITEM_FIELDS for item in body["items"])
    by_company = {item["company"]: item for item in body["items"]}
    sent = by_company["Brandco 1"]
    assert sent["contact_id"] == message.contact_id
    assert (sent["last_message_status"], sent["last_message_dry_run"]) == ("scheduled", True)
    assert by_company["Pending Co"]["lead_id"] == pending
    assert by_company["Pending Co"]["last_message_status"] is None


def test_contacts_list_filters_by_state_and_pages(api_world, signed_in) -> None:
    api_world.message()
    api_world.message()
    _pending_lead(api_world)

    pending = signed_in.get("/api/contacts", params={"status": "awaiting_person"}).json()
    page = signed_in.get(
        "/api/contacts", params={"status": "ready", "limit": 1, "offset": 1}
    ).json()

    assert (pending["total"], len(pending["items"])) == (1, 1)
    assert (page["total"], len(page["items"])) == (2, 1)
    assert page["items"][0]["company"] == "Brandco 2"
    assert (page["limit"], page["offset"]) == (1, 1)


@pytest.mark.parametrize(
    "params",
    [{"status": "nope"}, {"limit": 0}, {"limit": 201}, {"offset": -1}, {"status": "a\x00b"}],
)
def test_contacts_list_bad_query_is_422(signed_in, params) -> None:
    assert signed_in.get("/api/contacts", params=params).status_code == 422


def test_manual_contact_add_fills_the_pending_contact(api_world, signed_in, db) -> None:
    lead = _pending_lead(api_world)

    response = signed_in.post(f"/api/leads/{lead}/contacts", json=NEW_CONTACT)

    assert response.status_code == 201
    body = response.json()
    assert (body["status"], body["email"], body["source"]) == (
        "ready",
        "ana@brandco.example.com",
        "manual",
    )
    db.rollback()
    stored = db.get(Contact, body["contact_id"])
    assert (stored.name, stored.linkedin_url) == ("Ana Brandco", NEW_CONTACT["linkedin_url"])
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "contact.ready")).one()
    assert event.actor == "user:admin"
    assert "ana@brandco" not in str(event.details)


@pytest.mark.usefixtures("us_only_policy")
def test_manual_contact_add_reports_why_it_was_refused(api_world, signed_in, db) -> None:
    lead = _pending_lead(api_world)
    path = f"/api/leads/{lead}/contacts"
    suppress(
        db, kind="domain", value="blocked.example.com", reason="unsubscribed", source="t", actor="t"
    )
    db.commit()

    eu = signed_in.post(path, json={**NEW_CONTACT, "email": "ana@brandco.example.de"})
    suppressed = signed_in.post(path, json={**NEW_CONTACT, "email": "x@blocked.example.com"})

    assert eu.status_code == 422
    assert "EU" in eu.json()["detail"]
    assert suppressed.status_code == 422
    assert "suppression" in suppressed.json()["detail"]
    db.rollback()
    left = db.scalars(select(Contact)).all()
    assert [c.status for c in left] == ["awaiting_person"]


def test_manual_contact_add_to_a_taken_address_is_422(api_world, signed_in) -> None:
    message = api_world.message()
    owner = api_world.contact_of(message)
    lead = _pending_lead(api_world)

    response = signed_in.post(
        f"/api/leads/{lead}/contacts", json={**NEW_CONTACT, "email": owner.email}
    )

    assert response.status_code == 422
    assert "another contact" in response.json()["detail"]


def test_manual_contact_add_to_an_unknown_lead_is_404(signed_in) -> None:
    response = signed_in.post(
        "/api/leads/6f1c0f0e-1111-4222-8333-444455556666/contacts", json=NEW_CONTACT
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "changes",
    [
        {"email": "not-an-address"},
        {"email": "a\x00b@brandco.example.com"},
        {"email": "ana,bob@firm.example.com"},
        {"email": "ana@firm.example.com."},
        {"email": "ana bob@firm.example.com"},
        {"email": '"ana bob"@firm.example.com'},
        {"email": "<ana@firm.example.com>"},
        {"email": "ana@firm.example.com\r\nBcc: x@other.example.com"},
        {"email": "ana@@firm.example.com"},
        {"email": "ana@firm"},
        {"email": "a(b@firm.example.com"},
        {"name": ""},
        {"source_detail": "   "},
        {"job_level": "ceo"},
        {"linkedin_url": "javascript:alert(1)"},
        {"name": "x" * 201},
    ],
)
def test_manual_contact_bad_body_is_422(api_world, signed_in, db, changes) -> None:
    lead = _pending_lead(api_world)
    response = signed_in.post(f"/api/leads/{lead}/contacts", json={**NEW_CONTACT, **changes})
    assert response.status_code == 422
    db.rollback()
    states = db.scalars(select(Contact.status).where(Contact.lead_id == lead)).all()
    assert states == ["awaiting_person"]


def test_a_lead_id_that_is_not_a_uuid_is_422(signed_in) -> None:
    assert signed_in.post("/api/leads/abc/contacts", json=NEW_CONTACT).status_code == 422


def test_manual_contact_add_without_a_verifier_is_ready_and_unverified(
    api_world, signed_in, db
) -> None:
    lead = _pending_lead(api_world)

    response = signed_in.post(f"/api/leads/{lead}/contacts", json=NEW_CONTACT)

    assert response.status_code == 201
    assert response.json()["verification"] == "unverified"
    db.rollback()
    assert db.scalars(select(AgentCall)).all() == []


def test_manual_contact_add_shows_what_the_verifier_said_and_records_the_call(
    api_world, signed_in, db
) -> None:
    signed_in.app.state.verifier = DryRunVerifier()  # not @dry-run.invalid: undeliverable
    lead = _pending_lead(api_world)

    response = signed_in.post(f"/api/leads/{lead}/contacts", json=NEW_CONTACT)

    assert response.status_code == 201
    body = response.json()
    assert (body["status"], body["verification"]) == ("ready", "undeliverable")
    db.rollback()
    [call] = db.scalars(select(AgentCall)).all()
    assert (call.command, call.model, call.message_id, call.ok) == (
        "verify",
        "dry_run",
        None,
        True,
    )


def _doubtful(api_world, **fields) -> Contact:
    lead_id = make_lead(api_world.db, campaign=api_world.campaign, company="Doubt Co").id
    contact = make_contact(
        api_world.db,
        campaign=api_world.campaign,
        lead_id=lead_id,
        source="web",
        status="risky",
        verification="accept_all",
        email_verified=False,
        **fields,
    )
    api_world.db.commit()
    return contact


def test_the_list_filters_doubtful_contacts_and_shows_how_they_were_verified(
    api_world, signed_in
) -> None:
    api_world.message()
    doubtful = _doubtful(api_world)

    body = signed_in.get("/api/contacts", params={"status": "risky"}).json()

    assert body["total"] == 1
    [item] = body["items"]
    assert (item["contact_id"], item["verification"]) == (doubtful.id, "accept_all")


def test_owner_accepts_a_doubtful_contact_and_it_is_audited(api_world, signed_in, db) -> None:
    doubtful = _doubtful(api_world)

    response = signed_in.post(f"/api/contacts/{doubtful.id}/accept-doubtful")

    assert response.status_code == 200
    body = response.json()
    assert (body["contact_id"], body["status"], body["verification"]) == (
        doubtful.id,
        "ready",
        "accept_all",
    )
    db.rollback()
    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "contact.accepted_doubtful")
    ).one()
    assert (event.actor, event.details) == ("user:admin", {"contact_id": doubtful.id})
    db.expire_all()
    assert db.get(Contact, doubtful.id).status == "ready"


def test_accepting_a_contact_that_is_not_doubtful_is_409(api_world, signed_in, db) -> None:
    message = api_world.message()
    contact = api_world.contact_of(message)

    response = signed_in.post(f"/api/contacts/{contact.id}/accept-doubtful")

    assert response.status_code == 409
    assert "doubtful" in response.json()["detail"]
    db.rollback()
    assert (
        db.scalars(select(AuditEvent).where(AuditEvent.action == "contact.accepted_doubtful")).all()
        == []
    )


def test_accepting_an_unknown_contact_as_doubtful_is_404(signed_in) -> None:
    assert signed_in.post("/api/contacts/987654/accept-doubtful").status_code == 404


def test_accepting_a_doubtful_contact_needs_sign_in_and_csrf(client, admin_user, api_world) -> None:
    doubtful = _doubtful(api_world)
    path = f"/api/contacts/{doubtful.id}/accept-doubtful"
    assert client.post(path).status_code == 401
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
    assert client.post(path).status_code == 403


def test_a_contact_id_out_of_range_is_422(signed_in) -> None:
    assert signed_in.post("/api/contacts/0/accept-doubtful").status_code == 422
    assert signed_in.post("/api/contacts/abc/accept-doubtful").status_code == 422
