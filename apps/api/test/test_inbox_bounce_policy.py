"""Two decisions about bounces.

1. A delivery report sent by our own Exchange (`MicrosoftExchange<hex>@<our domain>`) is believed,
   when it is a formal report that names the contact's address.
2. A 5.7.x bounce says the receiving side refuses US, not that the address is bad: nobody is
   suppressed and the lead is kept; the contact's sequence stops and the bounce counts against
   the mailbox (three in 24 hours pause it).

The mails are the invented `.eml` fixtures, changed field by field.
"""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from fixtures.eml import load_eml, mail_from
from fixtures.send_world import NOW, World, go_autonomous
from sqlalchemy import select
from test_inbox import contact_row, lead_of, level, replies, sent, suppressions

from nod.adapters import dsn
from nod.adapters.mail_reader import IncomingMail
from nod.db.models import AuditEvent, Message
from nod.domain.inbox import handle_incoming

# The test mailbox is sender1@send.example.com: this is the NDR sender of its own tenant.
OUR_EXCHANGE = "MicrosoftExchange329e71ec88ae4615bbc36ab6ce41109e@send.example.com"
POLICY = "5.7.708"


def report(world: World, message: Message, **fields) -> IncomingMail:
    """A bounce report about `message` that names its contact, from a mail daemon."""
    mail = mail_from(
        "dsn_m365",
        original_id=message.message_id_smtp,
        recipient=world.contact_of(message).email,
    )
    return replace(mail, **fields)


def deliver(world: World, mail: IncomingMail, when: datetime = NOW) -> None:
    with world.factory() as db:
        handle_incoming(db, mail, "bounce", when)
        db.commit()


def events(world: World, action: str) -> list[dict]:
    with world.factory() as db:
        return list(db.scalars(select(AuditEvent.details).where(AuditEvent.action == action)))


def assert_untouched(world: World, message: Message) -> None:
    assert world.stored(message).status == "sent"
    assert suppressions(world) == []
    assert lead_of(world, message) == ("contacted", None)
    assert contact_row(world, message).sequence_stopped_at is None


# --- 1. our own Exchange is a mail daemon ------------------------------------------------------


@pytest.mark.parametrize("sender", [OUR_EXCHANGE, OUR_EXCHANGE.upper()])
def test_a_report_from_our_own_exchange_is_believed(world: World, sender: str) -> None:
    message = sent(world)
    contact = world.contact_of(message)

    deliver(world, report(world, message, from_address=sender))

    assert world.stored(message).status == "bounced"
    [row] = suppressions(world)
    assert (row.value, row.reason) == (contact.email, "hard_bounce")
    assert lead_of(world, message) == ("discarded", "hard_bounce")
    assert events(world, "reply.bounce_unverified") == []


@pytest.mark.parametrize(
    "sender",
    [
        "MicrosoftExchange329e71ec88ae4615bbc36ab6ce41109e@evil.example.com",
        # Our domain as a label of somebody else's, or as a suffix of another name.
        "MicrosoftExchange329e71ec@send.example.com.evil.example.net",
        "MicrosoftExchange329e71ec@notsend.example.com",
        "exchange@send.example.com",
        "owner@send.example.com",
    ],
)
def test_an_exchange_sender_that_is_not_ours_is_not_believed(world: World, sender: str) -> None:
    message = sent(world)

    deliver(world, report(world, message, from_address=sender))

    assert_untouched(world, message)
    [event] = events(world, "reply.bounce_unverified")
    assert event["reason"] == "sender_unverified"


def test_a_report_from_our_exchange_must_name_an_address(world: World) -> None:
    """A daemon's word is taken when it names nobody; our Exchange's is not: it always does."""
    message = sent(world)

    deliver(world, report(world, message, from_address=OUR_EXCHANGE, dsn_recipient=None))

    assert_untouched(world, message)
    [event] = events(world, "reply.bounce_unverified")
    assert event["reason"] == "recipient_missing"


