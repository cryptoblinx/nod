"""nod's own leads: reading one, moving its status forward, and the key that keeps it unique.

A lead carries its one signal inline (signal_title, signal_url, signal_summary). Its status only
moves forward: qualified, contacted, replied, meeting; a lead is discarded from any open state.
"""

from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from nod import clock
from nod.db.models import Campaign, Lead
from nod.domain.drafting.drafter import LeadContext

# Target status -> the statuses a lead may move from.
FORWARD_FROM: dict[str, tuple[str, ...]] = {
    "contacted": ("qualified",),
    "replied": ("contacted",),
    "meeting": ("contacted", "replied"),
}
DISCARD_FROM = ("qualified", "contacted", "replied")
DISCARDED = "discarded"
# Only these leads get cold mail: past `contacted` a human conversation exists (a reply, a
# meeting), and anything else (or a lead that is gone) is not ours to write to.
MAILABLE = frozenset({"qualified", "contacted"})
# An answer to the lead's own reply also goes to a lead that `replied`: that reply moved it there.
REPLYABLE = MAILABLE | {"replied"}


def lead_state(db: Session, lead_id: UUID) -> str | None:
    """The lead's status; None when there is no such lead."""
    return db.scalar(select(Lead.status).where(Lead.id == lead_id))


def is_mailable(state: str | None) -> bool:
    return state in MAILABLE


def has_signal(lead: LeadContext) -> bool:
    """A lead has a reason to write when it carries a signal title or a signal link."""
    return lead.signal_title is not None or lead.signal_url is not None


def lead_context(db: Session, lead_id: UUID) -> LeadContext | None:
    """What the drafter and the contact search need to know about a lead; None when it is gone."""
    row = db.execute(
        select(Lead, Campaign.name)
        .join(Campaign, Campaign.id == Lead.campaign_id)
        .where(Lead.id == lead_id)
    ).one_or_none()
    if row is None:
        return None
    lead, campaign_key = row
    return LeadContext(
        lead_id=lead.id,
        company=lead.company,
        website=lead.website,
        region=lead.region,
        signal_title=lead.signal_title,
        signal_url=lead.signal_url,
        signal_summary=lead.signal_summary,
        person_hint=lead.person_hint,
        country=lead.country,
        city=lead.city,
        employees=lead.employees,
        campaign=campaign_key,
    )


def _set_status(
    db: Session,
    lead_id: UUID,
    status: str,
    allowed_from: tuple[str, ...],
    reason: str | None = None,
) -> bool:
    values: dict[str, object] = {"status": status, "updated_at": clock.now()}
    if reason is not None:
        values["status_reason"] = reason
    result = db.execute(
        update(Lead).where(Lead.id == lead_id, Lead.status.in_(allowed_from)).values(**values)
    )
    return result.rowcount == 1


def advance_lead(db: Session, lead_id: UUID, to: str) -> bool:
    """Move a lead forward; False when it is not in a status that allows that move."""
    return _set_status(db, lead_id, to, FORWARD_FROM[to])


def discard_lead(db: Session, lead_id: UUID, reason: str) -> bool:
    """Discard a lead from any open status; never one that reached a meeting."""
    return _set_status(db, lead_id, DISCARDED, DISCARD_FROM, reason)


def _domain(website: str) -> str:
    """The host of a website, without scheme, `www.`, port or path."""
    text = website.strip()
    parsed = urlparse(text if "://" in text else f"//{text}")
    host = (parsed.hostname or text).casefold()
    return host.removeprefix("www.")


def dedupe_key(company: str, region: str | None, website: str | None) -> str:
    """One key per company: the website's domain when there is one, else company and region."""
    if website and website.strip():
        return f"site:{_domain(website)}"
    return f"name:{' '.join(company.casefold().split())}|{(region or '').strip().casefold()}"
