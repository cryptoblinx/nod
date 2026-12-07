"""Review and approval of drafts (5 at approval, 14).

A draft reaches `in_review` through the daily `run_revision` job. In `with_approval` only the
owner approves, with the hash of the exact text he saw; asking twice is one approval.
In `autonomous` the job approves clean drafts as `auto`, but only after the validator, the
suppression list and the region check pass again on the stored text. Editing,
redoing or discarding a message the owner did not approve himself demotes the level.

An answer to a reply (`kind = reply`) is reviewed the same way but counts on its own action,
`reply_email`, with its own 50 and its own demotion; its text is hashed with the signature
block instead of the footer.

Every function works inside the caller's transaction and locks the message row; callers commit.
That includes `approve`, which discards a refused message and then raises `ApprovalRefused`: the
caller must commit the discard. Logs and audit carry ids, counts and reason codes, never the text.
"""

import logging
import random
from datetime import datetime
from typing import Literal, cast
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod.constants import COLD, REPLY
from nod.db.models import Campaign, Contact, Footer, Mailbox, Message
from nod.domain import audit, autonomy, lessons
from nod.domain.autonomy import DemotionCause
from nod.domain.drafting.compose_candidates import review_date
from nod.domain.drafting.validator import validate_email
from nod.domain.legal.footer import FooterError, footer_for_contact
from nod.domain.legal.region import check_recipient
from nod.domain.legal.suppression import find_suppression
from nod.domain.messages.assistant import NO_SIGNING, ReplySigning
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.signature import UNSET_NAME, signature_block
from nod.domain.review_queue import DaySummary, ReviewItem, ReviewQueue, day_bounds
from nod.domain.review_queue import review_item as review_item
from nod.domain.review_queue import review_queue as review_queue
from nod.domain.scheduling import schedule

__all__ = [
    "SAMPLE_SIZE",
    "ApprovalRefused",
    "DaySummary",
    "HashMismatch",
    "MessageNotFound",
    "NotReviewable",
    "ReviewItem",
    "ReviewQueue",
    "approve",
    "approve_auto",
    "auto_approve_isolated",
    "discard",
    "edit",
    "redo",
    "review_item",
    "review_queue",
    "run_revision",
    "unapprove",
]

log = logging.getLogger("nod.review")

SAMPLE_SIZE = 5
OWNER = "owner"
AUTO = "auto"
APPROVED_STATES = ("approved", "scheduled")
# A message can still be changed until the sender takes it.
CHANGEABLE_STATES = ("draft", "in_review", *APPROVED_STATES)
SUPPRESSED = "suppressed"
# The cause the owner's touch has when the message is an answer to a reply, not a cold email.
REPLY_CAUSES = {
    DemotionCause.OWNER_CORRECTED_AUTO: DemotionCause.OWNER_CORRECTED_AUTO_REPLY,
    DemotionCause.OWNER_DISCARDED_AUTO: DemotionCause.OWNER_DISCARDED_AUTO_REPLY,
}


class HashMismatch(Exception):
    """The text changed after the owner saw it."""


class MessageNotFound(LookupError):
    pass


