"""The Sent folder: the threads the owner answers by hand, its job and cursor."""

import hashlib
from datetime import timedelta

import pytest
from fixtures.inbox_world import (
    contact_row,
    cursor_of,
    failing_on,
    replies,
    sent_job,
    sent_mail,
    sent_message,
    store_reply,
    three_sent,
    write_reply,
    write_sent,
)
from fixtures.send_world import NOW
from sqlalchemy import select

from nod.adapters.mail_reader import (
    DryRunMailReader,
)
from nod.db.models import AuditEvent, Mailbox, Reply
from nod.domain.inbox import handle_sent, mark_attended
from nod.domain.mailboxes import reading_mailbox
from nod.worker.jobs import _sent, build_jobs

# --- the sent folder: what the owner answers by hand
# -----------------------------------------------


def test_a_human_reply_in_sent_stops_the_agent_in_that_thread(world) -> None:
    message = sent_message(world)
    reply_id = store_reply(world, message)
    assert contact_row(world, message).agent_stopped_at is None
    answer = sent_mail(
        in_reply_to=replies(world)[0].message_id_smtp,
        to_address=world.contact_of(message).email,
    )

    with world.factory() as db:
        assert handle_sent(db, answer, NOW) is True
        db.commit()

    [reply] = replies(world)
    assert (reply.id, reply.handled_by, reply.handled_at) == (reply_id, "owner", NOW)
    assert contact_row(world, message).agent_stopped_at == NOW
    with world.factory() as db:
        [audit] = list(db.scalars(select(AuditEvent).where(AuditEvent.action == "reply.attended")))
    assert (audit.actor, audit.details["by"]) == ("sent-folder", "owner")


def test_the_recipient_pairs_a_reply_when_there_is_no_in_reply_to(world) -> None:
    message = sent_message(world)
    # A "not_interested": an older interested reply would be covered by the same answer.
    older = store_reply(world, message, "not_interested", received=NOW - timedelta(hours=2))
    newer = store_reply(world, message, received=NOW - timedelta(hours=1))
    other = sent_message(world)
    store_reply(world, other)

    with world.factory() as db:
        handled = handle_sent(
            db, sent_mail(to_address=world.contact_of(message).email.upper()), NOW
        )
        db.commit()

    assert handled is True
    by_id = {r.id: r for r in replies(world)}
    assert by_id[newer].handled_by == "owner"  # the latest one
    assert by_id[older].handled_at is None
    assert contact_row(world, other).agent_stopped_at is None


@pytest.mark.parametrize(
    "classification", ["bounce", "out_of_office", "unsubscribe", "do_not_contact"]
)
def test_the_recipient_fallback_never_attends_a_bounce_an_auto_reply_or_an_opt_out(
    world, classification
) -> None:
    message = sent_message(world)
    store_reply(world, message, classification)
    answer = sent_mail(to_address=world.contact_of(message).email)

    with world.factory() as db:
        assert handle_sent(db, answer, NOW) is False
        db.commit()

    assert replies(world)[0].handled_at is None
    assert contact_row(world, message).agent_stopped_at is None


@pytest.mark.parametrize(
    "classification", ["interested", "not_interested", "wants_human", "uncertain"]
)
def test_the_recipient_fallback_attends_a_conversational_reply_below_a_bounce(
    world, classification
) -> None:
    message = sent_message(world)
    wanted = store_reply(world, message, classification, received=NOW - timedelta(hours=2))
    store_reply(world, message, "bounce", received=NOW - timedelta(hours=1))
    store_reply(world, message, "out_of_office", received=NOW - timedelta(minutes=30))
    answer = sent_mail(to_address=world.contact_of(message).email)

    with world.factory() as db:
        assert handle_sent(db, answer, NOW) is True
        db.commit()

    by_id = {r.id: r for r in replies(world)}
    assert by_id[wanted].handled_by == "owner"
    assert sum(r.handled_at is not None for r in by_id.values()) == 1
    assert contact_row(world, message).agent_stopped_at == NOW


