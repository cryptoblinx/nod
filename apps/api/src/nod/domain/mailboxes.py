"""Mailboxes, their live status, and the versioned legal footer. Callers commit.

A mailbox is created `disabled` or `dry_run` only, and a mode change goes through `set_send_mode`,
which refuses `live` in this phase. A footer is never edited: a change is a new version.
Audit and logs carry ids and field names, never an address or a footer text.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod.config import Settings
from nod.db.models import AuditEvent, Footer, Mailbox
from nod.domain import audit, operator
from nod.domain.legal.addresses import is_valid_address
from nod.domain.legal.footer import REQUIRED_PLACEHOLDERS, unsubscribe_line_has_words
from nod.domain.legal.postal import footer_address_problem, is_placeholder
from nod.domain.legal.suppression import normalize_email
from nod.domain.scheduling import (
    MAILBOX_MAX_DAILY,
    RAMP_DAYS,
    counter_value,
    day_cap,
    mailbox_local_date,
)
from nod.domain.sending.mode import set_send_mode

log = logging.getLogger("nod.mailboxes")

CREATABLE_MODES = ("disabled", "dry_run")
POSTAL_ADDRESS_REFUSED = (
    "The footer needs a real postal address: send one, or set NOD_POSTAL_ADDRESS"
    " (no <placeholders>)."
)
POSTAL_ADDRESS_INCOMPLETE = (
    "The footer's postal address must be a full address with street and ZIP, for example"
    " 100 Main Street, Austin, TX 78701. Leave the field empty to use NOD_POSTAL_ADDRESS."
)
UNSUBSCRIBE_WORDS_MISSING = (
    "Put words next to the unsubscribe link that say what it is for, on the same line,"
    " for example: To stop these emails: {unsubscribe_url}"
)
# The only state the owner may set: back to sending. Pausing is the system's (health, errors).
RESUME_FIELD = "send_status"
SENDING_OK = "ok"
EDITABLE_FIELDS = (
    "display_name",
    "provider",
    "timezone",
    "daily_limit",
    "spacing_minutes",
)


class MailboxExists(ValueError):
    pass


@dataclass(frozen=True)
class MailboxInput:
    address: str
    display_name: str
    provider: str
    domain: str = ""
    timezone: str = field(default_factory=operator.timezone_name)
    daily_limit: int = 30
    spacing_minutes: int = 5
    send_mode: str = "disabled"


@dataclass(frozen=True)
class MailboxStatus:
    sent_today: int
    cap_today: int
    ramping: bool
    send_status: str
    read_status: str
    pause_reason: str | None
    send_mode: str


def _check_zone(zone: str) -> None:
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Unknown time zone.") from exc


def _check_display_name(name: str) -> None:
    # The name goes into the From header: a line break there would break every email built.
    if "\r" in name or "\n" in name:
        raise ValueError("The display name must be a single line.")


def _check_numbers(daily_limit: int, spacing_minutes: int) -> None:
    if not 1 <= daily_limit <= MAILBOX_MAX_DAILY:
        raise ValueError(f"The daily limit must be between 1 and {MAILBOX_MAX_DAILY}.")
    if spacing_minutes < 0:
        raise ValueError("The spacing in minutes cannot be negative.")


def create_mailbox(db: Session, data: MailboxInput, *, actor: str) -> Mailbox:
    if data.send_mode not in CREATABLE_MODES:
        raise ValueError("A new mailbox starts disabled or in dry run.")
    if not is_valid_address(normalize_email(data.address)):
        raise ValueError("Enter a valid mailbox address.")
    address = normalize_email(data.address)
    domain = address.partition("@")[2]
    _check_zone(data.timezone)
    _check_numbers(data.daily_limit, data.spacing_minutes)
    if not data.display_name.strip() or not data.provider.strip():
        raise ValueError("A mailbox needs a display name and a provider.")
    _check_display_name(data.display_name)
    if db.scalar(select(Mailbox.id).where(Mailbox.address == address)) is not None:
        raise MailboxExists("A mailbox with that address already exists.")
    mailbox = Mailbox(
        address=address,
        display_name=data.display_name.strip(),
        domain=normalize_email(data.domain) or domain,
        provider=data.provider.strip(),
        timezone=data.timezone,
        daily_limit=data.daily_limit,
        spacing_minutes=data.spacing_minutes,
        send_mode=data.send_mode,
    )
    db.add(mailbox)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="mailbox.created",
        entity="mailbox",
        entity_id=mailbox.id,
        details={"mailbox_id": mailbox.id, "send_mode": mailbox.send_mode},
    )
    log.info("mailbox created mailbox_id=%d", mailbox.id)
    return mailbox


def update_mailbox(
    db: Session,
    mailbox_id: int,
    changes: dict[str, Any],
    *,
    actor: str,
    now: datetime,
    unsubscribe_base_url: str,
    settings: Settings | None = None,
) -> Mailbox:
    """Apply a partial change. `send_mode` raises LiveSendingLocked/LiveSenderUnavailable for live.

    LookupError when the mailbox is unknown; ValueError for a field that cannot change.
    """
    mailbox = db.get(Mailbox, mailbox_id)
    if mailbox is None:
        raise LookupError("Unknown mailbox.")
    unknown = set(changes) - {*EDITABLE_FIELDS, "send_mode", RESUME_FIELD}
    if unknown:
        raise ValueError(f"These fields cannot be changed: {', '.join(sorted(unknown))}.")
    if RESUME_FIELD in changes and changes[RESUME_FIELD] != SENDING_OK:
        raise ValueError("A mailbox can only be set back to ok; the system pauses it.")
    plain = {name: changes[name] for name in EDITABLE_FIELDS if name in changes}
    if "timezone" in plain:
        _check_zone(plain["timezone"])
    if "display_name" in plain:
        _check_display_name(plain["display_name"])
    _check_numbers(
        plain.get("daily_limit", mailbox.daily_limit),
        plain.get("spacing_minutes", mailbox.spacing_minutes),
    )
    if "send_mode" in changes and (
        changes["send_mode"] != mailbox.send_mode or changes["send_mode"] == "live"
    ):
        # Before any write, so a refused mode leaves every other field untouched.
        set_send_mode(
            db,
            mailbox_id,
            changes["send_mode"],
            actor=actor,
            unsubscribe_base_url=unsubscribe_base_url,
            settings=settings,
        )
    if plain:
        for name, value in plain.items():
            setattr(mailbox, name, value)
        audit.record(
            db,
            actor=actor,
            action="mailbox.updated",
            entity="mailbox",
            entity_id=mailbox.id,
            details={"mailbox_id": mailbox.id, "changed": sorted(plain)},
        )
    if RESUME_FIELD in changes:
        _resume(db, mailbox, actor, now)
    db.flush()
    return mailbox


def _resume(db: Session, mailbox: Mailbox, actor: str, now: datetime) -> None:
    """The owner sends again from a paused mailbox. The send level is not promoted back by this.

    `resumed_at` marks the moment: health only counts sends after it, so the bounces that
    paused the mailbox do not pause it again.
    """
    if mailbox.send_status == SENDING_OK:
        return
    was = mailbox.pause_reason
    mailbox.send_status = SENDING_OK
    mailbox.resumed_at = now
    mailbox.pause_reason = None
    mailbox.paused_at = None
    mailbox.consecutive_send_errors = 0
    audit.record(
        db,
        actor=actor,
        action="mailbox.resumed",
        entity="mailbox",
        entity_id=mailbox.id,
        details={"mailbox_id": mailbox.id, "was": was},
    )
    log.info("mailbox resumed mailbox_id=%d", mailbox.id)


def resume_mailbox(db: Session, mailbox_id: int, *, actor: str, now: datetime) -> Mailbox:
    """Resume a mailbox under lock; one that is already `ok` is left alone (no second audit).

    LookupError when the mailbox does not exist.
    """
    mailbox = db.scalars(select(Mailbox).where(Mailbox.id == mailbox_id).with_for_update()).first()
    if mailbox is None:
        raise LookupError("Unknown mailbox.")
    _resume(db, mailbox, actor, now)
    db.flush()
    return mailbox


def reading_mailbox(db: Session) -> Mailbox | None:
    """The mailbox the dry-run reader keeps its cursors on: the lowest-id one not `disabled`.

    The dry-run reader has one folder for every mailbox, so its place is kept on that one. The
    Graph and Gmail readers do not use this: each mailbox has its own reader and its own cursors
    (worker/readers.py).
    """
    return db.scalars(
        select(Mailbox).where(Mailbox.send_mode != "disabled").order_by(Mailbox.id).limit(1)
    ).first()


@dataclass(frozen=True)
class ModeChange:
    at: datetime
    actor: str
    from_mode: str | None
    to_mode: str | None


def last_mode_change(db: Session, mailbox_id: int) -> ModeChange | None:
    """Who last changed this mailbox's send mode, when, and from what to what."""
    event = db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.action == "mailbox.send_mode",
            AuditEvent.entity == "mailbox",
            AuditEvent.entity_id == str(mailbox_id),
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
    ).one_or_none()
    if event is None:
        return None
    return ModeChange(
        at=event.at,
        actor=event.actor,
        from_mode=event.details.get("from"),
        to_mode=event.details.get("to"),
    )


