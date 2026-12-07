"""Turn qualified leads into pending contacts, one per lead."""

import secrets
from datetime import datetime
from typing import TypedDict
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from nod.constants import FIRST_STEP
from nod.db.models import Campaign, Contact, Lead, Sequence, SequenceStep
from nod.domain.campaigns import ACTIVE
from nod.domain.legal.region import country_reason

PENDING = "awaiting_person"
QUALIFIED = "qualified"
US = "US"


def _us_state(country: str, region: str | None) -> str | None:
    """The lead's region as a US state code; another country's region is not a state."""
    code = (region or "").strip().upper()
    return code if country == US and len(code) == 2 else None


class IntakeCounts(TypedDict):
    created: int
    skipped_existing: int
    skipped_no_campaign: int
    skipped_region: int


def _first_step_variants(db: Session) -> dict[int, list[str]]:
    """Active campaigns by id: their step 1 variants in order."""
    rows = db.execute(
        select(Campaign.id, SequenceStep.variant)
        .join(Sequence, Sequence.campaign_id == Campaign.id)
        .join(SequenceStep, SequenceStep.sequence_id == Sequence.id)
        .where(Campaign.status == ACTIVE, SequenceStep.step == FIRST_STEP)
        .order_by(Campaign.id, SequenceStep.variant)
    ).all()
    campaigns: dict[int, list[str]] = {}
    for campaign_id, variant in rows:
        campaigns.setdefault(campaign_id, []).append(variant)
    return campaigns


def _leads_with_contact(db: Session, lead_ids: list[UUID]) -> set[UUID]:
    return set(db.scalars(select(Contact.lead_id).where(Contact.lead_id.in_(lead_ids))))


def take_leads(db: Session, now: datetime) -> IntakeCounts:
    """Create a pending contact for each qualified lead that has none; flushes, never commits."""
    counts = IntakeCounts(created=0, skipped_existing=0, skipped_no_campaign=0, skipped_region=0)
    leads = db.scalars(select(Lead).where(Lead.status == QUALIFIED).order_by(Lead.id)).all()
    if not leads:
        return counts
    campaigns = _first_step_variants(db)
    known = _leads_with_contact(db, [lead.id for lead in leads])
    for lead in leads:
        variants = campaigns.get(lead.campaign_id)
        country = (lead.country or "").strip().upper()
        if variants is None:
            counts["skipped_no_campaign"] += 1
        elif country_reason(country) is not None:
            counts["skipped_region"] += 1
        elif lead.id in known:
            counts["skipped_existing"] += 1
        else:
            variant = variants[int(lead.id.hex, 16) % len(variants)]
            created = db.execute(
                insert(Contact)
                .values(
                    lead_id=lead.id,
                    campaign_id=lead.campaign_id,
                    country=country,
                    us_state=_us_state(country, lead.region),
                    status=PENDING,
                    unsubscribe_token=secrets.token_urlsafe(32),
                    variant=variant,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[Contact.lead_id],
                    index_where=text("status = 'awaiting_person'"),
                )
                .returning(Contact.id)
            ).scalar_one_or_none()
            if created is None:
                counts["skipped_existing"] += 1
            else:
                counts["created"] += 1
                known.add(lead.id)
    return counts