def test_a_report_from_our_exchange_about_another_address_is_not_believed(world: World) -> None:
    message, other = sent(world), sent(world)
    mail = report(
        world, message, from_address=OUR_EXCHANGE, dsn_recipient=world.contact_of(other).email
    )

    deliver(world, mail)

    assert_untouched(world, message)
    [event] = events(world, "reply.bounce_unverified")
    assert event["reason"] == "recipient_mismatch"


def test_plain_mail_from_our_exchange_sender_is_not_a_bounce(world: World) -> None:
    message = sent(world)
    mail = report(
        world,
        message,
        from_address=OUR_EXCHANGE,
        is_dsn=False,
        dsn_status=None,
        dsn_recipient=None,
        original_message_id=None,
        in_reply_to=message.message_id_smtp,
    )

    deliver(world, mail)

    assert_untouched(world, message)
    [event] = events(world, "reply.bounce_unverified")
    assert event["reason"] == "not_a_dsn"


def test_the_parser_reads_a_vendor_notice_sent_by_exchange_itself() -> None:
    """The Microsoft notice with the original attached, from the NDR sender, not postmaster."""
    raw = load_eml("dsn_m365", original_id="<ours-1@send.example.com>", recipient="ana@b.example")
    raw = raw.replace(
        b"From: Microsoft Outlook <postmaster@brandco-mail.example.net>",
        b"From: Microsoft Outlook <" + OUR_EXCHANGE.encode() + b">",
    )

    parsed = dsn.parse(raw)

    assert parsed is not None
    assert (parsed.status, parsed.recipient) == ("5.1.1", "ana@b.example")
    assert parsed.original_message_id == "<ours-1@send.example.com>"


def test_the_exchange_sender_without_the_ndr_mark_is_not_a_notice() -> None:
    raw = load_eml("dsn_m365").replace(
        b"From: Microsoft Outlook <postmaster@brandco-mail.example.net>",
        b"From: Somebody <" + OUR_EXCHANGE.encode() + b">",
    )
    raw = raw.replace(b"X-MS-Exchange-Message-Is-Ndr:\r\n", b"")
    raw = raw.replace(b"Subject: Undeliverable: Your opening", b"Subject: Your opening")

    assert dsn.parse(raw) is None


# --- 2. a 5.7.x bounce is about the sender ----------------------------------------------------


@pytest.mark.parametrize("status", [POLICY, "5.7.1", "5.7.26"])
def test_a_policy_bounce_suppresses_nobody_and_keeps_the_lead(world: World, status: str) -> None:
    message = sent(world)

    deliver(world, report(world, message, dsn_status=status))

    assert world.stored(message).status == "sent"  # not an address that bounced
    assert suppressions(world) == []
    assert lead_of(world, message) == ("contacted", None)
    contact = contact_row(world, message)
    assert contact.stop_reason == "policy_bounce"  # no follow-up to someone we cannot reach
    assert contact.sequence_stopped_at == NOW
    [event] = events(world, "reply.policy_bounce")
    assert event == {
        "reply_id": replies(world)[0].id,
        "message_id": message.id,
        "contact_id": message.contact_id,
        "mailbox_id": world.mailbox.id,
        "status": status,
        "paired_by": "id",
    }
    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("ok", None)  # one is not a pattern


@pytest.mark.parametrize("status", ["5.1.1", "5.0.0", "5.2.2", "5.70.1", "5.71.0"])
def test_any_other_permanent_status_is_still_a_hard_bounce(world: World, status: str) -> None:
    message = sent(world)

    deliver(world, report(world, message, dsn_status=status))

    assert world.stored(message).status == "bounced"
    assert [row.reason for row in suppressions(world)] == ["hard_bounce"]
    assert events(world, "reply.policy_bounce") == []


