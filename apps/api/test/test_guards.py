"""The fifteen send guards, one by one, over hand-built facts (no database)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from nod.domain.messages.reply_rules import MAX_REPLIES_PER_DAY
from nod.domain.sending.guards import SendFacts, Verdict, evaluate

pytestmark = pytest.mark.usefixtures("us_only_policy")


NOW = datetime(2026, 11, 3, 18, 0, tzinfo=UTC)
HASH = "a" * 64


def facts(**overrides) -> SendFacts:
    """Facts under which everything passes; a test breaks exactly the guard it is about."""
    base = SendFacts(
        now=NOW,
        global_pause=False,
        mailbox_status="ok",
        send_mode="dry_run",
        gate_complete=False,
        campaign_active=True,
        requires_owner=True,
        approved_by="owner",
        sequence_stopped=False,
        footer_error=False,
        approved_hash=HASH,
        recalculated_hash=HASH,
        suppressed=False,
        region_reason=None,
        contact_source="manual",
        lead_state="qualified",
        sent_today=0,
        day_cap=30,
        in_window=True,
        last_sent_at=None,
        spacing=timedelta(minutes=5),
    )
    return replace(base, **overrides)


def test_everything_in_order_proceeds() -> None:
    assert evaluate(facts()) == (Verdict.PROCEED, None)


def test_guard_1_global_pause() -> None:
    assert evaluate(facts(global_pause=True)) == (Verdict.WAIT, "global_pause")


@pytest.mark.parametrize(
    "broken",
    [{"mailbox_status": "paused"}, {"mailbox_status": "error"}, {"send_mode": "disabled"}],
)
def test_guard_2_mailbox(broken) -> None:
    assert evaluate(facts(**broken)) == (Verdict.WAIT, "mailbox")


def test_guard_3_gate() -> None:
    assert evaluate(facts(send_mode="live", gate_complete=False)) == (Verdict.WAIT, "gate")


def test_guard_3_does_not_hold_live_once_the_gate_is_complete() -> None:
    verdict, _ = evaluate(facts(send_mode="live", gate_complete=True, contact_source="manual"))
    assert verdict is Verdict.PROCEED


def test_guard_3_lets_a_listed_test_recipient_through_while_the_gate_is_open() -> None:
    """With the gate open, live reaches only an address on NOD_TEST_RECIPIENTS."""
    listed = facts(send_mode="live", gate_complete=False, recipient_listed=True)
    assert evaluate(listed) == (Verdict.PROCEED, None)


def test_guard_3_holds_an_unlisted_recipient_while_the_gate_is_open() -> None:
    unlisted = facts(send_mode="live", gate_complete=False, recipient_listed=False)
    assert evaluate(unlisted) == (Verdict.WAIT, "gate")


def test_guard_3_ignores_the_test_list_once_the_gate_is_complete() -> None:
    for listed in (False, True):
        complete = facts(send_mode="live", gate_complete=True, recipient_listed=listed)
        assert evaluate(complete) == (Verdict.PROCEED, None)


def test_the_test_list_means_nothing_outside_live() -> None:
    assert evaluate(facts(send_mode="disabled", recipient_listed=True)) == (
        Verdict.WAIT,
        "mailbox",
    )


def test_a_test_lead_in_live_reaches_only_a_listed_address_even_with_the_gate_complete() -> None:
    """A made-up company from the panel only ever gets the owner's
    addresses."""
    for gate in (False, True):
        unlisted = facts(send_mode="live", gate_complete=gate, test_lead=True)
        listed = facts(send_mode="live", gate_complete=gate, test_lead=True, recipient_listed=True)
        assert evaluate(listed) == (Verdict.PROCEED, None)
        if gate:
            assert evaluate(unlisted) == (Verdict.DISCARD, "test_lead")
    # With the gate open, guard 3 already holds an unlisted recipient.
    assert evaluate(facts(send_mode="live", test_lead=True)) == (Verdict.WAIT, "gate")


def test_a_test_lead_in_dry_run_goes_on_as_any_other() -> None:
    assert evaluate(facts(send_mode="dry_run", test_lead=True)) == (Verdict.PROCEED, None)


def test_guard_4_campaign_paused() -> None:
    assert evaluate(facts(campaign_active=False)) == (Verdict.WAIT, "campaign")


def test_guard_5_stopped_sequence() -> None:
    assert evaluate(facts(sequence_stopped=True)) == (Verdict.DISCARD, "sequence_stopped")


@pytest.mark.parametrize("approved_by", ["auto", None])
def test_guard_6_autonomy(approved_by) -> None:
    assert evaluate(facts(requires_owner=True, approved_by=approved_by)) == (
        Verdict.TO_REVIEW,
        "autonomy",
    )


def test_guard_6_lets_auto_through_in_autonomous() -> None:
    assert evaluate(facts(requires_owner=False, approved_by="auto")) == (Verdict.PROCEED, None)


def test_guard_7_footer() -> None:
    assert evaluate(facts(footer_error=True, recalculated_hash=None)) == (
        Verdict.TO_REVIEW,
        "footer",
    )


def test_guard_8_hash() -> None:
    assert evaluate(facts(recalculated_hash="b" * 64)) == (Verdict.TO_REVIEW, "hash")


def test_guard_8_a_missing_approved_hash_is_a_mismatch() -> None:
    assert evaluate(facts(approved_hash=None)) == (Verdict.TO_REVIEW, "hash")


def test_guard_9_suppression() -> None:
    assert evaluate(facts(suppressed=True)) == (Verdict.DISCARD, "suppressed")


@pytest.mark.parametrize(
    "reason", ["eu_country", "non_us_country", "eu_domain", "legal_basis", "no_email"]
)
def test_guard_10_region_gives_its_own_reason(reason) -> None:
    assert evaluate(facts(region_reason=reason)) == (Verdict.DISCARD, reason)


def test_guard_11_dry_run_contact_in_a_real_mailbox() -> None:
    verdict = evaluate(facts(send_mode="live", gate_complete=True, contact_source="dry_run"))
    assert verdict == (Verdict.DISCARD, "dry_run_contact")


def test_guard_11_lets_a_dry_run_contact_into_a_dry_run_mailbox() -> None:
    assert evaluate(facts(send_mode="dry_run", contact_source="dry_run")) == (
        Verdict.PROCEED,
        None,
    )


def test_guard_12_discarded_lead() -> None:
    assert evaluate(facts(lead_state="discarded")) == (Verdict.DISCARD, "lead_discarded")


@pytest.mark.parametrize("lead_state", ["replied", "meeting", "client", "new", None])
def test_guard_12_only_qualified_and_contacted_are_mailable(lead_state) -> None:
    assert evaluate(facts(lead_state=lead_state)) == (Verdict.DISCARD, "lead_not_mailable")


@pytest.mark.parametrize("lead_state", ["qualified", "contacted"])
def test_guard_12_lets_mailable_leads_through(lead_state) -> None:
    assert evaluate(facts(lead_state=lead_state)) == (Verdict.PROCEED, None)


@pytest.mark.parametrize(("sent", "verdict"), [(29, Verdict.PROCEED), (30, Verdict.RESCHEDULE)])
def test_guard_13_cap(sent, verdict) -> None:
    assert evaluate(facts(sent_today=sent, day_cap=30))[0] is verdict


def test_guard_13_reason_and_overshoot() -> None:
    assert evaluate(facts(sent_today=31, day_cap=30)) == (Verdict.RESCHEDULE, "cap")


def test_guard_14_outside_the_recipient_window() -> None:
    assert evaluate(facts(in_window=False)) == (Verdict.RESCHEDULE, "window")


def test_guard_14_comes_after_the_cap() -> None:
    assert evaluate(facts(in_window=False, sent_today=30)) == (Verdict.RESCHEDULE, "cap")


def test_guard_15_spacing() -> None:
    held = facts(last_sent_at=NOW - timedelta(minutes=4), spacing=timedelta(minutes=5))
    assert evaluate(held) == (Verdict.WAIT, "spacing")


def test_guard_15_spacing_is_over_exactly_at_the_gap() -> None:
    free = facts(last_sent_at=NOW - timedelta(minutes=5), spacing=timedelta(minutes=5))
    assert evaluate(free) == (Verdict.PROCEED, None)


def test_the_first_failing_guard_wins() -> None:
    everything_wrong = facts(
        global_pause=True,
        mailbox_status="paused",
        send_mode="live",
        campaign_active=False,
        sequence_stopped=True,
        approved_by="auto",
        footer_error=True,
        recalculated_hash=None,
        suppressed=True,
        region_reason="eu_domain",
        contact_source="dry_run",
        lead_state="discarded",
        sent_today=30,
        in_window=False,
        last_sent_at=NOW,
    )
    assert evaluate(everything_wrong) == (Verdict.WAIT, "global_pause")
    chain = [
        ("global_pause", {"global_pause": False}, (Verdict.WAIT, "mailbox")),
        ("mailbox", {"mailbox_status": "ok"}, (Verdict.WAIT, "gate")),
        ("gate", {"gate_complete": True}, (Verdict.WAIT, "campaign")),
        ("campaign", {"campaign_active": True}, (Verdict.DISCARD, "sequence_stopped")),
        ("secuencia", {"sequence_stopped": False}, (Verdict.TO_REVIEW, "autonomy")),
        ("autonomy", {"approved_by": "owner"}, (Verdict.TO_REVIEW, "footer")),
        (
            "footer",
            {"footer_error": False, "recalculated_hash": "b" * 64},
            (Verdict.TO_REVIEW, "hash"),
        ),
        ("hash", {"recalculated_hash": HASH}, (Verdict.DISCARD, "suppressed")),
        ("suppressed", {"suppressed": False}, (Verdict.DISCARD, "eu_domain")),
        ("region", {"region_reason": None}, (Verdict.DISCARD, "dry_run_contact")),
        ("dry_run", {"contact_source": "manual"}, (Verdict.DISCARD, "lead_discarded")),
        ("lead", {"lead_state": "qualified"}, (Verdict.RESCHEDULE, "cap")),
        ("cap", {"sent_today": 0}, (Verdict.RESCHEDULE, "window")),
        ("window", {"in_window": True}, (Verdict.WAIT, "spacing")),
        ("spacing", {"last_sent_at": None}, (Verdict.PROCEED, None)),
    ]
    current = everything_wrong
    for name, fix, expected in chain:
        current = replace(current, **fix)
        assert evaluate(current) == expected, name


# --- answers to a reply (`kind = reply`) ----------------------


def reply_facts(**overrides) -> SendFacts:
    """Facts of an agent reply that passes, with every cold-only guard set to fail if it ran."""
    base = facts(
        kind="reply",
        presentation_present=True,
        replies_today=0,
        footer_error=True,  # guard 7 is replaced by the presentation line
        sent_today=999,  # the cold daily cap does not apply
        last_sent_at=NOW,  # nor does the spacing
        lead_state="replied",  # the prospect's own reply moved the lead here
    )
    return replace(base, **overrides)


def test_a_reply_that_passes_proceeds_although_the_cold_only_guards_would_fail() -> None:
    assert evaluate(reply_facts()) == (Verdict.PROCEED, None)


def test_a_cold_message_ignores_the_reply_facts() -> None:
    assert evaluate(facts(presentation_present=False, replies_today=99)) == (
        Verdict.PROCEED,
        None,
    )


@pytest.mark.parametrize("approved_by", ["auto", None])
def test_a_reply_not_approved_by_owner_in_with_approval_goes_back_to_review(approved_by) -> None:
    verdict = evaluate(reply_facts(requires_owner=True, approved_by=approved_by))
    assert verdict == (Verdict.TO_REVIEW, "autonomy")


def test_a_reply_without_the_presentation_line_goes_back_to_review() -> None:
    assert evaluate(reply_facts(presentation_present=False)) == (Verdict.TO_REVIEW, "presentation")


def test_a_cold_message_without_its_footer_still_goes_back_to_review() -> None:
    assert evaluate(facts(footer_error=True)) == (Verdict.TO_REVIEW, "footer")


def test_the_reply_cap_is_ten_a_day_and_waits_for_tomorrow() -> None:
    assert evaluate(reply_facts(replies_today=MAX_REPLIES_PER_DAY - 1)) == (Verdict.PROCEED, None)
    assert evaluate(reply_facts(replies_today=MAX_REPLIES_PER_DAY)) == (Verdict.RESCHEDULE, "cap")
    assert MAX_REPLIES_PER_DAY == 10


def test_a_reply_at_night_is_rescheduled_to_the_window() -> None:
    assert evaluate(reply_facts(in_window=False)) == (Verdict.RESCHEDULE, "window")


def test_a_reply_in_a_thread_the_agent_left_is_discarded() -> None:
    # For a reply, `sequence_stopped` carries the contact's `agent_stopped_at`.
    assert evaluate(reply_facts(sequence_stopped=True)) == (Verdict.DISCARD, "sequence_stopped")


@pytest.mark.parametrize(
    ("broken", "expected"),
    [
        ({"suppressed": True}, (Verdict.DISCARD, "suppressed")),
        ({"region_reason": "fuera_de_ee_uu"}, (Verdict.DISCARD, "fuera_de_ee_uu")),
        ({"recalculated_hash": "b" * 64}, (Verdict.TO_REVIEW, "hash")),
        ({"global_pause": True}, (Verdict.WAIT, "global_pause")),
        ({"mailbox_status": "paused"}, (Verdict.WAIT, "mailbox")),
        ({"campaign_active": False}, (Verdict.WAIT, "campaign")),
        ({"send_mode": "live", "gate_complete": False}, (Verdict.WAIT, "gate")),
    ],
)
def test_a_reply_keeps_the_guards_it_inherits(broken, expected) -> None:
    assert evaluate(reply_facts(**broken)) == expected


def test_a_dry_run_contact_gets_no_reply_from_a_live_mailbox() -> None:
    live = reply_facts(contact_source="dry_run", send_mode="live", gate_complete=True)
    assert evaluate(live) == (Verdict.DISCARD, "dry_run_contact")  # the guard covers replies


@pytest.mark.parametrize("state", ["replied", "contacted", "qualified"])
def test_a_reply_goes_to_a_lead_that_replied_or_is_still_open(state) -> None:
    assert evaluate(reply_facts(lead_state=state)) == (Verdict.PROCEED, None)


@pytest.mark.parametrize("state", ["meeting", "client", None])
def test_a_reply_does_not_go_to_a_lead_past_the_conversation(state) -> None:
    assert evaluate(reply_facts(lead_state=state)) == (Verdict.DISCARD, "lead_not_mailable")


def test_a_reply_to_a_discarded_lead_is_discarded() -> None:
    assert evaluate(reply_facts(lead_state="discarded")) == (Verdict.DISCARD, "lead_discarded")


def test_a_cold_message_still_cannot_go_to_a_lead_that_replied() -> None:
    assert evaluate(facts(lead_state="replied")) == (Verdict.DISCARD, "lead_not_mailable")


# --- A newer reply sends an answer back to review -----------------------------------


def test_an_answer_with_a_newer_reply_goes_back_to_review() -> None:
    assert evaluate(reply_facts(newer_reply_exists=True)) == (Verdict.TO_REVIEW, "thread_changed")


def test_the_newer_reply_check_comes_right_after_guard_5() -> None:
    stopped = reply_facts(newer_reply_exists=True, sequence_stopped=True)
    assert evaluate(stopped) == (Verdict.DISCARD, "sequence_stopped")  # guard 5 first
    unapproved = reply_facts(newer_reply_exists=True, requires_owner=True, approved_by="auto")
    assert evaluate(unapproved) == (Verdict.TO_REVIEW, "thread_changed")  # before guard 6
    paused = reply_facts(newer_reply_exists=True, global_pause=True)
    assert evaluate(paused) == (Verdict.WAIT, "global_pause")  # guards 1-4 first


def test_a_cold_message_ignores_the_newer_reply_fact() -> None:
    assert evaluate(facts(newer_reply_exists=True)) == (Verdict.PROCEED, None)
