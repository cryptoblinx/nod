from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fixtures.pipeline import (
    make_campaign,
    make_contact,
    make_footer,
    make_lead,
    make_mailbox,
)
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from nod.db.models import (
    Autonomy,
    Campaign,
    Contact,
    Footer,
    Mailbox,
    Message,
    Reply,
    SequenceStep,
)

MOTOR_TABLES = {
    "contacts",
    "campaigns",
    "sequences",
    "sequence_steps",
    "footers",
    "messages",
    "mailboxes",
    "send_counters",
    "suppression",
    "replies",
    "outcomes",
    "autonomy",
    "agent_calls",
    "job_runs",
}

HASH = "a" * 64


def test_motor_tables_exist(engine) -> None:
    assert MOTOR_TABLES <= set(inspect(engine).get_table_names(schema="outreach"))


@pytest.mark.parametrize(
    ("table", "names"),
    [
        (
            "contacts",
            [
                "ck_contacts_country_format",
                "ck_contacts_legal_basis_value",
                "ck_contacts_email_normalized",
                "ck_contacts_job_level_value",
                "ck_contacts_source_value",
                "ck_contacts_status_value",
                "ck_contacts_ready_has_source",
                "ck_contacts_verification_value",
            ],
        ),
        (
            "campaigns",
            [
                "ck_campaigns_window_order",
                "ck_campaigns_daily_limit_positive",
                "ck_campaigns_language_value",
                "ck_campaigns_status_value",
            ],
        ),
        (
            "sequence_steps",
            [
                "ck_sequence_steps_step_range",
                "ck_sequence_steps_variant_value",
                "ck_sequence_steps_wait_non_negative",
            ],
        ),
        (
            "footers",
            ["ck_footers_address_present", "ck_footers_has_unsubscribe_placeholder"],
        ),
        (
            "messages",
            [
                "ck_messages_status_value",
                "ck_messages_approved_by_value",
                "ck_messages_step_number_range",
                "ck_messages_approval_complete",
                "ck_messages_auto_never_corrected",
                "ck_messages_sent_has_ts",
                "ck_messages_scheduled_has_time",
                "ck_messages_kind_value",
                "ck_messages_step_matches_kind",
            ],
        ),
        (
            "mailboxes",
            [
                "ck_mailboxes_address_normalized",
                "ck_mailboxes_read_status_value",
                "ck_mailboxes_send_status_value",
                "ck_mailboxes_send_mode_value",
                "ck_mailboxes_daily_limit_range",
                "ck_mailboxes_spacing_non_negative",
            ],
        ),
        ("send_counters", ["ck_send_counters_sent_non_negative"]),
        (
            "suppression",
            [
                "ck_suppression_kind_value",
                "ck_suppression_value_normalized",
                "ck_suppression_reason_value",
            ],
        ),
        (
            "replies",
            [
                "ck_replies_classification_value",
                "ck_replies_body_length",
                "ck_replies_handled_by_value",
            ],
        ),
        (
            "outcomes",
            ["ck_outcomes_kind_value", "ck_outcomes_amount_non_negative"],
        ),
        (
            "autonomy",
            [
                "ck_autonomy_action_value",
                "ck_autonomy_level_value",
                "ck_autonomy_clean_approvals_non_negative",
            ],
        ),
        (
            "agent_calls",
            ["ck_agent_calls_command_value", "ck_agent_calls_usage_non_negative"],
        ),
    ],
)
def test_check_constraint_names_match_the_models(engine, table, names) -> None:
    # compare_metadata ignores CHECK constraints, so read the names from the live schema.
    checks = inspect(engine).get_check_constraints(table, schema="outreach")
    assert sorted(check["name"] for check in checks) == sorted(names)


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("messages", "mailbox_id"),
        ("messages", "campaign_id"),
        ("messages", "step_id"),
        ("replies", "message_id"),
        ("replies", "contact_id"),
        ("outcomes", "message_id"),
        ("contacts", "campaign_id"),
    ],
)
def test_foreign_keys_read_on_hot_paths_are_indexed(engine, table, column) -> None:
    indexes = inspect(engine).get_indexes(table, schema="outreach")
    assert any(index["column_names"] == [column] for index in indexes), f"{table}.{column}"


@dataclass
class Setup:
    mailbox: Mailbox
    campaign: Campaign
    contact: Contact
    footer: Footer
    step: SequenceStep


@contextmanager
def violates(db, constraint: str):
    """Expect the block to break `constraint`, leaving the session usable afterwards."""
    with pytest.raises(IntegrityError, match=constraint):
        with db.begin_nested():
            yield
            db.flush()


