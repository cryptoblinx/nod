"""The whole autonomy cycle in one place.

Fifty clean approvals by the owner propose `autonomous`; the owner promotes the level; the daily
revision approves clean drafts as `auto` and flags a sample of cold mail; any of the seven causes
that take the level down returns the unsent `auto` mail to review before the next send tick.
"""

from datetime import timedelta

import pytest
from fixtures.pipeline import BASE_URL
from fixtures.reply_world import (
    NAME,
    answer_for,
    promote_replies,
    scene,
    signing_for,
    with_assistant,
)
from fixtures.send_world import NOW, ScriptedSender, World, go_autonomous, scripted
from sqlalchemy import select, text

from nod.adapters.mail_reader import IncomingMail
from nod.adapters.sender import Uncertain
from nod.db.models import AuditEvent, Autonomy, Message
from nod.domain import autonomy, health, review
from nod.domain.autonomy import REPLY_ACTION, SEND_ACTION
from nod.domain.drafting.compose_candidates import review_date
from nod.domain.inbox import handle_incoming, record_complaint

OWNER_ACTOR = "owner:U1"
AUTO_MAIL = 7


def pending_review(world: World) -> Message:
    """A due, clean message waiting for the owner, of a fresh contact."""
    return world.message(
        status="in_review", approved_by=None, scheduled_for=None, expires_on=review_date(NOW)
    )


def due_draft(world: World) -> Message:
    """A clean draft the daily revision picks up."""
    return world.message(
        status="draft", approved_by=None, scheduled_for=None, expires_on=review_date(NOW)
    )


def approve_as_owner(world: World, message: Message) -> None:
    review.approve(world.db, message.id, shown_hash=message.content_hash, actor="owner", now=NOW)
    world.db.commit()


def rows(world: World, statement: str, **params) -> list:
    world.db.commit()  # end the open snapshot: the views must see what was just written
    return list(world.db.execute(text(statement), params).all())


def proposals(world: World) -> list[Autonomy]:
    """The send level, while a `autonomous` proposal waits for the owner."""
    level = live(world)
    pending = level.level == "with_approval" and level.proposed_at is not None
    return [level] if pending else []


def autonomous_levels(world: World) -> list[str]:
    """The actions that are at `autonomous` (the classifier always is, and is left out)."""
    return [
        action
        for action in (SEND_ACTION, REPLY_ACTION)
        if live(world, action).level == "autonomous"
    ]


def sampled_ids(world: World) -> list[int]:
    return [
        row.id for row in rows(world, "SELECT id FROM outreach.messages WHERE sample ORDER BY 1")
    ]


def live(world: World, action: str = SEND_ACTION) -> Autonomy:
    world.db.expire_all()
    return autonomy.current(world.db, action)


def audit_rows(world: World, action: str) -> list[AuditEvent]:
    with world.factory() as fresh:
        return list(
            fresh.scalars(
                select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.id)
            )
        )


def autonomy_audit(world: World, audit_action: str, action: str) -> list[AuditEvent]:
    return [row for row in audit_rows(world, audit_action) if row.details["action"] == action]


# --- the way up ---------------------------------------------------------------------------


def test_fifty_clean_approvals_propose_and_the_owner_promotes_the_level(world) -> None:
    # Fifty real approvals by the owner on fifty real messages (about a second): no shortcut here.
    for _ in range(autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS):
        approve_as_owner(world, pending_review(world))

    assert live(world).clean_approvals == autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS
    [proposal] = proposals(world)
    assert proposal.id == live(world).id
    assert autonomous_levels(world) == []

    autonomy.promote(world.db, SEND_ACTION, actor=OWNER_ACTOR, now=NOW)
    world.db.commit()

    promoted = live(world)
    assert (promoted.level, promoted.changed_by) == ("autonomous", OWNER_ACTOR)
    assert proposals(world) == []
    assert autonomous_levels(world) == [SEND_ACTION]
    [event] = autonomy_audit(world, "autonomy.promoted", SEND_ACTION)
    assert event.actor == OWNER_ACTOR
    # And the level works: the next due draft is approved by the system, not queued for the owner.
    draft = due_draft(world)
    assert review.run_revision(world.db, NOW)["auto_approved"] == 1
    world.db.commit()
    assert world.stored(draft).approved_by == "auto"


def test_a_postponed_proposal_stays_quiet_until_the_seventh_day(world) -> None:
    for _ in range(autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS):
        autonomy.record_owner_approval(
            world.db, action=SEND_ACTION, corrected=False, actor="owner", now=NOW
        )
    world.db.commit()
    [proposal] = proposals(world)

    autonomy.postpone_proposal(world.db, SEND_ACTION, actor=OWNER_ACTOR, now=NOW)
    world.db.commit()

    postponed = live(world)
    assert (postponed.proposed_at, postponed.proposal_snoozed_at) == (None, NOW)
    assert proposals(world) == []
    # Day 6: another clean approval does not propose again.
    autonomy.record_owner_approval(
        world.db,
        action=SEND_ACTION,
        corrected=False,
        actor="owner",
        now=NOW + timedelta(days=6, hours=23),
    )
    world.db.commit()
    assert proposals(world) == []
    assert live(world).level == "with_approval"
    # Day 7: the next clean approval proposes again, and now the owner promotes.
    seventh = NOW + timedelta(days=7)
    autonomy.record_owner_approval(
        world.db, action=SEND_ACTION, corrected=False, actor="owner", now=seventh
    )
    world.db.commit()
    [again] = proposals(world)
    assert again.id == proposal.id
    autonomy.promote(world.db, SEND_ACTION, actor=OWNER_ACTOR, now=seventh)
    world.db.commit()
    assert live(world).level == "autonomous"


