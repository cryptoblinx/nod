"""Taking the next due message: lock it, check every guard, and mark it `sending`.

`claim_next` runs inside the caller's transaction. The message row is taken with `FOR UPDATE SKIP
LOCKED` so another worker moves on to a different message instead of waiting; the mailbox row is
then locked, so that two workers never read the same daily counter at once. Only after
the counter is incremented and the message is `sending` does the caller commit and send: the send
itself happens outside any transaction.

An answer to a reply (`kind = reply`) is claimed the same way, with its own subset of guards
(see guards.py): its trailer is the signature block with the presentation line, it has no
unsubscribe link, and it counts on the reply cap, never on the mailbox's cold counter.

Logs and audit carry ids and reason codes only, never an address, a subject or a body.
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod.constants import REPLY, SYSTEM_ACTOR
from nod.db.models import Campaign, Contact, Footer, Lead, Mailbox, Message, Reply
from nod.domain import audit, autonomy
from nod.domain.campaigns import ACTIVE
from nod.domain.control import gate_complete, get_app_settings
from nod.domain.leads import lead_state
from nod.domain.legal.footer import FooterError, render_footer, unsubscribe_url
from nod.domain.legal.region import check_recipient
from nod.domain.legal.suppression import find_suppression
from nod.domain.messages.assistant import NO_SIGNING, ReplySigning
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.reply_rules import CONVERSATIONAL
from nod.domain.messages.signature import has_presentation, signature_block
from nod.domain.scheduling import (
    counter_value,
    day_cap,
    in_window,
    increment_counter,
    mailbox_local_date,
    recipient_window,
    replies_sent_today,
    schedule,
)
from nod.domain.sending.guards import SendFacts, Verdict, evaluate
from nod.domain.sending.mime import build_email
from nod.domain.test_leads import is_test_lead

log = logging.getLogger("nod.send")

NO_EMAIL = "no_email"
GLOBAL_PAUSE = "global_pause"
CAP = "cap"
IN_FLIGHT = "sending"
MIME = "mime"  # the email's headers could not be built from the stored row


@dataclass(frozen=True)
class Claimed:
    message_id: int
    mailbox_id: int
    local_date: date
    email: EmailMessage
    send_mode: str
    kind: str = "cold"
    # False for a live mail that left only because its recipient is on the test list: it
    # must not start the ramp.
    gate_complete: bool = True
    # The address of the mailbox the mail leaves from: the live sender acts as it.
    mailbox_address: str | None = None


@dataclass
class Tally:
    """What one or more `claim_next` calls did besides claiming (the job reports it)."""

    rescheduled: int = 0
    to_review: int = 0
    discarded: int = 0
    waiting_ids: set[int] = field(default_factory=set)


@dataclass(frozen=True)
class _Snapshot:
    facts: SendFacts
    contact: Contact
    mailbox: Mailbox
    local_date: date
    footer_text: str | None  # the cold footer, or the signature block of an answer to a reply
    unsubscribe_url: str | None
    newer_reply_id: str | None = None  # the Message-ID of the newest reply after the one named


def _next_due(db: Session, now: datetime, skip: list[int]) -> Message | None:
    query = select(Message).where(Message.status == "scheduled", Message.scheduled_for <= now)
    if skip:
        query = query.where(Message.id.not_in(skip))
    return db.scalars(
        query.order_by(Message.scheduled_for, Message.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).first()


def _lock_mailbox(db: Session, mailbox_id: int) -> Mailbox:
    return db.scalars(
        select(Mailbox)
        .where(Mailbox.id == mailbox_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def _render_footer(
    db: Session, message: Message, contact: Contact, base_url: str
) -> tuple[str | None, str | None]:
    """The footer text and unsubscribe URL this message would carry, or (None, None) if it fails."""
    footer = db.scalars(select(Footer).where(Footer.version == message.footer_version)).one()
    try:
        url = unsubscribe_url(base_url, contact.unsubscribe_token)
        return render_footer(footer, unsubscribe_url=url), url
    except FooterError:
        return None, None


def _reply_trailer(db: Session, message: Message, signing: ReplySigning) -> str | None:
    """The signature block an answer to a reply carries; None while its mailbox has no name."""
    block = signature_block(db, message, signing)
    return None if block.missing else block.text


def _newer_reply_id(db: Session, message: Message) -> str | None:
    """The Message-ID of the newest conversational reply received after the one the answer names.

    An out-of-office, a bounce or an opt-out is not a person talking: it never counts.
    """
    named = db.scalars(select(Reply).where(Reply.message_id_smtp == message.in_reply_to)).first()
    if named is None:
        return None
    return db.scalar(
        select(Reply.message_id_smtp)
        .where(
            Reply.contact_id == message.contact_id,
            Reply.classification.in_(CONVERSATIONAL),
            Reply.received_at > named.received_at,
        )
        .order_by(Reply.received_at.desc(), Reply.id.desc())
        .limit(1)
    )


def _region_reason(contact: Contact) -> str | None:
    if contact.email is None:
        return NO_EMAIL
    verdict = check_recipient(
        country=contact.country, email=contact.email, legal_basis=contact.legal_basis
    )
    return None if verdict.ok else verdict.reason


def _utc(moment: datetime) -> datetime:
    """The same instant in UTC; a naive value is taken to be UTC already."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _last_send(db: Session, mailbox: Mailbox, message: Message, now: datetime) -> datetime | None:
    """When the mailbox last sent, for the spacing guard.

    A message another worker claimed (`sending`) has no `sent_at` yet but may be on the wire
    right now, so it counts as a send at this instant: two workers never send back to back from
    one mailbox. The mailbox row is locked, so a claim committed before this one is visible here.
    """
    in_flight = db.scalar(
        select(func.count())
        .select_from(Message)
        .where(
            Message.mailbox_id == mailbox.id,
            Message.status == IN_FLIGHT,
            Message.id != message.id,
            Message.kind != REPLY,
        )
    )
    if in_flight:
        return _utc(now)
    last = db.scalar(
        select(func.max(Message.sent_at)).where(
            Message.mailbox_id == mailbox.id, Message.kind != REPLY
        )
    )
    return None if last is None else _utc(last)


