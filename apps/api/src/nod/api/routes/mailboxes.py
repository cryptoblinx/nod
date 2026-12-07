from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.orm import Session

from nod import clock
from nod.adapters.sender import (
    AssistantNameMissing,
    DemoDataPresent,
    LiveSenderUnavailable,
    LiveSendingLocked,
    PostalAddressPlaceholder,
    UnsubscribeBaseNotPublic,
    UnsubscribeBaseUnsafe,
)
from nod.api.deps import (
    Auth,
    AuthContext,
    DbSession,
    EmailAddress,
    MessageId,
    NoNulStr,
    RowId,
)
from nod.db.models import Mailbox, Message
from nod.domain import mailboxes
from nod.domain.legal.postal import MAX_POSTAL_ADDRESS_CHARS, footer_address_problem
from nod.domain.scheduling import MAILBOX_MAX_DAILY
from nod.domain.sending import uncertain
from nod.domain.sending.live_check import live_checklist

router = APIRouter(prefix="/api", tags=["mailboxes"])

DEMO_DATA = (
    "This database holds the demo data. Start again with an empty database before sending for real."
)
LOCKED = (
    "Live sending stays locked until G1-G6 are done, or until NOD_TEST_RECIPIENTS names the test"
    " addresses."
)
NO_SENDER = "No live sender is configured yet."
POSTAL_PLACEHOLDER = (
    "Live sending needs the real postal address in NOD_POSTAL_ADDRESS (no <placeholders>)."
)
NO_ASSISTANT_NAME = (
    "Live sending needs your name in NOD_OWNER_NAME and an assistant name for this mailbox in"
    " NOD_ASSISTANT_NAME."
)
UNSAFE_BASE = "Live sending needs a public https unsubscribe address (NOD_UNSUBSCRIBE_BASE_URL)."
NOT_PUBLIC = (
    "Live sending needs the unsubscribe address (NOD_UNSUBSCRIBE_BASE_URL) on the public host"
    " (NOD_PUBLIC_HOST)."
)

