"""Sending due mail: claim in one transaction, send outside any, record the result in another.

A message is `sending` from the moment it is claimed. If the process dies between the claim and
the result, it is never sent again: at start-up `recover_stuck` turns it into `uncertain`, and
`sweep_stuck` does the same for any row left `sending` for more than `STUCK_AFTER`. Then
`resolve_uncertain` asks the sender whether it went out. A message is sent once or
not at all, and what is unclear waits for a person.

An answer to a reply (`kind = reply`) follows the same path. When it is sent, the replies it
answers are marked attended by the agent; it never touches the cold counters, the ramp or the
lead's state.

Logs and audit carry ids, counts and reason codes only.
"""

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from nod import clock
from nod.adapters.sender import (
    Accepted,
    LiveSenderUnavailable,
    LiveSendingLocked,
    RecipientNotListed,
    Rejected,
    Sender,
    SendResult,
    SentProbe,
    Uncertain,
    sender_for,
)
from nod.config import Settings
from nod.constants import REPLY, SYSTEM_ACTOR
from nod.db.models import Contact, Mailbox, Message, Reply
from nod.domain import audit, autonomy
from nod.domain.autonomy import DemotionCause
from nod.domain.control import gate_complete
from nod.domain.leads import advance_lead, discard_lead
from nod.domain.legal.suppression import suppress
from nod.domain.pause_reasons import add_pause_reason, mark_paused
from nod.domain.scheduling import mailbox_local_date, refund_counter
from nod.domain.sending.claim import Claimed, Tally, claim_next

__all__ = [
    "MAX_SENDS_PER_TICK",
    "REPEATED_ERRORS",
    "STUCK_AFTER",
    "Claimed",
    "claim_next",
    "recover_stuck",
    "record_result",
    "resolve_uncertain",
    "send_due",
    "settle_sent",
    "sweep_stuck",
]

log = logging.getLogger("nod.send")

MAX_SENDS_PER_TICK = 50
REPEATED_ERRORS = 3
RETRY_DELAY = timedelta(minutes=5)
STUCK_AFTER = timedelta(minutes=10)
RECORDABLE_STATES = ("sending", "uncertain")
RESULT_KEYS = ("sent", "rejected", "uncertain", "rescheduled", "to_review", "discarded", "waiting")

SenderFactory = Callable[..., Sender]