def _listed(email: str | None, test_recipients: tuple[str, ...]) -> bool:
    """Whether the contact's address, in normal form, is one of the owner's test addresses."""
    return email is not None and email.strip().lower() in test_recipients


def _snapshot(
    db: Session,
    message: Message,
    mailbox: Mailbox,
    now: datetime,
    base_url: str,
    signing: ReplySigning,
    test_recipients: tuple[str, ...] = (),
) -> _Snapshot:
    contact = db.get(Contact, message.contact_id)
    campaign = db.get(Campaign, message.campaign_id)
    is_reply = message.kind == REPLY
    if is_reply:
        footer_text, url = _reply_trailer(db, message, signing), None
    else:
        footer_text, url = _render_footer(db, message, contact, base_url)
    local_date = mailbox_local_date(mailbox.timezone, now)
    newer_reply_id = _newer_reply_id(db, message) if is_reply else None
    # For an answer, the thread is closed by the agent leaving it; the reply it answers has
    # stopped the sequence itself.
    stopped = contact.agent_stopped_at if is_reply else contact.sequence_stopped_at
    facts = SendFacts(
        now=now,
        global_pause=get_app_settings(db).global_pause,
        mailbox_status=mailbox.send_status,
        send_mode=mailbox.send_mode,
        gate_complete=gate_complete(db),
        campaign_active=campaign.status == ACTIVE,
        requires_owner=autonomy.requires_owner(db, autonomy.action_for_kind(message.kind)),
        approved_by=message.approved_by,
        sequence_stopped=stopped is not None,
        footer_error=footer_text is None and not is_reply,
        approved_hash=message.approved_hash,
        recalculated_hash=(
            None
            if footer_text is None
            else content_hash(message.subject, message.body, footer_text, mailbox.display_name)
        ),
        suppressed=contact.email is not None and find_suppression(db, contact.email) is not None,
        region_reason=_region_reason(contact),
        contact_source=contact.source,
        lead_state=lead_state(db, contact.lead_id),
        sent_today=counter_value(db, mailbox.id, local_date),
        day_cap=day_cap(mailbox, local_date),
        in_window=in_window(now, *recipient_window(campaign, contact, message.kind)),
        last_sent_at=_last_send(db, mailbox, message, now),
        spacing=timedelta(minutes=mailbox.spacing_minutes),
        kind=message.kind,
        presentation_present=(
            has_presentation(footer_text, signing.name_for(mailbox.address), signing.owner_name)
            if is_reply
            else True
        ),
        replies_today=replies_sent_today(db, mailbox, now, other_than=message.id),
        newer_reply_exists=newer_reply_id is not None,
        recipient_listed=_listed(contact.email, test_recipients),
        test_lead=is_test_lead(db.get(Lead, contact.lead_id)),
    )
    return _Snapshot(facts, contact, mailbox, local_date, footer_text, url, newer_reply_id)


def _clear_approval(message: Message) -> None:
    message.approved_by = None
    message.approved_at = None
    message.approved_hash = None
    message.scheduled_for = None
    message.message_id_smtp = None


def _record(db: Session, action: str, message: Message, reason: str | None) -> None:
    audit.record(
        db,
        actor=SYSTEM_ACTOR,
        action=action,
        entity="message",
        entity_id=message.id,
        details={"message_id": message.id, "step_number": message.step_number, "reason": reason},
    )
    log.info("%s message_id=%d reason=%s", action, message.id, reason)


