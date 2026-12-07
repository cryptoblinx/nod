import logging
import threading
from datetime import UTC, datetime, timedelta

from fixtures.clock import DEFAULT_NOW
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from nod.db.models.jobs import JobRun
from nod.worker.scheduler import (
    DailyAt,
    Every,
    Job,
    claim_run,
    is_due,
    run_due_jobs,
    run_job,
)

NOON = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


HOURLY = Every(3600)


def counting_job(name: str = "counting", schedule: Every | DailyAt = HOURLY):
    calls: list[datetime] = []

    def run(_session_factory, now: datetime) -> dict[str, int]:
        calls.append(now)
        return {"done": len(calls)}

    return Job(name, schedule, run), calls


def test_every_is_due_after_its_interval() -> None:
    schedule = Every(3600)
    assert is_due(schedule, None, NOON)
    assert not is_due(schedule, NOON - timedelta(seconds=3599), NOON)
    assert is_due(schedule, NOON - timedelta(seconds=3600), NOON)


def test_daily_at_runs_once_a_day_at_9_valencia() -> None:
    schedule = DailyAt(9, 0, "Europe/Madrid")
    assert not is_due(schedule, None, datetime(2026, 11, 2, 7, 59, tzinfo=UTC))
    assert is_due(schedule, None, datetime(2026, 11, 2, 8, 0, tzinfo=UTC))
    started = datetime(2026, 11, 2, 8, 0, tzinfo=UTC)
    assert not is_due(schedule, started, datetime(2026, 11, 2, 15, 0, tzinfo=UTC))
    assert is_due(schedule, started, datetime(2026, 11, 3, 8, 0, tzinfo=UTC))


def test_daily_at_follows_the_local_clock_across_the_dst_change() -> None:
    schedule = DailyAt(9, 0, "Europe/Madrid")
    # Madrid leaves summer time on 2026-10-25: 09:00 local is 07:00 UTC before, 08:00 UTC after.
    assert is_due(schedule, None, datetime(2026, 10, 24, 7, 0, tzinfo=UTC))
    assert not is_due(schedule, None, datetime(2026, 10, 26, 7, 59, tzinfo=UTC))
    assert is_due(schedule, None, datetime(2026, 10, 26, 8, 0, tzinfo=UTC))


def test_a_due_job_is_claimed_once_until_it_is_due_again(engine) -> None:
    factory = sessionmaker(engine, expire_on_commit=False)
    job, _ = counting_job()
    assert claim_run(factory, job, NOON)
    assert not claim_run(factory, job, NOON + timedelta(seconds=10))
    assert claim_run(factory, job, NOON + timedelta(seconds=3600))


def test_two_workers_claim_a_job_once(engine) -> None:
    factory = sessionmaker(engine, expire_on_commit=False)
    job, _ = counting_job()
    barrier = threading.Barrier(2)
    results: list[bool] = []

    def worker() -> None:
        barrier.wait(timeout=10)
        results.append(claim_run(factory, job, NOON))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(results) == [False, True]


def test_run_due_jobs_runs_each_due_job_once_and_records_it(frozen_clock, engine, db) -> None:
    factory = sessionmaker(engine, expire_on_commit=False)
    job, calls = counting_job()
    outcomes = run_due_jobs(factory, [job], NOON)
    assert [(o.name, o.ok, o.counts) for o in outcomes] == [("counting", True, {"done": 1})]
    assert run_due_jobs(factory, [job], NOON + timedelta(seconds=5)) == []
    assert calls == [NOON]
    row = db.scalars(select(JobRun).where(JobRun.name == "counting")).one()
    assert (row.last_started_at, row.last_finished_at, row.last_ok, row.last_error) == (
        NOON,
        DEFAULT_NOW,
        True,
        None,
    )


def test_a_failing_job_is_recorded_by_type_and_the_loop_goes_on(engine, db, caplog) -> None:
    factory = sessionmaker(engine, expire_on_commit=False)

    def explode(_session_factory, _now) -> dict[str, int]:
        raise ValueError("secret detail about a lead")

    failing = Job("failing", Every(60), explode)
    healthy, calls = counting_job("healthy")
    with caplog.at_level(logging.INFO, logger="nod.worker"):
        outcomes = run_due_jobs(factory, [failing, healthy], NOON)
    assert [(o.name, o.ok) for o in outcomes] == [("failing", False), ("healthy", True)]
    assert calls == [NOON]
    row = db.scalars(select(JobRun).where(JobRun.name == "failing")).one()
    assert row.last_ok is False
    assert row.last_error == "ValueError"
    assert "job failing failed" in caplog.text
    assert "job healthy: {'done': 1}" in caplog.text


def test_run_job_ignores_the_schedule(engine) -> None:
    factory = sessionmaker(engine, expire_on_commit=False)
    job, calls = counting_job()
    assert run_job(factory, job, NOON).ok
    assert run_job(factory, job, NOON).ok
    assert len(calls) == 2
