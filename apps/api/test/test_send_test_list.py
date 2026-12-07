"""Before the gate is complete, a live mailbox reaches the owner's test addresses only.

Guard 3 holds every other recipient; the live sender built while the gate is open refuses one
again where the mail would leave. A test mail never starts the ramp.
"""

from datetime import timedelta

import pytest
from fixtures.send_world import LOCAL_DAY, NOW, ScriptedSender
from sqlalchemy import select
from test_sender import sample_email

from nod.adapters import sender as sender_module
from nod.adapters.sender import (
    Accepted,
    ListedRecipientsOnly,
    LiveSendingLocked,
    RecipientNotListed,
    SentProbe,
    sender_for,
)
from nod.db.models import AuditEvent
from nod.domain.sending.uncertain import confirm_sent

LISTED = "alex@test.example.com"


@pytest.fixture
def provider(monkeypatch) -> ScriptedSender:
    """The provider's sender, recorded: what reaches it is what would have left the machine."""
    recorded = ScriptedSender(Accepted(provider_id=None))
    monkeypatch.setattr(
        sender_module, "_provider_sender", lambda _settings, _http, _mailbox=None: recorded
    )
    return recorded


def _live(world, *, listed: tuple[str, ...]) -> None:
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live', ramp_start = NULL")
    world.settings = world.settings.model_copy(update={"test_recipients": listed})


def _to(world, message, address: str) -> None:
    world.sql(
        "UPDATE outreach.contacts SET email = :e WHERE id = :id", e=address, id=message.contact_id
    )


def test_a_listed_test_address_gets_its_mail_and_the_ramp_does_not_start(world, provider) -> None:
    message = world.message()
    _to(world, message, LISTED)
    _live(world, listed=(LISTED,))

    counts = world.tick()

    assert counts["sent"] == 1
    assert provider.sent == 1
    assert world.stored(message).status == "sent"
    assert world.mailbox_row().ramp_start is None  # a test mail is not the first real day


def test_an_unlisted_recipient_waits_on_the_gate_tick_after_tick(
    world, provider, frozen_clock
) -> None:
    message = world.message()
    _live(world, listed=(LISTED,))

    first = world.tick()
    frozen_clock.advance(timedelta(minutes=3))
    second = world.tick()

    for counts in (first, second):
        assert counts["waiting"] == 1
        assert counts["sent"] == 0
    assert provider.sent == 0
    assert world.stored(message).status == "scheduled"
    assert world.counter() == 0


def test_with_the_gate_complete_the_list_means_nothing(world, provider) -> None:
    message = world.message()  # its recipient is not on the list
    _live(world, listed=(LISTED,))
    world.open_gate()

    counts = world.tick()

    assert counts["sent"] == 1
    assert world.stored(message).status == "sent"
    assert world.mailbox_row().ramp_start == LOCAL_DAY  # a real cold send starts the ramp


def test_the_sender_refuses_an_unlisted_to_and_the_claim_is_given_back(world) -> None:
    """The second lock: even past guard 3, the live sender built with the gate open only sends
    to the list, and a refusal is not an attempt (the claim comes back untouched)."""
    message = world.message()
    _to(world, message, LISTED)
    _live(world, listed=(LISTED,))
    inner = ScriptedSender(Accepted(provider_id=None))
    guarded = ListedRecipientsOnly(inner, ("someone-else@test.example.com",))

    counts = world.tick(sender_factory=lambda *_args, **_kwargs: guarded)

    assert inner.sent == 0
    assert counts["sent"] == 0
    row = world.stored(message)
    assert row.status == "scheduled"
    assert world.counter() == 0
    assert world.mailbox_row().consecutive_send_errors == 0


def test_sender_for_builds_live_with_the_gate_open_only_for_a_listed_recipient(
    world, provider, tmp_path
) -> None:
    empty = world.settings.model_copy(update={"test_recipients": ()})
    with pytest.raises(LiveSendingLocked):
        sender_for("live", gate_complete=False, outbox=tmp_path, settings=empty)
    with pytest.raises(LiveSendingLocked):
        sender_for("live", gate_complete=False, outbox=tmp_path)

    listed = world.settings.model_copy(update={"test_recipients": (LISTED,)})
    live = sender_for("live", gate_complete=False, outbox=tmp_path, settings=listed)

    with pytest.raises(RecipientNotListed):
        live.send(sample_email())  # addressed to ana@brandco.example.com
    assert provider.sent == 0
    email = sample_email()
    email.replace_header("To", "Alex <ALEX@test.example.com>")
    assert live.send(email) == Accepted(provider_id=None)
    assert provider.sent == 1
    assert live.find_sent(SentProbe("<x@send.example.com>")) is None
    assert sender_for("live", gate_complete=True, outbox=tmp_path, settings=listed) is provider


def test_confirming_a_test_mail_by_hand_does_not_start_the_ramp(world) -> None:
    message = world.message(status="uncertain")
    _live(world, listed=(LISTED,))

    with world.factory() as db:
        confirm_sent(db, message.id, actor="owner", now=NOW)
        db.commit()

    assert world.stored(message).status == "sent"
    assert world.mailbox_row().ramp_start is None
    with world.factory() as db:
        actions = list(db.scalars(select(AuditEvent.action)))
    assert "message.confirmed_sent" in actions


def _test_lead(world, message) -> None:
    """The message's lead came in as a test (`origin = test`), as the panel's test leads do."""
    world.sql(
        "UPDATE outreach.leads SET origin = 'test' WHERE id = "
        "(SELECT lead_id FROM outreach.contacts WHERE id = :id)",
        id=message.contact_id,
    )


def test_a_test_lead_is_discarded_for_an_unlisted_address_once_the_gate_is_complete(
    world, provider
) -> None:
    """The made-up company never reaches anyone but the owner."""
    message = world.message()  # its recipient is not on the list
    _test_lead(world, message)
    _live(world, listed=(LISTED,))
    world.open_gate()

    world.tick()

    assert provider.sent == 0
    stored = world.stored(message)
    assert (stored.status, stored.reason) == ("discarded", "test_lead")


def test_a_test_lead_still_gets_mail_at_a_listed_address(world, provider) -> None:
    message = world.message()
    _to(world, message, LISTED)
    _test_lead(world, message)
    _live(world, listed=(LISTED,))
    world.open_gate()

    counts = world.tick()

    assert counts["sent"] == 1
    assert world.stored(message).status == "sent"
