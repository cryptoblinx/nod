"""What was saved can be corrected. A contact's details,
the footer (checked before it is saved) and a whole campaign while it has written nothing."""

import pytest
from fixtures.pipeline import FOOTER_ADDRESS, make_mailbox
from sqlalchemy import func, select

from nod.db.models import AuditEvent, Contact, Footer
from nod.domain.legal.suppression import suppress

REAL_ADDRESS = "100 Main Street, Austin, TX 78701"
FOOTER = {
    "company": "Example Sender LLC",
    "postal_address": REAL_ADDRESS,
    "body": "From {company}, {postal_address}.\nTo stop these emails: {unsubscribe_url}",
}
EDIT = {
    "name": "Ana Brandt",
    "job_title": "Controller",
    "job_level": "director",
    "email": "Ana.Brandt@brandco1.example.com",
    "source_detail": "Team page, checked by hand",
}


def _count(db, action: str) -> int:
    db.rollback()
    return db.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.action == action))


# --- editing a contact --------------------------------------------------------------------------


def test_editing_and_rejecting_need_sign_in(client, api_world) -> None:
    assert client.patch("/api/contacts/1", json=EDIT).status_code == 401
    assert client.post("/api/contacts/1/reject").status_code == 401


def test_a_ready_contact_with_a_draft_in_review_can_be_corrected(api_world, signed_in) -> None:
    message = api_world.message()
    contact = api_world.contact_of(message)

    response = signed_in.patch(f"/api/contacts/{contact.id}", json=EDIT)

    assert response.status_code == 200
    body = response.json()
    assert (body["name"], body["email"], body["source"], body["status"]) == (
        "Ana Brandt",
        "ana.brandt@brandco1.example.com",
        "manual",
        "ready",
    )
    api_world.db.rollback()
    stored = api_world.db.get(Contact, contact.id)
    assert (stored.email, stored.source_detail) == (
        "ana.brandt@brandco1.example.com",
        "Team page, checked by hand",
    )
    assert _count(api_world.db, "contact.edited") == 1
    # The draft was written for the old address: it goes back to be written again, so the old
    # text can never be approved for the new person.
    redone = api_world.stored(message)
    assert redone.status == "draft"
    assert "contact changed" in redone.redo_note
    assert (
        signed_in.post(
            f"/api/messages/{message.id}/approve", json={"hash": message.content_hash}
        ).status_code
        == 409
    )


def test_an_edit_that_keeps_name_and_address_leaves_the_draft_in_review(
    api_world, signed_in
) -> None:
    message = api_world.message()
    contact = api_world.contact_of(message)
    same = {**EDIT, "name": contact.name or "Owner", "email": contact.email, "job_title": "Partner"}

    assert signed_in.patch(f"/api/contacts/{contact.id}", json=same).status_code == 200
    assert api_world.stored(message).status == "in_review"


def test_a_contact_with_an_approved_or_sent_email_is_not_edited(api_world, signed_in) -> None:
    for status in ("scheduled", "sent"):
        message = api_world.message(status=status, approved_by="owner")
        contact = api_world.contact_of(message)
        response = signed_in.patch(f"/api/contacts/{contact.id}", json=EDIT)
        assert response.status_code == 409
        assert "approved or sent" in response.json()["detail"]


@pytest.mark.usefixtures("us_only_policy")
def test_an_edit_keeps_the_contact_rules(api_world, signed_in) -> None:
    first = api_world.contact_of(api_world.message())
    second = api_world.contact_of(api_world.message())
    suppress(
        api_world.db,
        kind="email",
        value="gone@blocked.example.com",
        reason="manual",
        source="test",
        actor="t",
    )
    api_world.db.commit()

    taken = signed_in.patch(f"/api/contacts/{first.id}", json={**EDIT, "email": second.email})
    blocked = signed_in.patch(
        f"/api/contacts/{first.id}", json={**EDIT, "email": "gone@blocked.example.com"}
    )
    eu = signed_in.patch(f"/api/contacts/{first.id}", json={**EDIT, "email": "ana@brandco.de"})

    assert (taken.status_code, blocked.status_code, eu.status_code) == (422, 422, 422)
    assert taken.json()["detail"] == "This address already belongs to another contact"
    assert blocked.json()["detail"] == "This address is on the suppression list"
    assert api_world.stored_contact(first).email == first.email


def test_an_unknown_or_rejected_contact_is_not_edited(api_world, signed_in) -> None:
    contact = api_world.contact_of(api_world.message())
    assert signed_in.patch("/api/contacts/999999", json=EDIT).status_code == 404
    assert signed_in.post(f"/api/contacts/{contact.id}/reject").status_code == 200
    assert signed_in.patch(f"/api/contacts/{contact.id}", json=EDIT).status_code == 409


# --- rejecting a contact ------------------------------------------------------------------------


