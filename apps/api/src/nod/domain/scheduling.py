"""When an approved email goes out: the recipient's business window, the mailbox's pace and caps.

Approving never sends. `schedule` only picks the instant (`scheduled_for`) inside the campaign's
window, in the recipient's time zone, spaced from the mailbox's other mail and under its daily cap.
The daily cap is 20 during the first four weeks of the mailbox's ramp, then its own limit. Send
counters turn over at the mailbox's local midnight, never at UTC midnight.

An answer to a reply (`kind = reply`) is outside all of that: it goes out when it is approved,
if it is a weekday between 08:00 and 17:00 for the recipient, else at the next 08:00 there, with
no spacing and no slot of the cold daily cap. The cold queue does not see replies either.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from nod.constants import COLD, REPLY
from nod.db.models import Campaign, Contact, Mailbox, Message, SendCounter
from nod.domain.us_timezones import recipient_timezone

log = logging.getLogger("nod.scheduling")

RAMP_DAYS = 28
RAMP_CAP = 20
# The most any mailbox may send in a day, ramp or not. The database
# CHECK ck_mailboxes_daily_limit_range holds the same number.
MAILBOX_MAX_DAILY = 30
MAX_SEARCH_DAYS = 14
SCHEDULED_STATES = ("scheduled", "sending")


class NoSlot(ValueError):
    """No instant inside the window, the spacing and the cap within MAX_SEARCH_DAYS."""


@dataclass(frozen=True)
class Window:
    """The hours of the day (in the recipient's zone) and ISO weekdays (1 = Monday) to send in."""

    start: time
    end: time
    weekdays: frozenset[int]


# Nobody writes to a person at night: an answer waits until the next weekday morning.
REPLY_WINDOW = Window(time(8), time(17), frozenset({1, 2, 3, 4, 5}))


def recipient_window(
    campaign: Campaign, contact: Contact, kind: str = COLD
) -> tuple[ZoneInfo, Window]:
    """The recipient's time zone and the sending window in it: the campaign's, or the reply one."""
    zone = recipient_timezone(contact.country, contact.us_state, campaign.default_timezone)
    if kind == REPLY:
        return zone, REPLY_WINDOW
    window = Window(campaign.window_start, campaign.window_end, frozenset(campaign.weekdays))
    return zone, window


def in_window(now: datetime, zone: ZoneInfo, window: Window) -> bool:
    """Whether `now` is on a sending weekday and inside the window's hours, in that zone."""
    local = now.astimezone(zone)
    return local.isoweekday() in window.weekdays and window.start <= local.time() < window.end


def mailbox_local_date(mailbox_tz: str, instant: datetime) -> date:
    """The calendar day the instant falls on in the mailbox's own zone."""
    return instant.astimezone(ZoneInfo(mailbox_tz)).date()


def day_cap(mailbox: Mailbox, local_date: date) -> int:
    """Sends allowed on a mailbox-local day.

    Through the ramp it is 20, or the mailbox's own limit when that is lower; after the ramp it is
    the limit, never above MAILBOX_MAX_DAILY. A mailbox with no `ramp_start` has not sent live
    yet, so it is still in its ramp.
    """
    if mailbox.ramp_start is None:
        return min(RAMP_CAP, mailbox.daily_limit)
    if local_date < mailbox.ramp_start + timedelta(days=RAMP_DAYS):
        return min(RAMP_CAP, mailbox.daily_limit)
    return min(mailbox.daily_limit, MAILBOX_MAX_DAILY)


def next_slot(
    *,
    now: datetime,
    recipient_tz: ZoneInfo,
    window: Window,
    mailbox_tz: ZoneInfo,
    taken: Sequence[datetime],
    spacing: timedelta,
    cap_for: Callable[[date], int],
) -> datetime:
    """The first free instant (UTC) in the window, after `now`, the spacing and under the cap."""
    first_day = now.astimezone(recipient_tz).date()
    for offset in range(MAX_SEARCH_DAYS):
        day = first_day + timedelta(days=offset)
        if day.isoweekday() not in window.weekdays:
            continue
        opens = datetime.combine(day, window.start, tzinfo=recipient_tz)
        closes = datetime.combine(day, window.end, tzinfo=recipient_tz)
        day_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=recipient_tz)
        candidate = max(now, opens)
        earlier = [instant for instant in taken if instant < day_end]
        if earlier:
            candidate = max(candidate, max(earlier) + spacing)
        if candidate >= closes:
            continue
        local_day = candidate.astimezone(mailbox_tz).date()
        used = sum(1 for instant in taken if instant.astimezone(mailbox_tz).date() == local_day)
        if used < cap_for(local_day):
            return candidate.astimezone(UTC)
    raise NoSlot(f"no free slot in the next {MAX_SEARCH_DAYS} days")


