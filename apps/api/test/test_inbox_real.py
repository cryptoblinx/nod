"""The real inbox, part one: DSN bounces, quoted text, and the replies a person has to answer.

The mails are invented `.eml` files (fixtures/mails/) read through the same parser the dry-run
reader uses; the classification is the dry-run one unless a test says otherwise.
"""

import logging
from dataclasses import replace
from datetime import timedelta

import pytest
from fixtures.eml import load_eml, mail_from
from fixtures.pipeline import make_message
from fixtures.send_world import NOW, World, go_autonomous
from sqlalchemy import select
from test_inbox import (
    contact_row,
    deliver,
    lead_of,
    level,
    mail_for,
    outcomes,
    replies,
    sent,
    suppressions,
)
from test_quotes import GMAIL_BOTTOM, OUTLOOK_BOTTOM

from nod.adapters.classifier import DryRunClassifier
from nod.adapters.mail_reader import DryRunMailReader, IncomingMail
from nod.db.models import AuditEvent, Message
from nod.domain.inbox import HANDOFF
from nod.worker import jobs as jobs_module
from nod.worker.jobs import build_jobs


def dsn_for(world: World, message: Message, name: str, **fields) -> IncomingMail:
    """A bounce notification about the message, as the reader would parse it."""
    mail = mail_from(
        name,
        original_id=message.message_id_smtp,
        recipient=world.contact_of(message).email,
    )
    return replace(mail, **fields)


def classified(mail: IncomingMail) -> str:
    return DryRunClassifier().classify(mail)


def audit_actions(world: World) -> list[str]:
    return world.audit_actions()


# --- bounces ------------------------------------------------------------------------------


def test_a_5xx_dsn_is_a_hard_bounce_that_suppresses_and_is_not_a_send_error(world) -> None:
    message = sent(world)
    contact = world.contact_of(message)
    mail = dsn_for(world, message, "dsn_m365")
    assert classified(mail) == "bounce"

    deliver(world, mail, "bounce")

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
    mailbox = world.mailbox_row()
    assert (mailbox.consecutive_send_errors, mailbox.send_status) == (0, "ok")
    [reply] = replies(world)
    assert (reply.classification, reply.message_id) == ("bounce", message.id)


def test_a_4xx_dsn_is_soft_and_counts_for_nothing(world) -> None:
    message = sent(world)
    mail = dsn_for(world, message, "dsn_gmail")
    assert (mail.is_dsn, mail.dsn_status) == (True, "4.4.1")

    deliver(world, mail, classified(mail))

    assert world.stored(message).status == "sent"
    assert suppressions(world) == []
    assert lead_of(world, message) == ("contacted", None)
    assert contact_row(world, message).sequence_stopped_at is None
    assert world.mailbox_row().consecutive_send_errors == 0  # not a send error
    [reply] = replies(world)
    assert (reply.classification, reply.message_id) == ("bounce", message.id)
    assert "reply.soft_bounce" in audit_actions(world)
    assert "message.bounced" not in audit_actions(world)


def test_soft_bounces_never_pause_the_mailbox_or_drop_the_level(world) -> None:
    go_autonomous(world.db)
    assert level(world) == "autonomous"
    for number in range(4):
        message = sent(world)
        mail = dsn_for(
            world, message, "dsn_soft", message_id_smtp=f"<soft-{number}@mx.example.org>"
        )
        deliver(world, mail, classified(mail))

    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("ok", None)
    assert mailbox.consecutive_send_errors == 0
    assert level(world) == "autonomous"
    assert audit_actions(world).count("reply.soft_bounce") == 4


# --- A bounce is believed only from a daemon, about the contact --------


def unverified_events(world: World) -> list[dict]:
    with world.factory() as db:
        return list(
            db.scalars(
                select(AuditEvent.details).where(AuditEvent.action == "reply.bounce_unverified")
            )
        )


def assert_nothing_happened(world: World, message: Message) -> None:
    assert world.stored(message).status == "sent"
    assert suppressions(world) == []
    assert lead_of(world, message) == ("contacted", None)
    assert contact_row(world, message).sequence_stopped_at is None
    assert world.mailbox_row().consecutive_send_errors == 0


