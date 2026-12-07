"""The owner uploads a sheet of his own leads (Excel or CSV): a preview that saves nothing, the
save (each row becomes a lead of the chosen campaign), and how far each sheet's rows got.

The file travels as the raw request body with its name in `X-Filename` (percent-encoded), so the
API needs no multipart parser. The preview and the save read the same file with the same rules.
"""

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from nod import clock
from nod.api.deps import MAX_BIGINT, Auth, DbSession
from nod.db.models import Campaign
from nod.db.models.imports import MAX_FILENAME
from nod.domain import lead_import, lead_import_status, sheets

router = APIRouter(prefix="/api/imports", tags=["imports"])

UNKNOWN_CAMPAIGN = "Unknown campaign."
UNKNOWN_IMPORT = "No such sheet."
TOO_BIG = f"This file is larger than {sheets.MAX_BYTES // (1024 * 1024)} MB."
NO_NAME = "The file has no name."
FILENAME_HEADER = "X-Filename"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TEMPLATE_NAME = "outreach-leads"
# The groups of a preview, in the order the panel lists them; anything else follows.
VERDICT_ORDER = (
    lead_import.NEW_LEAD,
    lead_import.ALREADY_A_LEAD,
    lead_import.ALREADY_IMPORTED,
    lead_import.REPEATED_IN_SHEET,
    "no_company",
    "no_region",
    "outside_us",
    "no_reason",
    "no_link",
    "invalid_link",
    "invalid_website",
    "too_long",
    "email_without_person",
    "invalid_email",
    "eu_email",
    "suppressed_email",
    "duplicate_email",
)

CampaignId = Annotated[int, Query(ge=1, le=2_147_483_647)]
ImportId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]


class PreviewRowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sheet_row: int
    company: str | None
    us_state: str | None
    country: str
    link: str | None
    person: str | None
    email: str | None
    detail: str | None


class PreviewGroupOut(BaseModel):
    verdict: str
    count: int
    rows: list[PreviewRowOut]


class PreviewOut(BaseModel):
    filename: str
    campaign_id: int
    campaign_name: str
    row_count: int
    entering: int
    groups: list[PreviewGroupOut]


class ImportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    campaign_id: int
    campaign_name: str
    filename: str
    sheet_rows: int
    saved_rows: int
    created_by: str
    created_at: datetime
    row_states: dict[str, int]


class ImportRowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sheet_row: int
    company: str
    us_state: str | None
    country: str
    link: str
    person: str | None
    email: str | None
    status: str
    detail: str | None
    contact_result: str | None


async def sheet_body(request: Request, _auth: Auth) -> bytes:
    """The uploaded file, read only for a signed-in user and never past the size cap."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > sheets.MAX_BYTES:
        raise HTTPException(status_code=413, detail=TOO_BIG)
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > sheets.MAX_BYTES:
            raise HTTPException(status_code=413, detail=TOO_BIG)
        chunks.append(chunk)
    return b"".join(chunks)


SheetBody = Annotated[bytes, Depends(sheet_body)]


def _filename(request: Request) -> str:
    """The file's own name: no folder, no control characters, at most what the column holds."""
    raw = unquote(request.headers.get(FILENAME_HEADER, ""))
    name = "".join(c for c in raw.replace("\\", "/").rsplit("/", 1)[-1] if c.isprintable())
    name = name.strip()[:MAX_FILENAME]
    if not name:
        raise HTTPException(status_code=422, detail=NO_NAME)
    return name


def _judged(db: Session, campaign_id: int, content: bytes, filename: str) -> tuple[Campaign, list]:
    try:
        campaign = lead_import.require_campaign(db, campaign_id)
        return campaign, lead_import.judge_rows(db, sheets.read_sheet(content, filename))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN_CAMPAIGN) from exc
    except sheets.SheetInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _groups(judged: list[lead_import.JudgedRow]) -> list[PreviewGroupOut]:
    by_verdict: dict[str, list[lead_import.JudgedRow]] = {}
    for row in judged:
        by_verdict.setdefault(row.verdict, []).append(row)
    known = [verdict for verdict in VERDICT_ORDER if verdict in by_verdict]
    ordered = known + sorted(set(by_verdict) - set(known))
    return [
        PreviewGroupOut(
            verdict=verdict,
            count=len(by_verdict[verdict]),
            rows=[PreviewRowOut.model_validate(row) for row in by_verdict[verdict]],
        )
        for verdict in ordered
    ]


@router.get("/template")
def download_template(
    _auth: Auth, format: Annotated[Literal["xlsx", "csv"], Query()] = "xlsx"
) -> Response:
    content, media_type = (
        (sheets.template_xlsx(), XLSX_TYPE)
        if format == "xlsx"
        else (sheets.template_csv(), "text/csv; charset=utf-8")
    )
    disposition = f'attachment; filename="{TEMPLATE_NAME}.{format}"'
    return Response(content, media_type=media_type, headers={"Content-Disposition": disposition})


@router.post("/preview")
def preview_import(
    campaign_id: CampaignId, request: Request, content: SheetBody, db: DbSession, _auth: Auth
) -> PreviewOut:
    """What saving this sheet would do with each row. Nothing is stored."""
    filename = _filename(request)
    campaign, judged = _judged(db, campaign_id, content, filename)
    return PreviewOut(
        filename=filename,
        campaign_id=campaign.id,
        campaign_name=campaign.name,
        row_count=len(judged),
        entering=sum(row.verdict == lead_import.NEW_LEAD for row in judged),
        groups=_groups(judged),
    )


@router.post("", status_code=201)
def create_import(
    campaign_id: CampaignId, request: Request, content: SheetBody, db: DbSession, auth: Auth
) -> ImportOut:
    """Save the rows of the sheet that enter: each becomes a lead of the campaign."""
    filename = _filename(request)
    _campaign, judged = _judged(db, campaign_id, content, filename)
    try:
        sheet = lead_import.save_import(
            db,
            campaign_id=campaign_id,
            filename=filename,
            judged=judged,
            actor=auth.actor,
            now=clock.now(),
        )
    except lead_import.ImportRefused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return ImportOut.model_validate(lead_import_status.sheet_summary(db, sheet))


@router.get("")
def list_imports(db: DbSession, _auth: Auth) -> list[ImportOut]:
    return [ImportOut.model_validate(item) for item in lead_import_status.list_imports(db)]


@router.get("/{import_id}/rows")
def list_import_rows(import_id: ImportId, db: DbSession, _auth: Auth) -> list[ImportRowOut]:
    try:
        rows = lead_import_status.import_rows(db, import_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=UNKNOWN_IMPORT) from exc
    return [ImportRowOut.model_validate(row) for row in rows]