def next_reply_slot(*, now: datetime, recipient_tz: ZoneInfo) -> datetime:
    """`now` when it is inside the reply window for the recipient, else the next opening (UTC)."""
    first_day = now.astimezone(recipient_tz).date()
    for offset in range(MAX_SEARCH_DAYS):
        day = first_day + timedelta(days=offset)
        if day.isoweekday() not in REPLY_WINDOW.weekdays:
            continue
        opens = datetime.combine(day, REPLY_WINDOW.start, tzinfo=recipient_tz)
        closes = datetime.combine(day, REPLY_WINDOW.end, tzinfo=recipient_tz)
        candidate = max(now, opens)
        if candidate < closes:
            return candidate.astimezone(UTC)
    raise NoSlot(f"no reply window in the next {MAX_SEARCH_DAYS} days")


def replies_sent_today(db: Session, mailbox: Mailbox, now: datetime, *, other_than: int) -> int:
    """Answers to replies this mailbox has spent on its local day: sent, on the wire, or unclear.

    The mailbox row is locked by the caller, so a claim committed before this one is counted.
    """
    tz = ZoneInfo(mailbox.timezone)
    today = now.astimezone(tz).date()
    day_start = datetime.combine(today, time.min, tzinfo=tz)
    day_end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=tz)
    return (
        db.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.mailbox_id == mailbox.id,
                Message.kind == REPLY,
                Message.id != other_than,
                or_(
                    and_(
                        Message.status == "sent",
                        Message.sent_at >= day_start,
                        Message.sent_at < day_end,
                    ),
                    Message.status == "sending",
                    and_(
                        Message.status == "uncertain",
                        Message.updated_at >= day_start,
                        Message.updated_at < day_end,
                    ),
                ),
            )
        )
        or 0
    )


def _taken_instants(
    db: Session, mailbox: Mailbox, message: Message, now: datetime
) -> list[datetime]:
    """Instants this mailbox already spent: scheduled or sending mail, and what it sent today."""
    tz = ZoneInfo(mailbox.timezone)
    today = now.astimezone(tz).date()
    day_start = datetime.combine(today, time.min, tzinfo=tz)
    day_end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=tz)
    scheduled = db.scalars(
        select(Message.scheduled_for).where(
            Message.mailbox_id == mailbox.id,
            Message.kind == COLD,
            Message.id != message.id,
            Message.status.in_(SCHEDULED_STATES),
            Message.scheduled_for.is_not(None),
        )
    )
    sent = db.scalars(
        select(Message.sent_at).where(
            Message.mailbox_id == mailbox.id,
            Message.kind == COLD,
            Message.id != message.id,
            Message.sent_at >= day_start,
            Message.sent_at < day_end,
        )
    )
    return [*scheduled, *sent]


def schedule(db: Session, message: Message, now: datetime) -> datetime:
    """Give the message its send instant and mark it `scheduled`; the caller commits.

    The mailbox row is locked so two approvals cannot pick the same slot. Approval columns are the
    caller's business and are not touched here.
    """
    mailbox = db.scalars(
        select(Mailbox).where(Mailbox.id == message.mailbox_id).with_for_update()
    ).one()
    campaign = db.get(Campaign, message.campaign_id)
    contact = db.get(Contact, message.contact_id)
    zone, window = recipient_window(campaign, contact, message.kind)
    if message.kind == REPLY:
        instant = next_reply_slot(now=now, recipient_tz=zone)
    else:
        instant = next_slot(
            now=now,
            recipient_tz=zone,
            window=window,
            mailbox_tz=ZoneInfo(mailbox.timezone),
            taken=_taken_instants(db, mailbox, message, now),
            spacing=timedelta(minutes=mailbox.spacing_minutes),
            cap_for=lambda local_date: day_cap(mailbox, local_date),
        )
    message.scheduled_for = instant
    message.status = "scheduled"
    db.flush()
    log.info("scheduled message_id=%d mailbox_id=%d", message.id, mailbox.id)
    return instant


def increment_counter(db: Session, mailbox_id: int, local_date: date) -> int:
    """Count one more send on the mailbox's local day and return the day's new total."""
    statement = insert(SendCounter).values(mailbox_id=mailbox_id, local_date=local_date, sent=1)
    return db.scalars(
        statement.on_conflict_do_update(
            index_elements=[SendCounter.mailbox_id, SendCounter.local_date],
            set_={"sent": SendCounter.sent + 1},
        ).returning(SendCounter.sent)
    ).one()


def refund_counter(db: Session, mailbox_id: int, local_date: date) -> None:
    """Give one send back (a send that failed after being counted); never goes below zero."""
    db.execute(
        update(SendCounter)
        .where(SendCounter.mailbox_id == mailbox_id, SendCounter.local_date == local_date)
        .values(sent=func.greatest(SendCounter.sent - 1, 0))
    )


def counter_value(db: Session, mailbox_id: int, local_date: date) -> int:
    """Sends counted on the mailbox's local day; 0 when nothing has been counted."""
    return (
        db.scalar(
            select(SendCounter.sent).where(
                SendCounter.mailbox_id == mailbox_id, SendCounter.local_date == local_date
            )
        )
        or 0
    )
