from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, StringConstraints

from nod.api.deps import Auth, DbSession, NoNulStr
from nod.domain.legal import suppression

router = APIRouter(prefix="/api", tags=["suppression"])

INVALID_VALUE = "Enter a valid email address or domain."
# A line holds at most one value (320 characters) and a line break.
MAX_IMPORT_CHARS = suppression.MAX_IMPORT_LINES * (suppression.MAX_VALUE_LENGTH + 2)


class SuppressionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    value: str
    reason: str
    source: str | None
    created_at: datetime


class SuppressionPageOut(BaseModel):
    items: list[SuppressionOut]
    total: int
    limit: int
    offset: int


class SuppressIn(BaseModel):
    value: Annotated[NoNulStr, StringConstraints(max_length=1_000)]


class ImportIn(BaseModel):
    text: Annotated[NoNulStr, StringConstraints(max_length=MAX_IMPORT_CHARS)]


class ImportOut(BaseModel):
    added: int
    existing: int
    invalid: int


@router.get("/suppression")
def search_suppression(
    db: DbSession,
    _auth: Auth,
    q: Annotated[NoNulStr | None, Query(max_length=320)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SuppressionPageOut:
    page = suppression.search(db, q, limit=limit, offset=offset)
    return SuppressionPageOut(
        items=[SuppressionOut.model_validate(row) for row in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )


@router.post("/suppression")
def add_suppression(body: SuppressIn, db: DbSession, auth: Auth) -> SuppressionOut:
    try:
        row = suppression.add_manual(db, body.value, actor=auth.actor)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=INVALID_VALUE) from exc
    db.commit()
    return SuppressionOut.model_validate(row)


@router.post("/suppression/import")
def import_suppression(body: ImportIn, db: DbSession, auth: Auth) -> ImportOut:
    try:
        result = suppression.import_values(db, body.text, actor=auth.actor)
    except suppression.TooManyLines as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return ImportOut(added=result.added, existing=result.existing, invalid=result.invalid)
