"""Mailbox health: hard bounces and the bounce rate over a week pause the mailbox.

Two hard bounces in the mailbox's local day pause it. So does a bounce rate over 3 % of the last
seven local days, but only once the week holds at least 34 sends: one bounce in a small sample is
noise and is only logged. Both counts start at the last resume, so a resumed mailbox is not paused
again by the bounces that came before. Logs and audit carry ids, counts and codes only.
"""

import logging
from collections.abc import Sequence
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod.constants import SYSTEM_ACTOR
from nod.db.models import Mailbox, Message
from nod.domain import audit, autonomy
from nod.domain.autonomy import DemotionCause
from nod.domain.pause_reasons import add_pause_reason, mark_paused
from nod.domain.scheduling import mailbox_local_date

log = logging.getLogger("nod.health")

BOUNCE_RATE_LIMIT = Decimal("0.03")
HARD_BOUNCES_PER_DAY = 2
MIN_SAMPLE_7D = 34
WINDOW_DAYS = 7
PAUSE_REASON = "bounces"
REPAIRABLE_REASONS = ("send_errors", PAUSE_REASON)


def _counts_since(db: Session, mailbox: Mailbox, start: datetime, end: datetime) -> tuple[int, int]:
    """(sent, bounced) among the mailbox's sends in [start, end), after its last resume."""
    # A send-time rejection has no `sent_at`: its instant is when the row was last written.
    happened = func.coalesce(Message.sent_at, Message.updated_at)
    conditions = [
        Message.mailbox_id == mailbox.id,
        Message.status.in_(("sent", "bounced")),
        happened >= start,
        happened < end,
    ]
    if mailbox.resumed_at is not None:
        conditions.append(happened > mailbox.resumed_at)
    sent, bounced = db.execute(
        select(
            func.count(Message.id),
            func.count(Message.id).filter(Message.status == "bounced"),
        ).where(*conditions)
    ).one()
    return sent, bounced


def _window(mailbox: Mailbox, now: datetime, days: int) -> tuple[datetime, datetime]:
    """From the start of the local day `days - 1` days back to the end of today (local)."""
    zone = ZoneInfo(mailbox.timezone)
    today = mailbox_local_date(mailbox.timezone, now)
    start = datetime.combine(today - timedelta(days=days - 1), time.min, tzinfo=zone)
    end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=zone)
    return start, end


def _pause(db: Session, mailbox: Mailbox, sent: int, bounced: int, now: datetime) -> None:
    mark_paused(mailbox, now)
    add_pause_reason(mailbox, PAUSE_REASON)
    audit.record(
        db,
        actor=SYSTEM_ACTOR,
        action="mailbox.paused",
        entity="mailbox",
        entity_id=mailbox.id,
        details={
            "mailbox_id": mailbox.id,
            "reason": PAUSE_REASON,
            "sent": sent,
            "bounced": bounced,
        },
    )
    autonomy.demote_both(db, DemotionCause.BOUNCES_OVER_3, actor=SYSTEM_ACTOR, now=now)
    log.warning(
        "mailbox paused for bounces mailbox_id=%d sent=%d bounced=%d", mailbox.id, sent, bounced
    )


def _should_pause(db: Session, mailbox: Mailbox, now: datetime) -> tuple[bool, int, int]:
    """Whether the mailbox's bounces call for a pause, with the (sent, bounced) that decided it."""
    sent_day, bounced_day = _counts_since(db, mailbox, *_window(mailbox, now, 1))
    if bounced_day >= HARD_BOUNCES_PER_DAY:
        return True, sent_day, bounced_day
    sent_week, bounced_week = _counts_since(db, mailbox, *_window(mailbox, now, WINDOW_DAYS))
    over_rate = (
        sent_week >= MIN_SAMPLE_7D
        and Decimal(bounced_week) / Decimal(sent_week) > BOUNCE_RATE_LIMIT
    )
    if over_rate:
        return True, sent_week, bounced_week
    if bounced_week:
        # Debug, not info: the check runs hourly and the same counts would repeat every time.
        log.debug(
            "bounces seen, no pause mailbox_id=%d sent=%d bounced=%d",
            mailbox.id,
            sent_week,
            bounced_week,
        )
    return False, sent_week, bounced_week


def _repair_level(db: Session, mailboxes: Sequence[Mailbox], now: datetime) -> None:
    """Safety net: a mailbox paused for errors or bounces never leaves the level at `autonomous`.

    The send path demotes after its result commits, in a second transaction; if that one is lost
    (a crash, a database error) the pause is already stored and this puts the level right.
    """
    broken = any(
        mailbox.send_status != "ok"
        and any(code in (mailbox.pause_reason or "") for code in REPAIRABLE_REASONS)
        for mailbox in mailboxes
    )
    levels = (
        autonomy.current(db, action).level
        for action in (autonomy.SEND_ACTION, autonomy.REPLY_ACTION)
    )
    if broken and autonomy.LEVEL_AUTONOMOUS in levels:
        autonomy.demote_both(db, DemotionCause.REPAIR, actor=SYSTEM_ACTOR, now=now)
        log.warning("autonomy levels repaired after a pause left one at autonomous")


def check_health(db: Session, now: datetime) -> dict[str, int]:
    """Pause every mailbox whose bounces call for it; flushes, never commits."""
    mailboxes = db.scalars(select(Mailbox).order_by(Mailbox.id).with_for_update()).all()
    paused = 0
    for mailbox in mailboxes:
        pause, sent, bounced = _should_pause(db, mailbox, now)
        if not pause:
            continue
        if mailbox.send_status == "paused" and PAUSE_REASON in (mailbox.pause_reason or ""):
            continue
        _pause(db, mailbox, sent, bounced, now)
        paused += 1
    _repair_level(db, mailboxes, now)
    db.flush()
    return {"checked": len(mailboxes), "paused": paused}