def test_an_explicit_in_reply_to_still_attends_a_bounce(world) -> None:
    message = sent_message(world)
    store_reply(world, message, "bounce")
    named = replies(world)[0].message_id_smtp

    with world.factory() as db:
        assert handle_sent(db, sent_mail(in_reply_to=named), NOW) is True
        db.commit()

    assert replies(world)[0].handled_by == "owner"


def test_warm_up_mail_in_sent_matches_nothing_and_does_nothing(world) -> None:
    message = sent_message(world)
    store_reply(world, message)
    before = world.audit_actions()

    with world.factory() as db:
        assert handle_sent(db, sent_mail(to_address="friend@elsewhere.example.com"), NOW) is False
        assert handle_sent(db, sent_mail(to_address=""), NOW) is False
        assert handle_sent(db, sent_mail(in_reply_to="<unknown@x.example.com>"), NOW) is False
        db.commit()

    assert replies(world)[0].handled_at is None
    assert contact_row(world, message).agent_stopped_at is None
    assert world.audit_actions() == before


def test_a_mail_outreach_sent_itself_is_not_a_human_answer(world) -> None:
    message = sent_message(world)
    store_reply(world, message)
    world.sql(
        "UPDATE outreach.messages SET provider_id = '<provider-1@graph.example.com>' "
        "WHERE id = :id",
        id=message.id,
    )
    address = world.contact_of(message).email

    with world.factory() as db:
        own = sent_mail(message_id_smtp=message.message_id_smtp, to_address=address)
        via_provider = sent_mail(
            message_id_smtp="<provider-1@graph.example.com>", to_address=address
        )
        assert handle_sent(db, own, NOW) is False
        assert handle_sent(db, via_provider, NOW) is False
        db.commit()

    assert replies(world)[0].handled_at is None


def test_an_attended_reply_is_not_attended_again(world) -> None:
    message = sent_message(world)
    store_reply(world, message)
    answer = sent_mail(to_address=world.contact_of(message).email)

    with world.factory() as db:
        assert handle_sent(db, answer, NOW) is True
        db.commit()
    with world.factory() as db:
        assert handle_sent(db, sent_mail(to_address=answer.to_address), NOW) is False
        db.commit()

    assert world.audit_actions().count("reply.attended") == 1


def test_an_in_reply_to_that_names_an_attended_reply_does_not_fall_back_to_another(world) -> None:
    message = sent_message(world)
    first = store_reply(world, message, received=NOW - timedelta(hours=2))
    second = store_reply(world, message, received=NOW - timedelta(hours=1))
    with world.factory() as db:
        named = db.get(Reply, first).message_id_smtp
    answer = sent_mail(in_reply_to=named, to_address=world.contact_of(message).email)

    with world.factory() as db:
        assert handle_sent(db, answer, NOW) is True  # the named one
        db.commit()
    with world.factory() as db:
        assert handle_sent(db, answer, NOW) is False  # named and attended: nothing more
        db.commit()

    by_id = {r.id: r for r in replies(world)}
    assert by_id[first].handled_by == "owner" and by_id[second].handled_at is None


# --- the job ----------------------------------------------------------------------------------


def test_the_job_attends_the_thread_and_keeps_the_cursor(world, tmp_path) -> None:
    message = sent_message(world)
    store_reply(world, message)
    sent = tmp_path / "sent"
    write_sent(
        sent,
        "001",
        to=world.contact_of(message).email,
        message_id="<j1@send.example.com>",
        in_reply_to=None,
    )
    write_sent(
        sent,
        "002",
        to="friend@elsewhere.example.com",
        message_id="<j2@send.example.com>",
        in_reply_to=None,
    )
    job = sent_job(world, sent)

    assert job.run(world.factory, NOW) == {"received": 2, "attended": 1, "failed": 0}
    assert cursor_of(world) == "002.eml"
    assert job.run(world.factory, NOW) == {"received": 0, "attended": 0, "failed": 0}
    assert replies(world)[0].handled_by == "owner"


