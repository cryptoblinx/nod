"""What the review screen shows: the messages waiting for the owner, today's counters and the
sample.

Read-only. Follow-ups come before first emails, and the oldest due day before the newest. In
`autonomous` the screen also shows the day's summary and the random sample of what went out
unreviewed.
`review_queue` is re-exported by `domain.review`. An answer the agent wrote to a reply is an item
too (`kind = reply`): it shows the signature block where a cold email shows its footer, and
the text of the reply it names (`thread_text`).
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from nod.constants import COLD, FIRST_STEP, REPLY
from nod.db.models import Campaign, Contact, Footer, Lead, Message, Reply
from nod.domain import autonomy, operator
from nod.domain.drafting.compose_candidates import (
    FOLLOW_UP_DAILY_CAP,
    first_email_cap,
    review_date,
)
from nod.domain.drafting.validator import style_warnings
from nod.domain.legal.footer import FooterError, footer_for_contact
from nod.domain.messages.assistant import NO_SIGNING, ReplySigning
from nod.domain.messages.signature import signature_block

log = logging.getLogger("nod.review")

# The replies the day summary counts: a person answered. Out-of-office and bounces are not replies.
HUMAN_REPLIES = ("interested", "not_interested", "unsubscribe", "do_not_contact")


def day_bounds(now: datetime) -> tuple[datetime, datetime]:
    """The operator's calendar day of `now` as [start, end), the day the review and the caps use."""
    day = review_date(now)
    zone = operator.day_zone()
    start = datetime.combine(day, time.min, tzinfo=zone)
    return start, datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)


@dataclass(frozen=True)
class ReviewItem:
    id: int
    step_number: int
    status: str
    expires_on: date | None
    company: str | None
    signal_title: str | None
    signal_url: str | None
    contact_name: str | None
    contact_job_title: str | None
    contact_source: str | None
    email: str | None
    subject: str
    body: str
    footer_text: str
    content_hash: str
    problems: list[str]
    warnings: list[str]
    corrected: bool
    approved_by: str | None
    scheduled_for: datetime | None
    sample: bool
    kind: str = COLD
    thread_text: str | None = None  # for an answer: the reply it answers, as received
    campaign: str | None = None  # the campaign it belongs to, so a test one stands out


@dataclass(frozen=True)
class DaySummary:
    sent: int
    replies: int
    bounces: int
    sample_ids: list[int]


@dataclass(frozen=True)
class ReviewQueue:
    mode: str
    first_today: int
    first_cap: int
    follow_ups_today: int
    follow_up_cap: int
    items: list[ReviewItem] = field(default_factory=list)
    summary: DaySummary | None = None


def _created_today(db: Session, now: datetime) -> tuple[int, int]:
    """(first emails, follow-ups) created on the operator's day, in any state: the caps' count."""
    start, end = day_bounds(now)
    rows = db.execute(
        select(Message.step_number, func.count())
        .where(Message.created_at >= start, Message.created_at < end, Message.kind == COLD)
        .group_by(Message.step_number)
    ).all()
    firsts = sum(n for step_number, n in rows if step_number == FIRST_STEP)
    return firsts, sum(n for step_number, n in rows if step_number != FIRST_STEP)


def _leads(db: Session, lead_ids: set[UUID]) -> dict[UUID, tuple[str, str | None, str | None]]:
    """Company, signal title and signal link of each lead."""
    if not lead_ids:
        return {}
    rows = db.execute(
        select(Lead.id, Lead.company, Lead.signal_title, Lead.signal_url).where(
            Lead.id.in_(lead_ids)
        )
    )
    return {row.id: (row.company, row.signal_title, row.signal_url) for row in rows}


def _items(
    db: Session, now: datetime, autonomous: bool, base_url: str, signing: ReplySigning
) -> list[ReviewItem]:
    start, end = day_bounds(now)
    wanted = Message.status == "in_review"
    if autonomous:
        wanted = or_(
            wanted,
            (Message.sample.is_(True))
            & (Message.approved_at >= start)
            & (Message.approved_at < end),
        )
    return _load_items(db, wanted, base_url, signing)


def review_item(
    db: Session,
    message_id: int,
    *,
    unsubscribe_base_url: str,
    signing: ReplySigning = NO_SIGNING,
) -> ReviewItem | None:
    """One message as the review screen shows it, in any state; None when it does not exist."""
    items = _load_items(db, Message.id == message_id, unsubscribe_base_url, signing)
    return items[0] if items else None