def test_a_policy_bounce_from_an_unverified_sender_does_nothing(world: World) -> None:
    message = sent(world)
    mail = report(world, message, dsn_status=POLICY, from_address="attacker@evil.example.com")

    deliver(world, mail)

    assert_untouched(world, message)
    assert events(world, "reply.policy_bounce") == []
    [event] = events(world, "reply.bounce_unverified")
    assert event["reason"] == "sender_unverified"


def test_a_policy_bounce_reported_by_our_own_exchange_is_applied(world: World) -> None:
    """The case of November 2026: Microsoft refused our new tenant and said so itself."""
    message = sent(world)

    deliver(world, report(world, message, dsn_status=POLICY, from_address=OUR_EXCHANGE))

    assert world.stored(message).status == "sent"
    assert suppressions(world) == []
    assert len(events(world, "reply.policy_bounce")) == 1


def bounce_three(world: World, when: datetime = NOW) -> list[Message]:
    messages = []
    for number in range(3):
        message = sent(world)
        mail = report(
            world, message, dsn_status=POLICY, message_id_smtp=f"<policy-{number}@mx.example.org>"
        )
        deliver(world, mail, when)
        # Graph accepts every mail of a blocked tenant: each accepted send clears the count of
        # send errors in a row. The pause must not depend on it.
        world.sql("UPDATE outreach.mailboxes SET consecutive_send_errors = 0")
        messages.append(message)
    return messages


def test_three_policy_bounces_in_a_day_pause_the_mailbox_and_drop_the_level(world: World) -> None:
    go_autonomous(world.db)
    assert level(world) == "autonomous"

    bounce_three(world)

    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("paused", "send_errors")
    assert mailbox.paused_at == NOW
    assert level(world) == "with_approval"
    [paused] = events(world, "mailbox.paused")
    assert paused == {
        "mailbox_id": world.mailbox.id,
        "reason": "send_errors",
        "bounce_policy": 3,
    }
    assert suppressions(world) == []  # and still nobody lost their address


def test_a_fourth_policy_bounce_does_not_pause_or_audit_the_pause_again(world: World) -> None:
    bounce_three(world)
    message = sent(world)

    deliver(world, report(world, message, dsn_status=POLICY, message_id_smtp="<policy-4@mx>"))

    assert len(events(world, "mailbox.paused")) == 1
    assert len(events(world, "reply.policy_bounce")) == 4


def test_policy_bounces_from_before_a_resume_do_not_count(world: World, frozen_clock) -> None:
    for number in range(2):
        message = sent(world)
        deliver(
            world,
            report(world, message, dsn_status=POLICY, message_id_smtp=f"<old-{number}@mx>"),
        )
    resumed = NOW + timedelta(minutes=30)
    world.sql("UPDATE outreach.mailboxes SET resumed_at = :at", at=resumed)
    later = NOW + timedelta(hours=1)
    frozen_clock.set(later)
    message = sent(world)

    deliver(world, report(world, message, dsn_status=POLICY, message_id_smtp="<new@mx>"), later)

    assert world.mailbox_row().send_status == "ok"  # one since the owner resumed it


def test_policy_bounces_older_than_a_day_do_not_count(world: World, frozen_clock) -> None:
    for number in range(2):
        message = sent(world)
        deliver(
            world,
            report(world, message, dsn_status=POLICY, message_id_smtp=f"<old-{number}@mx>"),
        )
    later = NOW + timedelta(hours=25)
    frozen_clock.set(later)
    message = sent(world)

    deliver(world, report(world, message, dsn_status=POLICY, message_id_smtp="<new@mx>"), later)

    assert world.mailbox_row().send_status == "ok"


def test_policy_bounces_of_another_mailbox_do_not_count(world: World) -> None:
    from test_two_mailboxes import second_world

    other = second_world(world)
    for number in range(2):
        message = sent(other)
        deliver(
            other,
            report(other, message, dsn_status=POLICY, message_id_smtp=f"<b-{number}@mx>"),
        )
    message = sent(world)

    deliver(world, report(world, message, dsn_status=POLICY, message_id_smtp="<a@mx>"))

    assert world.mailbox_row().send_status == "ok"
    assert other.mailbox_row().send_status == "ok"


