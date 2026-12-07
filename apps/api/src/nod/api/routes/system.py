from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select, text

from nod import __version__
from nod.api.deps import Auth, DbSession
from nod.db.models.jobs import JobRun
from nod.domain import control, heartbeat
from nod.worker.jobs import JOB_NAMES

router = APIRouter(prefix="/api", tags=["system"])


class WorkerOut(BaseModel):
    last_tick_at: datetime | None
    stale: bool


class StatusOut(BaseModel):
    version: str
    global_pause: bool
    worker: WorkerOut


class JobRunOut(BaseModel):
    name: str
    last_started_at: datetime | None = None
    last_finished_at: datetime | None = None
    last_ok: bool | None = None
    last_error: str | None = None


@router.get("/health")
def health(db: DbSession) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ok", "version": __version__}


@router.get("/system/status")
def status(request: Request, db: DbSession, _auth: Auth) -> StatusOut:
    stale_after = timedelta(minutes=request.app.state.settings.worker_stale_minutes)
    worker = heartbeat.worker_status(db, stale_after)
    return StatusOut(
        version=__version__,
        global_pause=control.get_app_settings(db).global_pause,
        worker=WorkerOut(last_tick_at=worker.last_tick_at, stale=worker.stale),
    )


@router.get("/system/jobs")
def jobs(db: DbSession, _auth: Auth) -> list[JobRunOut]:
    """Last run of every worker job, in tick order; a job that never ran has empty fields."""
    rows = {row.name: row for row in db.scalars(select(JobRun))}
    return [
        JobRunOut.model_validate(rows[name], from_attributes=True)
        if name in rows
        else JobRunOut(name=name)
        for name in JOB_NAMES
    ]
