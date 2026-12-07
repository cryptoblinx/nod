"""What comes back, in dry run: replies, bounces and opt-outs, complaints, the reader."""

from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path
from uuid import uuid4

import pytest
from fixtures.pipeline import make_message
from fixtures.send_world import NOW, World, go_autonomous
from sqlalchemy import select

from nod.adapters import mail_reader as mail_reader_module
from nod.adapters.classifier import DryRunClassifier
from nod.adapters.mail_reader import (
    DisabledMailReader,
    DryRunMailReader,
    IncomingMail,
    build_mail_reader,
)
from nod.config import Settings
from nod.db.models import (
    AuditEvent,
    Contact,
    Lead,
    Mailbox,
    Message,
    Outcome,
    Reply,
    Suppression,
)
from nod.domain import autonomy
from nod.domain.drafting.prompts_classify import classify_system_prompt
from nod.domain.inbox import (
    OPT_OUTS,
    REPLY_TEXT_LIMIT,
    handle_incoming,
    record_complaint,
)
from nod.worker import jobs as jobs_module
from nod.worker.jobs import JOB_NAMES, build_jobs

YESTERDAY = NOW - timedelta(days=1)


def sent(world: World, **fields) -> Message:
    """A message that went out an hour ago, to a contact whose lead is `contacted`."""
    message = world.message(status="sent", sent_at=NOW - timedelta(hours=1), **fields)
    world.sql(
        "UPDATE outreach.leads SET status = 'contacted' WHERE id = :id",
        id=world.contact_of(message).lead_id,
    )
    return message


def mail_for(world: World, message: Message, **fields) -> IncomingMail:
    """A reply to the message, from its recipient."""
    values = {
        "message_id_smtp": f"<{uuid4().hex}@client.example.com>",
        "in_reply_to": message.message_id_smtp,
        "from_address": world.contact_of(message).email,
        "subject": "Re: your opening",
        "text": "Thanks for the note.",
        "received": NOW,
    }
    values.update(fields)
    return IncomingMail(ack_token="", **values)


def deliver(world: World, mail: IncomingMail, classification: str) -> int | None:
    with world.factory() as db:
        reply = handle_incoming(db, mail, classification, NOW)
        db.commit()
        return None if reply is None else reply.id


def replies(world: World) -> list[Reply]:
    with world.factory() as db:
        return list(db.scalars(select(Reply).order_by(Reply.id)))


def lead_of(world: World, message: Message) -> tuple[str, str | None]:
    with world.factory() as db:
        row = db.execute(
            select(Lead.status, Lead.status_reason).where(
                Lead.id == world.contact_of(message).lead_id
            )
        ).one()
    return row.status, row.status_reason


def contact_row(world: World, message: Message) -> Contact:
    with world.factory() as db:
        return db.get(Contact, message.contact_id)


def suppressions(world: World) -> list[Suppression]:
    with world.factory() as db:
        return list(db.scalars(select(Suppression).order_by(Suppression.id)))


def outcomes(world: World) -> list[Outcome]:
    with world.factory() as db:
        return list(db.scalars(select(Outcome).order_by(Outcome.id)))


def level(world: World) -> str:
    with world.factory() as db:
        return autonomy.current(db, autonomy.SEND_ACTION).level


# --- A human reply -----------------------------------------------------------------


def test_a_human_reply_stops_the_sequence(world) -> None:
    message = sent(world)
    contact = world.contact_of(message)
    follow_up = make_message(
        world.db, contact=contact, step_number=2, footer=world.footer, approved_by="owner"
    )
    follow_up.status = "scheduled"
    follow_up.scheduled_for = NOW - timedelta(minutes=1)
    world.db.commit()

    assert deliver(world, mail_for(world, message), "interested") is not None

    stopped = contact_row(world, message)
    assert stopped.sequence_stopped_at == NOW
    assert stopped.stop_reason == "reply"
    assert lead_of(world, message) == ("replied", None)
    [outcome] = outcomes(world)
    assert (outcome.message_id, outcome.kind, outcome.occurred_on, outcome.actor) == (
        message.id,
        "reply",
        NOW.date(),
        "inbox",
    )
    counts = world.tick()
    assert counts["discarded"] == 1
    assert world.stored(follow_up).status == "discarded"
    assert world.emls() == []


def test_a_no_reply_stops_the_sequence_and_is_not_interest(world) -> None:
    message = sent(world)

    deliver(world, mail_for(world, message), "not_interested")

    assert contact_row(world, message).stop_reason == "reply"
    assert lead_of(world, message) == ("replied", None)
    assert [o.kind for o in outcomes(world)] == ["not_interested"]


def test_a_reply_is_paired_by_the_message_it_answers(world) -> None:
    message = sent(world)
    other = sent(world)

    deliver(world, mail_for(world, message, from_address="someone.else@example.org"), "interested")

    [reply] = replies(world)
    assert (reply.message_id, reply.contact_id) == (message.id, message.contact_id)
    assert contact_row(world, other).sequence_stopped_at is None


def test_a_reply_without_a_thread_header_is_paired_by_the_contact_address(world) -> None:
    older = sent(world)
    contact = world.contact_of(older)
    newer = make_message(
        world.db, contact=contact, step_number=2, footer=world.footer, approved_by="owner"
    )
    newer.status = "sent"
    newer.sent_at = NOW - timedelta(minutes=5)
    world.db.commit()

    deliver(world, mail_for(world, older, in_reply_to=None), "interested")

    [reply] = replies(world)
    assert (reply.message_id, reply.contact_id) == (newer.id, contact.id)


# --- A hard bounce -----------------------------------------------------------------


def test_a_hard_bounce_suppresses_the_address(world) -> None:
    message = sent(world)
    contact = world.contact_of(message)
    bounce = mail_for(world, message, from_address="mailer-daemon@send.example.com")

    deliver(world, bounce, "bounce")

    assert world.stored(message).status == "bounced"
    [row] = suppressions(world)
    assert (row.kind, row.value, row.reason, row.source) == (
        "email",
        contact.email,
        "hard_bounce",
        "reply",
    )
    assert lead_of(world, message) == ("discarded", "hard_bounce")
    assert contact_row(world, message).stop_reason == "hard_bounce"


# --- An opt-out --------------------------------------------------------------------


def test_an_opt_out_reply_suppresses_the_same_day(world) -> None:
    message = sent(world)
    contact = world.contact_of(message)
    domain = contact.email.rpartition("@")[2]
    neighbour = world.message()
    world.sql(
        "UPDATE outreach.contacts SET email = :email WHERE id = :id",
        email=f"other@{domain}",
        id=neighbour.contact_id,
    )

    deliver(world, mail_for(world, message, text="Please unsubscribe me."), "unsubscribe")

    assert {(row.kind, row.value, row.reason, row.source) for row in suppressions(world)} == {
        ("email", contact.email, "unsubscribed", "reply"),
        ("domain", domain, "unsubscribed", "reply"),
    }
    stopped = contact_row(world, message)
    assert (stopped.sequence_stopped_at, stopped.stop_reason) == (NOW, "unsubscribed")
    assert lead_of(world, message) == ("discarded", "unsubscribed")
    assert [o.kind for o in outcomes(world)] == ["unsubscribe"]
    counts = world.tick()
    assert counts["discarded"] == 1
    assert world.stored(neighbour).status == "discarded"
    assert world.emls() == []


def test_do_not_contact_is_suppressed_with_its_own_code(world) -> None:
    message = sent(world)

    deliver(world, mail_for(world, message, text="Do not contact me again."), "do_not_contact")

    assert {row.reason for row in suppressions(world)} == {"do_not_contact"}
    assert contact_row(world, message).stop_reason == "do_not_contact"
    assert [o.kind for o in outcomes(world)] == ["unsubscribe"]


