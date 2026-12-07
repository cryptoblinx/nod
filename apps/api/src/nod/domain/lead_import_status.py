"""How far each row of an uploaded sheet got: the lead it made (or found), that lead's state, and
whether its person became a contact. Read only.

Nothing is stored about this: a row's state is read every time from the row, from nod's `leads`
and from the contact the row's person made.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.db.models import Campaign, Lead, LeadImport, LeadImportRow
from nod.domain.leads import DISCARDED as LEAD_DISCARDED

LEAD_CREATED = "lead_created"
ALREADY_A_LEAD = "already_a_lead"
REJECTED = "rejected"
DISCARDED = "discarded"
CONTACT_READY = "contact_ready"
# `lead_import_rows.contact_result` once the row's person became a contact.
CONTACT_ADDED = "ready"


@dataclass(frozen=True)
class RowStatus:
    id: int
    import_id: int
    sheet_row: int
    company: str
    us_state: str | None
    country: str
    link: str
    person: str | None
    email: str | None
    status: str
    # Why the lead was discarded.
    detail: str | None
    # `ready` once the row's person became a contact, or the rule that refused it.
    contact_result: str | None


@dataclass(frozen=True)
class ImportSummary:
    id: int
    campaign_id: int
    campaign_name: str
    filename: str
    sheet_rows: int
    saved_rows: int
    created_by: str
    created_at: datetime
    row_states: dict[str, int]


def _row_state(
    row: LeadImportRow, lead_status: str | None, lead_reason: str | None, lead_signal: str | None
) -> tuple[str, str | None]:
    if row.lead_id is None or lead_status is None:
        return REJECTED, None
    if lead_status == LEAD_DISCARDED:
        return DISCARDED, lead_reason
    if row.contact_result == CONTACT_ADDED:
        return CONTACT_READY, None
    # The row's own posting is the lead's signal when this row made the lead.
    return (LEAD_CREATED if lead_signal == row.link else ALREADY_A_LEAD), None


def _statuses(db: Session, import_id: int | None) -> list[RowStatus]:
    query = select(LeadImportRow, Lead.status, Lead.status_reason, Lead.signal_url).outerjoin(
        Lead, Lead.id == LeadImportRow.lead_id
    )
    if import_id is not None:
        query = query.where(LeadImportRow.import_id == import_id)
    statuses = []
    for row, lead_status, lead_reason, lead_signal in db.execute(
        query.order_by(LeadImportRow.import_id, LeadImportRow.sheet_row)
    ).all():
        status, detail = _row_state(row, lead_status, lead_reason, lead_signal)
        statuses.append(
            RowStatus(
                id=row.id,
                import_id=row.import_id,
                sheet_row=row.sheet_row,
                company=row.company,
                us_state=row.us_state,
                country=row.country,
                link=row.link,
                person=row.person,
                email=row.email,
                status=status,
                detail=detail,
                contact_result=row.contact_result,
            )
        )
    return statuses


def import_rows(db: Session, import_id: int) -> list[RowStatus]:
    """The rows of one sheet with their state, in the sheet's order. LookupError when unknown."""
    if db.get(LeadImport, import_id) is None:
        raise LookupError(f"import {import_id} does not exist")
    return _statuses(db, import_id)


def _summary(sheet: LeadImport, campaign_name: str, counts: Counter[str]) -> ImportSummary:
    return ImportSummary(
        id=sheet.id,
        campaign_id=sheet.campaign_id,
        campaign_name=campaign_name,
        filename=sheet.filename,
        sheet_rows=sheet.sheet_rows,
        saved_rows=sheet.saved_rows,
        created_by=sheet.created_by,
        created_at=sheet.created_at,
        row_states=dict(counts),
    )


def sheet_summary(db: Session, sheet: LeadImport) -> ImportSummary:
    """One sheet with how many of its rows are in each state."""
    counts = Counter(status.status for status in _statuses(db, sheet.id))
    return _summary(
        sheet, db.scalar(select(Campaign.name).where(Campaign.id == sheet.campaign_id)), counts
    )


def list_imports(db: Session) -> list[ImportSummary]:
    """Every uploaded sheet, the newest first, with how many of its rows are in each state."""
    counts: dict[int, Counter[str]] = {}
    for status in _statuses(db, None):
        counts.setdefault(status.import_id, Counter())[status.status] += 1
    sheets = db.execute(
        select(LeadImport, Campaign.name)
        .join(Campaign, Campaign.id == LeadImport.campaign_id)
        .order_by(LeadImport.id.desc())
    ).all()
    return [_summary(sheet, name, counts.get(sheet.id, Counter())) for sheet, name in sheets]
