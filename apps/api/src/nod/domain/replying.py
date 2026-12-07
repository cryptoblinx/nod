"""The agent that answers replies: who it answers, who it hands over.

`plan_replies` decides, in one short transaction, which interested replies get an answer drafted.
It also does the handing over: a reply that asks for a person (a call, a meeting, a price, a
contract, a complaint), one the classifier could not read, and the third reply of a thread are
reclassified `wants_human`, the agent leaves that contact's thread for good, and the owner is told
by the usual event. The caller commits.

`draft_replies` is the job. Like the cold drafting job it holds no transaction while the drafter
works (a model call takes seconds and costs money): the message id is reserved and committed
first, then the drafter is called, then one transaction validates and stores the answer. An answer
goes straight to `in_review`, with no 7:00 batch: the owner sees it in the review queue
with the thread. In `autonomous` it is approved on its own when the validator passed. The
presentation line and the signature are appended by code, never written by the model, and they
are inside the content hash.

Logs and audit carry ids and codes only, never the text of a reply or of an answer.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal, cast

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nod.adapters.llm.base import LLMError
from nod.constants import COLD, REPLY, SYSTEM_ACTOR
from nod.db.models import Campaign, Contact, Footer, Mailbox, Message, Reply
from nod.domain import audit, autonomy, lessons, review
from nod.domain.campaigns import ACTIVE
from nod.domain.contacts import stop_agent_thread
from nod.domain.drafting.compose import reserve_message_id
from nod.domain.drafting.compose_candidates import (
    MAX_DRAFT_ATTEMPTS,
    VALIDATOR_REASON,
    review_date,
)
from nod.domain.drafting.drafter import Draft, Drafter, DraftFormatError, DraftRequest
from nod.domain.drafting.prompts_reply import FROM_ASSISTANT, FROM_PROSPECT, FROM_US
from nod.domain.drafting.validator import validate_email
from nod.domain.leads import REPLYABLE, lead_context, lead_state
from nod.domain.legal.footer import current_footer
from nod.domain.legal.region import check_recipient
from nod.domain.legal.suppression import find_suppression
from nod.domain.messages.assistant import ReplySigning
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.reply_rules import (
    CONVERSATIONAL,
    HANDOFF_BY_TEXT,
    HANDOFF_BY_TURNS,
    HANDOFF_TRIGGERS,
    HANDOFF_WORDS,
    MAX_AGENT_TURNS,
    MAX_REPLIES_PER_DAY,
    asks_for_a_person,
    without_quotes,
)
from nod.domain.messages.signature import (
    PRESENTATION_LINE,
    UNSET_OWNER,
    SignatureParts,
    presentation_line,
    render_signature,
    signature_parts,
)
from nod.domain.replying_handoff import HANDOFF_DISCARD, discard_pending_answers

__all__ = [
    "HANDOFF_DISCARD",
    "HANDOFF_TRIGGERS",
    "HANDOFF_WORDS",
    "MAX_AGENT_TURNS",
    "MAX_REPLIES_PER_DAY",
    "PRESENTATION_LINE",
    "ReplyWork",
    "draft_replies",
    "plan_replies",
    "presentation_line",
]

log = logging.getLogger("nod.replying")

DRAFT_ERRORS = (DraftFormatError, LLMError)
SessionFactory = Callable[[], Session]

INTERESTED = "interested"
HANDOFF_CLASS = "wants_human"
THREAD_TEXT_LIMIT = 2000
THREAD_MAX_ENTRIES = 12
DISCARDED_BY_OWNER = "owner"
UNSENT_STATES = ("draft", "in_review", "approved", "scheduled", "sending", "uncertain")
RE_PREFIX = "Re: "

DRAFTED = "drafted"
REDONE = "redone"
AUTO_APPROVED = "auto_approved"
HANDOFF = "handoff"
INVALID = "invalid"
SUPPRESSED = "skipped_suppressed"
LEAD_STATE = "skipped_lead_state"
NO_FOOTER = "skipped_no_footer"
NO_NAME = "skipped_no_name"
NO_THREAD = "skipped_no_thread"
DECLINED = "skipped_declined"
STOPPED = "skipped_stopped"
PENDING = "skipped_pending"
FROZEN = "skipped_frozen"
DISABLED = "disabled"
COUNT_KEYS = (
    DRAFTED,
    REDONE,
    AUTO_APPROVED,
    HANDOFF,
    INVALID,
    SUPPRESSED,
    LEAD_STATE,
    NO_FOOTER,
    NO_NAME,
    NO_THREAD,
    DECLINED,
    STOPPED,
    PENDING,
    FROZEN,
    DISABLED,
)


@dataclass(frozen=True)
class ReplyWork:
    """One answer to ask for, with everything storing it needs, so phase 3 reads nothing else."""

    reply_id: int
    contact_id: int
    campaign_id: int
    mailbox_id: int
    footer_version: int
    signature: SignatureParts
    assistant_name: str  # the name configured for this mailbox
    display_name: str  # the sender name the hash covers
    subject: str
    in_reply_to: str  # the Message-ID of the reply being answered
    thread_id: str  # the Message-ID of the first cold email of the thread
    step_number: int  # the assistant's turn in the thread
    request: DraftRequest
    diagnostic_script_ready: bool
    prior_discards: int
    redo_id: int | None


@dataclass
class _Plan:
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(COUNT_KEYS, 0))
    works: list[ReplyWork] = field(default_factory=list)


def hand_off(db: Session, reply: Reply, contact: Contact, reason: str, now: datetime) -> None:
    """The agent leaves this contact's thread for good and the owner answers: the reply is his."""
    reply.classification = HANDOFF_CLASS
    stop_agent_thread(db, contact, now)
    discard_pending_answers(db, contact)
    audit.record(
        db,
        actor=SYSTEM_ACTOR,
        action="reply.handoff",
        entity="reply",
        entity_id=reply.id,
        details={
            "reply_id": reply.id,
            "message_id": reply.message_id,
            "contact_id": contact.id,
            "reason": reason,
        },
    )
    log.info("reply handed to owner reply_id=%d reason=%s", reply.id, reason)


