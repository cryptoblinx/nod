from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints
from sqlalchemy.orm import Session

from nod import clock
from nod.api.deps import Auth, DbSession, MessageId, NoNulStr, ReplyId
from nod.domain import inbox, replies, review
from nod.domain.messages.assistant import ReplySigning
from nod.domain.scheduling import MAX_SEARCH_DAYS, NoSlot

router = APIRouter(prefix="/api", tags=["review"])

CHANGED = "This email changed since you opened it. Reload it before approving."
REFUSED = "This address is suppressed or outside the US; the email was discarded."
CANNOT_UNAPPROVE = (
    "Only an email you approved yourself can go back to review, and only before it is sent."
)
NO_SLOT = f"No sending slot in the next {MAX_SEARCH_DAYS} days."


class ReviewItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    step_number: int
    status: str
    expires_on: date | None
    company: str | None
    signal_title: str | None
    signal_url: str | None
    contact_name: str | None
    contact_job_title: str | None
    contact_source: str | None
    email: str | None
    subject: str
    body: str
    footer_text: str
    content_hash: str
    problems: list[str]
    warnings: list[str]
    corrected: bool
    approved_by: str | None
    scheduled_for: datetime | None
    sample: bool
    kind: str
    thread_text: str | None
    campaign: str | None


class DaySummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sent: int
    replies: int
    bounces: int
    sample_ids: list[int]


class ReviewQueueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mode: str
    first_today: int
    first_cap: int
    follow_ups_today: int
    follow_up_cap: int
    items: list[ReviewItemOut]
    summary: DaySummaryOut | None


def _one_line(value: str) -> str:
    # A line break in a Subject would let the text write headers of its own.
    if "\r" in value or "\n" in value:
        raise ValueError("must be a single line")
    return value


class EditIn(BaseModel):
    subject: Annotated[
        NoNulStr, StringConstraints(min_length=1, max_length=200), AfterValidator(_one_line)
    ]
    body: Annotated[NoNulStr, StringConstraints(min_length=1, max_length=5000)]


class ApproveIn(BaseModel):
    hash: Annotated[NoNulStr, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class RedoIn(BaseModel):
    note: Annotated[NoNulStr, StringConstraints(min_length=1, max_length=1000)]


class DiscardIn(BaseModel):
    note: Annotated[NoNulStr, StringConstraints(min_length=1, max_length=1000)] | None = None


def _base_url(request: Request) -> str:
    return request.app.state.settings.unsubscribe_base_url


def _signing(request: Request) -> ReplySigning:
    return request.app.state.settings.reply_signing


def _item(db: Session, request: Request, message_id: int) -> ReviewItemOut:
    item = review.review_item(
        db,
        message_id,
        unsubscribe_base_url=_base_url(request),
        signing=_signing(request),
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Unknown message.")
    return ReviewItemOut.model_validate(item)


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Unknown message.")


def _not_reviewable(exc: review.NotReviewable) -> HTTPException:
    return HTTPException(
        status_code=409, detail=f"This email cannot be changed now ({exc.reason})."
    )


@router.get("/review")
def get_review(request: Request, db: DbSession, _auth: Auth) -> ReviewQueueOut:
    queue = review.review_queue(
        db,
        now=clock.now(),
        unsubscribe_base_url=_base_url(request),
        signing=_signing(request),
    )
    return ReviewQueueOut.model_validate(queue)


@router.put("/messages/{message_id}")
def edit_message(
    message_id: MessageId, body: EditIn, request: Request, db: DbSession, auth: Auth
) -> ReviewItemOut:
    try:
        review.edit(
            db,
            message_id,
            subject=body.subject,
            body=body.body,
            actor=auth.actor,
            now=clock.now(),
            unsubscribe_base_url=_base_url(request),
            signing=_signing(request),
        )
    except review.MessageNotFound as exc:
        raise _not_found() from exc
    except review.NotReviewable as exc:
        raise _not_reviewable(exc) from exc
    db.commit()
    return _item(db, request, message_id)


@router.post("/messages/{message_id}/approve")
def approve_message(
    message_id: MessageId, body: ApproveIn, request: Request, db: DbSession, auth: Auth
) -> ReviewItemOut:
    try:
        review.approve(db, message_id, shown_hash=body.hash, actor=auth.actor, now=clock.now())
    except review.MessageNotFound as exc:
        raise _not_found() from exc
    except review.HashMismatch as exc:
        raise HTTPException(status_code=409, detail=CHANGED) from exc
    except review.NotReviewable as exc:
        raise _not_reviewable(exc) from exc
    except review.ApprovalRefused as exc:
        db.commit()  # the refusal discarded the message: keep that
        raise HTTPException(status_code=409, detail=REFUSED) from exc
    except NoSlot as exc:
        # Nothing is committed: the message stays in review, unapproved, for another day.
        raise HTTPException(status_code=409, detail=NO_SLOT) from exc
    db.commit()
    return _item(db, request, message_id)


@router.post("/messages/{message_id}/redo")
def redo_message(
    message_id: MessageId, body: RedoIn, request: Request, db: DbSession, auth: Auth
) -> ReviewItemOut:
    try:
        review.redo(db, message_id, note=body.note, actor=auth.actor, now=clock.now())
    except review.MessageNotFound as exc:
        raise _not_found() from exc
    except review.NotReviewable as exc:
        raise _not_reviewable(exc) from exc
    db.commit()
    return _item(db, request, message_id)


@router.post("/messages/{message_id}/unapprove")
def unapprove_message(
    message_id: MessageId, request: Request, db: DbSession, auth: Auth
) -> ReviewItemOut:
    """The owner takes his approval back before the message leaves: it waits in review again."""
    try:
        review.unapprove(db, message_id, actor=auth.actor)
    except review.MessageNotFound as exc:
        raise _not_found() from exc
    except review.NotReviewable as exc:
        raise HTTPException(status_code=409, detail=CANNOT_UNAPPROVE) from exc
    db.commit()
    return _item(db, request, message_id)


@router.post("/messages/{message_id}/discard")
def discard_message(
    message_id: MessageId,
    request: Request,
    db: DbSession,
    auth: Auth,
    body: DiscardIn | None = None,
) -> ReviewItemOut:
    try:
        review.discard(
            db, message_id, actor=auth.actor, now=clock.now(), note=body.note if body else None
        )
    except review.MessageNotFound as exc:
        raise _not_found() from exc
    except review.NotReviewable as exc:
        raise _not_reviewable(exc) from exc
    db.commit()
    return _item(db, request, message_id)


class ReplyOut(BaseModel):
    """A reply as the owner reads it: the text cut short and never the sender's address."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    contact_id: int | None
    company: str | None
    contact_name: str | None
    classification: str | None
    received_at: datetime
    handled_at: datetime | None
    handled_by: str | None
    body: str


@router.get("/replies")
def list_replies(
    db: DbSession, _auth: Auth, unattended: Annotated[bool, Query()] = False
) -> list[ReplyOut]:
    return [ReplyOut.model_validate(row) for row in replies.list_replies(db, unattended=unattended)]


@router.post("/replies/{reply_id}/attended")
def attend_reply(reply_id: ReplyId, db: DbSession, auth: Auth) -> ReplyOut:
    """The owner dealt with the reply himself: the agent leaves the thread. Again changes
    nothing."""
    try:
        inbox.mark_attended(db, reply_id, by="manual", actor=auth.actor, now=clock.now())
    except inbox.ReplyNotFound as exc:
        raise HTTPException(status_code=404, detail="Unknown reply.") from exc
    db.commit()
    row = replies.get_reply(db, reply_id)
    return ReplyOut.model_validate(row)
