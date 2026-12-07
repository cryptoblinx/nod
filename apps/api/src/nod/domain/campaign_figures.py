"""What each campaign holds right now, for its block in Campaigns.

`first_emails_today` is what the campaign's daily limit counts: first emails created on today's
operator's day in any state, discarded ones included, the same count the drafter uses.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod.constants import COLD, FIRST_STEP
from nod.db.models import Campaign, Contact, Message
from nod.domain.drafting.compose_candidates import first_email_cap
from nod.domain.review_queue import day_bounds


@dataclass(frozen=True)
class CampaignFigures:
    campaign_id: int
    contacts: int
    by_status: dict[str, int]
    first_emails_today: int
    daily_limit: int
    first_emails_today_all: int
    global_cap: int


def campaign_figures(db: Session, now: datetime) -> list[CampaignFigures]:
    start, end = day_bounds(now)
    contact_counts = dict(
        db.execute(select(Contact.campaign_id, func.count()).group_by(Contact.campaign_id)).all()
    )
    states: dict[int, dict[str, int]] = {}
    for campaign_id, status, count in db.execute(
        select(Message.campaign_id, Message.status, func.count()).group_by(
            Message.campaign_id, Message.status
        )
    ).all():
        states.setdefault(campaign_id, {})[status] = count
    firsts = dict(
        db.execute(
            select(Message.campaign_id, func.count())
            .where(
                Message.kind == COLD,
                Message.step_number == FIRST_STEP,
                Message.created_at >= start,
                Message.created_at < end,
            )
            .group_by(Message.campaign_id)
        ).all()
    )
    all_firsts = sum(firsts.values())
    global_cap = first_email_cap(db, now)
    return [
        CampaignFigures(
            campaign_id=campaign.id,
            contacts=contact_counts.get(campaign.id, 0),
            by_status=states.get(campaign.id, {}),
            first_emails_today=firsts.get(campaign.id, 0),
            daily_limit=campaign.daily_limit,
            first_emails_today_all=all_firsts,
            global_cap=global_cap,
        )
        for campaign in db.scalars(select(Campaign).order_by(Campaign.id))
    ]
