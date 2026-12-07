"""Confirm after the commit and what a database failure does to incoming mail."""

import hashlib

import pytest
from fixtures.inbox_world import (
    CommitLog,
    SpyReader,
    replies,
    sent_message,
    write_reply,
    write_sent,
)
from fixtures.send_world import NOW
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from nod.adapters.classifier import DryRunClassifier
from nod.adapters.mail_reader import (
    DisabledMailReader,
    DryRunMailReader,
)
from nod.db.models import AuditEvent
from nod.worker import jobs as jobs_module
from nod.worker.jobs import _inbox

# --- the reader contract ---------------------------------------------------------------------


def test_fetch_new_returns_the_same_mail_until_it_is_acked_or_rejected(tmp_path) -> None:
    inbox = tmp_path / "inbox"
    message = type("M", (), {"message_id_smtp": "<sent-1@send.example.com>"})()
    write_reply(inbox, "a", message, "ana@client.example.com", "One.")
    write_reply(inbox, "b", message, "ana@client.example.com", "Two.")
    reader = DryRunMailReader(inbox)

    first = reader.fetch_new()
    again = reader.fetch_new()
    assert [m.message_id_smtp for m in again] == [m.message_id_smtp for m in first]

    reader.ack(first[0].ack_token)
    reader.reject(first[1].ack_token)

    assert reader.fetch_new() == []
    assert (inbox / "done" / "a.eml").exists() and (inbox / "rejected" / "b.eml").exists()


def test_a_token_that_is_a_path_cannot_move_a_file_outside_the_inbox(tmp_path) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    outside = tmp_path / "outside.eml"
    outside.write_bytes(b"x")

    DryRunMailReader(inbox).ack("../outside.eml")
    DryRunMailReader(inbox).reject("../outside.eml")

    assert outside.exists()


def test_the_disabled_reader_acks_and_reads_nothing() -> None:
    reader = DisabledMailReader()
    reader.ack("x")
    reader.reject("x")
    assert reader.fetch_new() == []
    assert reader.fetch_sent_since("abc") == ([], "abc")


def test_the_sent_reader_returns_what_is_after_the_cursor(tmp_path) -> None:
    sent = tmp_path / "sent"
    for name in ("001", "002"):
        write_sent(
            sent,
            name,
            to="ana@client.example.com",
            message_id=f"<{name}@s.example.com>",
            in_reply_to="<r@c.example.com>",
        )
    (sent / "003.eml").write_bytes(b"not a mail \xff\xfe")  # parsed leniently: still a mail
    reader = DryRunMailReader(tmp_path / "inbox", sent)

    mails, cursor = reader.fetch_sent_since(None)
    assert [m.message_id_smtp for m in mails[:2]] == ["<001@s.example.com>", "<002@s.example.com>"]
    assert mails[0].in_reply_to == "<r@c.example.com>"
    assert mails[0].to_address == "ana@client.example.com"
    assert mails[0].sent_at == NOW
    assert cursor == "003.eml"
    assert reader.fetch_sent_since(cursor) == ([], "003.eml")
    mails, cursor = reader.fetch_sent_since("001.eml")
    assert len(mails) == 2 and cursor == "003.eml"
    assert DryRunMailReader(tmp_path / "inbox").fetch_sent_since(None) == ([], None)


# --- The order of commit and ack -----------------------------------------------------


def test_ack_is_called_only_after_commit(world, tmp_path) -> None:
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    write_reply(inbox, "one", message, world.contact_of(message).email, "Tell me more.")

    with CommitLog() as log:
        counts = _inbox(
            world.factory, NOW, SpyReader(DryRunMailReader(inbox), log), DryRunClassifier()
        )

    assert counts == {"received": 1, "stored": 1, "failed": 0, "deferred": 0}
    assert log.events == ["commit", "ack"]
    assert (inbox / "done" / "one.eml").exists()


def test_a_crash_between_store_and_ack_rereads_and_stores_once(world, tmp_path) -> None:
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    message_id = write_reply(
        inbox, "one", message, world.contact_of(message).email, "Tell me more."
    )
    classifier = DryRunClassifier()

    with CommitLog() as log:
        crashing = SpyReader(DryRunMailReader(inbox), log, crash_on_ack=True)
        with pytest.raises(SystemExit):
            _inbox(world.factory, NOW, crashing, classifier)
    assert [r.message_id_smtp for r in replies(world)] == [message_id]  # stored before the crash
    assert (inbox / "one.eml").exists()  # but never confirmed

    counts = _inbox(world.factory, NOW, DryRunMailReader(inbox), classifier)

    assert counts == {
        "received": 1,
        "stored": 0,
        "failed": 0,
        "deferred": 0,
    }  # read again, stored once
    assert [r.message_id_smtp for r in replies(world)] == [message_id]
    assert (inbox / "done" / "one.eml").exists()
    with world.factory() as db:
        events = list(
            db.scalars(select(AuditEvent.action).where(AuditEvent.action == "reply.received"))
        )
    assert events == ["reply.received"]


def test_a_crash_before_the_commit_loses_nothing(world, tmp_path) -> None:
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    write_reply(inbox, "one", message, world.contact_of(message).email, "Tell me more.")
    real = jobs_module.handle_incoming

    def dies(db, mail, classification, now):
        real(db, mail, classification, now)
        raise SystemExit("the process died before the commit")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(jobs_module, "handle_incoming", dies)
        with pytest.raises(SystemExit):
            _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier())
    assert replies(world) == []
    assert (inbox / "one.eml").exists()

    counts = _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier())

    assert counts == {"received": 1, "stored": 1, "failed": 0, "deferred": 0}
    assert len(replies(world)) == 1


