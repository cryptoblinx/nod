from datetime import date
from decimal import Decimal

import pytest
from fixtures.outreach_world import NOW
from sqlalchemy import select, text

from nod.db.models import AgentCall, AuditEvent, Outcome


def _sent(api_world, *, step_number=1, variant="A", status="sent", outcomes=()):
    """A message of a fresh lead that went out; `outcomes` are the types recorded on it."""
    message = api_world.message(step_number=step_number, status=status, approved_by="owner")
    api_world.contact_of(message).variant = variant
    for kind in outcomes:
        api_world.db.add(
            Outcome(message_id=message.id, kind=kind, occurred_on=NOW.date(), actor="user:admin")
        )
    api_world.db.commit()
    return message


def _lead_state(api_world, message) -> str:
    api_world.db.rollback()
    return api_world.db.execute(
        text("SELECT status FROM outreach.leads WHERE id = :id"),
        {"id": api_world.contact_of(message).lead_id},
    ).scalar_one()


def _set_lead_state(api_world, message, status: str) -> None:
    api_world.db.execute(
        text("UPDATE outreach.leads SET status = :status WHERE id = :id"),
        {"status": status, "id": api_world.contact_of(message).lead_id},
    )
    api_world.db.commit()


def test_results_need_sign_in_and_csrf(client, admin_user, api_world) -> None:
    message = _sent(api_world)
    path = f"/api/messages/{message.id}/outcomes"
    body = {"kind": "reply", "occurred_on": "2026-11-03"}
    assert client.get("/api/results").status_code == 401
    assert client.post(path, json=body).status_code == 401
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"}
    )
    assert login.status_code == 200  # signed in, but no X-CSRF-Token header
    assert client.post(path, json=body).status_code == 403
    assert client.get("/api/results").status_code == 200


def test_results_are_empty_before_anything_is_sent(api_world, signed_in) -> None:
    api_world.message()  # in review: not sent

    body = signed_in.get("/api/results").json()

    assert body == {
        "rows": [],
        "cost_usd_total": 0.0,
        "cost_per_lead": 0.0,
        "cost_complete": True,
    }


def test_results_rates_by_segment_variant_and_step(api_world, signed_in, db) -> None:
    _sent(api_world, outcomes=("reply",))
    _sent(api_world, outcomes=("reply", "meeting"))
    _sent(api_world, status="bounced")
    _sent(api_world, variant="B")
    _sent(api_world, step_number=2)
    api_world.message()  # still in review: not counted anywhere
    db.add_all(
        [
            AgentCall(model="m", command="write_draft", cost_usd=Decimal("0.25"), ok=True),
            AgentCall(model="m", command="humanize", cost_usd=Decimal("0.50"), ok=False),
        ]
    )
    db.commit()

    body = signed_in.get("/api/results").json()

    rows = {(r["segment"], r["variant"], r["step_number"]): r for r in body["rows"]}
    assert list(rows) == [
        ("accounting_us", "A", 1),
        ("accounting_us", "A", 2),
        ("accounting_us", "B", 1),
    ]
    first = rows[("accounting_us", "A", 1)]
    assert first == {
        "segment": "accounting_us",
        "variant": "A",
        "step_number": 1,
        "sent": 3,
        "delivered": 2,
        "replies": 2,
        "meetings": 1,
        "delivery_rate": 0.6667,
        "reply_rate": 0.6667,
        "meeting_rate": 0.3333,
    }
    other = rows[("accounting_us", "B", 1)]
    assert (other["sent"], other["delivered"], other["delivery_rate"]) == (1, 1, 1.0)
    assert (other["replies"], other["reply_rate"], other["meeting_rate"]) == (0, 0.0, 0.0)
    # Five leads were written to (the sixth message is still in review).
    assert body["cost_usd_total"] == 0.75
    assert body["cost_per_lead"] == 0.15


def test_a_message_with_two_replies_counts_once(api_world, signed_in) -> None:
    _sent(api_world, outcomes=("reply", "reply"))

    row = signed_in.get("/api/results").json()["rows"][0]

    assert (row["sent"], row["replies"], row["reply_rate"]) == (1, 1, 1.0)


def test_marking_a_meeting_moves_the_lead(api_world, signed_in, db) -> None:
    message = _sent(api_world)
    _set_lead_state(api_world, message, "contacted")

    response = signed_in.post(
        f"/api/messages/{message.id}/outcomes",
        json={"kind": "meeting", "occurred_on": "2026-11-03", "notes": "Booked for Friday."},
    )

    assert response.status_code == 201
    body = response.json()
    assert (body["message_id"], body["kind"], body["occurred_on"]) == (
        message.id,
        "meeting",
        "2026-11-03",
    )
    assert (body["notes"], body["amount"], body["actor"]) == (
        "Booked for Friday.",
        None,
        "user:admin",
    )
    assert _lead_state(api_world, message) == "meeting"
    stored = db.scalars(select(Outcome)).one()
    assert (stored.kind, stored.occurred_on, stored.notes) == (
        "meeting",
        date(2026, 11, 3),
        "Booked for Friday.",
    )
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "outcome.recorded")).one()
    assert event.actor == "user:admin"
    assert event.details == {
        "outcome_id": stored.id,
        "message_id": message.id,
        "kind": "meeting",
        "lead_advanced": True,
    }
    assert "Friday" not in str(event.details)


def test_other_outcomes_leave_the_lead_alone_and_keep_the_amount(api_world, signed_in) -> None:
    message = _sent(api_world)
    _set_lead_state(api_world, message, "contacted")

    sold = signed_in.post(
        f"/api/messages/{message.id}/outcomes",
        json={"kind": "diagnostic_sold", "occurred_on": "2026-11-03", "amount": "1500.50"},
    )

    assert sold.status_code == 201
    assert sold.json()["amount"] == 1500.5
    assert _lead_state(api_world, message) == "contacted"


def test_a_meeting_on_a_lead_that_cannot_advance_is_still_recorded(
    api_world, signed_in, db
) -> None:
    message = _sent(api_world, status="bounced")  # the lead is still `qualified`

    response = signed_in.post(
        f"/api/messages/{message.id}/outcomes",
        json={"kind": "meeting", "occurred_on": "2026-11-03"},
    )

    assert response.status_code == 201
    assert _lead_state(api_world, message) == "qualified"
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "outcome.recorded")).one()
    assert event.details["lead_advanced"] is False


def test_an_outcome_needs_a_message_that_went_out(api_world, signed_in, db) -> None:
    waiting = api_world.message(status="scheduled", approved_by="owner")
    body = {"kind": "reply", "occurred_on": "2026-11-03"}

    refused = signed_in.post(f"/api/messages/{waiting.id}/outcomes", json=body)
    unknown = signed_in.post("/api/messages/999/outcomes", json=body)

    assert refused.status_code == 409
    assert "not been sent" in refused.json()["detail"]
    assert unknown.status_code == 404
    db.rollback()
    assert db.scalars(select(Outcome)).all() == []


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "other"},
        {"occurred_on": "yesterday"},
        {"occurred_on": None},
        {"notes": "a\x00b"},
        {"notes": "x" * 2001},
        {"amount": "-1"},
        {"amount": "1.234"},
        {"amount": "10000000000"},
    ],
)
def test_bad_outcome_bodies_are_422(api_world, signed_in, db, changes) -> None:
    message = _sent(api_world)

    response = signed_in.post(
        f"/api/messages/{message.id}/outcomes",
        json={"kind": "reply", "occurred_on": "2026-11-03", **changes},
    )

    assert response.status_code == 422
    db.rollback()
    assert db.scalars(select(Outcome)).all() == []


def test_a_message_id_out_of_range_is_422(signed_in) -> None:
    body = {"kind": "reply", "occurred_on": "2026-11-03"}
    assert signed_in.post("/api/messages/0/outcomes", json=body).status_code == 422


def test_a_call_with_unknown_cost_makes_the_total_partial(api_world, signed_in, db) -> None:
    db.add_all(
        [
            AgentCall(model="m", command="write_draft", cost_usd=Decimal("0.25"), ok=True),
            AgentCall(model="m", command="humanize", cost_usd=None, ok=True),
        ]
    )
    db.commit()

    body = signed_in.get("/api/results").json()

    assert body["cost_usd_total"] == 0.25  # the known part; the unknown one is not counted as 0
    assert body["cost_complete"] is False