def test_the_read_cursor_advances_only_to_the_last_contiguous_success(
    world, tmp_path, monkeypatch
) -> None:
    sent = tmp_path / "sent"
    three_sent(world, sent)
    job = sent_job(world, sent)
    failing_on(monkeypatch, "<j002@send.example.com>", None)

    # runs 1-3: the failing mail holds the cursor right behind it
    for received, attended in ((3, 1), (2, 0), (2, 0)):
        counts = job.run(world.factory, NOW)
        assert counts == {"received": received, "attended": attended, "failed": 1}
        assert cursor_of(world) == "001.eml"
    assert world.audit_actions().count("reply.attended") == 1
    assert "mail.sent_skipped" not in world.audit_actions()

    result = job.run(world.factory, NOW)  # run 4: parked, the cursor moves past it
    assert result == {"received": 2, "attended": 0, "failed": 0}
    assert cursor_of(world) == "003.eml"
    with world.factory() as db:
        [event] = list(
            db.scalars(select(AuditEvent).where(AuditEvent.action == "mail.sent_skipped"))
        )
    digest = hashlib.sha256(b"<j002@send.example.com>").hexdigest()[:16]
    assert event.details == {"hash": digest, "error": "RepeatedFailure"}
    assert job.run(world.factory, NOW) == {"received": 0, "attended": 0, "failed": 0}


def test_a_transient_sent_failure_advances_normally_with_no_skip_audit(
    world, tmp_path, monkeypatch
) -> None:
    sent = tmp_path / "sent"
    three_sent(world, sent)
    job = sent_job(world, sent)
    tries = failing_on(monkeypatch, "<j002@send.example.com>", 1)

    assert job.run(world.factory, NOW)["failed"] == 1
    assert cursor_of(world) == "001.eml"
    assert job.run(world.factory, NOW)["failed"] == 0
    assert cursor_of(world) == "003.eml"
    assert len(tries) == 2
    assert "mail.sent_skipped" not in world.audit_actions()
    assert world.audit_actions().count("reply.attended") == 1


def test_two_failures_then_a_success_never_park_the_mail(world, tmp_path, monkeypatch) -> None:
    sent = tmp_path / "sent"
    three_sent(world, sent)
    job = sent_job(world, sent)
    tries = failing_on(monkeypatch, "<j002@send.example.com>", 2)
    job.run(world.factory, NOW)
    job.run(world.factory, NOW)
    assert cursor_of(world) == "001.eml"
    job.run(world.factory, NOW)  # two failures, then it succeeds: nothing is parked
    assert cursor_of(world) == "003.eml"
    assert len(tries) == 3
    assert "mail.sent_skipped" not in world.audit_actions()


def test_the_sent_job_does_nothing_without_a_mailbox_to_keep_the_cursor_on(world, tmp_path) -> None:
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'disabled'")
    sent = tmp_path / "sent"
    write_sent(
        sent, "001", to="x@client.example.com", message_id="<j1@send.example.com>", in_reply_to=None
    )

    assert sent_job(world, sent).run(world.factory, NOW) == {
        "received": 0,
        "attended": 0,
        "failed": 0,
    }
    assert cursor_of(world) is None


def test_the_reading_mailbox_is_the_lowest_id_one_that_is_not_disabled(world) -> None:
    with world.factory() as db:
        assert reading_mailbox(db).id == world.mailbox.id
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'disabled'")
    with world.factory() as db:
        assert reading_mailbox(db) is None
        assert db.scalar(select(Mailbox.sent_cursor)) is None


def test_review_focus_2_owner_answers_from_his_client_and_the_agent_stays_out(
    world, tmp_path
) -> None:
    message = sent_message(world)
    address = world.contact_of(message).email
    inbox, sent = tmp_path / "inbox", tmp_path / "sent"
    reply_id = write_reply(
        inbox, "prospect", message, address, "Tell me more, I might be interested."
    )
    settings = world.settings.model_copy(
        update={"mail_reader": "dry_run", "dryrun_inbox": inbox, "dryrun_sent": sent}
    )
    jobs = {job.name: job for job in build_jobs(settings, world.factory)}
    assert jobs["inbox"].run(world.factory, NOW)["stored"] == 1
    assert contact_row(world, message).agent_stopped_at is None

    write_sent(
        sent, "001", to=address, message_id="<owner-answer@send.example.com>", in_reply_to=reply_id
    )
    assert jobs["read_sent"].run(world.factory, NOW) == {"received": 1, "attended": 1, "failed": 0}

    [reply] = replies(world)
    assert reply.handled_by == "owner"
    assert contact_row(world, message).agent_stopped_at == NOW


