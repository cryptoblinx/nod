import logging
from datetime import timedelta
from uuid import uuid4

import pytest
from fixtures.outreach_world import NOW, TODAY
from fixtures.pipeline import BASE_URL, CLEAN_BODY
from sqlalchemy import func, select, text

from nod.api.deps import MAX_BIGINT
from nod.db.models import AuditEvent, Lesson, Reply
from nod.domain import autonomy
from nod.domain.legal.footer import footer_for_contact
from nod.domain.legal.suppression import suppress

STALE = "0" * 64
CHANGED = "This email changed since you opened it. Reload it before approving."
REFUSED = "This address is suppressed or outside the US; the email was discarded."
NEW_BODY = CLEAN_BODY.replace("the month-end close first", "the monthly close first")
ITEM_FIELDS = {
    "id",
    "step_number",
    "status",
    "expires_on",
    "company",
    "signal_title",
    "signal_url",
    "contact_name",
    "contact_job_title",
    "contact_source",
    "email",
    "subject",
    "body",
    "footer_text",
    "content_hash",
    "problems",
    "warnings",
    "corrected",
    "approved_by",
    "scheduled_for",
    "sample",
    "kind",
    "thread_text",
    "campaign",
}


def _clean_count(db) -> int:
    db.rollback()
    return autonomy.current(db, autonomy.SEND_ACTION).clean_approvals


def _audit_count(db, action: str) -> int:
    db.rollback()
    return db.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.action == action))


def test_review_needs_sign_in(client, api_world) -> None:
    message = api_world.message()
    assert client.get("/api/review").status_code == 401
    assert client.put(f"/api/messages/{message.id}", json={}).status_code == 401
    assert client.post(f"/api/messages/{message.id}/approve", json={}).status_code == 401
    assert client.post(f"/api/messages/{message.id}/redo", json={}).status_code == 401
    assert client.post(f"/api/messages/{message.id}/discard").status_code == 401


def test_review_queue_shows_the_counters_and_the_footer(api_world, signed_in) -> None:
    follow_up = api_world.message(step_number=2)
    first = api_world.message()
    api_world.message(status="draft")
    contact = api_world.contact_of(first)

    body = signed_in.get("/api/review").json()

    assert body["mode"] == "with_approval"
    assert (body["first_today"], body["first_cap"]) == (2, 25)
    assert (body["follow_ups_today"], body["follow_up_cap"]) == (1, 60)
    assert body["summary"] is None
    assert [item["id"] for item in body["items"]] == [follow_up.id, first.id]
    item = body["items"][1]
    assert item["footer_text"] == footer_for_contact(
        api_world.footer, token=contact.unsubscribe_token, base_url=BASE_URL
    )
    assert item["content_hash"] == first.content_hash
    assert item["email"] == contact.email
    assert (item["company"], item["signal_title"]) == ("Brandco 2", "Staff Accountant")
    assert item["expires_on"] == TODAY.isoformat()
    assert set(item) == ITEM_FIELDS


def test_a_footer_saved_with_a_placeholder_address_keeps_the_queue_open_and_blocks_edits(
    api_world, signed_in, db, caplog
) -> None:
    """Approving is still allowed: the claim sends such a message back to review."""
    message = api_world.message()
    db.execute(
        text("UPDATE outreach.footers SET postal_address = :address"),
        {"address": "<street>, Miami, FL <zip>"},
    )
    db.commit()

    with caplog.at_level(logging.WARNING, logger="nod.review"):
        queue = signed_in.get("/api/review")
    edit = signed_in.put(
        f"/api/messages/{message.id}", json={"subject": message.subject, "body": NEW_BODY}
    )

    assert queue.status_code == 200
    assert queue.json()["items"][0]["footer_text"] == ""
    footer_version = message.footer_version
    assert f"footer does not render message_id={message.id} footer_version={footer_version}" in (
        caplog.text
    )
    assert "Miami" not in caplog.text
    assert "<street>" not in caplog.text
    assert edit.status_code == 409
    assert "(footer)" in edit.json()["detail"]
    assert api_world.stored(message).body == message.body


def test_approve_with_a_stale_hash_is_409(api_world, signed_in, db) -> None:
    message = api_world.message()

    response = signed_in.post(f"/api/messages/{message.id}/approve", json={"hash": STALE})

    assert response.status_code == 409
    assert response.json() == {"detail": CHANGED}
    assert api_world.stored(message).status == "in_review"
    assert _clean_count(db) == 0