# --- the sample ---------------------------------------------------------------------------


def test_in_autonomous_the_revision_approves_auto_and_samples_up_to_five_cold_mails(
    world,
) -> None:
    with_assistant(world)
    go_autonomous(world.db)
    # The agent's answer was approved by the system today, as a cold mail would be.
    answer = answer_for(world, scene(world), approved_by="auto")
    drafts = [due_draft(world) for _ in range(AUTO_MAIL)]

    counts = review.run_revision(world.db, NOW)
    world.db.commit()

    assert counts["auto_approved"] == AUTO_MAIL
    assert counts["sampled"] == review.SAMPLE_SIZE
    with world.factory() as fresh:
        sampled = list(fresh.scalars(select(Message.id).where(Message.sample).order_by(Message.id)))
    assert len(sampled) == review.SAMPLE_SIZE
    assert set(sampled) <= {draft.id for draft in drafts}
    assert answer.id not in sampled
    # What the dropped view checked: sampled mail is cold, auto-approved and approved today.
    with world.factory() as fresh:
        for message in fresh.scalars(select(Message).where(Message.id.in_(sampled))):
            assert message.kind == "cold"
            assert message.approved_by == "auto"
            assert message.approved_at is not None and message.approved_at.date() == NOW.date()
    # A second pass the same day flags nothing more: five is the day's cap.
    assert review.run_revision(world.db, NOW)["sampled"] == 0


def test_replies_alone_never_make_a_sample(world) -> None:
    with_assistant(world)
    go_autonomous(world.db)
    for _ in range(6):
        answer_for(world, scene(world), approved_by="auto")

    counts = review.run_revision(world.db, NOW)
    world.db.commit()

    assert counts["sampled"] == 0
    assert sampled_ids(world) == []


# --- D7: the cause of a discarded automatic answer -----------------------------------------


def auto_reply_world(world: World) -> World:
    with_assistant(world)
    go_autonomous(world.db)
    promote_replies(world)
    return world


@pytest.mark.parametrize(
    ("how", "cause"),
    [
        ("discard", "owner_discarded_auto_reply"),
        ("redo", "owner_corrected_auto_reply"),
        ("edit", "owner_corrected_auto_reply"),
    ],
)
def test_a_discarded_auto_reply_is_its_own_cause(world, how: str, cause: str) -> None:
    auto_reply_world(world)
    answer = answer_for(world, scene(world), approved_by="auto")
    cold = world.message(approved_by="auto")

    if how == "discard":
        review.discard(world.db, answer.id, actor="owner", now=NOW)
    elif how == "redo":
        review.redo(world.db, answer.id, note="warmer", actor="owner", now=NOW)
    else:
        review.edit(
            world.db,
            answer.id,
            subject=answer.subject,
            body=answer.body + " Alex's words.",
            actor="owner",
            now=NOW,
            unsubscribe_base_url=BASE_URL,
            signing=signing_for(NAME),
        )
    world.db.commit()

    row = live(world, REPLY_ACTION)
    assert (row.level, row.change_reason) == ("with_approval", cause)
    [event] = autonomy_audit(world, "autonomy.demoted", REPLY_ACTION)
    assert event.details["cause"] == cause
    assert live(world, SEND_ACTION).level == "autonomous"  # the cold level is untouched
    assert world.stored(cold).approved_by == "auto"


def test_a_discarded_auto_cold_mail_keeps_the_cold_cause(world) -> None:
    auto_reply_world(world)
    cold = world.message(approved_by="auto")

    review.discard(world.db, cold.id, actor="owner", now=NOW)
    world.db.commit()

    assert live(world, SEND_ACTION).change_reason == "owner_discarded_auto"
    assert live(world, REPLY_ACTION).level == "autonomous"


# --- Every way down returns the unsent auto mail to review -------------------------


CAUSES = {
    "edit_sampled_auto": "owner_corrected_auto",
    "discard_sampled_auto": "owner_discarded_auto",
    "bounces": "bounces_over_3",
    "complaint": "spam_complaint",
    "opt_out_of_suppressed": "suppressed_unsubscribed",
    "send_errors": "send_errors",
    "owner_lowers": "manual",
}