def test_a_forged_report_from_anyone_suppresses_nothing(world) -> None:
    message = sent(world)
    mail = dsn_for(world, message, "dsn_m365", from_address="attacker@evil.example.com")

    deliver(world, mail, "bounce")

    assert_nothing_happened(world, message)
    [reply] = replies(world)
    assert (reply.classification, reply.message_id) == ("bounce", message.id)
    [event] = unverified_events(world)
    assert set(event) == {"reply_id", "message_id", "contact_id", "reason"}
    assert event["reason"] == "sender_unverified"


def test_a_daemon_report_about_another_address_suppresses_nothing(world) -> None:
    message = sent(world)
    other = sent(world)
    mail = dsn_for(
        world, message, "dsn_m365", dsn_recipient=world.contact_of(other).email
    )  # names message A, but the address that bounced is contact B's

    deliver(world, mail, "bounce")

    assert_nothing_happened(world, message)
    assert_nothing_happened(world, other)
    assert [e["reason"] for e in unverified_events(world)] == ["recipient_mismatch"]


def test_a_daemon_report_with_no_recipient_is_accepted_by_its_original(world) -> None:
    message = sent(world)
    mail = dsn_for(world, message, "dsn_m365", dsn_recipient=None)

    deliver(world, mail, "bounce")

    assert world.stored(message).status == "bounced"
    assert unverified_events(world) == []


@pytest.mark.parametrize("name", ["dsn_m365", "dsn_rfc3464"])
def test_the_genuine_hard_fixtures_still_suppress(world, name) -> None:
    message = sent(world)

    deliver(world, dsn_for(world, message, name), "bounce")

    assert world.stored(message).status == "bounced"
    assert [row.reason for row in suppressions(world)] == ["hard_bounce"]
    assert unverified_events(world) == []


def test_the_gmail_hard_bounce_still_suppresses(world) -> None:
    message = sent(world)
    mail = dsn_for(world, message, "dsn_gmail", dsn_status="5.1.1")

    deliver(world, mail, "bounce")

    assert world.stored(message).status == "bounced"
    assert unverified_events(world) == []


def test_a_human_mail_labelled_rebote_suppresses_nothing(world) -> None:
    message = sent(world)
    human = mail_for(world, message, from_address="ana@firm.example.com", text="Bounce?")

    deliver(world, human, "bounce")

    assert_nothing_happened(world, message)
    [reply] = replies(world)
    assert reply.classification == "bounce"
    assert [e["reason"] for e in unverified_events(world)] == ["not_a_dsn"]


def test_a_non_dsn_mail_from_a_daemon_labelled_rebote_still_bounces(world) -> None:
    message = sent(world)

    deliver(world, mail_for(world, message, from_address="mailer-daemon@mx.example.org"), "bounce")

    assert world.stored(message).status == "bounced"
    assert unverified_events(world) == []


def test_the_soft_bounce_audit_carries_ids_and_the_code_only(world) -> None:
    message = sent(world)
    mail = dsn_for(world, message, "dsn_soft")

    deliver(world, mail, "bounce")

    with world.factory() as db:
        [details] = db.scalars(
            select(AuditEvent.details).where(AuditEvent.action == "reply.soft_bounce")
        )
    assert set(details) == {"reply_id", "message_id", "contact_id", "status"}
    assert details["status"] == "4.2.2"
    assert world.contact_of(message).email not in str(details)


def test_a_dsn_is_paired_by_the_recipient_when_the_original_is_unknown(world) -> None:
    message = sent(world)
    mail = dsn_for(world, message, "dsn_rfc3464", original_message_id="<unknown@nowhere.example>")

    deliver(world, mail, "bounce")

    [reply] = replies(world)
    assert (reply.message_id, reply.contact_id) == (message.id, message.contact_id)
    assert world.stored(message).status == "bounced"


def test_a_dsn_is_paired_with_the_original_even_without_angle_brackets(world) -> None:
    message = sent(world)
    bare = message.message_id_smtp.strip("<>")
    mail = dsn_for(world, message, "dsn_rfc3464", original_message_id=bare, dsn_recipient=None)

    deliver(world, mail, "bounce")

    assert replies(world)[0].message_id == message.id


def test_a_dsn_for_nothing_we_sent_is_only_stored(world) -> None:
    sent(world)
    mail = mail_from(
        "dsn_m365",
        original_id="<stranger@elsewhere.example>",
        recipient="who@elsewhere.example.com",
    )

    deliver(world, mail, "bounce")

    [reply] = replies(world)
    assert (reply.message_id, reply.contact_id) == (None, None)
    assert suppressions(world) == []
    assert world.mailbox_row().consecutive_send_errors == 0


def test_a_dsn_with_no_status_is_stored_and_changes_nothing(world) -> None:
    message = sent(world)
    mail = dsn_for(world, message, "dsn_soft", dsn_status=None)

    deliver(world, mail, "bounce")

    assert len(replies(world)) == 1
    assert world.stored(message).status == "sent"
    assert suppressions(world) == []
    assert world.mailbox_row().consecutive_send_errors == 0


def test_a_bounce_is_logged_without_the_address(world, caplog) -> None:
    message = sent(world)
    email = world.contact_of(message).email

    with caplog.at_level(logging.DEBUG):
        deliver(world, dsn_for(world, message, "dsn_gmail"), "bounce")
        deliver(world, dsn_for(world, message, "dsn_m365"), "bounce")

    assert email not in caplog.text


# --- The person's words, not the mail they answered --------------------------------


@pytest.mark.parametrize(
    "name", ["quote_gmail", "quote_outlook", "quote_outlook_original", "quote_apple"]
)
def test_unsubscribe_inside_quoted_text_is_not_an_opt_out(world, name) -> None:
    message = sent(world)
    reply = mail_from(
        name, original_id=message.message_id_smtp, recipient=world.contact_of(message).email
    )
    assert "unsubscribe" in reply.text

    classification = classified(reply)
    deliver(world, reply, classification)

    assert classification == "interested"
    assert suppressions(world) == []
    assert lead_of(world, message) == ("replied", None)


def test_unsubscribe_written_above_the_quote_still_is_an_opt_out(world) -> None:
    message = sent(world)
    raw = load_eml(
        "quote_gmail",
        original_id=message.message_id_smtp,
        recipient=world.contact_of(message).email,
    ).replace(b"Sounds interesting. Can you send more details?", b"Please unsubscribe me.")
    inbox = world.settings.dryrun_inbox
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "one.eml").write_bytes(raw)

    [mail] = DryRunMailReader(inbox).fetch_new()
    deliver(world, mail, classified(mail))

    assert {row.reason for row in suppressions(world)} == {"unsubscribed"}


def test_the_stored_reply_keeps_the_whole_text(world) -> None:
    message = sent(world)
    mail = mail_from(
        "quote_gmail",
        original_id=message.message_id_smtp,
        recipient=world.contact_of(message).email,
    )

    deliver(world, mail, "interested")

    assert "unsubscribe" in replies(world)[0].body  # a person reads the thread as it came


# --- replies that need a person --------------------------------------------------------------


def test_wants_human_stops_the_agent_and_raises_an_event(world) -> None:
    message = sent(world)
    follow_up = make_message(
        world.db,
        contact=world.contact_of(message),
        step_number=2,
        footer=world.footer,
        approved_by="owner",
    )
    follow_up.status = "scheduled"
    follow_up.scheduled_for = NOW - timedelta(minutes=1)
    world.db.commit()

    reply_id = deliver(world, mail_for(world, message, text="Can we set up a call?"), "wants_human")

    contact = contact_row(world, message)
    assert contact.agent_stopped_at == NOW
    assert contact.sequence_stopped_at is None  # the owner decides what happens to the sequence
    assert lead_of(world, message) == ("replied", None)
    assert [(o.kind, o.message_id) for o in outcomes(world)] == [("reply", message.id)]
    assert suppressions(world) == []
    with world.factory() as db:
        [event] = db.scalars(select(AuditEvent).where(AuditEvent.action == "reply.handoff"))
    assert event.entity_id == str(reply_id)
    assert event.details["reply_id"] == reply_id
    assert event.details["contact_id"] == message.contact_id


def test_the_handoff_set_is_exported() -> None:
    assert HANDOFF == ("wants_human",)