class NotReviewable(Exception):
    """The message is not in a state or on a day where this action applies."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ApprovalRefused(Exception):
    """Suppression or region stops the send; the message was discarded with `.reason`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _lock(db: Session, message_id: int) -> Message:
    message = db.scalars(
        select(Message)
        .where(Message.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if message is None:
        raise MessageNotFound(f"message {message_id} does not exist")
    return message


def clear_approval(message: Message) -> None:
    message.approved_by = None
    message.approved_at = None
    message.approved_hash = None
    message.scheduled_for = None
    message.message_id_smtp = None


def _stamp_approval(db: Session, message: Message, *, by: str, now: datetime) -> None:
    mailbox = db.get(Mailbox, message.mailbox_id)
    message.approved_by = by
    message.approved_at = now
    message.approved_hash = message.content_hash
    message.message_id_smtp = f"<{uuid4().hex}@{mailbox.domain}>"
    message.status = "approved"


def _audit(db: Session, action: str, message: Message, actor: str, **extra: object) -> None:
    audit.record(
        db,
        actor=actor,
        action=action,
        entity="message",
        entity_id=message.id,
        details={"message_id": message.id, "step_number": message.step_number, **extra},
    )


def _refusal(db: Session, contact: Contact) -> str | None:
    """Why this recipient can no longer be written to: suppression first, then region."""
    if contact.email is None or find_suppression(db, contact.email) is not None:
        return SUPPRESSED
    verdict = check_recipient(
        country=contact.country, email=contact.email, legal_basis=contact.legal_basis
    )
    return None if verdict.ok else verdict.reason


def _problems(
    db: Session, message: Message, contact: Contact, subject: str, body: str
) -> list[str]:
    campaign = db.get(Campaign, message.campaign_id)
    return validate_email(
        subject,
        body,
        step_number=message.step_number,
        allowed_amounts=frozenset(),
        diagnostic_script_ready=campaign.diagnostic_script_ready,
        language=cast(Literal["en", "es"], campaign.language),
        reply=message.kind == REPLY,
        signature=campaign.signature or "",
    )


def approve(db: Session, message_id: int, *, shown_hash: str, actor: str, now: datetime) -> Message:
    """The owner approves the text whose hash he saw; the message is scheduled, never sent here."""
    message = _lock(db, message_id)
    if message.status in APPROVED_STATES and message.approved_hash == shown_hash:
        return message  # a double click: already approved, nothing counts twice
    if message.status != "in_review":
        raise NotReviewable("wrong_state")
    if message.expires_on is None or message.expires_on > review_date(now):
        raise NotReviewable("not_due")
    if shown_hash != message.content_hash:
        raise HashMismatch(f"message {message.id} changed after it was shown")
    contact = db.get(Contact, message.contact_id)
    reason = _refusal(db, contact)
    if reason is not None:
        message.status = "discarded"
        message.reason = reason
        _audit(db, "message.refused", message, actor, reason=reason)
        db.flush()
        log.info("approval refused message_id=%d reason=%s", message.id, reason)
        raise ApprovalRefused(reason)
    _stamp_approval(db, message, by=OWNER, now=now)
    autonomy.record_owner_approval(
        db,
        action=autonomy.action_for_kind(message.kind),
        corrected=message.corrected,
        actor=actor,
        now=now,
    )
    schedule(db, message, now)
    _audit(db, "message.approved", message, actor, corrected=message.corrected)
    log.info("approved message_id=%d", message.id)
    return message


def approve_auto(db: Session, message: Message, now: datetime) -> bool:
    """Approve a clean draft without the owner, only in `autonomous`; False means review instead.

    The stored text goes through the validator again, with the suppression list and the region
    check: a draft stored clean under older rules, or to an address suppressed since, never goes
    out unreviewed. The caller gives a row it holds locked.
    """
    if (
        autonomy.current(db, autonomy.action_for_kind(message.kind)).level
        != autonomy.LEVEL_AUTONOMOUS
    ):
        return False
    contact = db.get(Contact, message.contact_id)
    problems = _problems(db, message, contact, message.subject, message.body)
    if problems or _refusal(db, contact) is not None:
        message.status = "in_review"
        message.problems = problems
        db.flush()
        return False
    _stamp_approval(db, message, by=AUTO, now=now)
    try:
        schedule(db, message, now)
    except ValueError:
        # No free slot in the coming days: the owner decides what to do with it.
        clear_approval(message)
        message.status = "in_review"
        db.flush()
        return False
    _audit(db, "message.auto_approved", message, AUTO)
    return True


def _demote_for_correction(
    db: Session, message: Message, cause: DemotionCause, *, actor: str, now: datetime
) -> None:
    """The owner touched what the system approved alone: its action goes back to
    `with_approval`."""
    if message.kind == REPLY:
        # .get: a cause with no answer-side twin keeps its own name instead of raising
        cause = REPLY_CAUSES.get(cause, cause)
    autonomy.demote(db, autonomy.action_for_kind(message.kind), cause, actor=actor, now=now)


def _correct(
    db: Session, message: Message, *, cause: DemotionCause, actor: str, now: datetime
) -> None:
    """The owner touched a message: an `auto` one demotes the level, any other restarts the
    streak."""
    if message.approved_by == AUTO:
        _demote_for_correction(db, message, cause, actor=actor, now=now)
    else:
        autonomy.record_correction(
            db, action=autonomy.action_for_kind(message.kind), actor=actor, now=now
        )


def _trailer(
    db: Session,
    message: Message,
    contact: Contact,
    *,
    unsubscribe_base_url: str,
    signing: ReplySigning,
) -> str:
    """What goes under the body: the cold footer, or the signature block of an answer."""
    if message.kind != REPLY:
        footer = db.scalars(select(Footer).where(Footer.version == message.footer_version)).one()
        try:
            return footer_for_contact(
                footer, token=contact.unsubscribe_token, base_url=unsubscribe_base_url
            )
        except FooterError as exc:  # e.g. a version saved with a placeholder address
            raise NotReviewable("footer") from exc
    block = signature_block(db, message, signing)
    if block.missing:
        # Either name missing: the block would carry a placeholder, so it is never hashed or sent.
        raise NotReviewable("no_assistant_name" if UNSET_NAME in block.text else "no_owner_name")
    return block.text


def edit(
    db: Session,
    message_id: int,
    *,
    subject: str,
    body: str,
    actor: str,
    now: datetime,
    unsubscribe_base_url: str,
    signing: ReplySigning = NO_SIGNING,
) -> Message:
    """The owner rewrites the text; the old approval is void and he must approve the new hash."""
    message = _lock(db, message_id)
    if message.status not in CHANGEABLE_STATES:
        raise NotReviewable("wrong_state")
    if subject == message.subject and body == message.body:
        return message
    contact = db.get(Contact, message.contact_id)
    footer_text = _trailer(
        db,
        message,
        contact,
        unsubscribe_base_url=unsubscribe_base_url,
        signing=signing,
    )
    if message.approved_by == AUTO:
        # First: the demotion returns every auto message, this one included, to review.
        _demote_for_correction(
            db, message, DemotionCause.OWNER_CORRECTED_AUTO, actor=actor, now=now
        )
    clear_approval(message)
    message.subject = subject
    message.body = body
    # Problems inform the owner; they do not stop him from approving his own words.
    message.problems = _problems(db, message, contact, subject, body)
    message.corrected = True
    message.content_hash = content_hash(
        subject, body, footer_text, db.get(Mailbox, message.mailbox_id).display_name
    )
    message.status = "in_review"
    _audit(db, "message.edited", message, actor)
    db.flush()
    return message


def redo(db: Session, message_id: int, *, note: str, actor: str, now: datetime) -> Message:
    """Send the draft back to the drafter with the owner's note."""
    message = _lock(db, message_id)
    if message.status not in CHANGEABLE_STATES:
        raise NotReviewable("wrong_state")
    _correct(db, message, cause=DemotionCause.OWNER_CORRECTED_AUTO, actor=actor, now=now)
    clear_approval(message)
    message.status = "draft"
    message.redo_note = note
    lessons.lesson_for_message(db, message, source="redo", body=note, actor=actor)
    _audit(db, "message.redone", message, actor)
    db.flush()
    return message


def discard(
    db: Session, message_id: int, *, actor: str, now: datetime, note: str | None = None
) -> Message:
    """The owner throws the message away; a note, if he gives one, becomes a lesson of the
    playbook."""
    message = _lock(db, message_id)
    if message.status not in CHANGEABLE_STATES:
        raise NotReviewable("wrong_state")
    _correct(db, message, cause=DemotionCause.OWNER_DISCARDED_AUTO, actor=actor, now=now)
    clear_approval(message)
    message.status = "discarded"
    message.reason = OWNER
    if note:
        lessons.lesson_for_message(db, message, source="reject", body=note, actor=actor)
    _audit(db, "message.discarded", message, actor)
    db.flush()
    return message


def unapprove(db: Session, message_id: int, *, actor: str) -> Message:
    """The owner takes back his own approval before the sender takes the message: it waits in review
    again, its slot is free and the approval stops counting toward `autonomous`.

    Only the owner's approvals: an `auto` one is corrected or discarded, which demotes the level.
    """
    message = _lock(db, message_id)
    if message.status not in APPROVED_STATES or message.approved_by != OWNER:
        raise NotReviewable("wrong_state")
    autonomy.undo_owner_approval(db, action=autonomy.action_for_kind(message.kind))
    clear_approval(message)
    message.status = "in_review"
    _audit(db, "message.unapproved", message, actor)
    db.flush()
    log.info("unapproved message_id=%d", message.id)
    return message


def _due_drafts(db: Session, now: datetime) -> list[Message]:
    return list(
        db.scalars(
            select(Message)
            .where(
                Message.kind == COLD,
                Message.status == "draft",
                func.jsonb_array_length(Message.problems) == 0,
                Message.redo_note.is_(None),
                Message.expires_on <= review_date(now),
            )
            .order_by(Message.expires_on, Message.id)
            .with_for_update()
        )
    )


def auto_approve_isolated(db: Session, message: Message, now: datetime) -> bool:
    """One draft's failure must not stop the others: its savepoint is undone and it stays put."""
    message_id = message.id
    try:
        with db.begin_nested():
            return approve_auto(db, message, now)
    except Exception as exc:
        # Only the type is logged: the traceback goes to the scrubbed log file.
        log.exception("auto approval failed message_id=%d error=%s", message_id, type(exc).__name__)
        return False


def _mark_sample(db: Session, now: datetime) -> int:
    """Flag up to SAMPLE_SIZE of today's auto-approved cold mail for the owner to look at.

    Only cold mail is sampled; an answer to a reply is never flagged (its action has its own level).
    """
    start, end = day_bounds(now)
    todays = list(
        db.scalars(
            select(Message)
            .where(
                Message.kind == COLD,
                Message.approved_by == AUTO,
                Message.approved_at >= start,
                Message.approved_at < end,
            )
            .order_by(Message.id)
        )
    )
    free = [message for message in todays if not message.sample]
    missing = max(0, SAMPLE_SIZE - (len(todays) - len(free)))
    # A seeded, repeatable pick of what to look at: not a secret, so the plain generator is right.
    picker = random.Random(review_date(now).isoformat())  # noqa: S311
    chosen = picker.sample(free, min(missing, len(free)))
    for message in chosen:
        message.sample = True
    db.flush()
    return len(chosen)


def run_revision(db: Session, now: datetime) -> dict[str, int]:
    """Move the due, clean drafts to review, or approve them as `auto` in `autonomous`."""
    autonomous = autonomy.current(db, autonomy.SEND_ACTION).level == autonomy.LEVEL_AUTONOMOUS
    to_review = auto_approved = 0
    for message in _due_drafts(db, now):
        if autonomous:
            if auto_approve_isolated(db, message, now):
                auto_approved += 1
            elif message.status == "in_review":
                to_review += 1
        else:
            message.status = "in_review"
            to_review += 1
    db.flush()
    sampled = _mark_sample(db, now) if autonomous else 0
    log.info("revision to_review=%d auto_approved=%d sampled=%d", to_review, auto_approved, sampled)
    return {"to_review": to_review, "auto_approved": auto_approved, "sampled": sampled}