def test_an_opt_out_of_an_already_suppressed_auto_recipient_demotes(world) -> None:
    go_autonomous(world.db)
    message = sent(world, approved_by="auto")
    email = world.contact_of(message).email
    domain = email.rpartition("@")[2]
    # The address was on the list before the email went out: a guard failed.
    world.sql(
        "INSERT INTO outreach.suppression (kind, value, reason, source, created_at) "
        "VALUES ('domain', :domain, 'manual', 'test', :created_at)",
        domain=domain,
        created_at=YESTERDAY - timedelta(days=30),
    )
    assert level(world) == "autonomous"

    deliver(world, mail_for(world, message), "unsubscribe")

    assert level(world) == "with_approval"
    with world.factory() as db:
        details = db.scalars(
            select(AuditEvent.details).where(AuditEvent.action == "autonomy.demoted")
        ).all()
    assert [(d["action"], d["cause"]) for d in details] == [
        ("send_email", "suppressed_unsubscribed"),
        ("reply_email", "suppressed_unsubscribed"),
    ]


def test_an_opt_out_of_a_fresh_auto_recipient_does_not_demote(world) -> None:
    go_autonomous(world.db)
    message = sent(world, approved_by="auto")

    deliver(world, mail_for(world, message), "unsubscribe")

    assert level(world) == "autonomous"


def test_a_suppression_added_after_the_send_does_not_demote(world) -> None:
    go_autonomous(world.db)
    message = sent(world, approved_by="auto")
    email = world.contact_of(message).email
    world.sql(
        "INSERT INTO outreach.suppression (kind, value, reason, source, created_at) "
        "VALUES ('email', :email, 'manual', 'test', :created_at)",
        email=email,
        created_at=NOW,
    )

    deliver(world, mail_for(world, message), "unsubscribe")

    assert level(world) == "autonomous"


# --- the rest of the classifications and the storage rules ---------------------------------


def test_out_of_office_keeps_the_sequence(world) -> None:
    message = sent(world)

    deliver(world, mail_for(world, message, text="I am out of office."), "out_of_office")

    [reply] = replies(world)
    assert reply.classification == "out_of_office"
    assert contact_row(world, message).sequence_stopped_at is None
    assert lead_of(world, message) == ("contacted", None)
    assert suppressions(world) == []
    assert outcomes(world) == []


def test_a_duplicate_incoming_mail_is_ignored(world) -> None:
    message = sent(world)
    mail = mail_for(world, message)

    first = deliver(world, mail, "interested")
    second = deliver(world, mail, "interested")

    assert first is not None
    assert second is None
    assert len(replies(world)) == 1
    assert len(outcomes(world)) == 1


def stranger(**fields) -> IncomingMail:
    values = {
        "message_id_smtp": "<stranger@elsewhere.example.org>",
        "in_reply_to": "<nobody@send.example.com>",
        "from_address": "Stranger@Elsewhere.Example.org",
        "subject": "Hello",
        "text": "Unsubscribe me please.",
        "received": NOW,
    }
    values.update(fields)
    return IncomingMail(ack_token="", **values)


@pytest.mark.parametrize("classification", ["unsubscribe", "do_not_contact"])
def test_an_unmatched_opt_out_suppresses_the_sender_address_only(world, classification) -> None:
    deliver(world, stranger(), classification)

    [reply] = replies(world)
    assert (reply.message_id, reply.contact_id, reply.classification) == (
        None,
        None,
        classification,
    )
    [row] = suppressions(world)
    assert (row.kind, row.value, row.reason, row.source) == (
        "email",
        "stranger@elsewhere.example.org",
        {"unsubscribe": "unsubscribed", "do_not_contact": "do_not_contact"}[classification],
        "reply_unmatched",
    )
    assert outcomes(world) == []


@pytest.mark.parametrize(
    "classification", ["interested", "not_interested", "out_of_office", "bounce"]
)
def test_other_unmatched_mail_is_stored_and_suppresses_nothing(world, classification) -> None:
    deliver(world, stranger(), classification)

    [reply] = replies(world)
    assert (reply.message_id, reply.contact_id) == (None, None)
    assert suppressions(world) == []
    assert outcomes(world) == []


@pytest.mark.parametrize("address", ["", "not-an-address", "@elsewhere.example.org"])
def test_an_unmatched_opt_out_without_a_usable_address_is_only_stored(
    world, address, caplog
) -> None:
    with caplog.at_level("WARNING"):
        deliver(world, stranger(from_address=address), "unsubscribe")

    assert len(replies(world)) == 1
    assert suppressions(world) == []
    assert "reason=bad_address" in caplog.text


