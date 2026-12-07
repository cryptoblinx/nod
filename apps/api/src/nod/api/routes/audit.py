from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from nod.api.deps import Auth, DbSession
from nod.domain import audit

router = APIRouter(prefix="/api", tags=["audit"])


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    at: datetime
    actor: str
    action: str
    entity: str | None
    entity_id: str | None
    details: dict[str, Any]


class AuditPageOut(BaseModel):
    items: list[AuditEventOut]
    total: int
    limit: int
    offset: int


@router.get("/audit")
def list_audit(
    db: DbSession,
    _auth: Auth,
    limit: Annotated[int, Query(ge=1, le=audit.MAX_PAGE_SIZE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    action: Annotated[str | None, Query(max_length=64)] = None,
) -> AuditPageOut:
    page = audit.list_events(db, action=action or None, limit=limit, offset=offset)
    return AuditPageOut(
        items=[AuditEventOut.model_validate(event) for event in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )
