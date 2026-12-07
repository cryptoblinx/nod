"""Test leads from the panel: a made-up company in a campaign, mailable only at the owner's test
addresses."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints

from nod import clock
from nod.api.deps import Auth, DbSession, NoNulStr
from nod.domain import test_leads

router = APIRouter(prefix="/api/test-leads", tags=["test-leads"])

UNKNOWN = "Unknown campaign."
Company = Annotated[NoNulStr, StringConstraints(strip_whitespace=True, max_length=120)]


class NewTestLeadIn(BaseModel):
    campaign_id: Annotated[int, Field(ge=1, le=2_147_483_647)]
    company: Company | None = None


class CreatedTestLeadOut(BaseModel):
    lead_id: UUID
    company: str
    campaign_id: int
    # The campaign is active, so contact search takes the lead on its next run.
    queued: bool


@router.post("", status_code=201)
def create_test_lead(
    body: NewTestLeadIn, db: DbSession, auth: Auth, request: Request
) -> CreatedTestLeadOut:
    try:
        lead = test_leads.create_test_lead(
            db,
            body.campaign_id,
            body.company,
            actor=auth.actor,
            now=clock.now(),
            test_recipients=request.app.state.settings.test_recipients,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN) from exc
    except test_leads.RefusedTestLead as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    queued = test_leads.campaign_is_active(db, lead.campaign_id)
    db.commit()
    return CreatedTestLeadOut(
        lead_id=lead.id, company=lead.company, campaign_id=lead.campaign_id, queued=queued
    )