def setup_engine(db) -> Setup:
    mailbox = make_mailbox(db)
    footer = make_footer(db)
    campaign = make_campaign(db, mailbox=mailbox)
    contact = make_contact(db, campaign=campaign)
    step = db.scalars(
        select(SequenceStep).order_by(SequenceStep.step, SequenceStep.variant).limit(1)
    ).one()
    return Setup(mailbox, campaign, contact, footer, step)


def new_message(setup: Setup, **overrides) -> Message:
    fields = {
        "contact_id": setup.contact.id,
        "campaign_id": setup.campaign.id,
        "step_id": setup.step.id,
        "step_number": 1,
        "mailbox_id": setup.mailbox.id,
        "subject": "Quick question about your close process",
        "body": "Hi Ana, a short note about the Staff Accountant role.",
        "footer_version": setup.footer.version,
        "content_hash": HASH,
        "status": "draft",
    }
    fields.update(overrides)
    return Message(**fields)


def approved_fields(**overrides) -> dict:
    fields = {
        "status": "scheduled",
        "approved_by": "owner",
        "approved_at": datetime(2026, 10, 21, 15, 0, tzinfo=UTC),
        "approved_hash": HASH,
        "message_id_smtp": f"<{uuid4().hex}@send.example.com>",
        "scheduled_for": datetime(2026, 10, 22, 15, 0, tzinfo=UTC),
    }
    fields.update(overrides)
    return fields


def test_a_ready_contact_needs_a_verifiable_source(db) -> None:
    mailbox = make_mailbox(db)
    campaign = make_campaign(db, mailbox=mailbox)
    lead_id = make_lead(db, campaign=campaign).id
    with violates(db, "ready_has_source"):
        make_contact(db, campaign=campaign, lead_id=lead_id, source="manual", source_detail=None)
    with violates(db, "ready_has_source"):
        make_contact(db, campaign=campaign, lead_id=lead_id, source="manual", source_detail="  ")
    # Any other source needs a verdict: nothing, "unknown" or "undeliverable" is refused.
    for verdict in ("unverified", "unknown", "undeliverable"):
        with violates(db, "ready_has_source"):
            make_contact(
                db, campaign=campaign, lead_id=lead_id, source="apollo", verification=verdict
            )
    # A deliverable address passes; a catch-all one passes (the owner accepted it) and is not
    # verified.
    make_contact(
        db, campaign=campaign, lead_id=lead_id, source="apollo", email_verified=True,
        verification="deliverable",
    )  # fmt: skip
    make_contact(
        db, campaign=campaign, email="b@brandco.example.com", source="web",
        email_verified=False, verification="accept_all",
    )  # fmt: skip
    # A pending contact without any source passes.
    make_contact(
        db,
        campaign=campaign,
        email=None,
        source=None,
        source_detail=None,
        status="awaiting_person",
    )


def test_contacts_only_accept_a_country_code_and_the_can_spam_basis(db) -> None:
    mailbox = make_mailbox(db)
    campaign = make_campaign(db, mailbox=mailbox)
    # Who may be written to is the recipient policy's call; the database asks for a code.
    make_contact(db, campaign=campaign, country="DE")
    with violates(db, "country_format"):
        make_contact(db, campaign=campaign, country="d1")
    with violates(db, "legal_basis_value"):
        make_contact(db, campaign=campaign, legal_basis="consent")
    with violates(db, "email_normalized"):
        make_contact(db, campaign=campaign, email="Ana@Brandco.example.com")


def test_an_approved_message_must_carry_its_approval(db) -> None:
    setup = setup_engine(db)
    with violates(db, "approval_complete"):
        db.add(new_message(setup, **approved_fields(approved_hash="b" * 64)))
    with violates(db, "approval_complete"):
        db.add(new_message(setup, **approved_fields(approved_hash=None)))
    with violates(db, "approval_complete"):
        db.add(new_message(setup, **approved_fields(message_id_smtp=None)))
    with violates(db, "approval_complete"):
        db.add(new_message(setup, **approved_fields(approved_by=None)))
    db.add(new_message(setup, **approved_fields()))
    db.flush()


def test_an_auto_approval_can_never_be_a_corrected_one(db) -> None:
    setup = setup_engine(db)
    with violates(db, "auto_never_corrected"):
        db.add(new_message(setup, **approved_fields(approved_by="auto", corrected=True)))
    db.add(new_message(setup, **approved_fields(approved_by="auto", corrected=False)))
    db.flush()


def test_a_sent_or_scheduled_message_carries_its_time(db) -> None:
    setup = setup_engine(db)
    with violates(db, "scheduled_has_time"):
        db.add(new_message(setup, **approved_fields(scheduled_for=None)))
    with violates(db, "sent_has_ts"):
        db.add(new_message(setup, **approved_fields(status="sent", sent_at=None)))


def test_one_live_message_per_contact_and_step(db) -> None:
    setup = setup_engine(db)
    db.add(new_message(setup))
    db.flush()
    with violates(db, "uq_messages_contact_step_live"):
        db.add(new_message(setup))
    # A discarded draft frees the slot, and a discarded one never blocks a live one.
    discarded = db.scalars(select(Message)).one()
    discarded.status = "discarded"
    db.flush()
    db.add(new_message(setup))
    db.flush()


def test_one_pending_contact_per_lead(db) -> None:
    mailbox = make_mailbox(db)
    campaign = make_campaign(db, mailbox=mailbox)
    lead_id = make_lead(db, campaign=campaign).id
    pending = {
        "email": None,
        "source": None,
        "source_detail": None,
        "status": "awaiting_person",
    }
    make_contact(db, campaign=campaign, lead_id=lead_id, **pending)
    with violates(db, "uq_contacts_lead_pending"):
        make_contact(db, campaign=campaign, lead_id=lead_id, **pending)
    # A lead may hold other contacts once its pending one is resolved.
    make_contact(db, campaign=campaign, lead_id=lead_id)


def test_the_autonomy_table_starts_with_the_design_levels(db) -> None:
    rows = db.scalars(select(Autonomy).order_by(Autonomy.id)).all()
    by_action = {row.action: row for row in rows}
    assert [row.action for row in rows] == [
        "send_email",
        "classify_reply",
        "reply_email",
    ]
    assert (
        by_action["send_email"].level,
        by_action["send_email"].clean_approvals,
    ) == (
        "with_approval",
        0,
    )
    assert by_action["classify_reply"].level == "autonomous"
    assert by_action["reply_email"].level == "with_approval"
    assert {row.change_reason for row in rows} == {"initial"}
    assert {row.changed_by for row in rows} == {"migration"}
    # `frozen` is not checked here: migration 0006 freezes the reply action at birth, and the
    # test reset puts every row back to false (see test_migrations.py for the frozen state).


def test_footer_text_must_hold_the_unsubscribe_placeholder_and_an_address(db) -> None:
    with violates(db, "has_unsubscribe_placeholder"):
        make_footer(db, body="This is a commercial message. No way out.")
    with violates(db, "address_present"):
        db.add(
            Footer(
                version=9,
                company="Example Sender LLC",
                postal_address="   ",
                body="Stop: {unsubscribe_url}",
            )
        )
    footer = make_footer(db, version=2)
    assert footer.version == 2


def test_make_lead_builds_a_qualified_lead_with_its_signal_inline(db) -> None:
    lead = make_lead(db, campaign=make_campaign(db, mailbox=make_mailbox(db)))
    row = db.execute(
        text("SELECT company, status, signal_title FROM outreach.leads WHERE id = :lead"),
        {"lead": lead.id},
    ).one()
    assert row == ("Brandco Accounting", "qualified", "Staff Accountant")


def _columns(engine, table: str) -> dict:
    return {c["name"]: c for c in inspect(engine).get_columns(table, schema="outreach")}


def test_the_engine_columns_exist_and_the_schema_has_no_views(engine) -> None:
    messages = _columns(engine, "messages")
    assert messages["kind"]["nullable"] is False
    assert "cold" in messages["kind"]["default"]
    assert messages["provider_id"]["nullable"] is True
    assert messages["provider_id"]["type"].length == 255
    replies = _columns(engine, "replies")
    assert replies["handled_at"]["nullable"] and replies["handled_by"]["nullable"]
    contacts = _columns(engine, "contacts")
    assert contacts["verification"]["nullable"] is False
    assert "unverified" in contacts["verification"]["default"]
    assert contacts["agent_stopped_at"]["nullable"] is True
    assert contacts["search_attempts"]["nullable"] is False
    assert "0" in contacts["search_attempts"]["default"]
    mailboxes = _columns(engine, "mailboxes")
    assert mailboxes["read_cursor"]["nullable"] and mailboxes["resumed_at"]["nullable"]
    assert mailboxes["sent_cursor"]["nullable"]
    assert mailboxes["read_cursor_at"]["nullable"]

    assert inspect(engine).get_view_names(schema="outreach") == []


def test_reply_email_is_seeded_in_with_approval(db) -> None:
    row = db.scalars(select(Autonomy).where(Autonomy.action == "reply_email")).one()
    assert (row.level, row.change_reason, row.changed_by) == (
        "with_approval",
        "initial",
        "migration",
    )
    assert (row.clean_approvals, row.proposed_at) == (0, None)


def test_a_message_is_cold_unless_it_is_a_reply(db) -> None:
    setup = setup_engine(db)
    cold = new_message(setup)
    db.add(cold)
    db.flush()
    assert cold.kind == "cold"
    with violates(db, "ck_messages_kind_value"):
        db.add(new_message(setup, step_number=2, kind="otro", step_id=None))
    db.add(new_message(setup, step_number=1, kind="reply", step_id=None, provider_id="prov-123"))
    db.flush()


def test_only_a_cold_message_follows_a_sequence_step(db) -> None:
    setup = setup_engine(db)
    with violates(db, "ck_messages_step_matches_kind"):
        db.add(new_message(setup, step_id=None))  # cold, no step
    with violates(db, "ck_messages_step_matches_kind"):
        db.add(new_message(setup, kind="reply"))  # an answer with a step
    db.add(new_message(setup, kind="reply", step_id=None))
    db.flush()


def test_live_cold_messages_collide_per_contact_and_step_but_answers_do_not_collide_with_them(
    db,
) -> None:
    setup = setup_engine(db)
    db.add(new_message(setup))
    db.flush()
    with violates(db, "uq_messages_contact_step_live"):
        db.add(new_message(setup))
    # The agent's turn 1 shares the number with cold step 1 and does not collide with it.
    db.add(new_message(setup, kind="reply", step_id=None, step_number=1))
    db.flush()
    with violates(db, "uq_messages_contact_reply_live"):
        db.add(new_message(setup, kind="reply", step_id=None, step_number=1))
    db.add(new_message(setup, kind="reply", step_id=None, step_number=2))
    discarded = db.scalars(
        select(Message).where(Message.kind == "reply", Message.step_number == 1)
    ).one()
    discarded.status = "discarded"
    db.flush()
    db.add(new_message(setup, kind="reply", step_id=None, step_number=1))  # the turn is free again
    db.flush()


def test_a_reply_is_attended_by_owner_the_agent_or_by_hand(db) -> None:
    for number, who in enumerate(("owner", "agent", "manual")):
        db.add(
            Reply(
                message_id_smtp=f"<r{number}@brandco.example.com>",
                received_at=datetime.now(UTC),
                classification="wants_human",
                body="invented text",
                handled_at=datetime.now(UTC),
                handled_by=who,
            )
        )
    db.flush()
    with violates(db, "ck_replies_handled_by_value"):
        db.add(
            Reply(
                message_id_smtp="<bad@brandco.example.com>",
                received_at=datetime.now(UTC),
                body="invented text",
                handled_by="robot",
            )
        )
    with violates(db, "ck_replies_classification_value"):
        db.add(
            Reply(
                message_id_smtp="<bad2@brandco.example.com>",
                received_at=datetime.now(UTC),
                classification="enfadado",
                body="invented text",
            )
        )
    db.add(
        Reply(
            message_id_smtp="<unsure@brandco.example.com>",
            received_at=datetime.now(UTC),
            classification="uncertain",
            body="invented text",
        )
    )
    db.flush()


def test_a_contact_can_be_doubtful_and_carries_how_its_email_was_verified(db) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    doubtful = make_contact(
        db,
        campaign=campaign,
        status="risky",
        email_verified=False,
        source="web",
        agent_stopped_at=datetime.now(UTC),
    )
    assert doubtful.verification == "unverified"
    for number, value in enumerate(("deliverable", "undeliverable", "accept_all", "unknown")):
        make_contact(
            db,
            campaign=campaign,
            email=f"owner{number}@brandco{number}.example.com",
            verification=value,
        )
    with violates(db, "ck_contacts_verification_value"):
        make_contact(db, campaign=campaign, verification="quizas")


def test_the_postpone_and_pause_columns_exist(engine, db) -> None:
    autonomy_columns = _columns(engine, "autonomy")
    assert autonomy_columns["proposal_snoozed_at"]["nullable"] is True
    assert autonomy_columns["proposal_snoozed_at"]["type"].timezone is True
    mailbox_columns = _columns(engine, "mailboxes")
    assert mailbox_columns["paused_at"]["nullable"] is True
    assert mailbox_columns["paused_at"]["type"].timezone is True
    assert db.scalars(select(Autonomy.proposal_snoozed_at)).all() == [None] * 3
