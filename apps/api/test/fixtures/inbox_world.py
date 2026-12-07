"""The inbox world: mails written as files, replies stored, readers that log their acks.

Shared by test_inbox_ack.py and test_inbox_sent.py (the Sent folder).
"""

from datetime import timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from fixtures.send_world import NOW, World
from nod.adapters.mail_reader import (
    DryRunMailReader,
    IncomingMail,
    SentMail,
)
from nod.db.models import Contact, Message, Reply
from nod.domain.inbox import handle_incoming
from nod.worker import jobs as jobs_module
from nod.worker.jobs import build_jobs


def sent_message(world: World) -> Message:
    return world.message(status="sent", sent_at=NOW - timedelta(hours=1))


def write_reply(inbox: Path, name: str, message: Message, address: str, text: str) -> str:
    mail = EmailMessage()
    message_id = f"<{name}-{uuid4().hex[:8]}@client.example.com>"
    mail["Message-ID"] = message_id
    mail["In-Reply-To"] = message.message_id_smtp
    mail["From"] = address
    mail["Subject"] = "Re: your opening"
    mail.set_content(text)
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / f"{name}.eml").write_bytes(mail.as_bytes())
    return message_id


def write_sent(
    folder: Path, name: str, *, to: str, message_id: str, in_reply_to: str | None
) -> None:
    mail = EmailMessage()
    mail["Message-ID"] = message_id
    if in_reply_to is not None:
        mail["In-Reply-To"] = in_reply_to
    mail["From"] = "owner@send.example.com"
    mail["To"] = to
    mail["Date"] = format_datetime(NOW)
    mail["Subject"] = "Re: your opening"
    mail.set_content("Happy to talk.")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.eml").write_bytes(mail.as_bytes())


def replies(world: World) -> list[Reply]:
    with world.factory() as db:
        return list(db.scalars(select(Reply).order_by(Reply.id)))


def contact_row(world: World, message: Message) -> Contact:
    with world.factory() as db:
        return db.get(Contact, message.contact_id)


def store_reply(
    world: World, message: Message, classification: str = "interested", **fields
) -> int:
    values = {
        "message_id_smtp": f"<{uuid4().hex}@client.example.com>",
        "in_reply_to": message.message_id_smtp,
        "from_address": world.contact_of(message).email,
        "subject": "Re: your opening",
        "text": "Tell me more.",
        "received": NOW,
    }
    values.update(fields)
    with world.factory() as db:
        reply = handle_incoming(db, IncomingMail(ack_token="", **values), classification, NOW)
        db.commit()
        return reply.id


def sent_mail(**fields) -> SentMail:
    values = {
        "message_id_smtp": f"<{uuid4().hex}@send.example.com>",
        "in_reply_to": None,
        "to_address": "nobody@elsewhere.example.com",
        "sent_at": NOW,
        "cursor": "000.eml",
    }
    values.update(fields)
    return SentMail(**values)


class CommitLog:
    """Every real commit the database makes, in order, next to what the reader is told."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def __enter__(self) -> "CommitLog":
        event.listen(Session, "after_commit", self._commit)
        return self

    def __exit__(self, *exc) -> None:
        event.remove(Session, "after_commit", self._commit)

    def _commit(self, _session) -> None:
        self.events.append("commit")


class SpyReader:
    def __init__(self, inner: DryRunMailReader, log: CommitLog, *, crash_on_ack: bool = False):
        self.inner, self.log, self.crash_on_ack = inner, log, crash_on_ack

    def fetch_new(self):
        return self.inner.fetch_new()

    def ack(self, token: str) -> None:
        self.log.events.append("ack")
        if self.crash_on_ack:
            raise SystemExit("the process died before the ack was written")
        self.inner.ack(token)

    def reject(self, token: str) -> None:
        self.log.events.append("reject")
        self.inner.reject(token)


def sent_job(world: World, sent: Path):
    settings = world.settings.model_copy(
        update={
            "mail_reader": "dry_run",
            "dryrun_inbox": sent.parent / "inbox",
            "dryrun_sent": sent,
        }
    )
    return {job.name: job for job in build_jobs(settings, world.factory)}["read_sent"]


def cursor_of(world: World) -> str | None:
    return world.mailbox_row().sent_cursor


def three_sent(world: World, sent: Path) -> str:
    """Three sent mails: the first answers a reply, two are warm-up. Returns the address."""
    message = sent_message(world)
    store_reply(world, message)
    address = world.contact_of(message).email
    for name, to in (
        ("001", address),
        ("002", "friend@elsewhere.example.com"),
        ("003", "b@c.example"),
    ):
        write_sent(sent, name, to=to, message_id=f"<j{name}@send.example.com>", in_reply_to=None)
    return address


def failing_on(monkeypatch, message_id: str, times: int | None) -> list[int]:
    """Make handle_sent fail for one mail (`times` times, or always if None); returns the tries."""
    real = jobs_module.handle_sent
    tries: list[int] = []

    def flaky(db, mail, now):
        if mail.message_id_smtp == message_id:
            tries.append(1)
            if times is None or len(tries) <= times:
                raise RuntimeError("boom")
        return real(db, mail, now)

    monkeypatch.setattr(jobs_module, "handle_sent", flaky)
    return tries
