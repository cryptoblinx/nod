from datetime import datetime, time
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from nod import clock
from nod.api.deps import Auth, DbSession, NoNulStr, RowId
from nod.domain import campaigns, operator
from nod.domain.campaign_figures import campaign_figures
from nod.domain.campaigns import MAX_STEPS

router = APIRouter(prefix="/api", tags=["campaigns"])

UNKNOWN = "Unknown campaign."

Text200 = Annotated[NoNulStr, StringConstraints(strip_whitespace=True, max_length=200)]
# What a campaign offers and its proof: a sentence or two each, in the operator's words.
WritingText = Annotated[NoNulStr, StringConstraints(strip_whitespace=True, max_length=600)]
ShortText = Annotated[
    NoNulStr, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]


class CampaignOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    playbook: str
    segment: str | None
    mailbox_id: int
    window_start: time
    window_end: time
    weekdays: list[int]
    default_timezone: str
    daily_limit: int
    target_title: str | None
    signature: str | None
    offer: str | None
    proof: str | None
    language: str
    status: str
    created_at: datetime


class CampaignIn(BaseModel):
    name: ShortText
    # The set of standing notes it writes by; the name when left out.
    playbook: (
        Annotated[NoNulStr, StringConstraints(strip_whitespace=True, max_length=120)] | None
    ) = None
    segment: Annotated[NoNulStr, StringConstraints(strip_whitespace=True, max_length=32)] | None = (
        None
    )
    mailbox_id: Annotated[int, Field(ge=1, le=2_147_483_647)]
    window_start: time = time(7, 0)
    window_end: time = time(19, 0)
    weekdays: Annotated[list[int], Field(min_length=1, max_length=7)] = [1, 2, 3, 4, 5]
    # Left out, the operator's zone (NOD_TIMEZONE).
    default_timezone: ShortText | None = None
    daily_limit: Annotated[int, Field(ge=1, le=10_000)] = 25
    target_title: Text200 | None = None
    signature: Text200 | None = None
    offer: WritingText | None = None
    proof: WritingText | None = None
    language: Literal["en", "es"] = "en"


