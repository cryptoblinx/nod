"""Every message in one list, an approval the owner can take
back,
the figures of each campaign and who last changed a mailbox's mode."""

from datetime import timedelta

from fixtures.outreach_world import NOW
from sqlalchemy import func, select

from nod.db.models import AuditEvent
from nod.domain import audit, autonomy

ITEM_FIELDS = {
    "id",
    "campaign_id",
    "campaign",
    "mailbox_id",
    "mailbox",
    "contact_id",
    "company",
    "contact_name",
    "email",
    "step_number",
    "kind",
    "status",
    "reason",
    "approved_by",
    "approved_at",
    "scheduled_for",
    "sent_at",
    "dry_run",
    "subject",
    "updated_at",
}


def _record_sent(db, message, *, dry_run: bool) -> None:
    audit.record(
        db,
        actor="system",
        action="message.sent",
        entity="message",
        entity_id=message.id,
        details={"message_id": message.id, "step_number": message.step_number, "dry_run": dry_run},
    )
    db.commit()


# --- the list -------------------------------------------------------------------------------


def test_the_list_needs_sign_in(client, api_world) -> None:
    assert client.get("/api/messages").status_code == 401
    assert client.post("/api/messages/1/unapprove").status_code == 401


def test_the_list_shows_every_state_newest_first(api_world, signed_in) -> None:
    review = api_world.message()
    scheduled = api_world.message(status="scheduled", approved_by="owner")
    discarded = api_world.message(status="discarded", reason="owner")

    body = signed_in.get("/api/messages").json()

    assert body["total"] == 3
    assert [item["id"] for item in body["items"]] == [discarded.id, scheduled.id, review.id]
    item = body["items"][1]
    assert set(item) == ITEM_FIELDS
    assert item["campaign"] == api_world.campaign.name
    assert item["mailbox"] == api_world.mailbox.address
    assert item["company"] == "Brandco 2"
    assert item["email"] == "owner2@brandco2.example.com"
    assert (item["status"], item["approved_by"]) == ("scheduled", "owner")
    assert item["scheduled_for"] is not None
    assert body["items"][0]["reason"] == "owner"


def test_the_list_filters_by_state_campaign_and_mailbox(api_world, signed_in) -> None:
    api_world.message()
    scheduled = api_world.message(status="scheduled", approved_by="owner")

    by_state = signed_in.get("/api/messages", params={"status": "scheduled"}).json()
    assert [item["id"] for item in by_state["items"]] == [scheduled.id]
    assert by_state["total"] == 1

    other = signed_in.get("/api/messages", params={"campaign_id": api_world.campaign.id + 99})
    assert other.json()["total"] == 0
    mine = signed_in.get("/api/messages", params={"mailbox_id": api_world.mailbox.id})
    assert mine.json()["total"] == 2


def test_the_list_refuses_an_unknown_state(api_world, signed_in) -> None:
    assert signed_in.get("/api/messages", params={"status": "lost"}).status_code == 422


def test_the_list_pages(api_world, signed_in) -> None:
    for _ in range(3):
        api_world.message()
    body = signed_in.get("/api/messages", params={"limit": 2, "offset": 2}).json()
    assert (body["total"], len(body["items"]), body["limit"], body["offset"]) == (3, 1, 2, 2)


def test_a_dry_run_send_says_so_even_after_the_mailbox_goes_live(api_world, signed_in) -> None:
    dry = api_world.message(status="sent", approved_by="owner")
    real = api_world.message(status="sent", approved_by="owner")
    _record_sent(api_world.db, dry, dry_run=True)
    _record_sent(api_world.db, real, dry_run=False)
    api_world.mailbox.send_mode = "live"
    api_world.db.commit()

    items = {item["id"]: item for item in signed_in.get("/api/messages").json()["items"]}

    assert items[dry.id]["dry_run"] is True
    assert items[real.id]["dry_run"] is False
    assert items[dry.id]["sent_at"] is not None


# --- taking an approval back -------------------------------------------------------------------


