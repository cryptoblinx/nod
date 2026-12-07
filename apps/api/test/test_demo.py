"""`nod demo`: an invented dry-run journey in an empty database, and nothing anywhere else."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from nod.adapters.sender import DemoDataPresent
from nod.cli import main
from nod.config import Settings
from nod.db.engine import make_session_factory
from nod.db.models import Campaign, Contact, Footer, Lead, Mailbox, Message, SequenceStep
from nod.domain import demo
from nod.domain.sending.live_check import live_checklist
from nod.domain.sending.mode import set_send_mode
from nod.worker.jobs import build_jobs
from nod.worker.scheduler import run_job

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)  # a Tuesday, mid-morning in every US zone
URL = "postgresql+psycopg://app:pw@127.0.0.1:5432/nod"


def _count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def test_an_empty_database_gets_the_whole_journey(db) -> None:
    result = demo.seed(db, now=NOW)
    db.commit()

    mailbox = db.get(Mailbox, result.mailbox_id)
    assert (mailbox.send_mode, mailbox.provider) == ("dry_run", "dry_run")
    campaign = db.get(Campaign, result.campaign_id)
    assert campaign.status == "active"
    assert campaign.offer and campaign.proof
    assert _count(db, SequenceStep) == 2
    assert _count(db, Footer) == 1
    assert result.leads == _count(db, Lead) == 10
    assert {lead.status for lead in db.scalars(select(Lead))} == {"qualified"}


def test_demo_leads_are_test_leads_under_example_com(db) -> None:
    demo.seed(db, now=NOW)
    db.commit()

    leads = list(db.scalars(select(Lead)))
    # The `test` origin is what the send guard reads: even on a live mailbox, mail to these leads
    # goes to the owner's own test addresses or nowhere.
    assert {lead.origin for lead in leads} == {"test"}
    assert all(lead.website.endswith(".example.com") for lead in leads)
    assert all(".example.com/" in lead.signal_url for lead in leads)
    assert db.scalar(select(Mailbox.address)).endswith("@send.example.com")


@pytest.mark.parametrize("existing", ["mailbox", "lead"])
def test_a_database_with_data_is_refused_and_left_alone(db, existing: str) -> None:
    demo.seed(db, now=NOW)
    db.commit()
    if existing == "lead":  # a mailbox alone is enough; so is anything left of an earlier run
        assert _count(db, Lead) == 10

    with pytest.raises(demo.DemoRefused, match="empty"):
        demo.seed(db, now=NOW)
    db.rollback()

    assert (_count(db, Mailbox), _count(db, Campaign), _count(db, Lead)) == (1, 1, 10)


def test_the_dry_run_worker_puts_ten_demo_drafts_in_review(engine, db, tmp_path) -> None:
    demo.seed(db, now=NOW)
    db.commit()
    settings = Settings(
        database_url=URL,
        drafter="dry_run",
        contact_provider="dry_run",
        email_verifier="dry_run",
        dryrun_outbox=tmp_path / "outbox",
        _env_file=None,
    )
    factory = make_session_factory(engine)
    jobs = {job.name: job for job in build_jobs(settings, factory)}

    for name in ("take_leads", "find_contacts", "draft", "review"):
        assert run_job(factory, jobs[name], NOW).ok, name

    db.expire_all()
    assert _count(db, Contact) == 10
    assert _count(db, Message) == 10
    assert {message.status for message in db.scalars(select(Message))} == {"in_review"}
    addresses = list(db.scalars(select(Contact.email)))
    # The dry-run provider invents its people under the reserved .invalid domain.
    assert all(address.endswith("@dry-run.invalid") for address in addresses)


def test_the_command_prints_the_next_steps_and_refuses_a_second_run(cli_env, capsys) -> None:
    assert main(["demo"]) == 0
    assert "Review" in capsys.readouterr().out

    assert main(["demo"]) == 1
    assert "only goes into an empty one" in capsys.readouterr().err


def test_no_mailbox_goes_live_next_to_the_demo(db, tmp_path) -> None:
    """The demo footer names an invented company: it must never be under a real email."""
    result = demo.seed(db, now=NOW)
    db.commit()
    settings = Settings(database_url=URL, _env_file=None)

    with pytest.raises(DemoDataPresent):
        set_send_mode(
            db,
            result.mailbox_id,
            "live",
            actor="owner",
            unsubscribe_base_url="https://unsubscribe.example.com",
            settings=settings,
        )
    db.rollback()

    mailbox = db.get(Mailbox, result.mailbox_id)
    assert mailbox.send_mode == "dry_run"
    first = live_checklist(db, mailbox, settings, NOW)[0]
    assert (first.code, first.status) == ("demo", "missing")