def test_approve_after_an_edit_with_the_old_hash_is_409(api_world, signed_in) -> None:
    message = api_world.message()
    old_hash = message.content_hash
    edited = signed_in.put(
        f"/api/messages/{message.id}", json={"subject": message.subject, "body": NEW_BODY}
    )
    assert edited.status_code == 200

    response = signed_in.post(f"/api/messages/{message.id}/approve", json={"hash": old_hash})

    assert response.status_code == 409
    assert response.json() == {"detail": CHANGED}


def test_approve_twice_is_one_approval(api_world, signed_in, db) -> None:
    message = api_world.message()
    url = f"/api/messages/{message.id}/approve"
    payload = {"hash": message.content_hash}

    first = signed_in.post(url, json=payload)
    second = signed_in.post(url, json=payload)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    item = first.json()
    assert (item["status"], item["approved_by"]) == ("scheduled", "owner")
    assert item["scheduled_for"] is not None
    assert _clean_count(db) == 1
    assert _audit_count(db, "message.approved") == 1
    assert api_world.stored(message).status == "scheduled"


def test_edit_then_approve_marks_corrected(api_world, signed_in, db) -> None:
    message = api_world.message()

    edited = signed_in.put(
        f"/api/messages/{message.id}", json={"subject": "A new subject", "body": NEW_BODY}
    )

    assert edited.status_code == 200
    body = edited.json()
    assert (body["subject"], body["body"], body["corrected"]) == (
        "A new subject",
        NEW_BODY,
        True,
    )
    assert body["content_hash"] != message.content_hash
    assert body["status"] == "in_review"
    approved = signed_in.post(
        f"/api/messages/{message.id}/approve", json={"hash": body["content_hash"]}
    )
    assert approved.status_code == 200
    assert approved.json()["corrected"] is True
    assert approved.json()["approved_by"] == "owner"
    assert _clean_count(db) == 0  # a corrected approval is not a clean one


def test_approving_a_suppressed_address_is_409_and_the_discard_is_kept(
    api_world, signed_in
) -> None:
    message = api_world.message()
    email = api_world.contact_of(message).email
    suppress(
        api_world.db, kind="email", value=email, reason="unsubscribed", source="test", actor="owner"
    )
    api_world.db.commit()

    response = signed_in.post(
        f"/api/messages/{message.id}/approve", json={"hash": message.content_hash}
    )

    assert response.status_code == 409
    assert response.json() == {"detail": REFUSED}
    stored = api_world.stored(message)
    assert (stored.status, stored.reason) == ("discarded", "suppressed")


def test_a_message_not_in_review_cannot_be_approved(api_world, signed_in) -> None:
    message = api_world.message(status="draft")

    response = signed_in.post(
        f"/api/messages/{message.id}/approve", json={"hash": message.content_hash}
    )

    assert response.status_code == 409
    assert "wrong_state" in response.json()["detail"]


def test_redo_sends_the_draft_back_and_discard_closes_it(api_world, signed_in) -> None:
    redone = api_world.message()
    discarded = api_world.message()

    back = signed_in.post(f"/api/messages/{redone.id}/redo", json={"note": "Make it shorter."})
    gone = signed_in.post(f"/api/messages/{discarded.id}/discard")

    assert back.status_code == gone.status_code == 200
    assert back.json()["status"] == "draft"
    assert gone.json()["status"] == "discarded"
    assert api_world.stored(redone).redo_note == "Make it shorter."
    assert api_world.stored(discarded).reason == "owner"
    assert signed_in.post(f"/api/messages/{discarded.id}/discard").status_code == 409


def test_redo_records_a_lesson_with_its_message_and_playbook(api_world, signed_in) -> None:
    message = api_world.message()

    signed_in.post(f"/api/messages/{message.id}/redo", json={"note": "No menciones el salario."})

    api_world.db.rollback()
    [lesson] = api_world.db.scalars(select(Lesson)).all()
    assert (lesson.playbook, lesson.kind, lesson.source) == (
        api_world.campaign.playbook,
        "cold",
        "redo",
    )
    assert (lesson.body, lesson.message_id) == ("No menciones el salario.", message.id)


def test_discard_with_a_note_records_a_reject_lesson_and_without_one_records_nothing(
    api_world, signed_in
) -> None:
    plain = api_world.message()
    empty_body = api_world.message()
    noted = api_world.message()

    assert signed_in.post(f"/api/messages/{plain.id}/discard").status_code == 200
    assert signed_in.post(f"/api/messages/{empty_body.id}/discard", json={}).status_code == 200
    api_world.db.rollback()
    assert api_world.db.scalars(select(Lesson)).all() == []

    done = signed_in.post(f"/api/messages/{noted.id}/discard", json={"note": "Demasiado largo."})

    assert done.status_code == 200
    api_world.db.rollback()
    [lesson] = api_world.db.scalars(select(Lesson)).all()
    assert (lesson.source, lesson.body, lesson.message_id) == (
        "reject",
        "Demasiado largo.",
        noted.id,
    )
    assert lesson.active is False  # a reject note waits for the owner to switch it on
    bad = api_world.message()
    for body in ({"note": ""}, {"note": "x" * 1001}, {"note": "a\u0000b"}):
        response = signed_in.post(f"/api/messages/{bad.id}/discard", json=body)
        assert response.status_code == 422


