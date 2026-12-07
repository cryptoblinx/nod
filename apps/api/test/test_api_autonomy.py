import pytest
from fixtures.outreach_world import NOW
from sqlalchemy import select

from nod.db.models import AuditEvent
from nod.domain import autonomy

SEND = autonomy.SEND_ACTION
OTHER = "classify_reply"


@pytest.fixture(autouse=True)
def _frozen_now(frozen_clock) -> None:
    # Before sign-in, so the session is created at the same instant the routes read.
    frozen_clock.set(NOW)


def _approve_clean(db, times: int) -> None:
    for _ in range(times):
        autonomy.record_owner_approval(
            db, action=autonomy.SEND_ACTION, corrected=False, actor="owner", now=NOW
        )
    db.commit()


def _entry(body: list[dict], action: str) -> dict:
    return next(entry for entry in body if entry["action"] == action)


def test_autonomy_needs_sign_in(client) -> None:
    assert client.get("/api/autonomy").status_code == 401
    assert client.post(f"/api/autonomy/{SEND}/promote").status_code == 401
    assert client.post(f"/api/autonomy/{SEND}/demote", json={}).status_code == 401
    assert client.post(f"/api/autonomy/{SEND}/freeze", json={"frozen": True}).status_code == 401


def test_autonomy_lists_every_action_with_its_progress(signed_in, db) -> None:
    _approve_clean(db, 3)

    body = signed_in.get("/api/autonomy").json()

    assert [entry["action"] for entry in body] == list(autonomy.ACTIONS)
    send = _entry(body, SEND)
    assert (send["level"], send["clean_approvals"], send["needed"]) == (
        "with_approval",
        3,
        50,
    )
    assert (send["proposal"], send["frozen"]) == (False, False)
    [seed] = send["history"]
    assert set(seed) == {"level", "since", "change_reason", "changed_by"}
    assert _entry(body, OTHER)["clean_approvals"] == 0


def test_promote_before_50_is_409_and_after_50_is_autonomous(signed_in, db) -> None:
    _approve_clean(db, 49)
    early = signed_in.post(f"/api/autonomy/{SEND}/promote")
    assert early.status_code == 409
    assert "not enough clean approvals" in early.json()["detail"]
    assert _entry(signed_in.get("/api/autonomy").json(), SEND)["proposal"] is False

    _approve_clean(db, 1)
    assert _entry(signed_in.get("/api/autonomy").json(), SEND)["proposal"] is True
    promoted = signed_in.post(f"/api/autonomy/{SEND}/promote")

    assert promoted.status_code == 200
    body = promoted.json()
    assert (body["action"], body["level"], body["proposal"]) == (SEND, "autonomous", False)
    changes = [(h["level"], h["change_reason"], h["changed_by"]) for h in body["history"]]
    assert changes[1:] == [("autonomous", "promoted", "user:admin")]
    assert signed_in.post(f"/api/autonomy/{SEND}/promote").status_code == 409


def test_demote_and_freeze(signed_in, db) -> None:
    _approve_clean(db, 50)
    signed_in.post(f"/api/autonomy/{SEND}/promote")

    demoted = signed_in.post(f"/api/autonomy/{SEND}/demote", json={"reason": "too many errors"})

    assert demoted.status_code == 200
    body = demoted.json()
    assert (body["level"], body["clean_approvals"]) == ("with_approval", 0)
    last = body["history"][-1]
    assert (last["change_reason"], last["changed_by"]) == ("manual", "user:admin")
    frozen = signed_in.post(f"/api/autonomy/{SEND}/freeze", json={"frozen": True})
    assert frozen.json()["frozen"] is True
    _approve_clean(db, 50)
    refused = signed_in.post(f"/api/autonomy/{SEND}/promote")
    assert refused.status_code == 409
    assert "frozen" in refused.json()["detail"]
    assert _entry(signed_in.get("/api/autonomy").json(), SEND)["proposal"] is False
    unfrozen = signed_in.post(f"/api/autonomy/{SEND}/freeze", json={"frozen": False})
    assert unfrozen.json()["frozen"] is False
    assert signed_in.post(f"/api/autonomy/{SEND}/promote").json()["level"] == "autonomous"


def test_demote_works_without_a_body_and_keeps_no_free_text(signed_in, db) -> None:
    assert signed_in.post(f"/api/autonomy/{SEND}/demote").status_code == 200
    signed_in.post(f"/api/autonomy/{SEND}/demote", json={"reason": "secret reason"})
    db.rollback()
    events = list(db.scalars(select(AuditEvent).where(AuditEvent.action == "autonomy.demoted")))
    assert len(events) == 2
    for event in events:
        assert event.details["cause"] == "manual"
        assert "secret reason" not in str(event.details)