# --- A sent mail behind a held cursor is not handled twice ---------------------------------


def test_a_sent_mail_behind_a_held_cursor_is_not_handled_again(
    world, tmp_path, monkeypatch
) -> None:
    message = sent_message(world)
    # A "not_interested", which a second pairing would attend; an older interested reply would be
    # covered by the first answer already.
    older = store_reply(world, message, "not_interested", received=NOW - timedelta(hours=2))
    newer = store_reply(world, message, received=NOW - timedelta(hours=1))
    address = world.contact_of(message).email
    sent = tmp_path / "sent"
    write_sent(
        sent,
        "001",
        to="x@elsewhere.example.com",
        message_id="<jA@send.example.com>",
        in_reply_to=None,
    )
    write_sent(sent, "002", to=address, message_id="<jB@send.example.com>", in_reply_to=None)
    reader = DryRunMailReader(tmp_path / "inbox", sent)
    failing_on(monkeypatch, "<jA@send.example.com>", None)
    failures: dict[str, int] = {}
    handled: set[str] = set()

    def run() -> dict[str, int]:
        return _sent(world.factory, NOW, reader, failures, handled)

    def attended_ids() -> set[int]:
        return {r.id for r in replies(world) if r.handled_at is not None}

    assert run() == {"received": 2, "attended": 1, "failed": 1}  # B attends the newest reply
    assert attended_ids() == {newer}
    assert cursor_of(world) is None
    for _ in range(2):  # A still fails: B is not handled again, so R1 is left alone
        assert run() == {"received": 2, "attended": 0, "failed": 1}
        assert attended_ids() == {newer}
    assert world.audit_actions().count("reply.attended") == 1
    assert len(handled) == 1 and len(failures) == 1

    assert run() == {"received": 2, "attended": 0, "failed": 0}  # A is skipped, both are passed
    assert cursor_of(world) == "002.eml"
    assert attended_ids() == {newer} and older not in attended_ids()
    assert world.audit_actions().count("mail.sent_skipped") == 1
    assert handled == set() and failures == {}


# --- Attending the newest reply covers the older interested ones -------------------------


def _waiting(world) -> list[int]:
    """The interested replies nobody has attended yet."""
    return [
        r.id
        for r in replies(world)
        if r.classification in ("interested", "wants_human") and r.handled_at is None
    ]


def test_owner_answering_the_newest_reply_from_sent_attends_the_older_interested_ones(
    world,
) -> None:
    message = sent_message(world)
    older = store_reply(world, message, received=NOW - timedelta(hours=3))
    out_of_office = store_reply(world, message, "out_of_office", received=NOW - timedelta(hours=2))
    newest = store_reply(world, message, received=NOW - timedelta(hours=1))
    assert set(_waiting(world)) == {older, newest}
    newest_id = next(r.message_id_smtp for r in replies(world) if r.id == newest)

    with world.factory() as db:
        assert handle_sent(db, sent_mail(in_reply_to=newest_id), NOW) is True
        db.commit()

    attended = {r.id: (r.handled_by, r.handled_at) for r in replies(world)}
    assert attended[newest] == ("owner", NOW)
    assert attended[older] == ("owner", NOW)  # one answer to the thread covers it
    assert attended[out_of_office] == (None, None)  # not a person asking anything
    assert _waiting(world) == []
    assert world.audit_actions().count("reply.attended") == 2


@pytest.mark.parametrize("by", ["manual", "owner"])
def test_attending_by_hand_also_attends_the_older_interested_replies(world, by) -> None:
    message = sent_message(world)
    older = store_reply(world, message, received=NOW - timedelta(hours=2))
    newest = store_reply(world, message, received=NOW - timedelta(hours=1))
    later = store_reply(world, message, received=NOW)  # newer than the one attended: stays

    with world.factory() as db:
        mark_attended(db, newest, by=by, now=NOW, actor="owner:U1")
        db.commit()

    attended = {r.id: r.handled_by for r in replies(world)}
    assert (attended[older], attended[newest], attended[later]) == (by, by, None)
    assert _waiting(world) == [later]
