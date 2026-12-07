"""Outcomes the owner records end the cold sequence; an `unsubscribe` is an opt-out."""

from datetime import timedelta

import pytest
from fixtures.pipeline import make_message
from fixtures.send_world import NOW, World
from sqlalchemy import select, text

from nod.db.models import Contact, Message, Suppression
from nod.domain.legal.suppression import find_suppression
from nod.domain.results import add_outcome


def sent_with_follow_up(world: World) -> tuple[Message, Message]:
    """Step 1 went out three days ago; step 2 is approved and due now."""
    first = world.message(status="sent", sent_at=NOW - timedelta(days=3))
    contact = world.contact_of(first)
    world.sql("UPDATE outreach.leads SET status = 'contacted' WHERE id = :id", id=contact.lead_id)
    follow_up = make_message(
        world.db, contact=contact, step_number=2, footer=world.footer, approved_by="owner"
    )
    follow_up.status = "scheduled"
    follow_up.scheduled_for = NOW - timedelta(minutes=1)
    world.db.commit()
    return first, follow_up


def record(world: World, message: Message, kind: str) -> None:
    with world.factory() as db:
        add_outcome(
            db,
            message.id,
            kind=kind,
            occurred_on=NOW.date(),
            notes=None,
            amount=None,
            actor="user:admin",
            now=NOW,
        )
        db.commit()


def contact_row(world: World, message: Message) -> Contact:
    with world.factory() as db:
        return db.get(Contact, message.contact_id)


def lead_state(world: World, message: Message) -> str:
    with world.factory() as db:
        return db.execute(
            text("SELECT status FROM outreach.leads WHERE id = :id"),
            {"id": contact_row(world, message).lead_id},
        ).scalar_one()


@pytest.mark.parametrize("kind", ["meeting", "diagnostic_sold", "not_interested"])
def test_an_outcome_stops_the_sequence_and_the_follow_up_is_discarded(world, kind) -> None:
    first, follow_up = sent_with_follow_up(world)

    record(world, first, kind)
    counts = world.tick()

    contact = contact_row(world, first)
    assert (contact.sequence_stopped_at, contact.stop_reason) == (NOW, kind)
    stored = world.stored(follow_up)
    assert (stored.status, stored.reason) == ("discarded", "sequence_stopped")
    assert (counts["sent"], counts["discarded"]) == (0, 1)
    assert world.emls() == []


def test_a_reply_outcome_alone_does_not_stop_the_sequence(world) -> None:
    first, follow_up = sent_with_follow_up(world)

    record(world, first, "reply")
    world.tick()

    assert contact_row(world, first).sequence_stopped_at is None
    assert world.stored(follow_up).status == "sent"


def test_a_baja_outcome_opts_the_contact_out(world) -> None:
    first, follow_up = sent_with_follow_up(world)
    email = contact_row(world, first).email

    record(world, first, "unsubscribe")
    world.tick()

    contact = contact_row(world, first)
    assert (contact.sequence_stopped_at, contact.stop_reason) == (NOW, "unsubscribed")
    assert lead_state(world, first) == "discarded"
    with world.factory() as db:
        assert find_suppression(db, email) is not None
        rows = db.scalars(select(Suppression).order_by(Suppression.id)).all()
    assert [(row.kind, row.reason, row.source) for row in rows] == [
        ("email", "unsubscribed", "outcome"),
        ("domain", "unsubscribed", "outcome"),
    ]
    stored = world.stored(follow_up)
    assert (stored.status, stored.reason) == ("discarded", "sequence_stopped")
    assert world.emls() == []


def test_a_second_outcome_keeps_the_first_stop_reason(world) -> None:
    first, _ = sent_with_follow_up(world)

    record(world, first, "not_interested")
    record(world, first, "meeting")

    assert contact_row(world, first).stop_reason == "not_interested"