def test_an_opt_out_from_an_alias_suppresses_the_alias_too(world) -> None:
    message = sent(world)
    contact = world.contact_of(message)
    domain = contact.email.rpartition("@")[2]

    deliver(world, mail_for(world, message, from_address="Alias@Other.Example.org"), "unsubscribe")

    assert {(row.kind, row.value, row.source) for row in suppressions(world)} == {
        ("email", contact.email, "reply"),
        ("domain", domain, "reply"),
        ("email", "alias@other.example.org", "reply"),
    }
    assert contact_row(world, message).stop_reason == "unsubscribed"


def test_an_opt_out_from_the_contact_address_adds_no_extra_row(world) -> None:
    message = sent(world)

    deliver(world, mail_for(world, message), "unsubscribe")

    assert sorted(row.kind for row in suppressions(world)) == ["domain", "email"]


def test_reply_text_is_plain_and_capped(world) -> None:
    message = sent(world)
    long_text = "x" * 6000

    deliver(world, mail_for(world, message, text=long_text), "interested")
    deliver(world, mail_for(world, message, text="Hello   there\n\n  friend\t!"), "out_of_office")

    long_reply, spaced_reply = replies(world)
    assert REPLY_TEXT_LIMIT == 5000
    assert long_reply.body == "x" * 5000
    assert spaced_reply.body == "Hello there\nfriend !"  # spaces collapsed, line starts kept


def test_the_audit_event_and_the_log_carry_ids_only(world, caplog) -> None:
    message = sent(world)
    secret = "My private phone number is 555-0100"

    with caplog.at_level("DEBUG"):
        deliver(world, mail_for(world, message, text=secret, subject=secret), "interested")

    with world.factory() as db:
        [event] = db.scalars(select(AuditEvent).where(AuditEvent.action == "reply.received")).all()
    assert set(event.details) == {"reply_id", "message_id", "contact_id", "classification"}
    assert event.details["classification"] == "interested"
    assert secret not in caplog.text
    assert world.contact_of(message).email not in caplog.text


# --- complaints ----------------------------------------------------------------------------


def test_a_spam_complaint_pauses_suppresses_and_demotes(world) -> None:
    go_autonomous(world.db)
    message = sent(world)
    contact = world.contact_of(message)
    domain = contact.email.rpartition("@")[2]

    with world.factory() as db:
        record_complaint(db, contact_id=contact.id, actor="owner", now=NOW)
        db.commit()

    assert {(row.kind, row.value, row.reason) for row in suppressions(world)} == {
        ("email", contact.email, "spam_complaint"),
        ("domain", domain, "spam_complaint"),
    }
    stopped = contact_row(world, message)
    assert (stopped.sequence_stopped_at, stopped.stop_reason) == (NOW, "spam_complaint")
    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("paused", "spam_complaint")
    assert mailbox.paused_at == NOW
    assert level(world) == "with_approval"
    with world.factory() as db:
        details = list(db.scalars(select(AuditEvent.details)))
    assert all(contact.email not in str(d) for d in details)


def test_a_complaint_adds_its_reason_to_the_ones_already_there(world) -> None:
    message = sent(world)
    contact = world.contact_of(message)
    earlier = NOW - timedelta(hours=5)
    world.sql(
        "UPDATE outreach.mailboxes SET send_status = 'paused', pause_reason = 'bounces', "
        "paused_at = :earlier",
        earlier=earlier,
    )

    with world.factory() as db:
        record_complaint(db, contact_id=contact.id, actor="owner", now=NOW)
        db.commit()

    mailbox = world.mailbox_row()
    assert mailbox.pause_reason == "bounces; spam_complaint"
    assert mailbox.paused_at == earlier  # the mailbox has been paused since the first reason


# --- the dry-run reader and classifier -----------------------------------------------------


