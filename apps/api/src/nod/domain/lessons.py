"""The owner's standing notes (lessons): what his redo and reject notes teach the next drafts.

A lesson is one short instruction per playbook and kind of mail (`cold`, `reply`). The
drafters read the newest active ones before writing. A reject note is often about one
lead ("already a client"), so it is born inactive and teaches only once the owner switches it on in
the Lessons page; redo and manual notes are born active. A manual lesson must name a
playbook some campaign carries. The text is the owner's own words: it goes to the
prompt and nowhere else. Audit rows and log lines carry ids and codes, never the text.
Every function works inside the caller's transaction; callers commit.
"""

import logging

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nod.db.models import Campaign, Message
from nod.db.models.lessons import (
    LESSON_KINDS,
    LESSON_SOURCES,
    Lesson,
)
from nod.db.models.lessons import (
    MAX_LESSON_CHARS as MAX_LESSON_CHARS,
)
from nod.domain import audit

__all__ = [
    "LESSONS_IN_PROMPT",
    "MAX_LESSON_CHARS",
    "UnknownPlaybookError",
    "active_texts",
    "add_manual",
    "clean_text",
    "delete_lesson",
    "lesson_for_message",
    "list_lessons",
    "record_lesson",
    "set_active",
]

log = logging.getLogger("nod.lessons")

LESSONS_IN_PROMPT = 10
MANUAL = "manual"
REJECT = "reject"
UNKNOWN_PLAYBOOK = "Unknown playbook."


class UnknownPlaybookError(ValueError):
    """A manual lesson for a playbook no campaign carries: it would never reach a prompt."""

    def __init__(self) -> None:
        super().__init__(UNKNOWN_PLAYBOOK)


def _now():
    """The wall clock of the database, which moves inside a transaction (unlike `now()`)."""
    return func.clock_timestamp()


def clean_text(raw: str) -> str:
    """Whitespace runs become one space, the ends are trimmed, and the text is cut at the cap."""
    return " ".join(raw.split())[:MAX_LESSON_CHARS].strip()


def _audit(db: Session, action: str, lesson: Lesson, actor: str) -> None:
    audit.record(
        db,
        actor=actor,
        action=action,
        entity="lesson",
        entity_id=lesson.id,
        details={
            "lesson_id": lesson.id,
            "playbook": lesson.playbook,
            "kind": lesson.kind,
            "source": lesson.source,
            "message_id": lesson.message_id,
        },
    )


def _existing(db: Session, playbook: str, kind: str, body: str) -> Lesson | None:
    return db.scalars(
        select(Lesson).where(Lesson.playbook == playbook, Lesson.kind == kind, Lesson.body == body)
    ).one_or_none()


def _repeated(db: Session, lesson: Lesson, source: str, actor: str) -> Lesson:
    """The owner wrote the same note again: it becomes the newest, and on again unless it is a
    reject.

    `created_at` moves to now so a note he just repeated is among the `LESSONS_IN_PROMPT` newest.
    """
    switch_on = not lesson.active and source != REJECT
    lesson.created_at = _now()
    if switch_on:
        lesson.active = True
    db.flush()
    if switch_on:
        _audit(db, "lesson.reactivated", lesson, actor)
    return lesson


def record_lesson(
    db: Session,
    *,
    playbook: str,
    kind: str,
    source: str,
    body: str,
    message_id: int | None,
    actor: str,
) -> Lesson | None:
    """Keep the owner's note as a lesson; the same text again is the same lesson, made the
    newest."""
    if kind not in LESSON_KINDS or source not in LESSON_SOURCES:
        raise ValueError("unknown lesson kind or source")
    cleaned = clean_text(body)
    if not cleaned:
        return None
    found = _existing(db, playbook, kind, cleaned)
    if found is not None:
        return _repeated(db, found, source, actor)
    lesson = Lesson(
        playbook=playbook,
        kind=kind,
        source=source,
        body=cleaned,
        message_id=message_id,
        active=source != REJECT,
        created_at=_now(),
        created_by=actor,
    )
    try:
        with db.begin_nested():  # a concurrent twin loses on the unique key, not the caller
            db.add(lesson)
            db.flush()
    except IntegrityError:
        found = _existing(db, playbook, kind, cleaned)
        if found is None:
            raise
        return _repeated(db, found, source, actor)
    _audit(db, "lesson.recorded", lesson, actor)
    log.info("lesson recorded lesson_id=%d source=%s", lesson.id, source)
    return lesson


def lesson_for_message(
    db: Session, message: Message, *, source: str, body: str, actor: str
) -> Lesson | None:
    """The lesson of a message's note: its campaign's playbook and the message's own kind."""
    campaign = db.get(Campaign, message.campaign_id)
    return record_lesson(
        db,
        playbook=campaign.playbook,
        kind=message.kind,
        source=source,
        body=body,
        message_id=message.id,
        actor=actor,
    )


def active_texts(db: Session, playbook: str, kind: str) -> tuple[str, ...]:
    """The newest active lessons of a playbook and kind, oldest first, for the prompt."""
    newest = db.scalars(
        select(Lesson.body)
        .where(Lesson.playbook == playbook, Lesson.kind == kind, Lesson.active.is_(True))
        .order_by(Lesson.created_at.desc(), Lesson.id.desc())
        .limit(LESSONS_IN_PROMPT)
    ).all()
    return tuple(reversed(newest))


def list_lessons(db: Session, playbook: str | None = None) -> list[Lesson]:
    query = select(Lesson).order_by(Lesson.playbook, Lesson.kind, Lesson.created_at, Lesson.id)
    if playbook is not None:
        query = query.where(Lesson.playbook == playbook)
    return list(db.scalars(query))


def _get(db: Session, lesson_id: int) -> Lesson:
    lesson = db.get(Lesson, lesson_id)
    if lesson is None:
        raise LookupError(f"lesson {lesson_id} does not exist")
    return lesson


def set_active(db: Session, lesson_id: int, *, active: bool, actor: str) -> Lesson:
    lesson = _get(db, lesson_id)
    if lesson.active != active:
        lesson.active = active
        if active:
            lesson.created_at = _now()  # switched back on: among the newest, like a repeated note
        db.flush()
        _audit(db, "lesson.activated" if active else "lesson.deactivated", lesson, actor)
    return lesson


def delete_lesson(db: Session, lesson_id: int, *, actor: str) -> None:
    lesson = _get(db, lesson_id)
    _audit(db, "lesson.deleted", lesson, actor)
    db.delete(lesson)
    db.flush()


def add_manual(db: Session, *, playbook: str, kind: str, body: str, actor: str) -> Lesson:
    if kind not in LESSON_KINDS:
        raise ValueError("unknown lesson kind")
    known = db.scalar(select(Campaign.id).where(Campaign.playbook == playbook).limit(1))
    if known is None:
        raise UnknownPlaybookError
    lesson = record_lesson(
        db, playbook=playbook, kind=kind, source=MANUAL, body=body, message_id=None, actor=actor
    )
    if lesson is None:
        raise ValueError("a lesson needs some text")
    return lesson