def _reschedule(db: Session, message: Message, snapshot: _Snapshot, reason: str | None) -> bool:
    """Push the message to the next free slot.

    Over the daily cap the search starts at the mailbox's next local midnight; outside the
    recipient's window it starts now, so the slot is the window's next opening (same day or the
    next sending weekday), still under the spacing and the cap.
    """
    start = snapshot.facts.now
    if reason == CAP:
        zone = ZoneInfo(snapshot.mailbox.timezone)
        start = datetime.combine(snapshot.local_date + timedelta(days=1), time.min, tzinfo=zone)
    try:
        schedule(db, message, start)
    except ValueError:
        return False  # no free slot within the search horizon: it stays as it is
    return True


def _apply(
    db: Session,
    message: Message,
    snapshot: _Snapshot,
    verdict: Verdict,
    reason: str | None,
    tally: Tally,
) -> None:
    if verdict is Verdict.RESCHEDULE and _reschedule(db, message, snapshot, reason):
        tally.rescheduled += 1
        _record(db, "send.rescheduled", message, reason)
    elif verdict is Verdict.TO_REVIEW:
        _clear_approval(message)
        message.status = "in_review"
        message.reason = reason
        if reason == "thread_changed":
            # The owner re-reads the answer against the newest reply, which it now names.
            message.in_reply_to = snapshot.newer_reply_id
        if reason == "hash" and snapshot.facts.recalculated_hash is not None:
            # The owner reviews the text as it is now, so approving it can match what is sent.
            message.content_hash = snapshot.facts.recalculated_hash
        tally.to_review += 1
        _record(db, "send.to_review", message, reason)
    elif verdict is Verdict.DISCARD:
        message.status = "discarded"
        message.reason = reason
        tally.discarded += 1
        _record(db, "send.discarded", message, reason)
    else:
        tally.waiting_ids.add(message.id)
        log.debug("send.wait message_id=%d reason=%s", message.id, reason)
    db.flush()


def _build(message: Message, snapshot: _Snapshot) -> EmailMessage | None:
    """The email as it will go out, or None when its headers cannot be built.

    Runs before anything is counted. A stored address or subject the mail library refuses (a
    row changed behind the app, or one older than the intake checks) must not stop the queue:
    the caller sends that message back to review. Only the error type is logged, never its text,
    because the text quotes the address.
    """
    try:
        email = build_email(
            message=message,
            contact=snapshot.contact,
            mailbox=snapshot.mailbox,
            footer_text=snapshot.footer_text,
            unsubscribe_url=snapshot.unsubscribe_url,
            kind=message.kind,
        )
        email.as_bytes()  # some malformed headers only fail when the message is serialised
    except Exception as exc:  # noqa: BLE001 - any failure here means "cannot be sent as it is"
        log.warning("email cannot be built message_id=%d error=%s", message.id, type(exc).__name__)
        return None
    return email


def _proceed(db: Session, message: Message, snapshot: _Snapshot, email: EmailMessage) -> Claimed:
    if message.kind != REPLY:  # an answer is counted by the reply cap, not by the cold counter
        increment_counter(db, snapshot.mailbox.id, snapshot.local_date)
    message.status = "sending"
    db.flush()
    log.info("claimed message_id=%d mailbox_id=%d", message.id, snapshot.mailbox.id)
    return Claimed(
        message_id=message.id,
        mailbox_id=snapshot.mailbox.id,
        local_date=snapshot.local_date,
        email=email,
        send_mode=snapshot.mailbox.send_mode,
        kind=message.kind,
        gate_complete=snapshot.facts.gate_complete,
        mailbox_address=snapshot.mailbox.address,
    )


def claim_next(
    db: Session,
    now: datetime,
    *,
    unsubscribe_base_url: str,
    signing: ReplySigning = NO_SIGNING,
    test_recipients: tuple[str, ...] = (),
    tally: Tally | None = None,
) -> Claimed | None:
    """The next due message that passes every guard, marked `sending`; None when there is none.

    A message that fails a guard is dealt with (rescheduled, sent back to review, discarded, or
    left alone to wait) and the next one is tried. The caller commits.
    """
    tally = tally if tally is not None else Tally()
    seen: list[int] = []
    while (message := _next_due(db, now, seen)) is not None:
        seen.append(message.id)
        mailbox = _lock_mailbox(db, message.mailbox_id)
        snapshot = _snapshot(
            db, message, mailbox, now, unsubscribe_base_url, signing, test_recipients
        )
        verdict, reason = evaluate(snapshot.facts)
        if verdict is Verdict.PROCEED:
            email = _build(message, snapshot)
            if email is not None:
                return _proceed(db, message, snapshot, email)
            verdict, reason = Verdict.TO_REVIEW, MIME
        _apply(db, message, snapshot, verdict, reason, tally)
        if reason == GLOBAL_PAUSE:
            return None  # nothing at all may go out; no need to look at the rest
    return None