class StepIO(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    step: Annotated[int, Field(ge=1, le=5)]
    variant: Literal["A", "B", "C"]
    wait_days: Annotated[int, Field(ge=0, le=365)]
    instructions: Annotated[
        NoNulStr, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]


class SequenceIO(BaseModel):
    steps: Annotated[list[StepIO], Field(max_length=MAX_STEPS)]


@router.get("/campaigns")
def list_campaigns(db: DbSession, _auth: Auth) -> list[CampaignOut]:
    return [CampaignOut.model_validate(c) for c in campaigns.list_campaigns(db)]


class CampaignFiguresOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    campaign_id: int
    contacts: int
    by_status: dict[str, int]
    first_emails_today: int
    daily_limit: int
    first_emails_today_all: int
    global_cap: int


@router.get("/campaigns/figures")
def list_campaign_figures(db: DbSession, _auth: Auth) -> list[CampaignFiguresOut]:
    """Contacts, messages by state and today's first emails against the limit, per campaign."""
    return [CampaignFiguresOut.model_validate(f) for f in campaign_figures(db, clock.now())]


@router.post("/campaigns", status_code=201)
def create_campaign(body: CampaignIn, db: DbSession, auth: Auth) -> CampaignOut:
    try:
        campaign = campaigns.create_campaign(
            db,
            campaigns.CampaignInput(
                name=body.name,
                playbook=body.playbook or None,
                segment=body.segment or None,
                mailbox_id=body.mailbox_id,
                window_start=body.window_start,
                window_end=body.window_end,
                weekdays=tuple(body.weekdays),
                default_timezone=body.default_timezone or operator.timezone_name(),
                daily_limit=body.daily_limit,
                target_title=body.target_title or None,
                signature=body.signature or None,
                offer=body.offer or None,
                proof=body.proof or None,
                language=body.language,
            ),
            actor=auth.actor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return CampaignOut.model_validate(campaign)


def _set_state(db: DbSession, auth: Auth, campaign_id: int, status: str) -> CampaignOut:
    try:
        campaign = campaigns.set_campaign_state(db, campaign_id, status, actor=auth.actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN) from exc
    db.commit()
    return CampaignOut.model_validate(campaign)


@router.post("/campaigns/{campaign_id}/pause")
def pause_campaign(campaign_id: RowId, db: DbSession, auth: Auth) -> CampaignOut:
    return _set_state(db, auth, campaign_id, campaigns.PAUSED)


@router.post("/campaigns/{campaign_id}/resume")
def resume_campaign(campaign_id: RowId, db: DbSession, auth: Auth) -> CampaignOut:
    return _set_state(db, auth, campaign_id, campaigns.ACTIVE)


class ScheduleIn(BaseModel):
    window_start: time
    window_end: time
    weekdays: Annotated[list[int], Field(min_length=1, max_length=7)]
    default_timezone: ShortText
    daily_limit: Annotated[int, Field(ge=1, le=10_000)]
    # Who sends and in what voice: only the fields sent are changed, and only while the campaign
    # has no emails. Null clears an optional one.
    mailbox_id: Annotated[int, Field(ge=1, le=2_147_483_647)] | None = None
    segment: Annotated[NoNulStr, StringConstraints(strip_whitespace=True, max_length=32)] | None = (
        None
    )
    target_title: Text200 | None = None
    signature: Text200 | None = None
    language: Literal["en", "es"] | None = None
    # What it offers and the proof it may use: changed whenever sent, emails or not. Null or an
    # empty text clears one, and a campaign with no offer is not written for.
    offer: WritingText | None = None
    proof: WritingText | None = None


REQUIRED_IDENTITY = {"mailbox_id", "language"}


def _identity(body: ScheduleIn) -> dict[str, object]:
    """The identity fields present in the body; an empty text means no value."""
    identity: dict[str, object] = {}
    for name in campaigns.IDENTITY_FIELDS:
        if name not in body.model_fields_set:
            continue
        value = getattr(body, name)
        if value is None and name in REQUIRED_IDENTITY:
            raise ValueError(f"{name} cannot be empty.")
        identity[name] = value or None
    return identity


@router.patch("/campaigns/{campaign_id}")
def change_schedule(campaign_id: RowId, body: ScheduleIn, db: DbSession, auth: Auth) -> CampaignOut:
    """When and how much a campaign sends, and, while it has no emails, who sends it and how."""
    try:
        campaign = campaigns.update_schedule(
            db,
            campaign_id,
            campaigns.ScheduleInput(
                window_start=body.window_start,
                window_end=body.window_end,
                weekdays=tuple(body.weekdays),
                default_timezone=body.default_timezone,
                daily_limit=body.daily_limit,
            ),
            actor=auth.actor,
            identity=_identity(body),
            writing={
                name: getattr(body, name) or None
                for name in campaigns.WRITING_FIELDS
                if name in body.model_fields_set
            },
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN) from exc
    except campaigns.CampaignHasEmails as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return CampaignOut.model_validate(campaign)


@router.delete("/campaigns/{campaign_id}", status_code=204)
def delete_campaign(campaign_id: RowId, db: DbSession, auth: Auth) -> Response:
    """Only a campaign that never reached anyone; one with contacts or emails is paused."""
    try:
        campaigns.delete_campaign(db, campaign_id, actor=auth.actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN) from exc
    except campaigns.CampaignInUse as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return Response(status_code=204)


@router.get("/campaigns/{campaign_id}/sequence")
def get_sequence(campaign_id: RowId, db: DbSession, _auth: Auth) -> SequenceIO:
    try:
        steps = campaigns.list_steps(db, campaign_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN) from exc
    return SequenceIO(steps=[StepIO.model_validate(step) for step in steps])


@router.put("/campaigns/{campaign_id}/sequence")
def put_sequence(campaign_id: RowId, body: SequenceIO, db: DbSession, auth: Auth) -> SequenceIO:
    try:
        steps = campaigns.replace_steps(
            db,
            campaign_id,
            [
                campaigns.StepInput(s.step, s.variant, s.wait_days, s.instructions)
                for s in body.steps
            ],
            actor=auth.actor,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN) from exc
    except campaigns.StepsInUse as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return SequenceIO(steps=[StepIO.model_validate(step) for step in steps])