def _subject_of(root: Message) -> str:
    base = root.subject
    while base[: len(RE_PREFIX)].lower() == RE_PREFIX.lower():
        base = base[len(RE_PREFIX) :].lstrip()
    return RE_PREFIX + base


def _thread_root(db: Session, contact_id: int) -> Message | None:
    """The first cold email that went out to the contact: where the thread starts."""
    return db.scalars(
        select(Message)
        .where(
            Message.contact_id == contact_id,
            Message.kind == COLD,
            Message.status == "sent",
            Message.message_id_smtp.is_not(None),
        )
        .order_by(Message.step_number, Message.id)
        .limit(1)
    ).first()


def _thread(db: Session, contact_id: int) -> tuple[tuple[str, str], ...]:
    """The conversation so far, oldest first, as (author, text); quotes cut from what they wrote."""
    entries: list[tuple[datetime, int, str, str]] = []
    sent = db.scalars(
        select(Message).where(Message.contact_id == contact_id, Message.status == "sent")
    )
    for message in sent:
        if message.kind == REPLY:
            entries.append((message.sent_at, message.id, FROM_ASSISTANT, message.body))
        else:
            text = f"Subject: {message.subject}\n\n{message.body}"
            entries.append((message.sent_at, message.id, FROM_US, text))
    replies = db.scalars(
        select(Reply).where(
            Reply.contact_id == contact_id, Reply.classification.in_(CONVERSATIONAL)
        )
    )
    entries.extend((r.received_at, r.id, FROM_PROSPECT, without_quotes(r.body)) for r in replies)
    entries.sort(key=lambda e: (e[0], e[2], e[1]))
    return tuple((author, text[:THREAD_TEXT_LIMIT]) for _, _, author, text in entries)[
        -THREAD_MAX_ENTRIES:
    ]


def _skip_reason(
    db: Session, contact: Contact, footer: Footer | None, state: str | None
) -> str | None:
    """The count key of why this contact cannot be written to now, or None."""
    if footer is None or not footer.postal_address.strip():
        return NO_FOOTER
    if contact.email is None or find_suppression(db, contact.email) is not None:
        return SUPPRESSED
    verdict = check_recipient(
        country=contact.country, email=contact.email, legal_basis=contact.legal_basis
    )
    if not verdict.ok:
        log.warning("reply not drafted contact_id=%d region=%s", contact.id, verdict.reason)
        return SUPPRESSED
    if state not in REPLYABLE:
        return LEAD_STATE
    return None


def _live_answers(db: Session, contact_id: int) -> list[Message]:
    return list(
        db.scalars(
            select(Message).where(
                Message.contact_id == contact_id,
                Message.kind == REPLY,
                Message.status != "discarded",
            )
        )
    )


