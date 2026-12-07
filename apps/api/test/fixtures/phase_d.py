"""Builders for the results views: sends, replies, calls and meetings on invented data."""

import itertools
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from fixtures.pipeline import (
    make_campaign,
    make_contact,
    make_lead,
    make_mailbox,
    make_message,
)
from nod.db.models import (
    AgentCall,
    Campaign,
    Contact,
    Footer,
    Mailbox,
    Message,
    Outcome,
    Reply,
)

MADRID = ZoneInfo("Europe/Madrid")
_numbers = itertools.count(1)


def madrid_today() -> date:
    return datetime.now(MADRID).date()


def this_monday() -> date:
    return madrid_today() - timedelta(days=madrid_today().weekday())


def last_week() -> tuple[date, date]:
    """Monday and Sunday of the Madrid week that just ended."""
    monday = this_monday() - timedelta(days=7)
    return monday, monday + timedelta(days=6)


def week_id(monday: date) -> int:
    year, week, _ = monday.isocalendar()
    return int(f"{year}{week:02d}")


def at(day: date, hour: int = 12, minute: int = 0) -> datetime:
    """A Madrid wall-clock instant, as an aware datetime."""
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


def add_campaign(
    db: Session, playbook: str, *, status: str = "active", mailbox=None, name: str | None = None
) -> Campaign:
    campaign = make_campaign(
        db,
        mailbox=mailbox or make_mailbox(db),
        name=f"{playbook}-{next(_numbers)}",
        playbook=playbook,
    )
    if status != "active":
        campaign.status = status
    if name is not None:
        db.get(Mailbox, campaign.mailbox_id).display_name = name
    db.flush()
    return campaign


def add_send(
    db: Session,
    campaign: Campaign,
    footer: Footer,
    *,
    when: datetime | None = None,
    status: str = "sent",
    kind: str = "cold",
    approved_by: str = "owner",
) -> Message:
    """One message to a new contact; `sent` and `bounced` happen at `when` (now by default)."""
    number = next(_numbers)
    lead_id = make_lead(db, campaign=campaign, company=f"Brandco {number}").id
    contact = make_contact(
        db,
        campaign=campaign,
        lead_id=lead_id,
        email=f"owner{number}@brandco{number}.example.com",
    )
    message = make_message(db, contact=contact, footer=footer, approved_by=approved_by, kind=kind)
    sent_at = when or datetime.now(UTC)
    message.status = status
    if status == "sent":
        message.sent_at = sent_at
    elif status == "bounced":
        message.updated_at = sent_at
    db.flush()
    return message


def add_answer(
    db: Session,
    message: Message,
    footer: Footer,
    *,
    when: datetime | None = None,
    turn: int = 1,
) -> Message:
    """The agent's answer in the same thread: same contact, `kind = reply`, sent at `when`."""
    contact = db.get(Contact, message.contact_id)
    answer = make_message(
        db, contact=contact, footer=footer, step_number=turn, approved_by="owner", kind="reply"
    )
    answer.status = "sent"
    answer.sent_at = when or datetime.now(UTC)
    db.flush()
    return answer


def add_sends(db: Session, campaign: Campaign, footer: Footer, count: int) -> list[Message]:
    return [add_send(db, campaign, footer) for _ in range(count)]


def add_reply(
    db: Session, message: Message, classification: str, *, when: datetime | None = None
) -> Reply:
    reply = Reply(
        message_id=message.id,
        contact_id=message.contact_id,
        message_id_smtp=f"<reply{next(_numbers)}@brandco.example.com>",
        received_at=when or datetime.now(UTC),
        classification=classification,
        body="invented text",
    )
    db.add(reply)
    db.flush()
    return reply


def add_call(
    db: Session, message: Message | None, cost: str, *, when: datetime | None = None
) -> AgentCall:
    call = AgentCall(
        ts=when or datetime.now(UTC),
        model="dry_run",
        command="write_draft",
        message_id=message.id if message is not None else None,
        cost_usd=Decimal(cost),
        ok=True,
    )
    db.add(call)
    db.flush()
    return call


def add_meeting(db: Session, message: Message, day: date) -> Outcome:
    outcome = Outcome(message_id=message.id, kind="meeting", occurred_on=day, actor="test")
    db.add(outcome)
    db.flush()
    return outcome


def two_playbooks(
    db: Session, footer: Footer, *, first: int = 50, second: int = 50
) -> tuple[Campaign, Campaign, list[Message], list[Message]]:
    """Playbooks `pb-a` and `pb-b` with that many sent messages each and nothing else."""
    a, b = add_campaign(db, "pb-a"), add_campaign(db, "pb-b")
    return a, b, add_sends(db, a, footer, first), add_sends(db, b, footer, second)


def add_orphan_reply(db: Session, classification: str, *, when: datetime | None = None) -> Reply:
    """A reply that could not be matched to any of our messages or contacts."""
    reply = Reply(
        message_id=None,
        contact_id=None,
        message_id_smtp=f"<orphan{next(_numbers)}@brandco.example.com>",
        received_at=when or datetime.now(UTC),
        classification=classification,
        body="invented text",
    )
    db.add(reply)
    db.flush()
    return reply