def test_a_failed_mail_is_rejected_not_acked(world, tmp_path, monkeypatch) -> None:
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    write_reply(inbox, "one", message, world.contact_of(message).email, "Tell me more.")

    def boom(db, mail, classification, now):
        raise RuntimeError("boom")

    monkeypatch.setattr(jobs_module, "handle_incoming", boom)
    with CommitLog() as log:
        counts = _inbox(
            world.factory, NOW, SpyReader(DryRunMailReader(inbox), log), DryRunClassifier()
        )

    assert counts == {"received": 1, "stored": 0, "failed": 1, "deferred": 0}
    assert log.events == ["commit", "reject"]  # the audit row is committed, then the mail parked
    assert (inbox / "rejected" / "one.eml").exists()


def test_a_rejected_mail_leaves_an_audit_row_with_its_hash_and_the_error_type(
    world, tmp_path, monkeypatch, caplog
) -> None:
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    message_id = write_reply(
        inbox, "secret-file-name", message, world.contact_of(message).email, "Tell me more."
    )

    def boom(db, mail, classification, now):
        raise RuntimeError("boom")

    monkeypatch.setattr(jobs_module, "handle_incoming", boom)
    with caplog.at_level("INFO"):
        _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier())

    digest = hashlib.sha256(message_id.encode()).hexdigest()[:16]
    with world.factory() as db:
        [event] = list(db.scalars(select(AuditEvent).where(AuditEvent.action == "mail.rejected")))
    assert event.details == {"hash": digest, "error": "RuntimeError"}
    assert event.entity_id == digest
    assert f"hash={digest}" in caplog.text
    assert "secret-file-name" not in caplog.text
    assert world.contact_of(message).email not in caplog.text
    assert message_id not in caplog.text
    assert world.contact_of(message).email not in str(event.details)


# --- A database failure defers the mail, it does not park it -----------------------------


def _db_down():
    return OperationalError("SELECT 1", {}, Exception("server closed the connection"))


def _dropped():
    return DBAPIError("SELECT 1", {}, Exception("gone"), connection_invalidated=True)


def _interface():
    return InterfaceError("SELECT 1", {}, Exception("closed"))


@pytest.mark.parametrize("failure", [_db_down, _dropped, _interface])
def test_a_database_failure_defers_the_mail_and_the_rest_of_the_batch(
    world, tmp_path, monkeypatch, caplog, failure
) -> None:
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    address = world.contact_of(message).email
    first = write_reply(inbox, "a", message, address, "Tell me more.")
    write_reply(inbox, "b", message, address, "And more.")
    real = jobs_module.handle_incoming
    calls: list[str] = []

    def down(db, mail, classification, now):
        calls.append(mail.message_id_smtp)
        raise failure()

    monkeypatch.setattr(jobs_module, "handle_incoming", down)
    with caplog.at_level("INFO"):
        counts = _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier())

    assert counts == {"received": 2, "stored": 0, "failed": 0, "deferred": 1}
    assert calls == [first]  # the batch stopped at the first one
    assert sorted(p.name for p in inbox.glob("*.eml")) == ["a.eml", "b.eml"]
    assert not (inbox / "rejected").exists()
    assert "mail.rejected" not in world.audit_actions()
    digest = hashlib.sha256(first.encode()).hexdigest()[:16]
    assert f"incoming mail deferred hash={digest} error=" in caplog.text

    monkeypatch.setattr(jobs_module, "handle_incoming", real)  # the next tick
    counts = _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier())

    assert counts == {"received": 2, "stored": 2, "failed": 0, "deferred": 0}
    assert len(replies(world)) == 2


def test_a_value_error_still_parks_the_mail(world, tmp_path, monkeypatch) -> None:
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    write_reply(inbox, "a", message, world.contact_of(message).email, "Tell me more.")

    def bad(db, mail, classification, now):
        raise ValueError("the mail's own content")

    monkeypatch.setattr(jobs_module, "handle_incoming", bad)
    counts = _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier())

    assert counts == {"received": 1, "stored": 0, "failed": 1, "deferred": 0}
    assert (inbox / "rejected" / "a.eml").exists()
    assert world.audit_actions().count("mail.rejected") == 1


def test_a_failure_writing_the_rejected_audit_defers_instead_of_parking(
    world, tmp_path, monkeypatch, caplog
) -> None:
    message = sent_message(world)
    inbox = tmp_path / "inbox"
    message_id = write_reply(inbox, "a", message, world.contact_of(message).email, "Hi.")

    def bad(db, mail, classification, now):
        raise ValueError("the mail's own content")

    def audit_down(db, **kwargs):
        raise _db_down()

    monkeypatch.setattr(jobs_module, "handle_incoming", bad)
    monkeypatch.setattr(jobs_module, "record_mail_failure", audit_down)
    with caplog.at_level("INFO"):
        counts = _inbox(world.factory, NOW, DryRunMailReader(inbox), DryRunClassifier())

    assert counts == {"received": 1, "stored": 0, "failed": 0, "deferred": 1}
    assert (inbox / "a.eml").exists() and not (inbox / "rejected").exists()
    digest = hashlib.sha256(message_id.encode()).hexdigest()[:16]
    assert f"mail.rejected not audited hash={digest} error=OperationalError" in caplog.text
