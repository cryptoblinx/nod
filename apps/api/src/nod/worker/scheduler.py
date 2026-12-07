"""Job scheduling: when a job is due, who claims it, and how a run is recorded.

A job is a named function with a schedule. `claim_run` makes sure that, with several workers, one
of them starts a due job; `run_job` runs it and records the outcome by exception type only (never
the message, which could carry lead data).
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from nod import clock
from nod.db.models.jobs import JobRun

log = logging.getLogger("nod.worker")
ERROR_MAX_LENGTH = 128

SessionFactory = Callable[[], Session]


@dataclass(frozen=True)
class Every:
    seconds: int


@dataclass(frozen=True)
class DailyAt:
    hour: int
    minute: int
    timezone: str


@dataclass(frozen=True)
class Job:
    name: str
    schedule: Every | DailyAt
    run: Callable[[SessionFactory, datetime], dict[str, int]]


class JobIncomplete(Exception):
    """A job did its work but left something it must report as a failed run.

    `reason` is a short fixed code, recorded as the run's error; `counts` are what it did.
    """

    def __init__(self, reason: str, counts: dict[str, int]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.counts = dict(counts)


@dataclass(frozen=True)
class JobOutcome:
    name: str
    ok: bool
    counts: dict[str, int] = field(default_factory=dict)


def is_due(schedule: Every | DailyAt, last_started: datetime | None, now: datetime) -> bool:
    if isinstance(schedule, Every):
        return last_started is None or (now - last_started).total_seconds() >= schedule.seconds
    zone = ZoneInfo(schedule.timezone)
    local_now = now.astimezone(zone)
    if local_now.time() < time(schedule.hour, schedule.minute):
        return False
    return last_started is None or last_started.astimezone(zone).date() < local_now.date()


def claim_run(session_factory: SessionFactory, job: Job, now: datetime) -> bool:
    """True for exactly one worker per due run: the one that locks the job's row and marks it."""
    with session_factory() as db:
        db.execute(insert(JobRun).values(name=job.name).on_conflict_do_nothing())
        db.commit()
        row = db.scalars(
            select(JobRun).where(JobRun.name == job.name).with_for_update(skip_locked=True)
        ).one_or_none()
        if row is None:
            return False  # another worker holds the row right now
        if not is_due(job.schedule, row.last_started_at, now):
            return False
        row.last_started_at = now
        db.commit()
        return True


def _record(session_factory: SessionFactory, name: str, ok: bool, error: str | None) -> None:
    with session_factory() as db:
        db.execute(insert(JobRun).values(name=name).on_conflict_do_nothing())
        row = db.get(JobRun, name)
        row.last_finished_at = clock.now()
        row.last_ok = ok
        row.last_error = error
        db.commit()


def run_job(session_factory: SessionFactory, job: Job, now: datetime) -> JobOutcome:
    """Run `job` once, whatever its schedule, and record how it ended."""
    try:
        counts = job.run(session_factory, now)
    except JobIncomplete as exc:
        log.error("job %s incomplete reason=%s: %s", job.name, exc.reason, exc.counts)
        outcome = JobOutcome(job.name, False, exc.counts)
        error = exc.reason[:ERROR_MAX_LENGTH]
    except Exception as exc:
        log.exception("job %s failed", job.name)
        outcome = JobOutcome(job.name, False, {})
        error: str | None = type(exc).__name__[:ERROR_MAX_LENGTH]
    else:
        log.info("job %s: %s", job.name, counts)
        outcome = JobOutcome(job.name, True, dict(counts))
        error = None
    try:
        _record(session_factory, job.name, outcome.ok, error)
    except Exception:
        log.exception("job %s: could not record the run", job.name)
    return outcome


def run_due_jobs(
    session_factory: SessionFactory, jobs: Sequence[Job], now: datetime
) -> list[JobOutcome]:
    outcomes: list[JobOutcome] = []
    for job in jobs:
        try:
            if not claim_run(session_factory, job, now):
                continue
        except Exception:
            log.exception("job %s: could not claim the run", job.name)
            continue
        outcomes.append(run_job(session_factory, job, now))
    return outcomes