def _trailer(
    db: Session,
    message: Message,
    contact: Contact,
    footer: Footer,
    base_url: str,
    signing: ReplySigning,
) -> str:
    if message.kind != REPLY:
        try:
            return footer_for_contact(footer, token=contact.unsubscribe_token, base_url=base_url)
        except FooterError:
            # A version saved with a placeholder address cannot render: the queue still
            # opens and the item shows no footer. Approving is allowed; the claim's guard
            # (`footer`) sends the message back to review instead of sending it. Ids only in the
            # log: the error text is fixed, but the address must never reach a log line.
            log.warning(
                "footer does not render message_id=%d footer_version=%d",
                message.id,
                footer.version,
            )
            return ""
    return signature_block(db, message, signing).text


def _thread_text(db: Session, message: Message) -> str | None:
    """The reply an answer names (`in_reply_to`), as received; None for cold mail."""
    if message.kind != REPLY or message.in_reply_to is None:
        return None
    return db.scalar(select(Reply.body).where(Reply.message_id_smtp == message.in_reply_to))


def _load_items(
    db: Session, wanted: ColumnElement[bool], base_url: str, signing: ReplySigning
) -> list[ReviewItem]:
    rows = db.execute(
        select(Message, Contact, Footer, Campaign.name)
        .join(Contact, Contact.id == Message.contact_id)
        .join(Footer, Footer.version == Message.footer_version)
        .join(Campaign, Campaign.id == Message.campaign_id)
        .where(wanted)
    ).all()
    leads = _leads(db, {c.lead_id for _, c, _, _ in rows})
    items = []
    for message, contact, footer, campaign in rows:
        company, title, url = leads.get(contact.lead_id, (None, None, None))
        items.append(
            ReviewItem(
                id=message.id,
                step_number=message.step_number,
                status=message.status,
                expires_on=message.expires_on,
                company=company,
                signal_title=title,
                signal_url=url,
                contact_name=contact.name,
                contact_job_title=contact.job_title,
                contact_source=contact.source,
                email=contact.email,
                subject=message.subject,
                body=message.body,
                footer_text=_trailer(db, message, contact, footer, base_url, signing),
                content_hash=message.content_hash,
                problems=list(message.problems),
                warnings=style_warnings(
                    message.body,
                    step_number=message.step_number if message.kind == COLD else FIRST_STEP,
                ),
                corrected=message.corrected,
                approved_by=message.approved_by,
                scheduled_for=message.scheduled_for,
                sample=message.sample,
                kind=message.kind,
                thread_text=_thread_text(db, message),
                campaign=campaign,
            )
        )
    # Waiting for the owner first, then the sample; a person waiting for an answer before cold mail;
    # follow-ups before first emails; oldest due first.
    items.sort(
        key=lambda i: (
            i.status != "in_review",
            i.kind != REPLY,
            i.step_number == FIRST_STEP,
            i.expires_on or date.max,
            i.id,
        )
    )
    return items


def _summary(db: Session, now: datetime) -> DaySummary:
    start, end = day_bounds(now)
    sent = db.scalar(
        select(func.count()).where(
            Message.status == "sent", Message.sent_at >= start, Message.sent_at < end
        )
    )
    replies = db.scalar(
        select(func.count()).where(
            Reply.classification.in_(HUMAN_REPLIES),
            Reply.received_at >= start,
            Reply.received_at < end,
        )
    )
    bounces = db.scalar(
        select(func.count()).where(
            Message.status == "bounced", Message.updated_at >= start, Message.updated_at < end
        )
    )
    sample = db.scalars(
        select(Message.id)
        .where(Message.sample.is_(True), Message.approved_at >= start, Message.approved_at < end)
        .order_by(Message.id)
    )
    return DaySummary(
        sent=sent or 0, replies=replies or 0, bounces=bounces or 0, sample_ids=list(sample)
    )


def review_queue(
    db: Session, now: datetime, *, unsubscribe_base_url: str, signing: ReplySigning = NO_SIGNING
) -> ReviewQueue:
    mode = autonomy.current(db, autonomy.SEND_ACTION).level
    autonomous = mode == autonomy.LEVEL_AUTONOMOUS
    first_today, follow_ups_today = _created_today(db, now)
    return ReviewQueue(
        mode=mode,
        first_today=first_today,
        first_cap=first_email_cap(db, now),
        follow_ups_today=follow_ups_today,
        follow_up_cap=FOLLOW_UP_DAILY_CAP,
        items=_items(db, now, autonomous, unsubscribe_base_url, signing),
        summary=_summary(db, now) if autonomous else None,
    )