def test_wants_human_without_a_contact_is_only_stored(world) -> None:
    sent(world)
    stranger = IncomingMail(
        "<s@elsewhere.example>",
        None,
        "who@elsewhere.example",
        "Hi",
        "Talk to me.",
        NOW,
        ack_token="",
    )

    deliver(world, stranger, "wants_human")

    assert len(replies(world)) == 1
    assert "reply.handoff" not in audit_actions(world)


def test_uncertain_is_stored_and_the_agent_leaves_the_thread(world) -> None:
    message = sent(world)

    deliver(world, mail_for(world, message, text="???"), "uncertain")

    [reply] = replies(world)
    assert reply.classification == "uncertain"
    contact = contact_row(world, message)
    # Nobody can tell what was meant, so the agent writes no more there; nothing else moves.
    assert (contact.sequence_stopped_at, contact.agent_stopped_at) == (None, NOW)
    assert lead_of(world, message) == ("contacted", None)
    assert outcomes(world) == []
    assert suppressions(world) == []
    assert world.stored(message).status == "sent"
    assert audit_actions(world)[-1] == "reply.received"
    assert "reply.handoff" not in audit_actions(world)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Sure, call me Tuesday.", "wants_human"),
        ("Can we talk to your manager?", "wants_human"),
        ("What is the price for this?", "wants_human"),
        ("Thanks, not interested. The price is too high.", "not_interested"),
        ("I will recall the details later.", "interested"),
        ("I am out of office, call my colleague.", "out_of_office"),
    ],
)
def test_the_dry_run_classifier_hands_off_calls_and_prices(text, expected) -> None:
    mail = IncomingMail(
        "<x@y.example.com>", None, "ana@client.example.com", "Re: hi", text, NOW, ack_token=""
    )

    assert DryRunClassifier().classify(mail) == expected


# --- the job -----------------------------------------------------------------------------------


def test_the_inbox_job_takes_its_classifier_from_build_classifier(
    world, tmp_path, monkeypatch
) -> None:
    message = sent(world)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "one.eml").write_bytes(
        load_eml(
            "quote_gmail",
            original_id=message.message_id_smtp,
            recipient=world.contact_of(message).email,
        )
    )
    asked: list[str] = []

    class Stub:
        def classify(self, mail: IncomingMail) -> str:
            asked.append(mail.message_id_smtp)
            return "wants_human"

    monkeypatch.setattr(jobs_module, "build_classifier", lambda settings, factory: Stub())
    settings = world.settings.model_copy(update={"mail_reader": "dry_run", "dryrun_inbox": inbox})
    jobs = {job.name: job for job in build_jobs(settings, world.factory)}

    counts = jobs["inbox"].run(world.factory, NOW)

    assert counts == {"received": 1, "stored": 1, "failed": 0, "deferred": 0}
    assert asked == ["<quote_gmail@client.example.com>"]
    assert [r.classification for r in replies(world)] == ["wants_human"]


def test_a_dsn_file_dropped_in_the_inbox_bounces_the_message(world, tmp_path) -> None:
    message = sent(world)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "bounce.eml").write_bytes(
        load_eml(
            "dsn_rfc3464",
            original_id=message.message_id_smtp,
            recipient=world.contact_of(message).email,
        )
    )
    settings = world.settings.model_copy(update={"mail_reader": "dry_run", "dryrun_inbox": inbox})
    jobs = {job.name: job for job in build_jobs(settings, world.factory)}

    jobs["inbox"].run(world.factory, NOW)

    assert world.stored(message).status == "bounced"
    assert [r.classification for r in replies(world)] == ["bounce"]


@pytest.mark.parametrize("shape", ["gmail", "outlook"])
def test_an_opt_out_written_below_the_quote_is_an_opt_out(world, shape) -> None:
    message = sent(world)
    text = GMAIL_BOTTOM if shape == "gmail" else OUTLOOK_BOTTOM
    mail = mail_for(world, message, text=text)

    classification = classified(mail)
    deliver(world, mail, classification)

    assert classification == "unsubscribe"
    assert {row.reason for row in suppressions(world)} == {"unsubscribed"}
