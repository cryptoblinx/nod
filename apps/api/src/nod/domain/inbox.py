"""What comes back: replies, bounces and opt-outs and complaints.

A reply is paired with the message it answers (its In-Reply-To), or else with the contact whose
address it came from; mail that pairs with neither is stored and, except for an opt-out, nothing
else happens to it. The classification decides the rest: a human answer stops the sequence, a hard
bounce suppresses the address, an opt-out suppresses it the same day. A delivery status
notification (DSN) pairs with the message it names, else with the address it bounced from. A
permanent bounce is applied only when the sender is a mail daemon and the address the report names
is the contact's (anyone can forge a report); otherwise the reply is stored and audited as
`reply.bounce_unverified`. Exchange's own NDR sender counts as a daemon when its domain is one of
our mailboxes' and its report names an address. A 5.7.x status is a refusal
of the SENDER by policy, not a bad address: nobody is suppressed and the lead
is kept; the contact's sequence stops, the bounce is audited as `reply.policy_bounce`, and three
messages of a mailbox refused that way within 24 hours pause it. Only a report that names a
message we sent counts towards that pause: one paired by the address alone could be written by
anyone. A temporary one (4.x.x) is stored and audited, nothing more. A
request for a person (`wants_human`) stops the agent in that thread and raises an event, but
not the sequence: the owner decides. `uncertain` is stored and also stops the agent in that thread
(as
a `not_interested` does): the agent writes no more where a refusal or an unreadable reply stands. An
opt-out that pairs with nothing still suppresses the sender's own address (email row only,
origin `reply_unmatched`), and one sent from an alias also suppresses that address besides the
contact's. An opt-out from an `auto` recipient who was already suppressed before the send means a
guard failed, and the level drops.

Callers commit. Logs and audit carry ids and codes only, never the mail's text or an address.
"""

import hashlib
import logging
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from nod.adapters.dsn import DSN_SENDERS, EXCHANGE_NDR_PREFIX
from nod.adapters.mail_reader import IncomingMail, SentMail
from nod.db.models import (
    AuditEvent,
    Campaign,
    Contact,
    Mailbox,
    Message,
    Outcome,
    Reply,
    Suppression,
)
from nod.domain import audit, autonomy
from nod.domain.autonomy import DemotionCause
from nod.domain.contacts import stop_agent_thread, stop_sequence
from nod.domain.leads import advance_lead, discard_lead
from nod.domain.legal.suppression import (
    email_domain,
    normalize_email,
    suppress,
    suppress_opt_out,
)
from nod.domain.messages.reply_rules import CONVERSATIONAL
from nod.domain.pause_reasons import add_pause_reason, mark_paused

__all__ = [
    "HANDOFF",
    "REPLY_TEXT_LIMIT",
    "ReplyNotFound",
    "handle_incoming",
    "handle_sent",
    "message_hash",
    "record_mail_failure",
    "mark_attended",
    "record_complaint",
]

log = logging.getLogger("nod.inbox")

REPLY_TEXT_LIMIT = 5000
ACTOR = "inbox"
SENT_ACTOR = "sent-folder"
OWNER = "owner"
SENT_STATES = ("sent", "bounced")
HUMAN_ANSWERS = {"interested": "reply", "not_interested": "not_interested"}
OPT_OUTS = ("unsubscribe", "do_not_contact")
# The suppression reason (and the contact's stop reason) of each opt-out classification.
OPT_OUT_REASONS = {"unsubscribe": "unsubscribed", "do_not_contact": "do_not_contact"}
HANDOFF = ("wants_human",)  # a person has to answer; the agent leaves the thread
HARD, SOFT, POLICY = "hard", "soft", "policy"
# 5.7.x: delivery refused for security or policy reasons. It is about who sends, not who receives.
POLICY_STATUS_PREFIX = "5.7."
POLICY_BOUNCE = "reply.policy_bounce"
POLICY_STOP_REASON = "policy_bounce"
# This many messages of one mailbox refused by policy inside the window pause it. They are
# counted over time, not "in a row": a blocked tenant's mails are all accepted at send time, and
# each accepted send clears the mailbox's count of send errors in a row.
POLICY_BOUNCES_TO_PAUSE = 3
# How the report was tied to the contact: by a message of ours it names, or by the address only.
PAIRED_BY_ID, PAIRED_BY_ADDRESS = "id", "address"
POLICY_WINDOW = timedelta(hours=24)
SEND_ERRORS = "send_errors"  # the pause reason repeated send errors already use
# CONVERSATIONAL (reply_rules) is also what a person's mail to the contact (no In-Reply-To) may
# answer by hand: a bounce, an out-of-office, an opt-out never is.
MAX_ADDRESS_CHARS = 320


