"""NOD_MAIL_PROVIDER=smtp with NOD_MAIL_READER=provider: the worker reads over IMAP.

Before the IMAP reader existed this combination raised on every tick of the inbox and sent jobs.
"""

import logging
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

import pytest
from fixtures.imap import FakeImap
from fixtures.pipeline import make_campaign, make_mailbox
from fixtures.send_world import NOW, RAMP_START, World
from sqlalchemy import select

from nod.adapters import mail_imap
from nod.config import Settings
from nod.db.models import Mailbox, Message, Reply
from nod.domain.sending.send import resolve_uncertain
from nod.worker.jobs import build_jobs

OWN = "sender@send.example.com"


@pytest.fixture
def smtp_settings(world: World, tmp_path: Path) -> Settings:
    logins = tmp_path / "logins.json"
    logins.write_text(f'{{"{world.mailbox.address}": {{"password": "pw"}}}}', encoding="utf-8")
    return Settings(
        database_url=world.settings.database_url,
        unsubscribe_base_url=world.settings.unsubscribe_base_url,
        postal_address=world.settings.postal_address,
        assistant_name=world.settings.assistant_name,
        owner_name=world.settings.owner_name,
        mail_provider="smtp",
        mail_reader="provider",
        mail_smtp_host="smtp.send.example.com",
        mail_imap_host="imap.send.example.com",
        mail_credentials_file=logins,
        _env_file=None,
    )


@pytest.fixture
def imap(monkeypatch: pytest.MonkeyPatch) -> FakeImap:
    fake = FakeImap({"INBOX": {}, "Sent Items": {}})
    monkeypatch.setattr(mail_imap, "_tls_connection", lambda host, port: fake)
    return fake


def reply_to(message: Message, address: str) -> bytes:
    mail = EmailMessage()
    mail["Message-ID"] = "<r1@client.example.com>"
    mail["In-Reply-To"] = message.message_id_smtp
    mail["From"] = address
    mail["Subject"] = "Re: your opening"
    mail.set_content("Tell me more.")
    return mail.as_bytes()


def jobs(settings: Settings, world: World) -> dict:
    return {job.name: job for job in build_jobs(settings, world.factory)}


def test_the_inbox_job_stores_a_reply_read_over_imap(
    world: World, imap: FakeImap, smtp_settings: Settings
) -> None:
    message = world.message(status="sent", sent_at=NOW - timedelta(hours=1))
    with world.factory() as db:
        db.get(Mailbox, world.mailbox.id).read_cursor = "7:0"
        db.commit()
    imap.folders["INBOX"][1] = reply_to(message, world.contact_of(message).email)

    counts = jobs(smtp_settings, world)["inbox"].run(world.factory, NOW)

    assert counts == {"received": 1, "stored": 1, "failed": 0, "deferred": 0}
    with world.factory() as db:
        assert db.scalars(select(Reply.message_id)).all() == [message.id]
        assert db.get(Mailbox, world.mailbox.id).read_cursor == "7:1"


def test_a_mailbox_with_no_login_is_skipped_and_the_other_is_still_read(
    world: World, imap: FakeImap, smtp_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    other = make_mailbox(world.db, ramp_start=RAMP_START, send_mode="dry_run")
    make_campaign(world.db, mailbox=other, name="us-b")
    world.db.commit()
    with world.factory() as db:
        db.get(Mailbox, world.mailbox.id).read_cursor = "7:0"
        db.commit()

    with caplog.at_level(logging.WARNING, logger="nod"):
        counts = jobs(smtp_settings, world)["inbox"].run(world.factory, NOW)

    assert counts["received"] == 0
    assert "has no reader" in caplog.text
    assert f"mailbox {other.id} " in caplog.text
    assert other.address not in caplog.text  # never an address in the logs
    assert str(smtp_settings.mail_credentials_file) not in caplog.text


def test_the_sent_job_and_the_uncertain_lookup_use_the_imap_folder(
    world: World, imap: FakeImap, smtp_settings: Settings
) -> None:
    from nod.adapters.sender import sender_for

    message = world.message(status="uncertain", sent_at=NOW - timedelta(hours=1))
    with world.factory() as db:
        db.get(Mailbox, world.mailbox.id).send_mode = "live"
        db.commit()
    copy = EmailMessage()
    copy["Message-ID"] = message.message_id_smtp
    copy["To"] = world.contact_of(message).email
    copy.set_content("hi")
    imap.folders["Sent Items"][1] = copy.as_bytes()

    def factory(mode, *, gate_complete, outbox, settings=None, mailbox=None):
        return sender_for(
            mode, gate_complete=True, outbox=outbox, settings=smtp_settings, mailbox=mailbox
        )

    counts = resolve_uncertain(world.factory, settings=smtp_settings, sender_factory=factory)

    assert counts["resolved"] == 1
    sent = jobs(smtp_settings, world)["read_sent"].run(world.factory, NOW)
    assert sent is not None  # the job runs instead of raising "no reader" on every tick