def test_unapprove_puts_a_scheduled_message_back_in_review(api_world, signed_in) -> None:
    message = api_world.message(status="scheduled", approved_by="owner")

    response = signed_in.post(f"/api/messages/{message.id}/unapprove")

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["approved_by"], body["scheduled_for"]) == (
        "in_review",
        None,
        None,
    )
    stored = api_world.stored(message)
    assert (stored.status, stored.approved_hash, stored.message_id_smtp) == (
        "in_review",
        None,
        None,
    )
    assert any(item["id"] == message.id for item in signed_in.get("/api/review").json()["items"])
    api_world.db.rollback()
    count = api_world.db.scalar(
        select(func.count(AuditEvent.id)).where(AuditEvent.action == "message.unapproved")
    )
    assert count == 1


def test_unapprove_takes_the_approval_off_the_clean_streak(api_world, signed_in) -> None:
    message = api_world.message()
    approved = signed_in.post(
        f"/api/messages/{message.id}/approve", json={"hash": message.content_hash}
    )
    assert approved.status_code == 200
    api_world.db.rollback()
    before = autonomy.current(api_world.db, autonomy.SEND_ACTION).clean_approvals

    signed_in.post(f"/api/messages/{message.id}/unapprove")

    api_world.db.rollback()
    after = autonomy.current(api_world.db, autonomy.SEND_ACTION).clean_approvals
    assert after == before - 1


def test_unapprove_refuses_what_owner_did_not_approve_or_is_gone(api_world, signed_in) -> None:
    auto = api_world.message(status="scheduled", approved_by="auto")
    sent = api_world.message(status="sent", approved_by="owner")
    waiting = api_world.message()

    for message in (auto, sent, waiting):
        response = signed_in.post(f"/api/messages/{message.id}/unapprove")
        assert response.status_code == 409
    assert signed_in.post("/api/messages/999999/unapprove").status_code == 404
    assert api_world.stored(auto).status == "scheduled"


def test_a_scheduled_message_can_be_discarded(api_world, signed_in) -> None:
    message = api_world.message(status="scheduled", approved_by="owner")
    response = signed_in.post(f"/api/messages/{message.id}/discard")
    assert response.status_code == 200
    assert api_world.stored(message).status == "discarded"


# --- the review card knows its campaign ---------------------------------------------------------


def test_a_review_item_names_its_campaign(api_world, signed_in) -> None:
    api_world.message()
    item = signed_in.get("/api/review").json()["items"][0]
    assert item["campaign"] == api_world.campaign.name


# --- campaign figures ---------------------------------------------------------------------------


def test_campaign_figures_count_states_contacts_and_todays_first_emails(
    api_world, signed_in
) -> None:
    api_world.message()
    api_world.message(status="scheduled", approved_by="owner")
    api_world.message(status="discarded", reason="owner")
    api_world.message(step_number=2)
    old = api_world.message(status="sent", approved_by="owner")
    old.created_at = NOW - timedelta(days=3)
    api_world.db.commit()

    body = signed_in.get("/api/campaigns/figures").json()

    assert len(body) == 1
    figures = body[0]
    assert figures["campaign_id"] == api_world.campaign.id
    assert figures["contacts"] == 5
    assert figures["by_status"] == {
        "in_review": 2,
        "scheduled": 1,
        "discarded": 1,
        "sent": 1,
    }
    # The cap counts first emails created today in any state, discarded ones too.
    assert (figures["first_emails_today"], figures["daily_limit"]) == (
        3,
        api_world.campaign.daily_limit,
    )
    # The drafter also stops at the cap for all campaigns together: 25 while the owner approves
    # each.
    assert (figures["first_emails_today_all"], figures["global_cap"]) == (3, 25)


def test_campaign_figures_need_sign_in(client, api_world) -> None:
    assert client.get("/api/campaigns/figures").status_code == 401


# --- who changed the mode -----------------------------------------------------------------------


def test_a_mailbox_shows_its_last_mode_change(api_world, signed_in) -> None:
    mailbox_id = api_world.mailbox.id
    first = signed_in.get("/api/mailboxes").json()[0]
    assert first["mode_changed"] is None

    assert (
        signed_in.patch(f"/api/mailboxes/{mailbox_id}", json={"send_mode": "disabled"}).status_code
        == 200
    )

    change = signed_in.get("/api/mailboxes").json()[0]["mode_changed"]
    assert (change["from_mode"], change["to_mode"]) == ("dry_run", "disabled")
    assert change["actor"]
    assert change["at"]