def test_an_unknown_action_is_404(signed_in) -> None:
    assert signed_in.post("/api/autonomy/nope/promote").status_code == 404
    assert signed_in.post("/api/autonomy/nope/demote", json={}).status_code == 404
    assert signed_in.post("/api/autonomy/nope/freeze", json={"frozen": True}).status_code == 404


def test_autonomy_writes_need_csrf(client, admin_user) -> None:
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
    assert client.post(f"/api/autonomy/{SEND}/promote").status_code == 403
    assert client.post(f"/api/autonomy/{SEND}/demote", json={}).status_code == 403
    assert client.post(f"/api/autonomy/{SEND}/freeze", json={"frozen": True}).status_code == 403
    assert client.get("/api/autonomy").status_code == 200


@pytest.mark.parametrize("payload", [{"reason": "a\x00b"}, {"reason": "x" * 201}])
def test_a_bad_demote_reason_is_422(signed_in, payload) -> None:
    assert signed_in.post(f"/api/autonomy/{SEND}/demote", json=payload).status_code == 422


def test_freeze_needs_a_boolean(signed_in) -> None:
    assert signed_in.post(f"/api/autonomy/{SEND}/freeze", json={}).status_code == 422


def test_autonomy_shows_three_actions(signed_in, db) -> None:
    _approve_clean(db, 50)

    body = signed_in.get("/api/autonomy").json()

    assert [entry["action"] for entry in body] == [
        "send_email",
        "classify_reply",
        "reply_email",
    ]
    for entry in body:
        assert {"level", "clean_approvals", "frozen", "proposed_at"} <= set(entry)
    send = _entry(body, SEND)
    assert send["proposed_at"] == NOW.isoformat().replace("+00:00", "Z")
    assert _entry(body, "reply_email")["proposed_at"] is None
    assert _entry(body, "reply_email")["level"] == "with_approval"
    # The answer action promotes on its own count, not on the send action's.
    refused = signed_in.post("/api/autonomy/reply_email/promote")
    assert refused.status_code == 409
    assert "not enough clean approvals" in refused.json()["detail"]


def test_promoting_with_a_paused_mailbox_is_409_with_a_plain_sentence(
    signed_in, db, api_world
) -> None:
    _approve_clean(db, 50)
    api_world.mailbox.send_status = "paused"
    api_world.mailbox.pause_reason = "send_errors"
    db.commit()

    response = signed_in.post(f"/api/autonomy/{SEND}/promote")

    assert response.status_code == 409
    assert response.json() == {"detail": "A mailbox is paused; resume it before promoting."}
    assert _entry(signed_in.get("/api/autonomy").json(), SEND)["level"] == "with_approval"


def test_the_listing_carries_the_postponement_instant(signed_in, db) -> None:
    _approve_clean(db, 50)
    assert _entry(signed_in.get("/api/autonomy").json(), SEND)["proposal_snoozed_at"] is None

    autonomy.postpone_proposal(db, SEND, actor="owner:U1", now=NOW)
    db.commit()

    send = _entry(signed_in.get("/api/autonomy").json(), SEND)
    assert send["proposal_snoozed_at"] == NOW.isoformat().replace("+00:00", "Z")
    assert send["proposed_at"] is None


def test_postpone_needs_sign_in_csrf_and_a_known_action(client, admin_user) -> None:
    assert client.post(f"/api/autonomy/{SEND}/postpone").status_code == 401
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
    assert client.post(f"/api/autonomy/{SEND}/postpone").status_code == 403


def test_an_unknown_action_cannot_be_postponed(signed_in) -> None:
    assert signed_in.post("/api/autonomy/nope/postpone").status_code == 404


def test_postponing_a_pending_proposal_quiets_it_and_is_audited(signed_in, db) -> None:
    _approve_clean(db, 50)
    assert _entry(signed_in.get("/api/autonomy").json(), SEND)["proposed_at"] is not None

    response = signed_in.post(f"/api/autonomy/{SEND}/postpone")

    assert response.status_code == 200
    body = response.json()
    assert body["proposed_at"] is None
    assert body["proposal_snoozed_at"] == NOW.isoformat().replace("+00:00", "Z")
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "autonomy.postponed")).one()
    assert (event.actor, event.details) == ("user:admin", {"action": SEND})


def test_postponing_with_no_proposal_is_409(signed_in, db) -> None:
    response = signed_in.post(f"/api/autonomy/{SEND}/postpone")

    assert response.status_code == 409
    assert response.json() == {"detail": "No proposal is pending."}


def test_promote_after_postpone_is_allowed_from_the_panel(signed_in, db) -> None:
    # The owner's explicit promote overrides his own postponement: it is a decision, not a nudge.
    _approve_clean(db, 50)
    assert signed_in.post(f"/api/autonomy/{SEND}/postpone").status_code == 200

    promoted = signed_in.post(f"/api/autonomy/{SEND}/promote")

    assert promoted.status_code == 200
    assert promoted.json()["level"] == "autonomous"