def _discards_of(db: Session, in_reply_to: str) -> tuple[int, int]:
    """(discarded by the owner, discarded by the validator) for the answers to this reply."""
    rows = db.execute(
        select(Message.reason, func.count())
        .where(
            Message.kind == REPLY,
            Message.in_reply_to == in_reply_to,
            Message.status == "discarded",
        )
        .group_by(Message.reason)
    ).all()
    by_reason = dict(rows)
    return by_reason.get(DISCARDED_BY_OWNER, 0), by_reason.get(VALIDATOR_REASON, 0)


def _request(
    db: Session,
    contact: Contact,
    campaign: Campaign,
    step_number: int,
    redo: Message | None,
) -> DraftRequest | None:
    lead = lead_context(db, contact.lead_id)
    if lead is None:
        return None
    return DraftRequest(
        message_id=redo.id if redo else 0,  # filled in once the id is reserved
        step_number=step_number,
        campaign_name=campaign.name,
        language=campaign.language,
        signature=campaign.signature or "",
        target_title=campaign.target_title,
        instructions="",
        contact_name=contact.name,
        contact_job_title=contact.job_title,
        lead=lead,
        previous=(),
        redo_note=redo.redo_note if redo else None,
        kind=REPLY,
        thread=_thread(db, contact.id),
        lesson_notes=lessons.active_texts(db, campaign.playbook, REPLY),
        offer=campaign.offer or "",
    )


def _work(
    db: Session,
    *,
    signing: ReplySigning,
    reply: Reply,
    contact: Contact,
    campaign: Campaign,
    footer: Footer,
    root: Message,
    step_number: int,
    prior_discards: int,
    redo: Message | None = None,
) -> ReplyWork | str:
    request = _request(db, contact, campaign, step_number, redo)
    if request is None:
        return LEAD_STATE
    mailbox = db.get(Mailbox, campaign.mailbox_id)
    assistant_name = signing.name_for(mailbox.address)
    if assistant_name is None or signing.owner_name is None:
        return NO_NAME
    return ReplyWork(
        reply_id=reply.id,
        contact_id=contact.id,
        campaign_id=campaign.id,
        mailbox_id=campaign.mailbox_id,
        footer_version=footer.version,
        signature=signature_parts(campaign, footer),
        assistant_name=assistant_name,
        display_name=mailbox.display_name,
        subject=redo.subject if redo else _subject_of(root),
        in_reply_to=reply.message_id_smtp,
        thread_id=root.provider_id or root.message_id_smtp,
        step_number=step_number,
        request=request,
        diagnostic_script_ready=campaign.diagnostic_script_ready,
        prior_discards=prior_discards,
        redo_id=redo.id if redo else None,
    )


def _candidates(db: Session) -> dict[int, list[tuple[Reply, Contact, Campaign]]]:
    """The conversational replies, oldest first, of contacts the agent is still in and that have
    an interested reply nobody attended, by contact."""
    waiting = select(Reply.contact_id).where(
        Reply.classification == INTERESTED, Reply.handled_at.is_(None)
    )
    rows = db.execute(
        select(Reply, Contact, Campaign)
        .join(Contact, Contact.id == Reply.contact_id)
        .join(Campaign, Campaign.id == Contact.campaign_id)
        .where(
            Reply.classification.in_(CONVERSATIONAL),
            Contact.id.in_(waiting),
            Contact.agent_stopped_at.is_(None),
            Contact.status == "ready",
            Campaign.status == ACTIVE,
        )
        .order_by(Reply.received_at, Reply.id)
    ).all()
    by_contact: dict[int, list[tuple[Reply, Contact, Campaign]]] = {}
    for row in rows:
        by_contact.setdefault(row[1].id, []).append(row)
    return by_contact