def write_eml(path: Path, *, message_id: str, text: str, multipart: bool = False) -> None:
    mail = EmailMessage()
    mail["Message-ID"] = message_id
    mail["In-Reply-To"] = "<sent-1@send.example.com>"
    mail["From"] = "Ana Client <Ana@Client.Example.com>"
    mail["To"] = "sender1@send.example.com"
    mail["Subject"] = "Re: your opening"
    mail.set_content(text)
    if multipart:
        mail.add_alternative(f"<p>{text}</p>", subtype="html")
    path.write_bytes(mail.as_bytes())


def test_the_dry_run_reader_reads_in_place_and_ack_moves_the_files(tmp_path, frozen_clock) -> None:
    frozen_clock.set(NOW)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    write_eml(inbox / "b.eml", message_id="<b@client.example.com>", text="Second one.")
    write_eml(
        inbox / "a.eml", message_id="<a@client.example.com>", text="First one.", multipart=True
    )
    (inbox / "notes.txt").write_text("not a mail")
    reader = DryRunMailReader(inbox)

    mails = reader.fetch_new()

    assert [m.message_id_smtp for m in mails] == [
        "<a@client.example.com>",
        "<b@client.example.com>",
    ]
    first = mails[0]
    assert first.in_reply_to == "<sent-1@send.example.com>"
    assert first.from_address == "Ana@Client.Example.com"
    assert first.subject == "Re: your opening"
    assert first.text.strip() == "First one."
    assert first.received == NOW
    assert first.ack_token == "a.eml"
    assert sorted(p.name for p in inbox.glob("*.eml")) == ["a.eml", "b.eml"]  # nothing moved yet
    assert [m.message_id_smtp for m in reader.fetch_new()] == [m.message_id_smtp for m in mails]

    for mail in mails:
        reader.ack(mail.ack_token)

    assert sorted(p.name for p in inbox.glob("*.eml")) == []
    assert sorted(p.name for p in (inbox / "done").glob("*.eml")) == ["a.eml", "b.eml"]
    assert (inbox / "notes.txt").exists()
    assert reader.fetch_new() == []


def test_a_missing_inbox_folder_reads_nothing(tmp_path) -> None:
    assert DryRunMailReader(tmp_path / "missing").fetch_new() == []
    assert DisabledMailReader().fetch_new() == []


def test_the_reader_is_chosen_by_the_setting(tmp_path) -> None:
    base = Settings(database_url="postgresql+psycopg://u@localhost/x", _env_file=None)
    assert base.mail_reader == "disabled"
    assert isinstance(build_mail_reader(base), DisabledMailReader)
    dry = base.model_copy(update={"mail_reader": "dry_run", "dryrun_inbox": tmp_path})
    reader = build_mail_reader(dry)
    assert isinstance(reader, DryRunMailReader)
    assert reader.inbox == tmp_path
    assert reader.sent == dry.dryrun_sent


def classify(*, sender="ana@client.example.com", subject="Re: hi", text="Tell me more.") -> str:
    mail = IncomingMail("<x@y.example.com>", None, sender, subject, text, NOW, ack_token="")
    return DryRunClassifier().classify(mail)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"sender": "MAILER-DAEMON@mx.example.com"}, "bounce"),
        ({"sender": "postmaster@mx.example.com", "text": "unsubscribe"}, "bounce"),
        ({"text": "Please do not contact me."}, "do_not_contact"),
        ({"text": "Unsubscribe"}, "unsubscribe"),
        ({"text": "Remove me from this list"}, "unsubscribe"),
        ({"subject": "STOP", "text": "ok"}, "unsubscribe"),
        ({"text": " stop \n"}, "unsubscribe"),
        ({"text": "Please don't stop writing, tell me more."}, "interested"),
        ({"text": "I am out of office until Monday."}, "out_of_office"),
        ({"text": "Thanks, not interested."}, "not_interested"),
        ({"text": "Sure, call me Tuesday."}, "wants_human"),
    ],
)
def test_the_dry_run_classifier_follows_its_fixed_rules(fields, expected) -> None:
    assert classify(**fields) == expected


