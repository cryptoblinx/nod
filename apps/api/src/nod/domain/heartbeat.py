"""Worker liveness: the worker upserts one row; the API calls it stale after N minutes."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from nod import clock
from nod.db.models.worker import WorkerHeartbeat


@dataclass(frozen=True)
class WorkerStatus:
    last_tick_at: datetime | None
    stale: bool


def beat(db: Session, version: str) -> None:
    now = clock.now()
    statement = insert(WorkerHeartbeat).values(id=1, last_tick_at=now, version=version)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[WorkerHeartbeat.id],
            set_={"last_tick_at": now, "version": version},
        )
    )


def worker_status(db: Session, stale_after: timedelta) -> WorkerStatus:
    row = db.get(WorkerHeartbeat, 1)
    if row is None:
        return WorkerStatus(last_tick_at=None, stale=True)
    return WorkerStatus(
        last_tick_at=row.last_tick_at, stale=clock.now() - row.last_tick_at > stale_after
    )