def opt_out_of_a_suppressed_recipient(world: World) -> None:
    """A reply 'unsubscribe' from an address that was on the list before the mail went out."""
    message = world.message(status="sent", approved_by="auto", sent_at=NOW - timedelta(hours=1))
    contact = world.contact_of(message)
    world.sql("UPDATE outreach.leads SET status = 'contacted' WHERE id = :id", id=contact.lead_id)
    world.sql(
        "INSERT INTO outreach.suppression (kind, value, reason, source, created_at) "
        "VALUES ('domain', :domain, 'manual', 'test', :created_at)",
        domain=contact.email.rpartition("@")[2],
        created_at=NOW - timedelta(days=30),
    )
    mail = IncomingMail(
        ack_token="",
        message_id_smtp="<optout@client.example.com>",
        in_reply_to=message.message_id_smtp,
        from_address=contact.email,
        subject="Re: your opening",
        text="Please unsubscribe me.",
        received=NOW,
    )
    with world.factory() as db:
        handle_incoming(db, mail, "unsubscribe", NOW)
        db.commit()


def trigger(world: World, cause: str, sampled: list[int]) -> set[int]:
    """Run the real entry point of the cause; the ids it takes out of the review round."""
    first = sampled[0]
    if cause == "edit_sampled_auto":
        message = world.db.get(Message, first)
        review.edit(
            world.db,
            first,
            subject=message.subject,
            body=message.body + "\nP.S. Sam",
            actor="owner",
            now=NOW,
            unsubscribe_base_url=BASE_URL,
        )
        world.db.commit()
        return {first}
    if cause == "discard_sampled_auto":
        review.discard(world.db, first, actor="owner", now=NOW)
        world.db.commit()
        return {first}
    if cause == "bounces":
        for _ in range(health.HARD_BOUNCES_PER_DAY):
            world.message(status="bounced", sent_at=NOW - timedelta(hours=1))
        with world.factory() as db:
            health.check_health(db, NOW)
            db.commit()
    elif cause == "complaint":
        with world.factory() as db:
            record_complaint(db, contact_id=world.message().contact_id, actor="owner", now=NOW)
            db.commit()
    elif cause == "opt_out_of_suppressed":
        opt_out_of_a_suppressed_recipient(world)
    elif cause == "send_errors":
        world.sql(
            "UPDATE outreach.messages SET scheduled_for = :due WHERE approved_by = 'auto'",
            due=NOW - timedelta(minutes=1),
        )
        world.tick(sender_factory=scripted(ScriptedSender(Uncertain("timeout"))))
        with world.factory() as db:
            return set(db.scalars(select(Message.id).where(Message.status == "uncertain")))
    else:
        autonomy.demote(
            world.db, SEND_ACTION, autonomy.DemotionCause.MANUAL, actor=OWNER_ACTOR, now=NOW
        )
        world.db.commit()
    return set()


@pytest.mark.parametrize("cause", list(CAUSES))
def test_every_demotion_cause_returns_to_approval_before_the_next_send(world, cause: str) -> None:
    go_autonomous(world.db)
    for _ in range(AUTO_MAIL):
        due_draft(world)
    assert review.run_revision(world.db, NOW)["auto_approved"] == AUTO_MAIL
    world.db.commit()
    autos = [
        row
        for row in rows(
            world, "SELECT id FROM outreach.messages WHERE approved_by = 'auto' ORDER BY id"
        )
    ]
    auto_ids = [row.id for row in autos]
    sampled = sampled_ids(world)
    assert len(sampled) == review.SAMPLE_SIZE
    # Before: the level is up; the mail waits for its slot.
    assert autonomous_levels(world) == [SEND_ACTION]
    # The slot of each arrives: from now the sender would take them.
    world.sql(
        "UPDATE outreach.messages SET scheduled_for = :due WHERE approved_by = 'auto'",
        due=NOW - timedelta(minutes=1),
    )

    touched = trigger(world, cause, sampled)

    assert live(world).level == "with_approval"
    assert live(world).clean_approvals == 0
    with world.factory() as fresh:
        stored = {m.id: m for m in fresh.scalars(select(Message).where(Message.id.in_(auto_ids)))}
    for message_id, message in stored.items():
        if message_id in touched:
            # the one the owner edited or discarded, or the ones a failed send left uncertain
            continue
        assert message.status == "in_review", (cause, message_id, message.status)
        assert message.approved_by is None
        assert message.scheduled_for is None
    assert not any(
        m.approved_by == "auto" and m.status in ("approved", "scheduled") for m in stored.values()
    )
    # The next send tick takes nothing the system approved on its own.
    outbox_before = len(world.emls())
    after = ScriptedSender(Uncertain("timeout"))
    world.tick(sender_factory=scripted(after))
    assert (after.sent, len(world.emls())) == (0, outbox_before)
    assert autonomous_levels(world) == []
    [demotion] = autonomy_audit(world, "autonomy.demoted", SEND_ACTION)
    assert demotion.details["cause"] == CAUSES[cause]


def test_the_sender_does_take_auto_mail_when_nothing_demoted(world) -> None:
    """The control of the test above: with the level up, a due `auto` message does go out."""
    go_autonomous(world.db)
    message = world.message(approved_by="auto")

    counts = world.tick()

    assert counts["sent"] == 1
    assert world.stored(message).status == "sent"