def _plain(text: str) -> str:
    """Each line with its spaces collapsed, blank lines dropped, line starts kept.

    The line starts stay because a quoted reply is told apart from prose by them ("> ..."); the
    agent that answers replies reads that.
    """
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)[:REPLY_TEXT_LIMIT]


def _id_variants(value: str | None) -> list[str]:
    """The id as written and with or without its angle brackets (a DSN may drop them)."""
    raw = (value or "").strip()
    bare = raw.strip("<>").strip()
    return [] if not bare else list(dict.fromkeys([raw, f"<{bare}>", bare]))


def _answered_message(db: Session, mail: IncomingMail) -> Message | None:
    """The message the mail names: for a DSN the one it bounced, else the one it answers."""
    for thread_id in (mail.original_message_id if mail.is_dsn else None, mail.in_reply_to):
        variants = _id_variants(thread_id)
        if not variants:
            continue
        # Our id, or the one the provider kept when it rewrote ours on the way out.
        found = db.scalars(
            select(Message).where(
                or_(Message.message_id_smtp.in_(variants), Message.provider_id.in_(variants))
            )
        ).first()
        if found is not None:
            return found
    return None


def _pair(db: Session, mail: IncomingMail) -> tuple[Message | None, Contact | None]:
    """The message the mail answers and its contact; else the contact it came from."""
    message = _answered_message(db, mail)
    if message is not None:
        return message, db.get(Contact, message.contact_id)
    # A bounce comes from the daemon: the address that matters is the one it bounced from.
    address = normalize_email(mail.dsn_recipient if mail.is_dsn else mail.from_address)
    contact = (
        db.scalars(select(Contact).where(Contact.email == address)).first() if address else None
    )
    if contact is None:
        return None, None
    latest = db.scalars(
        select(Message)
        .where(Message.contact_id == contact.id, Message.status.in_(SENT_STATES))
        .order_by(Message.sent_at.desc().nulls_last(), Message.id.desc())
        .limit(1)
    ).first()
    return latest, contact


def _outcome(db: Session, message: Message | None, kind: str, now: datetime) -> None:
    if message is not None:
        db.add(Outcome(message_id=message.id, kind=kind, occurred_on=now.date(), actor=ACTOR))


def _suppressed_before(db: Session, email: str, instant: datetime | None) -> bool:
    """Whether the address, or its domain or a parent, was on the list before `instant`."""
    if instant is None:
        return False
    address = normalize_email(email)
    labels = email_domain(address).split(".")
    domains = [".".join(labels[i:]) for i in range(len(labels))]
    return (
        db.scalar(
            select(func.count(Suppression.id)).where(
                or_(
                    and_(Suppression.kind == "email", Suppression.value == address),
                    and_(Suppression.kind == "domain", Suppression.value.in_(domains)),
                ),
                Suppression.created_at < instant,
            )
        )
        or 0
    ) > 0


def _human_answer(
    db: Session, classification: str, message: Message | None, contact: Contact, now: datetime
) -> None:
    stop_sequence(db, contact, "reply", now)
    if classification == "not_interested":
        stop_agent_thread(db, contact, now)  # a refusal: the agent writes no more in the thread
    _outcome(db, message, HUMAN_ANSWERS[classification], now)
    advance_lead(db, contact.lead_id, "replied")


def _usable_address(value: str) -> str | None:
    """The normalized address when it can be a suppression value, else None."""
    address = normalize_email(value)
    local, at, domain = address.partition("@")
    if not (local and at and domain) or len(address) > MAX_ADDRESS_CHARS:
        return None
    return address


def _suppress_sender(db: Session, mail: IncomingMail, reason: str, source: str) -> None:
    """Suppress the address the opt-out came from (the email only, never its domain)."""
    address = _usable_address(mail.from_address)
    if address is None:
        log.warning("opt-out sender not suppressed reason=bad_address")
        return
    suppress(db, kind="email", value=address, reason=reason, source=source, actor=ACTOR)