Name = Annotated[NoNulStr, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Zone = Annotated[NoNulStr, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
DailyLimit = Annotated[int, Field(ge=1, le=MAILBOX_MAX_DAILY)]
Spacing = Annotated[int, Field(ge=0, le=1_440)]


class MailboxStatusOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sent_today: int
    cap_today: int
    ramping: bool
    send_status: str
    read_status: str
    pause_reason: str | None
    send_mode: str


class ModeChangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    at: datetime
    actor: str
    from_mode: str | None
    to_mode: str | None


class MailboxOut(BaseModel):
    id: int
    address: str
    display_name: str
    domain: str
    provider: str
    timezone: str
    daily_limit: int
    spacing_minutes: int
    send_mode: str
    ramp_start: date | None
    # When the reader last wrote its cursor, and whether it keeps a Sent-folder cursor; never
    # the cursor values themselves.
    last_read_at: datetime | None
    reads_sent_folder: bool
    status: MailboxStatusOut
    # Who last changed the send mode, so a mailbox that went quiet says why.
    mode_changed: ModeChangeOut | None


class UncertainOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    contact_name: str | None
    company: str | None
    subject: str
    scheduled_for: datetime | None
    updated_at: datetime
    kind: str


class SettledOut(BaseModel):
    """A message the owner settled by hand, with the state it is in now."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    kind: str
    sent_at: datetime | None


class MailboxIn(BaseModel):
    address: EmailAddress
    display_name: Name
    provider: Name
    domain: Annotated[NoNulStr, StringConstraints(strip_whitespace=True, max_length=253)] = ""
    # Left out, the operator's zone (NOD_TIMEZONE).
    timezone: Zone | None = None
    daily_limit: DailyLimit = 30
    spacing_minutes: Spacing = 5
    send_mode: Annotated[NoNulStr, StringConstraints(max_length=16)] = "disabled"


class MailboxPatch(BaseModel):
    """A null or missing field means no change; the address and domain never change."""

    model_config = ConfigDict(extra="forbid")

    display_name: Name | None = None
    provider: Name | None = None
    timezone: Zone | None = None
    daily_limit: DailyLimit | None = None
    spacing_minutes: Spacing | None = None
    send_mode: Literal["disabled", "dry_run", "live"] | None = None
    # Only "ok": the owner resumes a mailbox the system paused; he never pauses it from here.
    send_status: Literal["ok"] | None = None


class FooterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    company: str
    postal_address: str
    body: str
    effective_from: datetime
    created_at: datetime


class FooterIn(BaseModel):
    company: Name
    # Left out, the address comes from NOD_POSTAL_ADDRESS; present, it must be a real one.
    postal_address: (
        Annotated[
            NoNulStr,
            StringConstraints(
                strip_whitespace=True, min_length=1, max_length=MAX_POSTAL_ADDRESS_CHARS
            ),
        ]
        | None
    ) = None
    body: Annotated[NoNulStr, StringConstraints(min_length=1, max_length=2000)]


def _out(db: Session, mailbox: Mailbox) -> MailboxOut:
    status = mailboxes.mailbox_status(db, mailbox, clock.now())
    return MailboxOut(
        id=mailbox.id,
        address=mailbox.address,
        display_name=mailbox.display_name,
        domain=mailbox.domain,
        provider=mailbox.provider,
        timezone=mailbox.timezone,
        daily_limit=mailbox.daily_limit,
        spacing_minutes=mailbox.spacing_minutes,
        send_mode=mailbox.send_mode,
        ramp_start=mailbox.ramp_start,
        last_read_at=mailbox.read_cursor_at,
        reads_sent_folder=mailbox.sent_cursor is not None,
        status=MailboxStatusOut.model_validate(status),
        mode_changed=_mode_change(db, mailbox.id),
    )


def _mode_change(db: Session, mailbox_id: int) -> ModeChangeOut | None:
    change = mailboxes.last_mode_change(db, mailbox_id)
    return None if change is None else ModeChangeOut.model_validate(change)


@router.get("/mailboxes")
def list_mailboxes(db: DbSession, _auth: Auth) -> list[MailboxOut]:
    return [_out(db, mailbox) for mailbox in mailboxes.list_mailboxes(db)]


@router.post("/mailboxes", status_code=201)
def create_mailbox(body: MailboxIn, db: DbSession, auth: Auth) -> MailboxOut:
    try:
        mailbox = mailboxes.create_mailbox(
            db, mailboxes.MailboxInput(**body.model_dump(exclude_none=True)), actor=auth.actor
        )
    except mailboxes.MailboxExists as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return _out(db, mailbox)


@router.patch("/mailboxes/{mailbox_id}")
def update_mailbox(
    mailbox_id: RowId, body: MailboxPatch, db: DbSession, auth: Auth, request: Request
) -> MailboxOut:
    try:
        mailbox = mailboxes.update_mailbox(
            db,
            mailbox_id,
            body.model_dump(exclude_none=True),
            actor=auth.actor,
            now=clock.now(),
            unsubscribe_base_url=request.app.state.settings.unsubscribe_base_url,
            settings=request.app.state.settings,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Unknown mailbox.") from exc
    except UnsubscribeBaseNotPublic as exc:
        raise HTTPException(status_code=409, detail=NOT_PUBLIC) from exc
    except UnsubscribeBaseUnsafe as exc:
        raise HTTPException(status_code=409, detail=UNSAFE_BASE) from exc
    except PostalAddressPlaceholder as exc:
        raise HTTPException(status_code=409, detail=POSTAL_PLACEHOLDER) from exc
    except AssistantNameMissing as exc:
        raise HTTPException(status_code=409, detail=NO_ASSISTANT_NAME) from exc
    except DemoDataPresent as exc:
        raise HTTPException(status_code=409, detail=DEMO_DATA) from exc
    except LiveSendingLocked as exc:
        raise HTTPException(status_code=409, detail=LOCKED) from exc
    except LiveSenderUnavailable as exc:
        raise HTTPException(status_code=409, detail=NO_SENDER) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return _out(db, mailbox)


@router.post("/mailboxes/{mailbox_id}/resume")
def resume_mailbox(mailbox_id: RowId, db: DbSession, auth: Auth) -> MailboxOut:
    """The owner sends again from a mailbox the system paused; one that is `ok` is left alone."""
    try:
        mailbox = mailboxes.resume_mailbox(db, mailbox_id, actor=auth.actor, now=clock.now())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Unknown mailbox.") from exc
    db.commit()
    return _out(db, mailbox)


@router.get("/footers")
def list_footers(db: DbSession, _auth: Auth) -> list[FooterOut]:
    return [FooterOut.model_validate(footer) for footer in mailboxes.list_footers(db)]


class FooterAddressOut(BaseModel):
    """NOD_POSTAL_ADDRESS as configured: a postal address printed in every email, not a secret."""

    address: str | None
    valid: bool


@router.get("/footers/address")
def footer_address(_auth: Auth, request: Request) -> FooterAddressOut:
    """What an empty address field in the footer form stands for, so the owner sees it before
    saving."""
    configured = request.app.state.settings.postal_address
    return FooterAddressOut(address=configured, valid=footer_address_problem(configured) is None)


@router.post("/footers", status_code=201)
def create_footer(body: FooterIn, db: DbSession, auth: Auth, request: Request) -> FooterOut:
    try:
        footer = mailboxes.create_footer(
            db,
            company=body.company,
            postal_address=body.postal_address,
            settings_address=request.app.state.settings.postal_address,
            body=body.body,
            actor=auth.actor,
            now=clock.now(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return FooterOut.model_validate(footer)


class LiveCheckOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    status: Literal["ok", "missing", "warning"]
    text: str


@router.get("/mailboxes/{mailbox_id}/live-check")
def live_check(
    mailbox_id: RowId, db: DbSession, _auth: Auth, request: Request
) -> list[LiveCheckOut]:
    """What live needs for this mailbox, piece by piece; whether each is there, never its value."""
    mailbox = db.get(Mailbox, mailbox_id)
    if mailbox is None:
        raise HTTPException(status_code=404, detail="Unknown mailbox.")
    checks = live_checklist(db, mailbox, request.app.state.settings, clock.now())
    return [LiveCheckOut.model_validate(check) for check in checks]


@router.get("/mailboxes/{mailbox_id}/uncertain")
def list_uncertain(mailbox_id: RowId, db: DbSession, _auth: Auth) -> list[UncertainOut]:
    if db.get(Mailbox, mailbox_id) is None:
        raise HTTPException(status_code=404, detail="Unknown mailbox.")
    return [UncertainOut.model_validate(row) for row in uncertain.list_uncertain(db, mailbox_id)]


def _settle(
    db: Session, settle: Callable[..., Message], message_id: int, auth: AuthContext
) -> SettledOut:
    try:
        message = settle(db, message_id, actor=auth.actor, now=clock.now())
    except uncertain.MessageNotFound as exc:
        raise HTTPException(status_code=404, detail="Unknown message.") from exc
    except uncertain.NotUncertain as exc:
        raise HTTPException(
            status_code=409, detail="This email is not waiting for a decision."
        ) from exc
    db.commit()
    return SettledOut.model_validate(message)


@router.post("/messages/{message_id}/confirm-sent")
def confirm_sent(message_id: MessageId, db: DbSession, auth: Auth) -> SettledOut:
    """The owner found the mail in the Sent folder: it counts as sent."""
    return _settle(db, uncertain.confirm_sent, message_id, auth)


@router.post("/messages/{message_id}/not-sent")
def not_sent(message_id: MessageId, db: DbSession, auth: Auth) -> SettledOut:
    """The mail never left: back to review, unapproved, with the day's slot returned."""
    return _settle(db, uncertain.not_sent, message_id, auth)