def _lock_message(db: Session, message_id: int) -> Message:
    return db.scalars(
        select(Message)
        .where(Message.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def _audit(db: Session, action: str, message: Message, **extra: object) -> None:
    audit.record(
        db,
        actor=SYSTEM_ACTOR,
        action=action,
        entity="message",
        entity_id=message.id,
        details={"message_id": message.id, "step_number": message.step_number, **extra},
    )


def _count_error(db: Session, mailbox: Mailbox, now: datetime) -> bool:
    """One more failed send; True when the third in a row has just paused the mailbox.

    The level is demoted by the caller once this transaction is committed.
    """
    mailbox.consecutive_send_errors += 1
    if mailbox.consecutive_send_errors < REPEATED_ERRORS:
        return False
    mark_paused(mailbox, now)
    if not add_pause_reason(mailbox, "send_errors"):
        return False  # already paused for this reason: audited and demoted then
    audit.record(
        db,
        actor=SYSTEM_ACTOR,
        action="mailbox.paused",
        entity="mailbox",
        entity_id=mailbox.id,
        details={"mailbox_id": mailbox.id, "reason": "send_errors"},
    )
    log.warning("mailbox paused after repeated send errors mailbox_id=%d", mailbox.id)
    return True


def _mark_answered(db: Session, message: Message, now: datetime) -> None:
    """The agent answered: the reply it names, and every older unattended interested reply of the
    contact, is attended by the agent (one answer to the thread covers them). Others stay."""
    named = db.scalars(select(Reply).where(Reply.message_id_smtp == message.in_reply_to)).first()
    if named is None:
        return
    covered = db.scalars(
        select(Reply).where(
            Reply.contact_id == named.contact_id,
            Reply.handled_at.is_(None),
            Reply.classification == "interested",
            Reply.received_at <= named.received_at,
        )
    ).all()
    if named.handled_at is None and all(reply.id != named.id for reply in covered):
        covered = [*covered, named]  # the one it names is attended whatever its class
    for reply in covered:
        reply.handled_at = now
        reply.handled_by = "agent"
        audit.record(
            db,
            actor=SYSTEM_ACTOR,
            action="reply.attended",
            entity="reply",
            entity_id=reply.id,
            details={"reply_id": reply.id, "by": "agent"},
        )


def after_sent(db: Session, message: Message, contact: Contact, now: datetime) -> None:
    """What a confirmed send changes besides the message: the lead for cold mail, the reply."""
    if message.kind == REPLY:
        _mark_answered(db, message, now)
    else:
        advance_lead(db, contact.lead_id, "contacted")


def settle_sent(
    db: Session,
    message: Message,
    mailbox: Mailbox,
    contact: Contact,
    now: datetime,
    *,
    send_mode: str,
    gate_done: bool,
    local_date: date | None = None,
) -> None:
    """The message is `sent`, whoever found out: the sender's answer, the sender asked again
    about an `uncertain`, or the owner who saw it in Sent. One place, so the three agree.

    The mailbox's error run ends. Only a real cold send with the gate complete starts the ramp:
    a dry run never does, an answer to a reply never does, and neither does a live mail that left
    only because its recipient is one of the owner's test addresses.
    """
    message.status = "sent"
    message.sent_at = now
    mailbox.consecutive_send_errors = 0
    starts_ramp = message.kind != REPLY and send_mode == "live" and gate_done
    if starts_ramp and mailbox.ramp_start is None:
        mailbox.ramp_start = local_date or mailbox_local_date(mailbox.timezone, now)
    after_sent(db, message, contact, now)


def _accepted(
    db: Session,
    claimed: Claimed,
    message: Message,
    mailbox: Mailbox,
    contact: Contact,
    now: datetime,
) -> None:
    settle_sent(
        db,
        message,
        mailbox,
        contact,
        now,
        send_mode=claimed.send_mode,
        gate_done=claimed.gate_complete,
        local_date=claimed.local_date,
    )
    _audit(db, "message.sent", message, dry_run=claimed.send_mode == "dry_run")


def _rejected(
    db: Session,
    claimed: Claimed,
    result: Rejected,
    message: Message,
    contact: Contact,
    now: datetime,
) -> None:
    if claimed.kind != REPLY:  # an answer never took a slot of the cold counter
        refund_counter(db, claimed.mailbox_id, claimed.local_date)
    if result.permanent:
        message.status = "bounced"
        message.updated_at = now  # the instant health counts the bounce at; no `sent_at`
        if contact.email is not None:
            suppress(
                db,
                kind="email",
                value=contact.email,
                reason="hard_bounce",
                source="send",
                actor=SYSTEM_ACTOR,
            )
        discard_lead(db, contact.lead_id, "hard_bounce")
        _audit(db, "message.bounced", message, code=result.code)
    else:
        message.status = "scheduled"
        message.scheduled_for = now + RETRY_DELAY
        _audit(db, "message.send_retry", message, code=result.code)


class Recorded(NamedTuple):
    """The outcome key (sent, rejected, uncertain, ignored) and the demotion it calls for."""

    outcome: str
    demote: DemotionCause | None = None


def record_result(db: Session, claimed: Claimed, result: SendResult, now: datetime) -> Recorded:
    """Write what the sender answered. A demotion is returned, not done: see `_deliver`."""
    message = _lock_message(db, claimed.message_id)
    if message.status not in RECORDABLE_STATES:
        log.warning("result for a message no longer in flight message_id=%d", message.id)
        return Recorded("ignored")
    mailbox = db.scalars(
        select(Mailbox).where(Mailbox.id == claimed.mailbox_id).with_for_update()
    ).one()
    contact = db.get(Contact, message.contact_id)
    demote = None
    if isinstance(result, Accepted):
        _accepted(db, claimed, message, mailbox, contact, now)
        outcome = "sent"
    else:
        counts_as_error = True
        if isinstance(result, Rejected):
            _rejected(db, claimed, result, message, contact, now)
            outcome = "rejected"
            counts_as_error = not result.permanent  # a hard bounce is the address, not the mailbox
        else:
            message.status = "uncertain"  # the count stays: the mail may have gone out
            _audit(db, "message.send_uncertain", message)
            outcome = "uncertain"
        if counts_as_error and _count_error(db, mailbox, now):
            demote = DemotionCause.REPEATED_SEND_ERRORS
    db.flush()
    log.info("send result message_id=%d outcome=%s", message.id, outcome)
    return Recorded(outcome, demote)


def _release(db: Session, claimed: Claimed) -> None:
    """Give a claim back untouched: no sender could be built for it, so nothing was attempted."""
    message = _lock_message(db, claimed.message_id)
    if message.status == "sending":
        message.status = "scheduled"
        if claimed.kind != REPLY:
            refund_counter(db, claimed.mailbox_id, claimed.local_date)
        db.flush()


def _deliver(
    session_factory: Callable[[], Session],
    claimed: Claimed,
    settings: Settings,
    sender_factory: SenderFactory,
    gate_done: bool,
) -> str | None:
    """Send one claimed message and record the answer; None when no sender exists for it."""
    try:
        sender = sender_factory(
            claimed.send_mode,
            gate_complete=gate_done,
            outbox=settings.dryrun_outbox,
            settings=settings,
            mailbox=claimed.mailbox_address,
        )
    except (LiveSendingLocked, LiveSenderUnavailable):
        log.warning("no sender for message_id=%d, claim given back", claimed.message_id)
        with session_factory() as db:
            _release(db, claimed)
            db.commit()
        return None
    try:
        result: SendResult = sender.send(claimed.email)
    except RecipientNotListed:
        # The second lock: refused before anything left, so the claim goes back as it was.
        log.warning(
            "recipient not on the test list message_id=%d, claim given back", claimed.message_id
        )
        with session_factory() as db:
            _release(db, claimed)
            db.commit()
        return None
    except Exception as exc:  # whatever went wrong, the mail may or may not have left
        log.warning("sender raised %s message_id=%d", type(exc).__name__, claimed.message_id)
        result = Uncertain(type(exc).__name__)
    now = clock.now()
    with session_factory() as db:
        recorded = record_result(db, claimed, result, now)
        db.commit()
    if recorded.demote is not None:
        # Lock order: the message and mailbox locks are released first, then the autonomy row.
        try:
            with session_factory() as db:
                autonomy.demote_both(db, recorded.demote, actor=SYSTEM_ACTOR, now=now)
                db.commit()
        except Exception as exc:  # the pause is stored; the health check repairs the level
            log.error("demotion after a pause failed error=%s", type(exc).__name__)
    return recorded.outcome


def send_due(
    session_factory: Callable[[], Session],
    *,
    settings: Settings,
    sender_factory: SenderFactory = sender_for,
) -> dict[str, int]:
    """One tick of the send job: up to MAX_SENDS_PER_TICK messages, one claim at a time."""
    tally = Tally()
    counts = dict.fromkeys(RESULT_KEYS, 0)
    for _ in range(MAX_SENDS_PER_TICK):
        with session_factory() as db:
            claimed = claim_next(
                db,
                clock.now(),
                unsubscribe_base_url=settings.unsubscribe_base_url,
                signing=settings.reply_signing,
                test_recipients=settings.test_recipients,
                tally=tally,
            )
            gate = gate_complete(db)
            db.commit()
        if claimed is None:
            break
        outcome = _deliver(session_factory, claimed, settings, sender_factory, gate)
        if outcome is None:
            break  # the same message would be claimed again at once
        counts[outcome] = counts.get(outcome, 0) + 1
    counts.update(
        rescheduled=tally.rescheduled,
        to_review=tally.to_review,
        discarded=tally.discarded,
        waiting=len(tally.waiting_ids),
    )
    return counts


def recover_stuck(db: Session, now: datetime) -> int:
    """After a restart: what was `sending` may or may not have left, so it becomes `uncertain`."""
    count = db.execute(
        update(Message).where(Message.status == "sending").values(status="uncertain")
    ).rowcount
    if count:
        audit.record(
            db,
            actor=SYSTEM_ACTOR,
            action="send.recovered",
            entity="message",
            details={"count": count},
        )
        log.warning("recovered stuck messages count=%d", count)
    return count


def sweep_stuck(db: Session, now: datetime) -> int:
    """A message left `sending` for over STUCK_AFTER may or may not have left: `uncertain`.

    The send counter is not given back, same as at start-up: the mail may have gone out.
    """
    count = db.execute(
        update(Message)
        .where(Message.status == "sending", Message.updated_at < now - STUCK_AFTER)
        .values(status="uncertain")
    ).rowcount
    if count:
        audit.record(
            db,
            actor=SYSTEM_ACTOR,
            action="send.swept",
            entity="message",
            details={"count": count},
        )
        log.warning("swept stuck messages count=%d", count)
    return count


def _resolve_one(
    db: Session,
    message_id: int,
    settings: Settings,
    gate: bool,
    now: datetime,
    sender_factory: SenderFactory = sender_for,
) -> str | None:
    message = _lock_message(db, message_id)
    if message.status != "uncertain" or message.message_id_smtp is None:
        return None
    mailbox = db.get(Mailbox, message.mailbox_id)
    try:
        sender = sender_factory(
            mailbox.send_mode,
            gate_complete=gate,
            outbox=settings.dryrun_outbox,
            settings=settings,
            mailbox=mailbox.address,
        )
    except (LiveSendingLocked, LiveSenderUnavailable):
        return "unresolved"
    contact = db.get(Contact, message.contact_id)
    probe = SentProbe(
        message.message_id_smtp, contact.email or "", message.updated_at, message.subject or ""
    )
    if sender.find_sent(probe) is not True:
        return "unresolved"  # a person decides what happens to mail that cannot be confirmed
    _keep_provider_id(sender, probe, message)
    settle_sent(db, message, mailbox, contact, now, send_mode=mailbox.send_mode, gate_done=gate)
    _audit(db, "message.sent", message, dry_run=mailbox.send_mode == "dry_run", resolved=True)
    return "resolved"


def _keep_provider_id(sender: Sender, probe: SentProbe, message: Message) -> None:
    """A provider that rewrote our Message-ID tells which it kept: replies will carry that one."""
    provider_id_of = getattr(sender, "provider_id_of", None)
    provider_id = None if provider_id_of is None else provider_id_of(probe)
    if provider_id:
        message.provider_id = provider_id


def resolve_uncertain(
    session_factory: Callable[[], Session],
    *,
    settings: Settings,
    sender_factory: SenderFactory = sender_for,
) -> dict[str, int]:
    """Ask the sender about every `uncertain` message; confirmed ones become `sent`."""
    counts = {"resolved": 0, "unresolved": 0}
    with session_factory() as db:
        ids = list(
            db.scalars(select(Message.id).where(Message.status == "uncertain").order_by(Message.id))
        )
        gate = gate_complete(db)
    for message_id in ids:
        with session_factory() as db:
            outcome = _resolve_one(db, message_id, settings, gate, clock.now(), sender_factory)
            db.commit()
        if outcome is not None:
            counts[outcome] += 1
    return counts