def _opt_out(
    db: Session,
    mail: IncomingMail,
    classification: str,
    message: Message | None,
    contact: Contact,
    now: datetime,
) -> None:
    reason = OPT_OUT_REASONS[classification]
    if contact.email is not None:
        known_before_send = message is not None and _suppressed_before(
            db, contact.email, message.sent_at
        )
        suppress_opt_out(db, contact.email, reason=reason, source="reply", actor=ACTOR)
        if known_before_send and message.approved_by == "auto":
            autonomy.demote_both(db, DemotionCause.OPT_OUT_OF_SUPPRESSED, actor=ACTOR, now=now)
    sender = _usable_address(mail.from_address)
    if sender is not None and sender != contact.email:
        _suppress_sender(db, mail, reason, "reply")  # an alias asked: it is out too
    stop_sequence(db, contact, reason, now)
    _outcome(db, message, "unsubscribe", now)
    discard_lead(db, contact.lead_id, "unsubscribed")


def _bounce_kind(mail: IncomingMail) -> str | None:
    """Policy (5.7.x), hard (any other 5.x.x, or mail from a daemon with no report), soft (4.x.x),
    else None (unknown)."""
    if not mail.is_dsn:
        return HARD
    status = mail.dsn_status or ""
    if status.startswith(POLICY_STATUS_PREFIX):
        return POLICY
    return HARD if status.startswith("5") else SOFT if status.startswith("4") else None


def _hard_bounce(db: Session, message: Message | None, contact: Contact, now: datetime) -> None:
    if message is not None:
        message.status = "bounced"
    if contact.email is not None:
        suppress(
            db,
            kind="email",
            value=contact.email,
            reason="hard_bounce",
            source="reply",
            actor=ACTOR,
        )
    discard_lead(db, contact.lead_id, "hard_bounce")
    stop_sequence(db, contact, "hard_bounce", now)


def _soft_bounce(db: Session, reply: Reply, mail: IncomingMail) -> None:
    """The mail may still arrive: it stays `sent`; nothing is suppressed or counted."""
    audit.record(
        db,
        actor=ACTOR,
        action="reply.soft_bounce",
        entity="reply",
        entity_id=reply.id,
        details={
            "reply_id": reply.id,
            "message_id": reply.message_id,
            "contact_id": reply.contact_id,
            "status": mail.dsn_status,
        },
    )


def _from_daemon(mail: IncomingMail) -> bool:
    return mail.from_address.strip().lower().partition("@")[0] in DSN_SENDERS


def _from_own_exchange(db: Session, mail: IncomingMail) -> bool:
    """Whether the mail is signed by Exchange's NDR sender at a domain of one of our mailboxes."""
    local, _, domain = mail.from_address.strip().lower().partition("@")
    if not domain or not local.startswith(EXCHANGE_NDR_PREFIX):
        return False
    ours = {value.strip().lower() for value in db.scalars(select(Mailbox.domain)) if value}
    return domain in ours


def _unverified_reason(db: Session, mail: IncomingMail, contact: Contact) -> str | None:
    """Why a permanent bounce cannot be trusted, or None when it can.

    A daemon (postmaster, mailer-daemon) is believed, and when its report names an address it
    must be the contact's. Our own Exchange is believed too, but only for a formal report that
    does name an address. Neither sender name is proof: a From line can be forged, and the
    engine does not see SPF or DKIM results. That is why a believed report can cost one contact
    and never, by itself, a mailbox (see `_policy_bounce`).
    """
    own_exchange = False
    if not _from_daemon(mail):
        own_exchange = mail.is_dsn and _from_own_exchange(db, mail)
        if not own_exchange:
            return "sender_unverified" if mail.is_dsn else "not_a_dsn"
    if own_exchange and not mail.dsn_recipient:
        return "recipient_missing"
    if mail.is_dsn and mail.dsn_recipient:
        if normalize_email(mail.dsn_recipient) != normalize_email(contact.email or ""):
            return "recipient_mismatch"
    return None


def _unverified_bounce(db: Session, reply: Reply, reason: str) -> None:
    audit.record(
        db,
        actor=ACTOR,
        action="reply.bounce_unverified",
        entity="reply",
        entity_id=reply.id,
        details={
            "reply_id": reply.id,
            "message_id": reply.message_id,
            "contact_id": reply.contact_id,
            "reason": reason,
        },
    )
    log.warning("bounce not applied reply_id=%d reason=%s", reply.id, reason)