def list_mailboxes(db: Session) -> list[Mailbox]:
    return list(db.scalars(select(Mailbox).order_by(Mailbox.id)))


def mailbox_status(db: Session, mailbox: Mailbox, now: datetime) -> MailboxStatus:
    """Today's sends (on the mailbox's own calendar day), today's cap and whether it is ramping."""
    today = mailbox_local_date(mailbox.timezone, now)
    ramping = mailbox.ramp_start is None or today < mailbox.ramp_start + timedelta(days=RAMP_DAYS)
    return MailboxStatus(
        sent_today=counter_value(db, mailbox.id, today),
        cap_today=day_cap(mailbox, today),
        ramping=ramping,
        send_status=mailbox.send_status,
        read_status=mailbox.read_status,
        pause_reason=mailbox.pause_reason,
        send_mode=mailbox.send_mode,
    )


def list_footers(db: Session) -> list[Footer]:
    return list(db.scalars(select(Footer).order_by(Footer.version.desc())))


def create_footer(
    db: Session,
    *,
    company: str,
    postal_address: str | None,
    settings_address: str | None,
    body: str,
    actor: str,
    now: datetime,
) -> Footer:
    """The next footer version, in force from `now`. Versions are never edited or removed.

    The address is the one given, else NOD_POSTAL_ADDRESS; none, or one holding a <marker> or
    [marker], is refused with a message that does not repeat it.
    """
    missing = [name for name in REQUIRED_PLACEHOLDERS if name not in body]
    if missing:
        raise ValueError(f"The footer body must contain {', '.join(missing)}.")
    if not unsubscribe_line_has_words(body):
        raise ValueError(UNSUBSCRIBE_WORDS_MISSING)
    address = postal_address if postal_address is not None else settings_address
    if is_placeholder(address):
        raise ValueError(POSTAL_ADDRESS_REFUSED)
    if footer_address_problem(address) is not None:
        raise ValueError(POSTAL_ADDRESS_INCOMPLETE)
    if not company.strip():
        raise ValueError("The footer needs a company name.")
    version = (db.scalar(select(func.max(Footer.version))) or 0) + 1
    footer = Footer(
        version=version,
        company=company.strip(),
        postal_address=(address or "").strip(),
        body=body,
        effective_from=now,
    )
    db.add(footer)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="footer.created",
        entity="footer",
        entity_id=footer.id,
        details={"footer_id": footer.id, "version": version},
    )
    return footer