@pytest.mark.parametrize(
    "fields",
    [{"text": "stop"}, {"text": "Stop."}, {"text": "STOP!"}, {"subject": "Stop", "text": "ok"}],
    ids=["bare", "full_stop", "shouted", "subject"],
)
def test_a_bare_stop_reply_is_an_opt_out_in_the_fallback_classifier_and_the_prompt_names_it(
    fields,
) -> None:
    # The line "Reply 'stop' and we will not write again." must be kept: a bare stop
    # lands in an opt-out class (the sequence ends and the address is suppressed).
    assert classify(**fields) in OPT_OUTS
    # The model classifier is told that asking to stop is an opt-out, and the label it wins over.
    prompt = classify_system_prompt()
    assert "stop receiving these emails" in prompt
    assert "choose the opt-out label" in prompt


# --- the job -------------------------------------------------------------------------------


def test_the_inbox_job_exists_only_with_a_mail_reader(tmp_path) -> None:
    base = Settings(database_url="postgresql+psycopg://u@localhost/x", _env_file=None)
    off = {job.name for job in build_jobs(base, lambda: None)}
    on = {
        job.name: job
        for job in build_jobs(
            base.model_copy(update={"mail_reader": "dry_run", "dryrun_inbox": tmp_path}),
            lambda: None,
        )
    }

    assert "inbox" in JOB_NAMES and "read_sent" in JOB_NAMES
    assert "inbox" not in off and "read_sent" not in off
    assert on["read_sent"].schedule.seconds == 180
    assert "health" in off
    assert on["inbox"].schedule.seconds == 180
    assert on["health"].schedule.seconds == 3600


BAD_CHARSET_EML = (
    b"Message-ID: <bad-charset@client.example.com>\r\n"
    b"From: Ana <ana@client.example.com>\r\n"
    b"Subject: Re: your opening\r\n"
    b"Content-Type: text/plain; charset=x-no-such-charset\r\n"
    b"\r\n"
    b"Please unsubscribe me.\r\n"
)


BROKEN_EML = BAD_CHARSET_EML.replace(b"Message-ID:", b"X-Broken: yes\r\nMessage-ID:")


@pytest.fixture
def broken_mail(monkeypatch):
    """A mail marked `X-Broken` cannot be parsed at all, whatever its text says."""
    real = mail_reader_module.parse_mail

    def parse(raw, received, ack_token):
        if b"X-Broken: yes" in raw:
            raise ValueError("this mail cannot be parsed")
        return real(raw, received, ack_token)

    monkeypatch.setattr(mail_reader_module, "parse_mail", parse)


def test_a_mail_in_an_unknown_charset_is_read_not_dropped(tmp_path, caplog) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "a-odd.eml").write_bytes(BAD_CHARSET_EML)

    with caplog.at_level("WARNING"):
        [mail] = DryRunMailReader(inbox).fetch_new()

    assert mail.message_id_smtp == "<bad-charset@client.example.com>"
    assert mail.text.strip() == "Please unsubscribe me."
    assert "unknown charset" in caplog.text
    assert "unsubscribe" not in caplog.text.lower()  # the warning never quotes the mail


def test_an_opt_out_in_an_unknown_charset_is_honoured(world, tmp_path) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "a-odd.eml").write_bytes(BAD_CHARSET_EML)
    settings = world.settings.model_copy(update={"mail_reader": "dry_run", "dryrun_inbox": inbox})
    jobs = {job.name: job for job in build_jobs(settings, world.factory)}

    counts = jobs["inbox"].run(world.factory, NOW)

    assert counts == {"received": 1, "stored": 1, "failed": 0, "deferred": 0}
    assert [r.classification for r in replies(world)] == ["unsubscribe"]


def test_an_unreadable_eml_is_parked_and_does_not_block_the_rest(
    tmp_path, caplog, broken_mail
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "a-bad.eml").write_bytes(BROKEN_EML)
    write_eml(inbox / "b-good.eml", message_id="<good@client.example.com>", text="Hello.")
    reader = DryRunMailReader(inbox)

    with caplog.at_level("WARNING"):
        mails = reader.fetch_new()

    assert [m.message_id_smtp for m in mails] == ["<good@client.example.com>"]
    assert [p.name for p in (inbox / "rejected").glob("*.eml")] == ["a-bad.eml"]
    assert [p.name for p in inbox.glob("*.eml")] == ["b-good.eml"]
    reader.ack(mails[0].ack_token)
    assert [p.name for p in (inbox / "done").glob("*.eml")] == ["b-good.eml"]
    assert list(inbox.glob("*.eml")) == []
    assert "error=ValueError" in caplog.text
    assert "unsubscribe" not in caplog.text.lower()
    assert reader.fetch_new() == []


