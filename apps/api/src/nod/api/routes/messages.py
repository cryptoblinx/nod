"""Every message in one list, whatever its state."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from nod.api.deps import MAX_INT, Auth, DbSession
from nod.domain import message_list

router = APIRouter(prefix="/api", tags=["messages"])

MAX_PAGE_SIZE = 200

State = Literal[
    "draft",
    "in_review",
    "approved",
    "scheduled",
    "sending",
    "sent",
    "bounced",
    "discarded",
    "uncertain",
]


class MessageRowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    campaign_id: int
    campaign: str
    mailbox_id: int
    mailbox: str
    contact_id: int
    company: str | None
    contact_name: str | None
    email: str | None
    step_number: int
    kind: str
    status: str
    reason: str | None
    approved_by: str | None
    approved_at: datetime | None
    scheduled_for: datetime | None
    sent_at: datetime | None
    dry_run: bool | None
    subject: str
    updated_at: datetime


class MessagesPageOut(BaseModel):
    items: list[MessageRowOut]
    total: int
    limit: int
    offset: int


@router.get("/messages")
def list_messages(
    db: DbSession,
    _auth: Auth,
    status: Annotated[State | None, Query()] = None,
    campaign_id: Annotated[int | None, Query(ge=1, le=MAX_INT)] = None,
    mailbox_id: Annotated[int | None, Query(ge=1, le=MAX_INT)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
    offset: Annotated[int, Query(ge=0, le=MAX_INT)] = 0,
) -> MessagesPageOut:
    filters = message_list.MessageFilter(
        status=status, campaign_id=campaign_id, mailbox_id=mailbox_id
    )
    page = message_list.list_messages(db, filters, limit=limit, offset=offset)
    return MessagesPageOut(
        items=[MessageRowOut.model_validate(item) for item in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )
