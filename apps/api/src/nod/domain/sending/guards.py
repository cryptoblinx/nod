"""The fifteen guards a due message passes, in a fixed order, just before it is sent.

`evaluate` is a pure function over a snapshot of facts; `claim.py` builds the snapshot from rows it
holds locked. The first guard that fails decides: wait (leave the message), reschedule it, send it
back to review, or discard it. Reason codes are short, fixed words; they never carry lead data.

The order: 1 global pause, 2 mailbox, 3 gate, 4 campaign, 5 stopped sequence, 6 autonomy,
7 footer, 8 hash, 9 suppression, 10 region, 11 dry-run contact, 12 lead state (only `qualified`
and `contacted` are mailable; a missing lead row is not), 13 daily cap, 14 the recipient's
window and weekdays, 15 spacing. Guard 3 holds live mail while the gate is open, except mail to an
address on NOD_TEST_RECIPIENTS (the owner's own test mailboxes); once the gate is complete the
list means nothing. Once every guard passes, the email is built; a row whose headers
cannot be built goes back to review with the code `mime` (see claim.py).

An answer to a reply (`kind = reply`) takes a subset, in the same order:
1-6, 8-10, 11 and 12 as above, with these differences.
- Guard 5 reads the contact's `agent_stopped_at` (carried in `sequence_stopped`): the reply that is
  being answered has stopped the sequence itself.
- Right after guard 5, a reply of the same contact newer than the one the answer names sends it
  back to review with the code `thread_changed`, so the owner re-reads it.
- Guard 7 is replaced by the presentation line: without the line saying an AI agent writes, the
  message goes back to review with the code `presentation`.
- Guard 12 also lets a lead that `replied` through (its own reply moved it there).
- Guard 13 is the reply cap, 10 a day per mailbox, apart from the cold counters.
- Guard 14 keeps only the night rule (the caller computes `in_window` over 08:00-17:00 on
  weekdays).
- Guard 15, the spacing, is skipped.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from nod.constants import COLD, REPLY
from nod.domain.leads import DISCARDED, MAILABLE, REPLYABLE
from nod.domain.messages.reply_rules import MAX_REPLIES_PER_DAY


class Verdict(StrEnum):
    PROCEED = "proceed"
    WAIT = "wait"
    RESCHEDULE = "reschedule"
    TO_REVIEW = "to_review"
    DISCARD = "discard"


@dataclass(frozen=True)
class SendFacts:
    now: datetime
    global_pause: bool
    mailbox_status: str  # the mailbox's send_status
    send_mode: str
    gate_complete: bool
    campaign_active: bool
    requires_owner: bool  # the send level is `with_approval`
    approved_by: str | None
    sequence_stopped: bool
    footer_error: bool  # the footer could not be rendered
    approved_hash: str | None
    recalculated_hash: str | None
    suppressed: bool
    region_reason: str | None  # why the recipient is refused, or None
    contact_source: str | None
    lead_state: str | None  # the lead's status
    sent_today: int
    day_cap: int
    in_window: bool  # `now` falls in the campaign's hours and weekdays in the recipient's zone
    last_sent_at: datetime | None
    spacing: timedelta
    # What only an answer to a reply (`kind = reply`) reads; a cold message never does.
    kind: str = COLD
    presentation_present: bool = True
    replies_today: int = 0
    # A reply of the same contact arrived after the one the answer names.
    newer_reply_exists: bool = False
    # The recipient is on NOD_TEST_RECIPIENTS: the only mail live may send with the gate open.
    recipient_listed: bool = False
    # The lead came in as a test (`origin = test`): live mail to it goes only
    # to a listed address, also once the gate is complete.
    test_lead: bool = False


def evaluate(facts: SendFacts) -> tuple[Verdict, str | None]:
    """The verdict and its reason code (None when it proceeds)."""
    is_reply = facts.kind == REPLY
    if facts.global_pause:
        return Verdict.WAIT, "global_pause"
    if facts.mailbox_status != "ok" or facts.send_mode == "disabled":
        return Verdict.WAIT, "mailbox"
    if facts.send_mode == "live" and not facts.gate_complete and not facts.recipient_listed:
        return Verdict.WAIT, "gate"  # with the gate open, only the owner's test addresses
    if facts.test_lead and facts.send_mode == "live" and not facts.recipient_listed:
        return (
            Verdict.DISCARD,
            "test_lead",
        )  # a made-up company: only the owner's test addresses
    if not facts.campaign_active:
        return Verdict.WAIT, "campaign"
    if facts.sequence_stopped:
        return Verdict.DISCARD, "sequence_stopped"
    if is_reply and facts.newer_reply_exists:
        return Verdict.TO_REVIEW, "thread_changed"  # the person wrote again: the owner re-reads
    if facts.requires_owner and facts.approved_by != "owner":
        return Verdict.TO_REVIEW, "autonomy"
    if is_reply and not facts.presentation_present:
        return Verdict.TO_REVIEW, "presentation"
    if not is_reply and facts.footer_error:
        return Verdict.TO_REVIEW, "footer"
    if facts.recalculated_hash is None or facts.recalculated_hash != facts.approved_hash:
        return Verdict.TO_REVIEW, "hash"
    if facts.suppressed:
        return Verdict.DISCARD, "suppressed"
    if facts.region_reason is not None:
        return Verdict.DISCARD, facts.region_reason
    if facts.contact_source == "dry_run" and facts.send_mode != "dry_run":
        return Verdict.DISCARD, "dry_run_contact"
    if facts.lead_state == DISCARDED:
        return Verdict.DISCARD, "lead_discarded"
    open_states = REPLYABLE if is_reply else MAILABLE
    if facts.lead_state not in open_states:
        return Verdict.DISCARD, "lead_not_mailable"  # a conversation exists, or the lead is gone
    over_cap = (
        facts.replies_today >= MAX_REPLIES_PER_DAY
        if is_reply
        else facts.sent_today >= facts.day_cap
    )
    if over_cap:
        return Verdict.RESCHEDULE, "cap"
    if not facts.in_window:
        return Verdict.RESCHEDULE, "window"  # the recipient's hours and weekdays
    if not is_reply and facts.last_sent_at is not None:
        if facts.last_sent_at + facts.spacing > facts.now:
            return Verdict.WAIT, "spacing"
    return Verdict.PROCEED, None