def test_the_inbox_job_goes_on_after_an_unreadable_eml(world, tmp_path, broken_mail) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "a-bad.eml").write_bytes(BROKEN_EML)
    write_eml(inbox / "b-good.eml", message_id="<good@client.example.com>", text="Unsubscribe.")
    settings = world.settings.model_copy(update={"mail_reader": "dry_run", "dryrun_inbox": inbox})
    jobs = {job.name: job for job in build_jobs(settings, world.factory)}

    counts = jobs["inbox"].run(world.factory, NOW)

    assert counts == {"received": 1, "stored": 1, "failed": 0, "deferred": 0}
    assert (inbox / "rejected" / "a-bad.eml").exists()
    assert [r.classification for r in replies(world)] == ["unsubscribe"]


def test_one_failing_mail_does_not_discard_the_others(world, tmp_path, monkeypatch) -> None:
    sent(world)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for name in ("a", "b", "c"):
        write_eml(inbox / f"{name}.eml", message_id=f"<{name}@client.example.com>", text="Hi.")
    real = jobs_module.handle_incoming

    def flaky(db, mail, classification, now):
        if mail.message_id_smtp == "<b@client.example.com>":
            raise RuntimeError("boom")
        return real(db, mail, classification, now)

    monkeypatch.setattr(jobs_module, "handle_incoming", flaky)
    settings = world.settings.model_copy(update={"mail_reader": "dry_run", "dryrun_inbox": inbox})
    jobs = {job.name: job for job in build_jobs(settings, world.factory)}

    counts = jobs["inbox"].run(world.factory, NOW)

    assert counts == {"received": 3, "stored": 2, "failed": 1, "deferred": 0}
    assert sorted(p.name for p in (inbox / "done").glob("*.eml")) == ["a.eml", "c.eml"]
    assert [p.name for p in (inbox / "rejected").glob("*.eml")] == ["b.eml"]  # parked, not stuck
    assert list(inbox.glob("*.eml")) == []
    assert sorted(r.message_id_smtp for r in replies(world)) == [
        "<a@client.example.com>",
        "<c@client.example.com>",
    ]


def test_the_inbox_job_reads_classifies_and_handles(world, tmp_path) -> None:
    message = sent(world)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    mail = EmailMessage()
    mail["Message-ID"] = "<job-1@client.example.com>"
    mail["In-Reply-To"] = message.message_id_smtp
    mail["From"] = world.contact_of(message).email
    mail["Subject"] = "Re: your opening"
    mail.set_content("Please unsubscribe me.")
    (inbox / "one.eml").write_bytes(mail.as_bytes())
    settings = world.settings.model_copy(update={"mail_reader": "dry_run", "dryrun_inbox": inbox})
    jobs = {job.name: job for job in build_jobs(settings, world.factory)}

    counts = jobs["inbox"].run(world.factory, NOW)

    assert counts == {"received": 1, "stored": 1, "failed": 0, "deferred": 0}
    [reply] = replies(world)
    assert reply.classification == "unsubscribe"
    assert {row.reason for row in suppressions(world)} == {"unsubscribed"}
    assert (inbox / "done" / "one.eml").exists()
    assert jobs["inbox"].run(world.factory, NOW) == {
        "received": 0,
        "stored": 0,
        "failed": 0,
        "deferred": 0,
    }


def test_the_mailbox_is_untouched_by_a_plain_reply(world) -> None:
    message = sent(world)

    deliver(world, mail_for(world, message), "interested")

    with world.factory() as db:
        mailbox = db.get(Mailbox, world.mailbox.id)
    assert (mailbox.send_status, mailbox.pause_reason) == ("ok", None)
