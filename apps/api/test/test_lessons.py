"""Lessons: the owner's redo and reject notes become standing notes of a playbook.

The rejection case runs on the send-path `world` (a rejection needs its message helpers), with the
compose and reply fixtures on top of it to build the next drafts.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from fixtures.compose_world import LONG_AGO, RecordingDrafter, add_ready_contact, run
from fixtures.phase_d import add_campaign
from fixtures.pipeline import make_campaign
from fixtures.reply_world import run_replies, scene, with_assistant
from fixtures.send_world import NOW
from sqlalchemy import select

from nod.db.models import AuditEvent, Lesson
from nod.domain import lessons, review
from nod.domain.drafting.prompts import draft_user_prompt
from nod.domain.drafting.prompts_reply import reply_user_prompt

NOTE = "no menciones el salario"
LONG_BEFORE = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)  # older than any clock the tests run on
PLAYBOOK = "playbook-uno"
OTHER_PLAYBOOK = "playbook-dos"


def record(db, body: str = NOTE, *, playbook: str = PLAYBOOK, kind: str = "cold", **kw):
    fields = dict(source="redo", message_id=None, actor="owner")
    fields.update(kw)
    return lessons.record_lesson(db, playbook=playbook, kind=kind, body=body, **fields)


def test_a_rejection_note_teaches_once_switched_on_and_its_playbook_only(
    world,
) -> None:
    db = world.db
    world.campaign.playbook = PLAYBOOK
    other = make_campaign(
        db, mailbox=world.mailbox, name="otra-campaign-test", playbook=OTHER_PLAYBOOK
    )
    world.footer.effective_from = LONG_AGO
    mine = add_ready_contact(db, world.campaign, 101)
    theirs = add_ready_contact(db, other, 102)
    rejected = world.message(status="in_review", approved_by=None)
    review.discard(db, rejected.id, actor="owner", now=NOW, note=NOTE)
    db.commit()
    [lesson] = db.scalars(select(Lesson)).all()
    assert (lesson.source, lesson.active) == ("reject", False)  # born inactive
    assert lessons.active_texts(db, PLAYBOOK, "cold") == ()
    lessons.set_active(db, lesson.id, active=True, actor="owner")  # the owner: it is general
    db.commit()
    drafter = RecordingDrafter()
    run(world.engine, drafter, NOW)

    by_campaign = {request.campaign_name: request for request in drafter.requests}
    assert mine.campaign_id == world.campaign.id and theirs.campaign_id == other.id
    assert by_campaign[world.campaign.name].lesson_notes == (NOTE,)
    assert by_campaign[other.name].lesson_notes == ()
    assert NOTE in draft_user_prompt(by_campaign[world.campaign.name])
    assert NOTE not in draft_user_prompt(by_campaign[other.name])
    # The note was about a cold email: the answers of the same playbook do not read it.
    with_assistant(world)
    scene(world)
    answers, _ = run_replies(world)
    [asked] = answers.requests
    assert asked.lesson_notes == ()
    assert NOTE not in reply_user_prompt(asked)


def test_the_same_note_twice_is_one_lesson_and_a_switched_off_one_comes_back(db) -> None:
    first = record(db)
    again = record(db, f"  {NOTE}\n")
    assert again.id == first.id
    first.active = False
    db.flush()

    still_off = record(db, source="reject")  # a reject note never switches a lesson on
    assert still_off.id == first.id and still_off.active is False
    back = record(db)

    assert back.id == first.id and back.active is True
    assert db.scalars(select(Lesson)).all() == [first]
    actions = db.scalars(select(AuditEvent.action).where(AuditEvent.entity == "lesson")).all()
    assert sorted(actions) == ["lesson.reactivated", "lesson.recorded"]
    # The same words for another playbook or kind of mail are another lesson.
    assert record(db, playbook=OTHER_PLAYBOOK).id != first.id
    assert record(db, kind="reply").id != first.id


def test_only_the_ten_newest_active_lessons_enter_oldest_first(db) -> None:
    rows = [record(db, f"note {number:02d}") for number in range(1, 14)]
    rows[12].active = False  # the newest of all is switched off
    for number, row in enumerate(rows):
        row.created_at = NOW + timedelta(minutes=number)
    record(db, "otra de otro playbook", playbook=OTHER_PLAYBOOK)
    record(db, "otra de las replies", kind="reply")
    db.flush()

    texts = lessons.active_texts(db, PLAYBOOK, "cold")

    assert texts == tuple(f"note {number:02d}" for number in range(3, 13))
    assert lessons.active_texts(db, "no-playbook", "cold") == ()


def test_a_lesson_is_cleaned_and_cut_at_300_and_blank_is_none(db) -> None:
    assert lessons.clean_text("  uno \n\t dos   tres ") == "uno dos tres"
    long = record(db, "a " * 400)
    assert long is not None and len(long.body) <= lessons.MAX_LESSON_CHARS == 300
    assert not long.body.endswith(" ")
    assert record(db, " \n\t ") is None
    assert record(db, "") is None
    assert db.scalars(select(Lesson)).all() == [long]
    with pytest.raises(ValueError):
        record(db, kind="unknown")


def test_the_lesson_text_never_reaches_the_audit_or_the_log(world, caplog) -> None:
    secret = "zqx-peacock-never-logged"
    message = world.message(status="in_review", approved_by=None)

    with caplog.at_level(logging.DEBUG):
        review.redo(world.db, message.id, note=f"{secret} one", actor="owner", now=NOW)
        other = world.message(status="in_review", approved_by=None)
        review.discard(world.db, other.id, actor="owner", now=NOW, note=f"{secret} two")
        lessons.add_manual(
            world.db,
            playbook=world.campaign.playbook,
            kind="cold",
            body=f"{secret} three",
            actor="owner",
        )
    world.db.commit()

    assert secret not in caplog.text
    details = world.db.scalars(select(AuditEvent.details)).all()
    assert secret not in "".join(str(item) for item in details)
    recorded = world.db.scalars(
        select(AuditEvent).where(AuditEvent.action == "lesson.recorded").order_by(AuditEvent.id)
    ).all()
    assert [set(event.details) for event in recorded] == [
        {"lesson_id", "playbook", "kind", "source", "message_id"}
    ] * 3
    assert [event.details["source"] for event in recorded] == ["redo", "reject", "manual"]


def test_the_lesson_of_a_message_is_its_campaigns_playbook_and_its_own_kind(world) -> None:
    message = world.message(status="in_review", approved_by=None)

    lesson = lessons.lesson_for_message(
        world.db, message, source="reject", body=NOTE, actor="owner"
    )

    assert (lesson.playbook, lesson.kind, lesson.message_id) == (
        world.campaign.playbook,
        "cold",
        message.id,
    )
    assert (
        lessons.lesson_for_message(world.db, message, source="reject", body="  ", actor="owner")
        is None
    )


def test_lessons_can_be_listed_switched_off_added_and_deleted(db) -> None:
    add_campaign(db, PLAYBOOK)
    mine = record(db, "primera")
    other = record(db, "segunda", playbook=OTHER_PLAYBOOK)

    assert lessons.list_lessons(db, PLAYBOOK) == [mine]
    assert lessons.list_lessons(db) == [other, mine]
    assert lessons.set_active(db, mine.id, active=False, actor="owner").active is False
    assert lessons.active_texts(db, PLAYBOOK, "cold") == ()
    added = lessons.add_manual(db, playbook=PLAYBOOK, kind="cold", body="tercera", actor="owner")
    assert (added.source, added.message_id) == ("manual", None)
    lessons.delete_lesson(db, added.id, actor="owner")
    assert lessons.list_lessons(db, PLAYBOOK) == [mine]
    with pytest.raises(LookupError):
        lessons.delete_lesson(db, added.id, actor="owner")
    with pytest.raises(LookupError):
        lessons.set_active(db, 999_999, active=True, actor="owner")
    with pytest.raises(ValueError):
        lessons.add_manual(db, playbook=PLAYBOOK, kind="cold", body="  ", actor="owner")
    with pytest.raises(ValueError):
        lessons.add_manual(db, playbook=PLAYBOOK, kind="unknown", body="something", actor="owner")


def test_a_reject_note_is_born_inactive_and_a_redo_or_manual_one_active(db) -> None:
    add_campaign(db, PLAYBOOK)

    rejected = record(db, "already a client", source="reject")
    redone = record(db, "shorter", source="redo")
    manual = lessons.add_manual(
        db, playbook=PLAYBOOK, kind="cold", body="first names", actor="owner"
    )

    assert (rejected.active, redone.active, manual.active) == (False, True, True)
    assert lessons.active_texts(db, PLAYBOOK, "cold") == ("shorter", "first names")


def test_a_manual_lesson_needs_a_playbook_some_campaign_carries(db) -> None:
    add_campaign(db, "playbooks/accounting_us.yaml")

    with pytest.raises(lessons.UnknownPlaybookError, match="Unknown playbook."):
        lessons.add_manual(
            db, playbook="accounting_us", kind="cold", body="something", actor="owner"
        )
    assert db.scalars(select(Lesson)).all() == []
    kept = lessons.add_manual(
        db, playbook="playbooks/accounting_us.yaml", kind="cold", body="something", actor="owner"
    )
    assert kept.active is True


def _eleven_aged_lessons(db) -> list[Lesson]:
    rows = [record(db, f"note {number:02d}") for number in range(1, 12)]
    for number, row in enumerate(rows):
        row.created_at = LONG_BEFORE + timedelta(minutes=number)
    db.flush()
    return rows


def test_a_repeated_note_becomes_the_newest_and_enters_the_prompt(db) -> None:
    _eleven_aged_lessons(db)
    assert lessons.active_texts(db, PLAYBOOK, "cold")[0] == "note 02"  # note 01 is out

    record(db, "note 01")  # the owner writes the oldest note again

    texts = lessons.active_texts(db, PLAYBOOK, "cold")
    assert texts == (*(f"note {number:02d}" for number in range(3, 12)), "note 01")
    assert "note 02" not in texts  # the previous tenth leaves


def test_a_lesson_switched_back_on_becomes_the_newest(db) -> None:
    rows = _eleven_aged_lessons(db)
    lessons.set_active(db, rows[0].id, active=False, actor="owner")
    assert "note 01" not in lessons.active_texts(db, PLAYBOOK, "cold")

    lessons.set_active(db, rows[0].id, active=True, actor="owner")

    texts = lessons.active_texts(db, PLAYBOOK, "cold")
    assert texts[-1] == "note 01"
    assert "note 02" not in texts
