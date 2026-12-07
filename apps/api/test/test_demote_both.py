"""The automatic demotion causes drop both send actions at once."""

import pytest
from fixtures.reply_world import answer_for, promote_replies, scene, with_assistant
from fixtures.send_world import NOW, ScriptedSender, World, go_autonomous, scripted
from sqlalchemy import select

from nod.adapters.sender import Uncertain
from nod.db.models import AuditEvent
from nod.domain import autonomy
from nod.domain.autonomy import REPLY_ACTION, SEND_ACTION, DemotionCause
from nod.domain.inbox import record_complaint

AUTOMATIC = [
    DemotionCause.BOUNCES_OVER_3,
    DemotionCause.SPAM_COMPLAINT,
    DemotionCause.OPT_OUT_OF_SUPPRESSED,
    DemotionCause.REPEATED_SEND_ERRORS,
    DemotionCause.REPAIR,
]


@pytest.fixture
def both_autonomous(world: World) -> World:
    with_assistant(world)
    go_autonomous(world.db)
    promote_replies(world)
    return world


def levels(world: World) -> tuple[str, str]:
    with world.factory() as db:
        return (
            autonomy.current(db, SEND_ACTION).level,
            autonomy.current(db, REPLY_ACTION).level,
        )


def demotions(world: World) -> list[tuple[str, str]]:
    with world.factory() as db:
        rows = db.scalars(
            select(AuditEvent.details).where(AuditEvent.action == "autonomy.demoted")
        ).all()
    return [(row["action"], row["cause"]) for row in rows]


@pytest.mark.parametrize("cause", AUTOMATIC)
def test_each_automatic_cause_demotes_both_actions_with_an_audit_row_each(
    both_autonomous: World, cause: DemotionCause
) -> None:
    assert levels(both_autonomous) == ("autonomous", "autonomous")

    rows = autonomy.demote_both(both_autonomous.db, cause, actor="system", now=NOW)
    both_autonomous.db.commit()

    assert [row.action for row in rows] == [SEND_ACTION, REPLY_ACTION]
    assert levels(both_autonomous) == ("with_approval", "with_approval")
    assert demotions(both_autonomous) == [(SEND_ACTION, cause.value), (REPLY_ACTION, cause.value)]
    with both_autonomous.factory() as db:
        for action in (SEND_ACTION, REPLY_ACTION):
            row = autonomy.current(db, action)
            assert (row.change_reason, row.clean_approvals) == (cause.value, 0)


def test_demoting_both_twice_changes_no_level(world: World) -> None:
    autonomy.demote_both(world.db, DemotionCause.REPAIR, actor="system", now=NOW)
    autonomy.demote_both(world.db, DemotionCause.REPAIR, actor="system", now=NOW)
    world.db.commit()

    assert levels(world) == ("with_approval", "with_approval")
    with world.factory() as db:
        for action in (SEND_ACTION, REPLY_ACTION):
            assert len(autonomy.history(db, action)) == 1  # no new level row


def test_a_demotion_of_one_action_sweeps_only_the_auto_mail_of_its_kind(
    both_autonomous: World,
) -> None:
    cold = both_autonomous.message(approved_by="auto")
    answer = answer_for(both_autonomous, scene(both_autonomous), approved_by="auto")

    autonomy.demote(both_autonomous.db, REPLY_ACTION, DemotionCause.MANUAL, actor="owner", now=NOW)
    both_autonomous.db.commit()
    assert both_autonomous.stored(answer).status == "in_review"
    assert both_autonomous.stored(cold).status == "scheduled"

    answer = answer_for(both_autonomous, scene(both_autonomous), approved_by="auto")
    autonomy.demote(both_autonomous.db, SEND_ACTION, DemotionCause.MANUAL, actor="owner", now=NOW)
    both_autonomous.db.commit()
    assert both_autonomous.stored(cold).status == "in_review"
    assert both_autonomous.stored(answer).status == "scheduled"


def test_three_send_errors_drop_the_reply_action_too(both_autonomous: World) -> None:
    for _ in range(3):
        both_autonomous.message(approved_by="auto")

    both_autonomous.tick(sender_factory=scripted(ScriptedSender(Uncertain("timeout"))))

    assert levels(both_autonomous) == ("with_approval", "with_approval")
    assert {cause for _, cause in demotions(both_autonomous)} == {"send_errors"}


def test_a_spam_complaint_drops_the_reply_action_too(both_autonomous: World) -> None:
    message = both_autonomous.message()
    contact = both_autonomous.contact_of(message)

    with both_autonomous.factory() as db:
        record_complaint(db, contact_id=contact.id, actor="owner", now=NOW)
        db.commit()

    assert levels(both_autonomous) == ("with_approval", "with_approval")
    assert demotions(both_autonomous) == [
        (SEND_ACTION, "spam_complaint"),
        (REPLY_ACTION, "spam_complaint"),
    ]