def test_rejecting_a_contact_cancels_what_has_not_left(api_world, signed_in) -> None:
    review = api_world.message()
    contact = api_world.contact_of(review)
    sent = api_world.message(status="sent", approved_by="owner")
    sent.contact_id = contact.id
    sent.step_number = 2
    api_world.db.commit()

    response = signed_in.post(f"/api/contacts/{contact.id}/reject")

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    gone = api_world.stored(review)
    assert (gone.status, gone.reason) == ("discarded", "contact_rejected")
    assert api_world.stored(sent).status == "sent"
    stored = api_world.stored_contact(contact)
    assert stored.sequence_stopped_at is not None
    assert _count(api_world.db, "contact.rejected") == 1
    assert signed_in.post(f"/api/contacts/{contact.id}/reject").status_code == 409


# --- the footer is checked before it is saved ----------------------------------------------------


def test_the_footer_refuses_a_setting_name_or_a_bare_zip_as_address(signed_in, db) -> None:
    for bad in ("NOD_POSTAL_ADDRESS", "46009", "Miami", "nod_postal_address"):
        response = signed_in.post("/api/footers", json={**FOOTER, "postal_address": bad})
        assert response.status_code == 422, bad
        assert "street" in response.json()["detail"]
    db.rollback()
    assert db.scalar(select(func.count(Footer.id))) == 0
    assert signed_in.post("/api/footers", json=FOOTER).status_code == 201


def test_the_unsubscribe_link_needs_words_that_say_what_it_is(signed_in, db) -> None:
    bare = "From {company}, {postal_address}.\n{unsubscribe_url}"
    dotted = "From {company}, {postal_address}. {unsubscribe_url}"
    for body in (bare, dotted):
        response = signed_in.post("/api/footers", json={**FOOTER, "body": body})
        assert response.status_code == 422
        assert "unsubscribe link" in response.json()["detail"]
    short = "{company}, {postal_address}. Unsubscribe: {unsubscribe_url}"
    assert signed_in.post("/api/footers", json={**FOOTER, "body": short}).status_code == 201


def test_the_panel_can_see_the_configured_address(signed_in) -> None:
    body = signed_in.get("/api/footers/address").json()
    assert body == {"address": signed_in.app.state.settings.postal_address, "valid": True}

    signed_in.app.state.settings = signed_in.app.state.settings.model_copy(
        update={"postal_address": "<street>"}
    )
    assert signed_in.get("/api/footers/address").json() == {
        "address": "<street>",
        "valid": False,
    }


def test_g3_stays_closed_while_the_footer_in_force_has_a_bad_address(api_world, signed_in) -> None:
    body = {"done": True, "note": "address checked"}
    api_world.footer.postal_address = "46009"
    api_world.db.commit()

    refused = signed_in.put("/api/gate/G3", json=body)

    assert refused.status_code == 409
    assert "footer in force" in refused.json()["detail"]
    api_world.footer.postal_address = FOOTER_ADDRESS
    api_world.db.commit()
    assert signed_in.put("/api/gate/G3", json=body).status_code == 200


# --- the whole campaign -------------------------------------------------------------------------

SCHEDULE = {
    "window_start": "08:00",
    "window_end": "17:00",
    "weekdays": [1, 2, 3, 4, 5],
    "default_timezone": "America/Chicago",
    "daily_limit": 25,
}


def test_a_campaign_that_wrote_nothing_can_change_everything(api_world, signed_in, db) -> None:
    other = make_mailbox(db)
    db.commit()
    change = {
        **SCHEDULE,
        "mailbox_id": other.id,
        "segment": "tax",
        "target_title": "Managing partner",
        "signature": "Alex",
        "language": "es",
    }

    response = signed_in.patch(f"/api/campaigns/{api_world.campaign.id}", json=change)

    assert response.status_code == 200
    body = response.json()
    assert (body["mailbox_id"], body["segment"], body["signature"], body["language"]) == (
        other.id,
        "tax",
        "Alex",
        "es",
    )
    cleared = signed_in.patch(
        f"/api/campaigns/{api_world.campaign.id}", json={**SCHEDULE, "signature": None}
    )
    assert cleared.json()["signature"] is None
    assert cleared.json()["mailbox_id"] == other.id  # what was left out stays


def test_a_campaign_with_emails_keeps_its_mailbox_and_voice(api_world, signed_in) -> None:
    api_world.message()
    campaign_id = api_world.campaign.id

    refused = signed_in.patch(f"/api/campaigns/{campaign_id}", json={**SCHEDULE, "language": "es"})
    schedule_only = signed_in.patch(
        f"/api/campaigns/{campaign_id}", json={**SCHEDULE, "daily_limit": 3}
    )

    assert refused.status_code == 409
    assert "discard" in refused.json()["detail"]
    assert schedule_only.status_code == 200
    assert schedule_only.json()["daily_limit"] == 3


def test_discarded_emails_do_not_lock_the_campaign(api_world, signed_in) -> None:
    api_world.message(status="discarded", reason="owner")
    response = signed_in.patch(
        f"/api/campaigns/{api_world.campaign.id}", json={**SCHEDULE, "signature": "Alex"}
    )
    assert response.status_code == 200


def test_a_campaign_cannot_move_to_an_unknown_mailbox(api_world, signed_in) -> None:
    response = signed_in.patch(
        f"/api/campaigns/{api_world.campaign.id}", json={**SCHEDULE, "mailbox_id": 99999}
    )
    assert response.status_code == 422