def test_a_policy_bounce_paired_by_address_alone_stops_the_sequence_but_never_pauses(
    world: World,
) -> None:
    """Anyone can write a report that names a lead's address. One that does not name a message
    we sent is applied to the contact, but it is no evidence against the mailbox."""
    go_autonomous(world.db)
    for number in range(4):
        message = sent(world)
        mail = report(
            world,
            message,
            dsn_status=POLICY,
            original_message_id=None,
            message_id_smtp=f"<forged-{number}@mx.example.org>",
        )
        deliver(world, mail)
        assert contact_row(world, message).stop_reason == "policy_bounce"

    assert {event["paired_by"] for event in events(world, "reply.policy_bounce")} == {"address"}
    assert {event["mailbox_id"] for event in events(world, "reply.policy_bounce")} == {
        world.mailbox.id
    }
    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("ok", None)
    assert level(world) == "autonomous"
    assert events(world, "mailbox.paused") == []


def test_the_bounce_counts_for_the_mailbox_that_sent_the_message_not_the_latest_one(
    world: World,
) -> None:
    """The contact's newest message is a draft on another mailbox: the refused one was the first."""
    from fixtures.pipeline import make_mailbox

    from nod.db.models import Mailbox as MailboxRow

    message = sent(world)
    other = make_mailbox(world.db)
    world.db.commit()
    draft = world.message(step_number=2, status="draft", approved_by=None)
    world.sql(
        "UPDATE outreach.messages SET contact_id = :contact, mailbox_id = :mailbox WHERE id = :id",
        contact=message.contact_id,
        mailbox=other.id,
        id=draft.id,
    )

    deliver(world, report(world, message, dsn_status=POLICY))

    [event] = events(world, "reply.policy_bounce")
    assert event["mailbox_id"] == world.mailbox.id
    with world.factory() as db:
        assert db.get(MailboxRow, other.id).send_status == "ok"


def test_late_reports_of_mail_sent_before_a_resume_do_not_pause_it_again(
    world: World, frozen_clock
) -> None:
    """The owner resumed the mailbox; the reports still arriving are of what left before that."""
    old = [sent(world) for _ in range(3)]  # sent an hour before NOW
    resumed = NOW + timedelta(minutes=30)
    world.sql("UPDATE outreach.mailboxes SET resumed_at = :at", at=resumed)
    later = NOW + timedelta(hours=1)
    frozen_clock.set(later)

    for number, message in enumerate(old):
        mail = report(world, message, dsn_status=POLICY, message_id_smtp=f"<late-{number}@mx>")
        deliver(world, mail, later)

    assert len(events(world, "reply.policy_bounce")) == 3  # each is recorded
    assert world.mailbox_row().send_status == "ok"  # none is of mail sent since the resume
    assert events(world, "mailbox.paused") == []


def test_three_reports_of_mail_sent_after_a_resume_pause_it(world: World, frozen_clock) -> None:
    resumed = NOW - timedelta(hours=3)
    world.sql("UPDATE outreach.mailboxes SET resumed_at = :at", at=resumed)

    bounce_three(world)  # sent an hour before NOW: after the resume

    assert world.mailbox_row().send_status == "paused"


def test_the_same_message_reported_three_times_is_one_bounce(world: World) -> None:
    message = sent(world)
    for number in range(3):
        mail = report(world, message, dsn_status=POLICY, message_id_smtp=f"<again-{number}@mx>")
        deliver(world, mail)

    assert len(events(world, "reply.policy_bounce")) == 3
    assert world.mailbox_row().send_status == "ok"


def test_a_report_from_our_exchange_without_a_status_changes_nothing(world: World) -> None:
    message = sent(world)

    deliver(world, report(world, message, from_address=OUR_EXCHANGE, dsn_status=None))

    assert_untouched(world, message)
    assert events(world, "reply.policy_bounce") == []
    assert events(world, "reply.bounce_unverified") == []