def _plan_contact(
    db: Session,
    plan: _Plan,
    rows: list[tuple[Reply, Contact, Campaign]],
    footer: Footer | None,
    now: datetime,
    signing: ReplySigning,
) -> None:
    """Answer the contact's newest conversational reply, and only if it is an unattended
    interested one: a `not_interested`, an unreadable or a handed-over reply last means the thread
    is the owner's."""
    reply, contact, campaign = rows[-1]
    if reply.classification != INTERESTED or reply.handled_at is not None:
        return
    unattended = [r for r, _, _ in rows if r.classification == INTERESTED and r.handled_at is None]
    triggered = next((r for r in unattended if asks_for_a_person(r.body)), None)
    if triggered is not None:
        hand_off(db, triggered, contact, HANDOFF_BY_TEXT, now)
        plan.counts[HANDOFF] += 1
        return
    live = _live_answers(db, contact.id)
    if any(message.status in UNSENT_STATES for message in live):
        plan.counts[PENDING] += 1  # an answer is waiting for the owner or for the sender
        return
    if len(live) >= MAX_AGENT_TURNS:
        hand_off(db, reply, contact, HANDOFF_BY_TURNS, now)
        plan.counts[HANDOFF] += 1
        return
    by_owner, by_validator = _discards_of(db, reply.message_id_smtp)
    if by_owner or by_validator >= MAX_DRAFT_ATTEMPTS:
        plan.counts[DECLINED] += 1  # the owner took it, or the model cannot pass the validator
        return
    skip = _skip_reason(db, contact, footer, lead_state(db, contact.lead_id))
    root = _thread_root(db, contact.id)
    if skip is None and root is None:
        skip = NO_THREAD
    if skip is None:
        skip_or_work = _work(
            db,
            signing=signing,
            reply=reply,
            contact=contact,
            campaign=campaign,
            footer=footer,
            root=root,
            step_number=len(live) + 1,
            prior_discards=by_validator,
        )
        if isinstance(skip_or_work, ReplyWork):
            plan.works.append(skip_or_work)
            return
        skip = skip_or_work
    plan.counts[skip] += 1


def _plan_redos(db: Session, plan: _Plan, footer: Footer | None, signing: ReplySigning) -> None:
    """Answers the owner sent back with a note: they are in place already, so no turn is spent."""
    rows = db.execute(
        select(Message, Reply, Contact, Campaign)
        .join(Reply, Reply.message_id_smtp == Message.in_reply_to)
        .join(Contact, Contact.id == Message.contact_id)
        .join(Campaign, Campaign.id == Message.campaign_id)
        .where(Message.kind == REPLY, Message.status == "draft", Message.redo_note.is_not(None))
        .order_by(Message.id)
    ).all()
    for message, reply, contact, campaign in rows:
        root = _thread_root(db, contact.id)
        gone = contact.agent_stopped_at is not None or reply.classification in HANDOFF_TRIGGERS
        skip = STOPPED if gone else None
        skip = skip or _skip_reason(db, contact, footer, lead_state(db, contact.lead_id))
        if skip is None and root is None:
            skip = NO_THREAD
        if skip is None:
            made = _work(
                db,
                signing=signing,
                reply=reply,
                contact=contact,
                campaign=campaign,
                footer=footer,
                root=root,
                step_number=message.step_number,
                prior_discards=0,
                redo=message,
            )
            if isinstance(made, ReplyWork):
                plan.works.append(made)
                continue
            skip = made
        plan.counts[skip] += 1


def _plan(db: Session, now: datetime, signing: ReplySigning) -> _Plan:
    plan = _Plan()
    if autonomy.current(db, autonomy.REPLY_ACTION).frozen:
        plan.counts[FROZEN] += 1
        return plan
    footer = current_footer(db, now)
    for rows in _candidates(db).values():
        _plan_contact(db, plan, rows, footer, now, signing)
    _plan_redos(db, plan, footer, signing)
    db.flush()
    return plan


def plan_replies(db: Session, now: datetime, signing: ReplySigning) -> list[ReplyWork]:
    """The answers to draft now. Handing a reply over writes to the session; the caller commits."""
    return _plan(db, now, signing).works


def _changed_since_planning(db: Session, work: ReplyWork, message_id: int) -> str | None:
    """The count key when the thread moved on while the drafter worked, else None."""
    contact = db.get(Contact, work.contact_id)
    reply = db.get(Reply, work.reply_id)
    if contact is None or contact.agent_stopped_at is not None:
        log.info("answer not stored message_id=%d reason=agent_stopped", message_id)
        return STOPPED
    if reply is None or reply.handled_at is not None or reply.classification in HANDOFF_TRIGGERS:
        log.info("answer not stored message_id=%d reason=attended_or_handed_over", message_id)
        return STOPPED
    if contact.email is None or find_suppression(db, contact.email) is not None:
        log.info("answer not stored message_id=%d reason=suppressed", message_id)
        return SUPPRESSED
    newer = db.scalar(
        select(Reply.id)
        .where(
            Reply.contact_id == work.contact_id,
            Reply.classification.in_(CONVERSATIONAL),
            Reply.received_at > reply.received_at,
        )
        .limit(1)
    )
    if newer is not None:
        log.info("answer not stored message_id=%d reason=newer_reply", message_id)
        return STOPPED
    return None