def _refused_messages(db: Session, mailbox: Mailbox, now: datetime) -> int:
    """How many messages of the mailbox were refused by policy inside the window.

    Counted: the distinct messages named by reports audited in the last POLICY_WINDOW that were
    paired by id, and sent after the mailbox was last resumed. A report that arrives late, about
    mail that left before the owner resumed the mailbox, says nothing about the mailbox as it is now
    (health.py counts address bounces the same way), and the same message reported twice is one.
    """
    refused = AuditEvent.details["message_id"].as_integer()
    conditions = [
        AuditEvent.action == POLICY_BOUNCE,
        AuditEvent.details["paired_by"].as_string() == PAIRED_BY_ID,
        AuditEvent.at >= now - POLICY_WINDOW,
        Message.mailbox_id == mailbox.id,
    ]
    if mailbox.resumed_at is not None:
        conditions.append(Message.sent_at > mailbox.resumed_at)
    return (
        db.scalar(
            select(func.count(func.distinct(Message.id)))
            .select_from(AuditEvent)
            .join(Message, Message.id == refused)
            .where(*conditions)
        )
        or 0
    )


def _locked_mailbox(db: Session, mailbox_id: int) -> Mailbox:
    return db.scalars(select(Mailbox).where(Mailbox.id == mailbox_id).with_for_update()).one()


def _policy_bounce(
    db: Session,
    reply: Reply,
    mail: IncomingMail,
    message: Message | None,
    contact: Contact,
    now: datetime,
) -> None:
    """The receiving side refused us (5.7.x): the address is not bad and the lead is not lost.

    The message stays `sent` (it is not an address bounce, so the bounce rate does not count
    it), nobody is suppressed, and the lead keeps its state. The contact's sequence stops: no
    follow-up goes to someone the first mail never reached. The bounce is the mailbox's problem,
    and the mailbox is the one that sent the refused message: enough messages refused in the
    window pause it, with the reason repeated send errors use.
    """
    stop_sequence(db, contact, POLICY_STOP_REASON, now)
    named = _answered_message(db, mail)
    paired_by = PAIRED_BY_ADDRESS if named is None else PAIRED_BY_ID
    # The message's own mailbox: the contact's newest message may be a draft on another one.
    mailbox = (
        _mailbox_of(db, contact) if message is None else _locked_mailbox(db, message.mailbox_id)
    )
    audit.record(
        db,
        actor=ACTOR,
        action=POLICY_BOUNCE,
        entity="reply",
        entity_id=reply.id,
        details={
            "reply_id": reply.id,
            "message_id": reply.message_id,
            "contact_id": reply.contact_id,
            "mailbox_id": mailbox.id,
            "status": mail.dsn_status,
            "paired_by": paired_by,
        },
    )
    db.flush()
    log.warning(
        "policy bounce reply_id=%d mailbox_id=%d status=%s paired_by=%s",
        reply.id,
        mailbox.id,
        mail.dsn_status,
        paired_by,
    )
    if paired_by != PAIRED_BY_ID:
        return  # applied to the contact, but no evidence against the mailbox
    count = _refused_messages(db, mailbox, now)
    if count < POLICY_BOUNCES_TO_PAUSE:
        return
    mark_paused(mailbox, now)
    if not add_pause_reason(mailbox, SEND_ERRORS):
        return  # already paused for this reason: audited and demoted then
    audit.record(
        db,
        actor=ACTOR,
        action="mailbox.paused",
        entity="mailbox",
        entity_id=mailbox.id,
        details={"mailbox_id": mailbox.id, "reason": SEND_ERRORS, "bounce_policy": count},
    )
    autonomy.demote_both(db, DemotionCause.REPEATED_SEND_ERRORS, actor=ACTOR, now=now)
    log.warning("mailbox paused after policy bounces mailbox_id=%d count=%d", mailbox.id, count)


def _bounce(
    db: Session,
    reply: Reply,
    mail: IncomingMail,
    message: Message | None,
    contact: Contact,
    now: datetime,
) -> None:
    kind = _bounce_kind(mail)
    if kind in (HARD, POLICY):
        reason = _unverified_reason(db, mail, contact)
        if reason is not None:
            _unverified_bounce(db, reply, reason)
        elif kind == HARD:
            _hard_bounce(db, message, contact, now)
        else:
            _policy_bounce(db, reply, mail, message, contact, now)
    elif kind == SOFT:
        _soft_bounce(db, reply, mail)
    else:
        log.info("bounce without a usable status reply_id=%d", reply.id)