def test_an_unknown_message_is_404(signed_in) -> None:
    edit = signed_in.put("/api/messages/999", json={"subject": "a", "body": "b"})
    assert edit.status_code == 404
    assert signed_in.post("/api/messages/999/approve", json={"hash": STALE}).status_code == 404
    assert signed_in.post("/api/messages/999/redo", json={"note": "x"}).status_code == 404
    assert signed_in.post("/api/messages/999/discard").status_code == 404


@pytest.mark.parametrize("message_id", ["0", "-1", str(MAX_BIGINT + 1), "abc"])
def test_a_message_id_out_of_range_is_422(signed_in, message_id) -> None:
    assert signed_in.post(f"/api/messages/{message_id}/discard").status_code == 422


def test_review_writes_need_csrf(client, admin_user, api_world) -> None:
    message = api_world.message()
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"}
    )
    assert login.status_code == 200  # signed in, but no X-CSRF-Token header
    base = f"/api/messages/{message.id}"

    assert client.put(base, json={"subject": "a", "body": "b"}).status_code == 403
    assert client.post(f"{base}/approve", json={"hash": message.content_hash}).status_code == 403
    assert client.post(f"{base}/redo", json={"note": "x"}).status_code == 403
    assert client.post(f"{base}/discard").status_code == 403
    assert api_world.stored(message).status == "in_review"
    assert client.get("/api/review").status_code == 200


def test_nul_bytes_are_422(api_world, signed_in, db) -> None:
    message = api_world.message()
    base = f"/api/messages/{message.id}"

    assert signed_in.put(base, json={"subject": "a\x00b", "body": "ok"}).status_code == 422
    assert signed_in.put(base, json={"subject": "ok", "body": "a\x00b"}).status_code == 422
    assert signed_in.post(f"{base}/redo", json={"note": "a\x00b"}).status_code == 422
    assert signed_in.post(f"{base}/approve", json={"hash": "\x00" * 64}).status_code == 422
    assert api_world.stored(message).subject == message.subject
    assert _audit_count(db, "message.edited") == 0


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("put", "", {"subject": "", "body": "ok"}),
        ("put", "", {"subject": "x" * 201, "body": "ok"}),
        ("put", "", {"subject": "ok", "body": ""}),
        ("put", "", {"subject": "ok", "body": "x" * 5001}),
        ("put", "", {"subject": "Your opening\r\nBcc: someone@example.com", "body": "ok"}),
        ("put", "", {"subject": "Your opening\nsecond line", "body": "ok"}),
        ("put", "", {"subject": "Your opening\r", "body": "ok"}),
        ("post", "/approve", {"hash": "abc"}),
        ("post", "/approve", {"hash": "g" * 64}),
        ("post", "/redo", {"note": ""}),
        ("post", "/redo", {"note": "x" * 1001}),
    ],
)
def test_bad_bodies_are_422(api_world, signed_in, method, path, payload) -> None:
    message = api_world.message()
    response = getattr(signed_in, method)(f"/api/messages/{message.id}{path}", json=payload)
    assert response.status_code == 422


def test_the_actor_is_the_signed_in_user(api_world, signed_in, db) -> None:
    message = api_world.message()
    signed_in.post(f"/api/messages/{message.id}/discard")
    db.rollback()
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "message.discarded")).one()
    assert (event.actor, event.details) == (
        "user:admin",
        {"message_id": message.id, "step_number": 1},
    )


def test_approving_with_no_free_slot_is_409_and_leaves_the_message_in_review(
    api_world, signed_in, db
) -> None:
    api_world.message(status="scheduled", approved_by="owner")
    message = api_world.message()
    db.execute(
        text("UPDATE outreach.mailboxes SET spacing_minutes = 100000 WHERE id = :id"),
        {"id": api_world.mailbox.id},
    )
    db.commit()

    response = signed_in.post(
        f"/api/messages/{message.id}/approve", json={"hash": message.content_hash}
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "No sending slot in the next 14 days."}
    stored = api_world.stored(message)
    assert (stored.status, stored.approved_by, stored.scheduled_for) == (
        "in_review",
        None,
        None,
    )
    assert _clean_count(db) == 0
    assert _audit_count(db, "message.approved") == 0


