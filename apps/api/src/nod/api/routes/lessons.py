from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from nod.api.deps import Auth, DbSession, NoNulStr
from nod.db.models.lessons import Lesson
from nod.domain import lessons

router = APIRouter(prefix="/api", tags=["lessons"])

UNKNOWN_LESSON = "Unknown lesson."


class LessonIn(BaseModel):
    playbook: Annotated[NoNulStr, StringConstraints(min_length=1, max_length=120)]
    kind: Literal["cold", "reply"]
    body: Annotated[NoNulStr, StringConstraints(min_length=1, max_length=lessons.MAX_LESSON_CHARS)]


class LessonActiveIn(BaseModel):
    active: bool


class LessonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    playbook: str
    kind: str
    source: str
    body: str
    message_id: int | None
    active: bool
    created_at: datetime
    created_by: str


def _out(lesson: Lesson) -> LessonOut:
    return LessonOut.model_validate(lesson)


@router.get("/lessons")
def list_lessons(db: DbSession, _auth: Auth, playbook: str | None = None) -> list[LessonOut]:
    return [_out(lesson) for lesson in lessons.list_lessons(db, playbook)]


@router.post("/lessons", status_code=201)
def add_lesson(body: LessonIn, db: DbSession, auth: Auth) -> LessonOut:
    try:
        lesson = lessons.add_manual(
            db, playbook=body.playbook, kind=body.kind, body=body.body, actor=auth.actor
        )
    except lessons.UnknownPlaybookError as exc:
        raise HTTPException(status_code=422, detail=lessons.UNKNOWN_PLAYBOOK) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return _out(lesson)


@router.patch("/lessons/{lesson_id}")
def set_lesson_active(lesson_id: int, body: LessonActiveIn, db: DbSession, auth: Auth) -> LessonOut:
    try:
        lesson = lessons.set_active(db, lesson_id, active=body.active, actor=auth.actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN_LESSON) from exc
    db.commit()
    return _out(lesson)


@router.delete("/lessons/{lesson_id}", status_code=204)
def delete_lesson(lesson_id: int, db: DbSession, auth: Auth) -> Response:
    try:
        lessons.delete_lesson(db, lesson_id, actor=auth.actor)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN_LESSON) from exc
    db.commit()
    return Response(status_code=204)