def _handoff(
    db: Session, reply: Reply, message: Message | None, contact: Contact, now: datetime
) -> None:
    """Someone asked for a person: the agent leaves the thread and the owner is told.

    The sequence is his to stop or keep; the lead becomes `replied`, which already keeps
    follow-ups from going out.
    """
    stop_agent_thread(db, contact, now)
    _outcome(db, message, "reply", now)
    advance_lead(db, contact.lead_id, "replied")
    audit.record(
        db,
        actor=ACTOR,
        action="reply.handoff",
        entity="reply",
        entity_id=reply.id,
        details={"reply_id": reply.id, "message_id": reply.message_id, "contact_id": contact.id},
    )


def handle_incoming(
    db: Session, mail: IncomingMail, classification: str, now: datetime
) -> Reply | None:
    """Store the mail and apply what its classification means; None for a mail seen before."""
    known = db.scalar(select(Reply.id).where(Reply.message_id_smtp == mail.message_id_smtp))
    if known is not None:
        return None
    message, contact = _pair(db, mail)
    reply = Reply(
        message_id=None if message is None else message.id,
        contact_id=None if contact is None else contact.id,
        message_id_smtp=mail.message_id_smtp,
        received_at=mail.received,
        classification=classification,
        body=_plain(mail.text),
    )
    db.add(reply)
    db.flush()
    if contact is None:
        if classification in OPT_OUTS:
            _suppress_sender(db, mail, OPT_OUT_REASONS[classification], "reply_unmatched")
    else:
        if classification in HUMAN_ANSWERS:
            _human_answer(db, classification, message, contact, now)
        elif classification in OPT_OUTS:
            _opt_out(db, mail, classification, message, contact, now)
        elif classification in HANDOFF:
            _handoff(db, reply, message, contact, now)
        elif classification == "uncertain":
            stop_agent_thread(db, contact, now)  # nobody knows what was meant: the owner reads it
        elif classification == "bounce":
            _bounce(db, reply, mail, message, contact, now)
    audit.record(
        db,
        actor=ACTOR,
        action="reply.received",
        entity="reply",
        entity_id=reply.id,
        details={
            "reply_id": reply.id,
            "message_id": reply.message_id,
            "contact_id": reply.contact_id,
            "classification": classification,
        },
    )
    log.info(
        "reply stored reply_id=%d classification=%s matched=%s",
        reply.id,
        classification,
        contact is not None,
    )
    return reply


def _mailbox_of(db: Session, contact: Contact) -> Mailbox:
    """The mailbox that wrote to the contact: its latest message's, else its campaign's."""
    mailbox_id = db.scalar(
        select(Message.mailbox_id)
        .where(Message.contact_id == contact.id)
        .order_by(Message.id.desc())
        .limit(1)
    )
    if mailbox_id is None:
        mailbox_id = db.get(Campaign, contact.campaign_id).mailbox_id
    return db.scalars(select(Mailbox).where(Mailbox.id == mailbox_id).with_for_update()).one()


def record_complaint(db: Session, *, contact_id: int, actor: str, now: datetime) -> None:
    """A spam complaint: suppress, stop the sequence, pause the mailbox and drop the level."""
    contact = db.get(Contact, contact_id)
    if contact.email is not None:
        suppress_opt_out(
            db, contact.email, reason="spam_complaint", source="complaint", actor=actor
        )
    stop_sequence(db, contact, "spam_complaint", now)
    mailbox = _mailbox_of(db, contact)
    mark_paused(mailbox, now)
    add_pause_reason(mailbox, "spam_complaint")
    audit.record(
        db,
        actor=actor,
        action="mailbox.paused",
        entity="mailbox",
        entity_id=mailbox.id,
        details={"mailbox_id": mailbox.id, "reason": "spam_complaint", "contact_id": contact.id},
    )
    autonomy.demote_both(db, DemotionCause.SPAM_COMPLAINT, actor=actor, now=now)
    log.warning("complaint recorded contact_id=%d mailbox_id=%d", contact.id, mailbox.id)


def message_hash(message_id: str) -> str:
    """A short stable name for a mail in logs and audit: its Message-ID is the only thing kept."""
    return hashlib.sha256(message_id.encode("utf-8", "replace")).hexdigest()[:16]


def record_mail_failure(
    db: Session, *, action: str, message_id: str, error: str, actor: str = ACTOR
) -> None:
    """Audit a mail the worker gave up on (`mail.rejected`, `mail.sent_skipped`), so it is findable.

    Only the hash of the Message-ID and the exception type: never an address, subject or file name.
    The caller commits, in its own transaction (the mail's own one has rolled back).
    """
    digest = message_hash(message_id)
    audit.record(
        db,
        actor=actor,
        action=action,
        entity="mail",
        entity_id=digest,
        details={"hash": digest, "error": error},
    )
    log.warning("%s hash=%s error=%s", action, digest, error)


def _is_ours(db: Session, message_id: str) -> bool:
    """Whether nod itself sent the mail with this id (its own or the provider's)."""
    variants = _id_variants(message_id)
    return variants != [] and (
        db.scalar(
            select(Message.id)
            .where(or_(Message.message_id_smtp.in_(variants), Message.provider_id.in_(variants)))
            .limit(1)
        )
        is not None
    )


def _reply_answered_by(db: Session, sent: SentMail) -> Reply | None:
    """The reply a mail from the sent folder answers: by In-Reply-To, else by the recipient.

    An In-Reply-To that names a reply decides alone, whatever its kind: if that reply is attended
    already there is nothing to do, and the recipient is not tried. Without one, the latest
    unattended conversational reply of the contact with that address.
    """
    variants = _id_variants(sent.in_reply_to)
    if variants:
        named = db.scalars(select(Reply).where(Reply.message_id_smtp.in_(variants))).first()
        if named is not None:
            return named
    address = normalize_email(sent.to_address)
    if not address:
        return None
    return db.scalars(
        select(Reply)
        .join(Contact, Contact.id == Reply.contact_id)
        .where(
            Contact.email == address,
            Reply.handled_at.is_(None),
            Reply.classification.in_(CONVERSATIONAL),
        )
        .order_by(Reply.received_at.desc(), Reply.id.desc())
        .limit(1)
    ).first()


def handle_sent(db: Session, sent: SentMail, now: datetime) -> bool:
    """A mail the owner sent from his own client answers a reply: mark it attended, stop the agent.

    True when a reply was newly marked attended. Mail nod sent itself, mail that answers no
    reply of ours (warm-up, personal) and a reply that is attended already change nothing. The
    caller commits.
    """
    if _is_ours(db, sent.message_id_smtp):
        return False
    reply = _reply_answered_by(db, sent)
    if reply is None or reply.handled_at is not None:
        return False
    mark_attended(db, reply.id, by=OWNER, actor=SENT_ACTOR, now=now)
    return True


class ReplyNotFound(LookupError):
    pass


def mark_attended(
    db: Session, reply_id: int, *, by: str = "manual", now: datetime, actor: str = ACTOR
) -> Reply:
    """Someone dealt with a reply by hand: record who, and the agent leaves the thread for good.

    Every older unattended `interested` reply of the same contact is attended with it: one answer
    to the thread covers them, the same rule as the agent's own answer, so no reminder
    goes on for a thread the owner has answered. Marking an attended reply again changes nothing.
    The
    caller commits.
    """
    reply = db.scalars(
        select(Reply)
        .where(Reply.id == reply_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if reply is None:
        raise ReplyNotFound(f"reply {reply_id} does not exist")
    if reply.handled_at is not None:
        return reply
    contact = None if reply.contact_id is None else db.get(Contact, reply.contact_id)
    for attended in (reply, *_older_interested(db, reply)):
        attended.handled_at = now
        attended.handled_by = by
        audit.record(
            db,
            actor=actor,
            action="reply.attended",
            entity="reply",
            entity_id=attended.id,
            details={"reply_id": attended.id, "by": by},
        )
        log.info("reply attended reply_id=%d by=%s", attended.id, by)
    if contact is not None:
        stop_agent_thread(db, contact, now)
    db.flush()
    return reply


def _older_interested(db: Session, reply: Reply) -> list[Reply]:
    """The contact's unattended interested replies received before (or with) this one."""
    if reply.contact_id is None:
        return []
    return list(
        db.scalars(
            select(Reply)
            .where(
                Reply.contact_id == reply.contact_id,
                Reply.id != reply.id,
                Reply.handled_at.is_(None),
                Reply.classification == "interested",
                Reply.received_at <= reply.received_at,
            )
            .order_by(Reply.id)
            .with_for_update()
        )
    )
