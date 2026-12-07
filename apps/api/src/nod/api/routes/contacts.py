from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from nod import clock
from nod.api.deps import Auth, ContactId, DbSession, EmailAddress, NoNulStr
from nod.db.models import Contact
from nod.domain import contact_edit, contacts

router = APIRouter(prefix="/api", tags=["contacts"])

NOT_AN_ADDRESS = "Enter a valid email address."
NO_CONTACT = "nod has no contact for this lead."
NO_SUCH_CONTACT = "No such contact."


Text200 = Annotated[
    NoNulStr, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
Text500 = Annotated[
    NoNulStr, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]
Url500 = Annotated[
    NoNulStr,
    StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^https?://\S+$"),
]


class ContactRowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    contact_id: int
    lead_id: UUID
    company: str | None
    website: str | None
    name: str | None
    job_title: str | None
    job_level: str | None
    email: str | None
    email_verified: bool
    source: str | None
    source_detail: str | None
    status: str
    verification: str
    last_message_status: str | None
    last_message_dry_run: bool
    linkedin_url: str | None
    removed_at: datetime | None
    removed_by: str | None


class ContactsPageOut(BaseModel):
    items: list[ContactRowOut]
    total: int
    limit: int
    offset: int


class ManualContactIn(BaseModel):
    name: Text200
    job_title: Text200 | None = None
    job_level: Literal["business_owner", "coo", "director", "manager"] | None = None
    email: EmailAddress
    source_detail: Text500
    linkedin_url: Url500 | None = None


class ContactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    contact_id: int
    lead_id: UUID
    name: str | None
    job_title: str | None
    job_level: str | None
    email: str | None
    source: str | None
    source_detail: str | None
    status: str
    verification: str


def _contact_out(contact: Contact) -> ContactOut:
    return ContactOut(
        contact_id=contact.id,
        lead_id=contact.lead_id,
        name=contact.name,
        job_title=contact.job_title,
        job_level=contact.job_level,
        email=contact.email,
        source=contact.source,
        source_detail=contact.source_detail,
        status=contact.status,
        verification=contact.verification,
    )


@router.get("/contacts")
def list_contacts(
    db: DbSession,
    _auth: Auth,
    status: Annotated[
        Literal["awaiting_person", "ready", "rejected", "risky"] | None, Query()
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ContactsPageOut:
    page = contacts.list_by_company(db, status=status, limit=limit, offset=offset)
    return ContactsPageOut(
        items=[ContactRowOut.model_validate(item) for item in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )


@router.post("/leads/{lead_id}/contacts", status_code=201)
def add_contact(
    lead_id: UUID, body: ManualContactIn, request: Request, db: DbSession, auth: Auth
) -> ContactOut:
    try:
        contact = contacts.add_manual(
            db,
            lead_id=lead_id,
            name=body.name,
            job_title=body.job_title,
            job_level=body.job_level,
            email=body.email,
            source_detail=body.source_detail,
            linkedin_url=body.linkedin_url,
            actor=auth.actor,
            now=clock.now(),
            verifier=request.app.state.verifier,
            recorder=request.app.state.recorder,
            test_recipients=request.app.state.settings.test_recipients,
        )
    except contacts.ContactRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=NO_CONTACT) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=NOT_AN_ADDRESS) from exc
    db.commit()
    return _contact_out(contact)


@router.post("/contacts/{contact_id}/accept-doubtful")
def accept_doubtful(contact_id: ContactId, db: DbSession, auth: Auth) -> ContactOut:
    """The owner accepts a doubtful address (a catch-all domain): the contact becomes ready."""
    try:
        contact = contacts.accept_doubtful(db, contact_id, actor=auth.actor, now=clock.now())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=NO_SUCH_CONTACT) from exc
    except contacts.ContactRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return _contact_out(contact)


@router.patch("/contacts/{contact_id}")
def edit_contact(
    contact_id: ContactId, body: ManualContactIn, request: Request, db: DbSession, auth: Auth
) -> ContactOut:
    """The owner corrects a decision-maker by hand, before any email to them is approved or sent."""
    try:
        contact = contact_edit.edit_contact(
            db,
            contact_id,
            name=body.name,
            job_title=body.job_title,
            job_level=body.job_level,
            email=body.email,
            source_detail=body.source_detail,
            linkedin_url=body.linkedin_url,
            actor=auth.actor,
            now=clock.now(),
            verifier=request.app.state.verifier,
            recorder=request.app.state.recorder,
            test_recipients=request.app.state.settings.test_recipients,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=NO_SUCH_CONTACT) from exc
    except contact_edit.ContactLocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except contacts.ContactRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=NOT_AN_ADDRESS) from exc
    db.commit()
    return _contact_out(contact)


@router.post("/contacts/{contact_id}/reject")
def reject_contact(contact_id: ContactId, db: DbSession, auth: Auth) -> ContactOut:
    """The owner drops a contact: its sequence stops and what has not left is discarded."""
    try:
        contact = contact_edit.reject_contact(db, contact_id, actor=auth.actor, now=clock.now())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=NO_SUCH_CONTACT) from exc
    except contact_edit.ContactLocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return _contact_out(contact)
