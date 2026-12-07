"""The drafting job: first emails, follow-ups that fall due, and redos, each within its daily cap.

One run has three phases so no transaction is open while the drafter works (a model call takes
seconds and costs money):

1. one short read-only transaction decides what to draft (`plan_work`), caps included;
2. per item, the message id is reserved and committed, then the drafter is called;
3. per item, one transaction validates the text and stores the message as `draft`, or as
   `discarded` with `reason = 'validator'` and the reasons in `problems`.

The reserved id is the model call's `task_id`, so a draft that fails after the call still left its
cost row under an id that belongs to nobody else. Caps count the messages created on the
date of `now` in the operator's time zone, in any state. Logs carry counts and ids, never a
subject, a body or
anything about the lead.
"""

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Literal, cast

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nod.adapters.llm.base import LLMError
from nod.constants import COLD
from nod.db.models import Campaign, Contact, Message
from nod.domain.drafting.compose_candidates import (
    COUNT_KEYS,
    FIRST_EMAIL_DAILY_CAP,
    FOLLOW_UP_DAILY_CAP,
    INVALID,
    MAX_DRAFT_ATTEMPTS,
    STOPPED,
    SUPPRESSED,
    VALIDATOR_REASON,
    Work,
    day_bounds,
    first_email_cap,
    plan_work,
    review_date,
)
from nod.domain.drafting.drafter import Draft, Drafter, DraftFormatError
from nod.domain.drafting.validator import (
    close_of,
    validate_email,
)
from nod.domain.legal.suppression import find_suppression
from nod.domain.messages.hashing import content_hash

__all__ = [
    "FIRST_EMAIL_DAILY_CAP",
    "FOLLOW_UP_DAILY_CAP",
    "MAX_DRAFT_ATTEMPTS",
    "draft_due",
    "first_email_cap",
    "reserve_message_id",
    "review_date",
]

log = logging.getLogger("nod.compose")

DRAFT_ERRORS = (DraftFormatError, LLMError)
SessionFactory = Callable[[], Session]


def reserve_message_id(db: Session) -> int:
    """The id the message will have. Commit before drafting: the id is burned if the draft fails."""
    return db.execute(text("SELECT nextval('outreach.messages_id_seq')")).scalar_one()


def closes_used_today(db: Session, now: datetime, *, exclude_contact_id: int) -> set[str]:
    """The closes of today's live cold drafts of other contacts (a redo may keep its own close).

    Each body is read without its own campaign's signature, so a signature is never a close.
    """
    start, end = day_bounds(now)
    rows = db.execute(
        select(Message.body, Campaign.signature)
        .join(Campaign, Campaign.id == Message.campaign_id)
        .where(
            Message.kind == COLD,
            Message.status != "discarded",
            Message.created_at >= start,
            Message.created_at < end,
            Message.contact_id != exclude_contact_id,
        )
    )
    closes = (close_of(body, signature or "") for body, signature in rows)
    return {close for close in closes if close is not None}


def _changed_since_planning(db: Session, work: Work, message_id: int) -> str | None:
    """The count key when the contact was stopped or suppressed while the drafter worked."""
    contact = db.get(Contact, work.contact_id)
    if contact is None or contact.sequence_stopped_at is not None:
        log.info("draft not stored message_id=%d reason=sequence_stopped", message_id)
        return STOPPED
    if contact.email is None or find_suppression(db, contact.email) is not None:
        log.info("draft not stored message_id=%d reason=suppressed", message_id)
        return SUPPRESSED
    return None


def _store(
    session_factory: SessionFactory, work: Work, message_id: int, draft: Draft, now: datetime
) -> str | None:
    """Validate and store the draft; the count key it belongs to, or None when nothing changed."""
    request = work.request
    subject = work.reply.subject if work.reply else draft.subject
    with session_factory() as db:
        skipped = _changed_since_planning(db, work, message_id)
        if skipped is not None:
            return skipped
        problems = validate_email(
            subject,
            draft.body,
            step_number=request.step_number,
            allowed_amounts=frozenset(),
            diagnostic_script_ready=work.diagnostic_script_ready,
            language=cast(Literal["en", "es"], request.language),
            closes_used=closes_used_today(db, now, exclude_contact_id=work.contact_id),
            previous=[body for _, body in request.previous],
            signature=request.signature,
        )
        status, reason = ("discarded", VALIDATOR_REASON) if problems else ("draft", None)
        content = {
            "subject": subject,
            "body": draft.body,
            "content_hash": content_hash(subject, draft.body, work.footer_text, work.display_name),
            "status": status,
            "reason": reason,
            "problems": problems,
            "expires_on": review_date(now),
        }
        if work.redo_id is None:
            db.add(
                Message(
                    id=message_id,
                    contact_id=work.contact_id,
                    campaign_id=work.campaign_id,
                    step_id=work.step_id,
                    step_number=request.step_number,
                    mailbox_id=work.mailbox_id,
                    footer_version=work.footer_version,
                    in_reply_to=work.reply.in_reply_to if work.reply else None,
                    thread_id=work.reply.thread_id if work.reply else None,
                    draft_attempts=work.prior_discards + 1,
                    created_at=now,
                    **content,
                )
            )
        else:
            row = db.get(Message, work.redo_id, with_for_update=True)
            if row is None or row.status != "draft" or row.redo_note != request.redo_note:
                log.info("redo dropped message_id=%d: the draft changed meanwhile", work.redo_id)
                return None
            for name, value in content.items():
                setattr(row, name, value)
            row.footer_version = work.footer_version
            row.draft_attempts += 1
            row.redo_note = None
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            log.warning("draft not stored message_id=%d: a live message exists", message_id)
            return INVALID
    return INVALID if problems else work.outcome


def _draft_one(
    session_factory: SessionFactory, drafter: Drafter, work: Work, now: datetime
) -> str | None:
    """Draft and store one item; whatever goes wrong inside it stays inside it."""
    message_id = work.redo_id
    try:
        if message_id is None:
            with session_factory() as db:
                message_id = reserve_message_id(db)
                db.commit()
        try:
            draft = drafter.draft(replace(work.request, message_id=message_id))
        except DRAFT_ERRORS as exc:
            # Only the type: the message may carry the model's text or the provider's reply.
            log.warning(
                "draft failed message_id=%d step_number=%d error=%s",
                message_id,
                work.request.step_number,
                type(exc).__name__,
            )
            return INVALID
        return _store(session_factory, work, message_id, draft, now)
    except Exception as exc:
        # The log line has the id and the type; the traceback goes to the scrubbed log file.
        log.exception(
            "drafting item failed message_id=%s step_number=%d error=%s",
            message_id,
            work.request.step_number,
            type(exc).__name__,
        )
        return INVALID


def draft_due(
    session_factory: SessionFactory,
    drafter: Drafter,
    now: datetime,
    *,
    unsubscribe_base_url: str,
) -> dict[str, int]:
    """Draft what is due now. An item whose draft fails is counted and the rest go on."""
    with session_factory() as db:
        plan = plan_work(db, now, unsubscribe_base_url)
    counts = plan.counts
    for work in plan.works:
        outcome = _draft_one(session_factory, drafter, work, now)
        if outcome is not None:
            counts[outcome] += 1
    log.info("drafting " + " ".join(f"{key}={counts[key]}" for key in COUNT_KEYS))
    return counts
