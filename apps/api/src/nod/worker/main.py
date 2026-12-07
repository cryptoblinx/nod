"""Background worker. Heartbeat and the scheduled jobs."""

import logging
import threading
from collections.abc import Callable, Sequence

from sqlalchemy.orm import Session

from nod import clock
from nod.domain import heartbeat
from nod.worker.scheduler import Job, run_due_jobs

log = logging.getLogger("nod.worker")
# On Windows a Ctrl+C or CTRL_BREAK is only noticed when a blocking Event.wait returns, so one
# long wait would delay a clean stop by the whole interval. Waiting in short slices bounds that.
MAX_WAIT_SLICE_SECONDS = 1.0


def wait_or_stop(stop: threading.Event, seconds: float) -> None:
    """Wait up to `seconds`, returning early once `stop` is set, in slices of at most one second."""
    remaining = seconds
    while remaining > 0 and not stop.is_set():
        step = min(remaining, MAX_WAIT_SLICE_SECONDS)
        stop.wait(step)
        remaining -= step


def run(
    session_factory: Callable[[], Session],
    *,
    version: str,
    beat_seconds: float,
    stop: threading.Event,
    max_ticks: int | None = None,
    jobs: Sequence[Job] = (),
) -> int:
    """Tick until `stop` is set (or `max_ticks` ticks, for tests). Returns the tick count."""
    ticks = 0
    while not stop.is_set():
        try:
            with session_factory() as db:
                heartbeat.beat(db, version)
                db.commit()
        except Exception:
            # Keep running: a stale heartbeat on the Overview is the visible signal.
            log.exception("Heartbeat failed; retrying next tick")
        try:
            run_due_jobs(session_factory, jobs, clock.now())
        except Exception:
            log.exception("Jobs failed; retrying next tick")
        ticks += 1
        if max_ticks is not None and ticks >= max_ticks:
            break
        wait_or_stop(stop, beat_seconds)
    return ticks
