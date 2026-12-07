"""The inbox never stalls silently. A mail deferred again and again is parked with a trail,
a pool timeout is a database blip, and a tick that deferred is a failed run of the job."""

import hashlib

from fixtures.inbox_world import replies, sent_message, write_reply
from fixtures.send_world import NOW
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from nod.adapters.classifier import DryRunClassifier
from nod.adapters.mail_reader import DryRunMailReader
from nod.db.models import AuditEvent
from nod.db.models.jobs import JobRun
from nod.worker import jobs as jobs_module
from nod.worker.jobs import INBOX_DEFERRALS, _inbox, build_jobs
from nod.worker.scheduler import run_job


def _canceled():
    # A statement timeout is an OperationalError too, but it fails the same mail every time.
    return OperationalError("SELECT 1", {}, Exception("canceling statement due to timeout"))


def _always(failure):
    def handle(db, mail, classification, now):
        raise failure()

    return handle


def _one_mail(world, tmp_path):
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    message_id = write_reply(inbox, "a", message, world.contact_of(message).email, "Tell me more.")
    return inbox, message_id


def test_a_mail_deferred_five_times_is_parked_with_its_trail(world, tmp_path, monkeypatch) -> None:
    inbox, message_id = _one_mail(world, tmp_path)
    monkeypatch.setattr(jobs_module, "handle_incoming", _always(_canceled))
    deferrals: dict[str, int] = {}

    def tick() -> dict[str, int]:
        return _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier(), deferrals)

    assert INBOX_DEFERRALS == 5
    for _ in range(INBOX_DEFERRALS):
        assert tick() == {"received": 1, "stored": 0, "failed": 0, "deferred": 1}
        assert (inbox / "a.eml").exists()
    assert "mail.rejected" not in world.audit_actions()

    assert tick() == {"received": 1, "stored": 0, "failed": 1, "deferred": 0}

    assert (inbox / "rejected" / "a.eml").exists()
    digest = hashlib.sha256(message_id.encode()).hexdigest()[:16]
    with world.factory() as db:
        [event] = db.scalars(select(AuditEvent).where(AuditEvent.action == "mail.rejected"))
    assert event.details == {"hash": digest, "error": "deferred_cap"}
    assert deferrals == {}  # parked: nothing left to count
    assert tick() == {"received": 0, "stored": 0, "failed": 0, "deferred": 0}  # no stall


def test_a_handled_mail_starts_its_count_again(world, tmp_path, monkeypatch) -> None:
    inbox, _ = _one_mail(world, tmp_path)
    real = jobs_module.handle_incoming
    deferrals: dict[str, int] = {}
    monkeypatch.setattr(jobs_module, "handle_incoming", _always(_canceled))
    for _ in range(3):
        _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier(), deferrals)
    assert list(deferrals.values()) == [3]

    monkeypatch.setattr(jobs_module, "handle_incoming", real)
    counts = _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier(), deferrals)

    assert counts["stored"] == 1
    assert deferrals == {}


def test_a_pool_timeout_defers_the_mail_instead_of_parking_it(world, tmp_path, monkeypatch) -> None:
    inbox, _ = _one_mail(world, tmp_path)
    monkeypatch.setattr(
        jobs_module, "handle_incoming", _always(lambda: PoolTimeout("QueuePool limit"))
    )

    counts = _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier())

    assert counts == {"received": 1, "stored": 0, "failed": 0, "deferred": 1}
    assert (inbox / "a.eml").exists() and not (inbox / "rejected").exists()
    assert "mail.rejected" not in world.audit_actions()


def _inbox_job(world, inbox):
    settings = world.settings.model_copy(
        update={"mail_reader": "dry_run", "dryrun_inbox": inbox, "dryrun_sent": inbox.parent / "s"}
    )
    return {job.name: job for job in build_jobs(settings, world.factory)}["inbox"]


def test_a_tick_that_deferred_is_a_failed_run_of_the_job(world, tmp_path, monkeypatch) -> None:
    inbox, _ = _one_mail(world, tmp_path)
    job = _inbox_job(world, inbox)
    monkeypatch.setattr(jobs_module, "handle_incoming", _always(_canceled))

    outcome = run_job(world.factory, job, NOW)

    assert not outcome.ok
    assert outcome.counts == {"received": 1, "stored": 0, "failed": 0, "deferred": 1}
    with world.factory() as db:
        row = db.get(JobRun, "inbox")
    assert (row.last_ok, row.last_error) == (False, "deferred")


def test_the_job_keeps_its_count_from_tick_to_tick_and_parks_on_the_sixth(
    world, tmp_path, monkeypatch
) -> None:
    inbox, _ = _one_mail(world, tmp_path)
    job = _inbox_job(world, inbox)
    monkeypatch.setattr(jobs_module, "handle_incoming", _always(_canceled))

    outcomes = [run_job(world.factory, job, NOW) for _ in range(INBOX_DEFERRALS + 1)]

    assert [o.ok for o in outcomes] == [False] * INBOX_DEFERRALS + [True]
    assert outcomes[-1].counts["failed"] == 1
    assert (inbox / "rejected" / "a.eml").exists()


def test_a_clean_tick_is_an_ok_run(world, tmp_path) -> None:
    inbox, _ = _one_mail(world, tmp_path)

    outcome = run_job(world.factory, _inbox_job(world, inbox), NOW)

    assert outcome.ok and outcome.counts["stored"] == 1
    assert len(replies(world)) == 1
