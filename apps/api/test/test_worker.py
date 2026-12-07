import logging
import threading
import time

import pytest
from fixtures.contacts_world import pending_contact
from sqlalchemy import func, select

from nod.adapters.calls import CallRecorder
from nod.adapters.verifier import DisabledVerifier, DryRunVerifier
from nod.db.engine import make_session_factory
from nod.db.models.worker import WorkerHeartbeat
from nod.worker.jobs import JOB_NAMES, REVIEW_HOUR, _search_contacts, build_jobs
from nod.worker.main import run, wait_or_stop
from nod.worker.scheduler import Every, Job


def test_one_tick_writes_the_heartbeat(frozen_clock, engine, db) -> None:
    ticks = run(
        make_session_factory(engine),
        version="9.9.9",
        beat_seconds=0,
        stop=threading.Event(),
        max_ticks=1,
    )
    assert ticks == 1
    row = db.get(WorkerHeartbeat, 1)
    assert row.version == "9.9.9"
    assert row.last_tick_at == frozen_clock.now()


def test_repeated_ticks_keep_a_single_row(engine, db) -> None:
    run(
        make_session_factory(engine),
        version="1",
        beat_seconds=0,
        stop=threading.Event(),
        max_ticks=3,
    )
    assert db.scalar(select(func.count()).select_from(WorkerHeartbeat)) == 1


def test_a_failing_tick_is_logged_and_the_loop_continues(caplog) -> None:
    def broken_factory():
        raise RuntimeError("database unreachable")

    with caplog.at_level(logging.ERROR, logger="nod.worker"):
        ticks = run(
            broken_factory, version="x", beat_seconds=0, stop=threading.Event(), max_ticks=2
        )
    assert ticks == 2
    assert caplog.text.count("Heartbeat failed") == 2


def test_a_set_stop_event_ends_the_loop_before_any_tick() -> None:
    stop = threading.Event()
    stop.set()
    assert run(lambda: pytest.fail("must not tick"), version="x", beat_seconds=30, stop=stop) == 0


def test_a_stop_during_the_wait_ends_the_loop_promptly(engine) -> None:
    stop = threading.Event()
    thread = threading.Thread(
        target=run,
        args=(make_session_factory(engine),),
        kwargs={"version": "x", "beat_seconds": 30, "stop": stop},
        daemon=True,
    )
    thread.start()
    try:
        time.sleep(0.2)
        stop.set()
        thread.join(2.0)
        assert not thread.is_alive()
    finally:
        stop.set()


def test_the_loop_never_asks_to_wait_longer_than_one_slice(engine, monkeypatch) -> None:
    stop = threading.Event()
    requested: list[float] = []

    def recording_wait(timeout: float) -> bool:
        requested.append(timeout)
        return False

    monkeypatch.setattr(stop, "wait", recording_wait)
    run(make_session_factory(engine), version="x", beat_seconds=30, stop=stop, max_ticks=2)
    assert requested
    assert max(requested) <= 1.0
    assert sum(requested) == pytest.approx(30)


def test_wait_or_stop_waits_in_slices_of_at_most_one_second(monkeypatch) -> None:
    stop = threading.Event()
    requested: list[float] = []

    def recording_wait(timeout: float) -> bool:
        requested.append(timeout)
        return False

    monkeypatch.setattr(stop, "wait", recording_wait)
    wait_or_stop(stop, 3.5)
    assert requested
    assert max(requested) <= 1.0
    assert sum(requested) == pytest.approx(3.5)


def test_wait_or_stop_returns_as_soon_as_stop_is_set(monkeypatch) -> None:
    stop = threading.Event()
    requested: list[float] = []

    def wait_then_stop(timeout: float) -> bool:
        requested.append(timeout)
        stop.set()
        return True

    monkeypatch.setattr(stop, "wait", wait_then_stop)
    wait_or_stop(stop, 30)
    assert requested == [1.0]


def test_each_tick_runs_the_due_jobs_after_the_heartbeat(frozen_clock, engine, db) -> None:
    calls: list[object] = []

    def job_run(_session_factory, now) -> dict[str, int]:
        calls.append(now)
        return {"done": 1}

    run(
        make_session_factory(engine),
        version="1",
        beat_seconds=0,
        stop=threading.Event(),
        max_ticks=3,
        jobs=[Job("tick_job", Every(3600), job_run)],
    )
    assert calls == [frozen_clock.now()]  # claimed once; the next ticks find it not due
    assert db.get(WorkerHeartbeat, 1).version == "1"


def test_a_failing_job_does_not_stop_the_heartbeat(frozen_clock, engine, db) -> None:
    def broken(_session_factory, _now) -> dict[str, int]:
        raise RuntimeError("boom")

    ticks = run(
        make_session_factory(engine),
        version="2",
        beat_seconds=0,
        stop=threading.Event(),
        max_ticks=2,
        jobs=[Job("broken", Every(1), broken)],
    )
    assert ticks == 2
    assert db.get(WorkerHeartbeat, 1).version == "2"


def test_revision_runs_at_seven_madrid() -> None:
    assert REVIEW_HOUR == 7


class CountingProvider:
    def __init__(self, name: str) -> None:
        self.name = name
        self.lookups = 0

    def find(self, lead, target_title):
        self.lookups += 1
        return []


@pytest.mark.parametrize("name", ["dry_run", "apollo"])
def test_the_contact_search_skips_a_real_provider_while_the_verifier_is_disabled(
    engine, db, frozen_clock, caplog, name
) -> None:
    pending_contact(db)
    db.commit()
    provider = CountingProvider(name)
    recorder = CallRecorder(make_session_factory(engine))

    with caplog.at_level(logging.INFO, logger="nod.worker"):
        counts = _search_contacts(
            make_session_factory(engine),
            frozen_clock.now(),
            provider,
            30,
            DisabledVerifier(),
            recorder,
        )

    assert counts == {"found": 0, "rejected": 0, "none": 0, "capped": 0}
    assert provider.lookups == 0
    assert caplog.text.count("contact search skipped reason=verifier_disabled") == 1


@pytest.mark.parametrize(
    ("name", "verifier"),
    [
        ("manual", DisabledVerifier()),
        ("disabled", DisabledVerifier()),
        ("apollo", DryRunVerifier()),
    ],
)
def test_the_contact_search_runs_for_free_providers_or_with_a_verifier(
    engine, db, frozen_clock, name, verifier
) -> None:
    pending_contact(db)
    db.commit()
    provider = CountingProvider(name)

    counts = _search_contacts(
        make_session_factory(engine),
        frozen_clock.now(),
        provider,
        30,
        verifier,
        CallRecorder(make_session_factory(engine)),
    )

    assert provider.lookups == 1
    assert counts["none"] == 1


def test_the_inbox_and_sent_jobs_run_before_sending_in_every_tick(
    app_settings, engine, tmp_path
) -> None:
    """An opt-out read in a tick is honoured by the sends of that same tick."""
    settings = app_settings.model_copy(
        update={"mail_reader": "dry_run", "dryrun_inbox": tmp_path / "in", "dryrun_sent": tmp_path}
    )
    order = [job.name for job in build_jobs(settings, make_session_factory(engine))]

    assert order.index("inbox") < order.index("read_sent") < order.index("send")
    assert [name for name in JOB_NAMES if name in order] == order  # one order, written once
    assert JOB_NAMES.index("inbox") < JOB_NAMES.index("send")