def _reply(api_world, message, **fields) -> Reply:
    contact = api_world.contact_of(message)
    values = {
        "message_id": message.id,
        "contact_id": contact.id,
        "message_id_smtp": f"<{uuid4().hex}@brandco.example.com>",
        "received_at": NOW - timedelta(hours=1),
        "classification": "interested",
        "body": "Tell me more.",
    }
    reply = Reply(**{**values, **fields})
    api_world.db.add(reply)
    api_world.db.commit()
    return reply


def test_unattended_replies_list_hides_addresses(api_world, signed_in) -> None:
    sent = api_world.message(status="sent", approved_by="owner")
    older = _reply(api_world, sent, received_at=NOW - timedelta(hours=3), body="x" * 900)
    newer = _reply(api_world, sent, body="Please call me. Write to private@example.org")
    done = _reply(api_world, sent, handled_at=NOW, handled_by="manual")
    contact = api_world.contact_of(sent)

    open_only = signed_in.get("/api/replies?unattended=1")
    everything = signed_in.get("/api/replies")

    assert open_only.status_code == 200
    assert [row["id"] for row in open_only.json()] == [newer.id, older.id]
    assert [row["id"] for row in everything.json()] == [done.id, newer.id, older.id]
    row = open_only.json()[1]
    assert set(row) == {
        "id",
        "contact_id",
        "company",
        "contact_name",
        "classification",
        "received_at",
        "handled_at",
        "handled_by",
        "body",
    }
    assert (row["contact_id"], row["classification"]) == (contact.id, "interested")
    assert row["company"].startswith("Brandco")
    assert row["body"] == "x" * 500
    assert contact.email not in everything.text
    assert "message_id_smtp" not in everything.text
    assert older.message_id_smtp not in everything.text


def test_the_replies_list_is_the_latest_hundred(api_world, signed_in) -> None:
    sent = api_world.message(status="sent", approved_by="owner")
    for index in range(103):
        _reply(api_world, sent, received_at=NOW - timedelta(minutes=index))

    assert len(signed_in.get("/api/replies").json()) == 100
    assert len(signed_in.get("/api/replies?unattended=1").json()) == 100


def test_a_reply_without_a_contact_still_lists(api_world, signed_in) -> None:
    orphan = Reply(
        message_id_smtp=f"<{uuid4().hex}@elsewhere.example.com>",
        received_at=NOW,
        body="Who is this?",
    )
    api_world.db.add(orphan)
    api_world.db.commit()

    [row] = signed_in.get("/api/replies").json()

    assert (row["id"], row["contact_id"], row["company"], row["contact_name"]) == (
        orphan.id,
        None,
        None,
        None,
    )


def test_attended_from_the_web_marks_manual(api_world, signed_in, db) -> None:
    sent = api_world.message(status="sent", approved_by="owner")
    reply = _reply(api_world, sent)

    response = signed_in.post(f"/api/replies/{reply.id}/attended")

    assert response.status_code == 200
    body = response.json()
    assert (body["id"], body["handled_by"], body["handled_at"]) == (
        reply.id,
        "manual",
        NOW.isoformat().replace("+00:00", "Z"),
    )
    db.rollback()
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "reply.attended")).one()
    assert (event.actor, event.details) == ("user:admin", {"reply_id": reply.id, "by": "manual"})
    assert [r["id"] for r in signed_in.get("/api/replies?unattended=1").json()] == []

    again = signed_in.post(f"/api/replies/{reply.id}/attended")

    assert again.status_code == 200
    assert again.json()["handled_by"] == "manual"
    assert _audit_count(db, "reply.attended") == 1


def test_attending_needs_sign_in_csrf_and_a_known_reply(client, admin_user, api_world) -> None:
    sent = api_world.message(status="sent", approved_by="owner")
    reply = _reply(api_world, sent)
    assert client.get("/api/replies").status_code == 401
    assert client.post(f"/api/replies/{reply.id}/attended").status_code == 401
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
    assert client.post(f"/api/replies/{reply.id}/attended").status_code == 403
    assert client.get("/api/replies").status_code == 200
    api_world.db.refresh(reply)
    assert reply.handled_at is None


def test_attending_an_unknown_or_bad_reply_id(signed_in) -> None:
    assert signed_in.post("/api/replies/999999/attended").status_code == 404
    assert signed_in.post("/api/replies/0/attended").status_code == 422
    assert signed_in.post(f"/api/replies/{MAX_BIGINT + 1}/attended").status_code == 422
    assert signed_in.get("/api/replies?unattended=maybe").status_code == 422