def _store(
    session_factory: SessionFactory,
    work: ReplyWork,
    message_id: int,
    draft: Draft,
    now: datetime,
    signing: ReplySigning,
) -> str | None:
    """Validate and store the answer; the count key it belongs to, or None when nothing changed."""
    request = work.request
    block = render_signature(
        work.assistant_name,
        signing.owner_name or UNSET_OWNER,
        work.signature,
        optout_line=signing.optout_line,
    )
    problems = validate_email(
        work.subject,
        draft.body,
        step_number=work.step_number,
        allowed_amounts=frozenset(),
        diagnostic_script_ready=work.diagnostic_script_ready,
        language=cast(Literal["en", "es"], request.language),
        reply=True,
    )
    status, reason = ("discarded", VALIDATOR_REASON) if problems else ("in_review", None)
    content = {
        "subject": work.subject,
        "body": draft.body,
        "content_hash": content_hash(work.subject, draft.body, block, work.display_name),
        "status": status,
        "reason": reason,
        "problems": problems,
        "expires_on": review_date(now),
    }
    with session_factory() as db:
        skipped = _changed_since_planning(db, work, message_id)
        if skipped is not None:
            return skipped
        message = _upsert(db, work, message_id, content, now)
        if message is None:
            return None
        try:
            db.flush()
            auto = status == "in_review" and review.auto_approve_isolated(db, message, now)
            db.commit()
        except IntegrityError:
            db.rollback()
            log.warning("answer not stored message_id=%d: a live answer exists", message_id)
            return INVALID
    if problems:
        return INVALID
    if work.redo_id is not None:
        return REDONE
    return AUTO_APPROVED if auto else DRAFTED


def _upsert(
    db: Session, work: ReplyWork, message_id: int, content: dict[str, object], now: datetime
) -> Message | None:
    if work.redo_id is None:
        message = Message(
            id=message_id,
            contact_id=work.contact_id,
            campaign_id=work.campaign_id,
            step_id=None,
            step_number=work.step_number,
            kind=REPLY,
            mailbox_id=work.mailbox_id,
            footer_version=work.footer_version,
            in_reply_to=work.in_reply_to,
            thread_id=work.thread_id,
            draft_attempts=work.prior_discards + 1,
            created_at=now,
            **content,
        )
        db.add(message)
        return message
    row = db.get(Message, work.redo_id, with_for_update=True)
    if row is None or row.status != "draft" or row.redo_note != work.request.redo_note:
        log.info("redo dropped message_id=%d: the draft changed meanwhile", work.redo_id)
        return None
    for name, value in content.items():
        setattr(row, name, value)
    row.footer_version = work.footer_version
    row.draft_attempts += 1
    row.redo_note = None
    return row


def _draft_one(
    session_factory: SessionFactory,
    drafter: Drafter,
    work: ReplyWork,
    now: datetime,
    signing: ReplySigning,
) -> str | None:
    """Draft and store one answer; whatever goes wrong inside it stays inside it."""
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
            log.warning("answer failed message_id=%d error=%s", message_id, type(exc).__name__)
            return INVALID
        return _store(session_factory, work, message_id, draft, now, signing)
    except Exception as exc:
        log.exception(
            "answering item failed message_id=%s step_number=%d error=%s",
            message_id,
            work.step_number,
            type(exc).__name__,
        )
        return INVALID


def draft_replies(
    session_factory: SessionFactory,
    now: datetime,
    drafter: Drafter,
    signing: ReplySigning,
) -> dict[str, int]:
    """Draft the answers due now. Without any assistant name nothing is planned or drafted."""
    counts = dict.fromkeys(COUNT_KEYS, 0)
    if not signing.configured:
        reason = "no_owner_name" if signing.owner_name is None else "no_assistant_name"
        log.info("reply agent disabled reason=%s", reason)
        counts[DISABLED] = 1
        return counts
    with session_factory() as db:
        plan = _plan(db, now, signing)
        db.commit()
    for key, value in plan.counts.items():
        counts[key] += value
    for work in plan.works:
        outcome = _draft_one(session_factory, drafter, work, now, signing)
        if outcome is not None:
            counts[outcome] += 1
    log.info("answering " + " ".join(f"{key}={counts[key]}" for key in COUNT_KEYS))
    return counts
