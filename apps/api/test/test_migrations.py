import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from test_pipeline_schema import MOTOR_TABLES

import nod.config
import nod.db.models  # noqa: F401  (registers every table on Base.metadata)
from nod.config import Settings
from nod.db.base import Base
from nod.db.migrate import API_ROOT, downgrade, include_name, upgrade
from nod.db.models.control import AppSettings, GateItem
from nod.db.models.lessons import MAX_LESSON_CHARS

VERSIONS_DIR = API_ROOT / "migrations" / "versions"
STAGE1_TABLES = {"users", "sessions", "audit_events", "settings", "gate_items", "worker_heartbeat"}
ALL_TABLES = STAGE1_TABLES | MOTOR_TABLES


def test_there_is_exactly_one_migration() -> None:
    versions = sorted(p.name for p in VERSIONS_DIR.glob("*.py") if p.name != "__init__.py")
    assert versions == ["0001_baseline.py"]


def test_head_creates_every_table_in_outreach(engine) -> None:
    inspector = inspect(engine)
    assert ALL_TABLES <= set(inspector.get_table_names(schema="outreach"))
    assert ALL_TABLES.isdisjoint(inspector.get_table_names(schema="public"))


def test_models_match_migrations(engine) -> None:
    opts = {"compare_type": True, "include_schemas": True, "include_name": include_name}
    with engine.connect() as conn:
        context = MigrationContext.configure(conn, opts=opts)
        diff = compare_metadata(context, Base.metadata)
    assert diff == []


def test_alembic_version_lives_in_outreach(engine) -> None:
    inspector = inspect(engine)
    assert inspector.has_table("alembic_version", schema="outreach")
    assert not inspector.has_table("alembic_version", schema="public")


def test_a_public_version_table_of_another_application_is_left_alone(test_db_url, engine) -> None:
    downgrade(test_db_url, "base")
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE outreach.alembic_version"))
        conn.execute(text("CREATE TABLE public.alembic_version (version_num varchar(32))"))
        conn.execute(text("INSERT INTO public.alembic_version VALUES ('0xyz_someone_else')"))
    try:
        upgrade(test_db_url, "head")
        inspector = inspect(engine)
        assert inspector.has_table("alembic_version", schema="public")
        assert inspector.has_table("alembic_version", schema="outreach")
        with engine.connect() as conn:
            kept = conn.execute(text("SELECT version_num FROM public.alembic_version")).all()
        assert kept == [("0xyz_someone_else",)]
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS public.alembic_version"))


def test_the_gate_holds_the_new_g1_to_g6(db) -> None:
    items = db.scalars(select(GateItem).order_by(GateItem.position)).all()
    assert [item.code for item in items] == ["G1", "G2", "G3", "G4", "G5", "G6"]
    assert items[0].label.startswith("Provider usage policies read")
    assert not any(item.done for item in items)


def test_seed_rows_exist(db) -> None:
    settings = db.get(AppSettings, 1)
    assert settings is not None
    assert settings.global_pause is False
    codes = db.scalars(select(GateItem.code).order_by(GateItem.position)).all()
    assert codes == ["G1", "G2", "G3", "G4", "G5", "G6"]


def test_settings_table_holds_a_single_row(engine) -> None:
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO outreach.settings (id, global_pause, updated_at) "
                    "VALUES (2, false, now())"
                )
            )


@pytest.mark.parametrize(
    ("table", "expected_name"),
    [
        ("settings", "ck_settings_single_row"),
        ("worker_heartbeat", "ck_worker_heartbeat_single_row"),
    ],
)
def test_check_constraint_names_match_the_models(engine, table, expected_name) -> None:
    # compare_metadata ignores CHECK constraints, so read the names from the live schema.
    checks = inspect(engine).get_check_constraints(table, schema="outreach")
    names = [check["name"] for check in checks]
    assert names == [expected_name]


def test_alembic_env_without_an_explicit_url_uses_the_migration_settings(
    test_db_url, engine, monkeypatch
) -> None:
    calls: list[str] = []

    def migration_settings() -> Settings:
        calls.append("called")
        return Settings(database_url=test_db_url, _env_file=None)

    monkeypatch.setattr(nod.config, "get_migration_settings", migration_settings)
    # No sqlalchemy.url is set, so migrations/env.py must find the URL itself.
    config = Config(str(API_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(API_ROOT / "migrations"))
    command.upgrade(config, "head")
    assert calls == ["called"]


def _outreach_relations(engine) -> set[str]:
    """Every relation (table, view, sequence, index...) of the outreach schema, by name."""
    with engine.connect() as conn:
        return set(
            conn.scalars(
                text(
                    "SELECT c.relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'outreach'"
                )
            )
        )


def test_downgrade_then_upgrade_round_trip(test_db_url, engine) -> None:
    downgrade(test_db_url, "base")
    inspector = inspect(engine)
    assert ALL_TABLES.isdisjoint(inspector.get_table_names(schema="public"))
    assert ALL_TABLES.isdisjoint(inspector.get_table_names(schema="outreach"))
    # Nothing but the version table may be left: DROP_ORDER in the baseline must name every
    # table and view, and the sequences and indexes go with them.
    assert _outreach_relations(engine) <= {"alembic_version", "alembic_version_pkc"}
    upgrade(test_db_url, "0001_baseline")
    assert ALL_TABLES <= set(inspect(engine).get_table_names(schema="outreach"))


def test_the_autonomy_seed_rows_and_their_sequence_are_as_head_has_them(
    test_db_url, engine
) -> None:
    downgrade(test_db_url, "base")
    upgrade(test_db_url, "head")  # fresh: earlier tests may have moved the sequence
    with engine.begin() as conn:
        rows = conn.execute(
            text("SELECT id, action, level, frozen, changed_by FROM outreach.autonomy ORDER BY id")
        ).all()
        assert [tuple(r) for r in rows] == [
            (1, "send_email", "with_approval", False, "migration"),
            (2, "classify_reply", "autonomous", False, "migration"),
            (3, "reply_email", "with_approval", True, "migration"),
        ]
        next_id = conn.scalar(text("SELECT nextval('outreach.autonomy_id_seq')"))
    assert next_id == 4


def test_agent_calls_allows_extract_person_and_refuses_an_unknown_command(engine) -> None:
    insert = text("INSERT INTO outreach.agent_calls (model, command, ok) VALUES ('m', :c, true)")
    with engine.begin() as conn:
        conn.execute(insert, {"c": "extract_person"})
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(insert, {"c": "unknown"})


HEAD_GATE_LABELS = {
    "G1": "Provider usage policies read; suspension risk accepted by the owner in writing; "
    "mitigations in place (separate tenant and domain, ramp-up, one-click unsubscribe, "
    "same-day suppression)",
    "G2": "Provider and plan bought; separate tenant or project; sending domain different from "
    "the company domain and from other ones; mailbox created; app credentials in the service "
    "environment",
    "G3": "The company signs every email with its real postal address in the footer",
    "G4": "SPF, DKIM and DMARC green; real test to a Gmail and an Outlook inbox; our Message-ID "
    "and List-Unsubscribe headers arrive intact",
    "G5": "Written conclusion on the laws that apply to you: the commercial-email rules of every "
    "country you write to (for example CAN-SPAM, GDPR and ePrivacy, CASL) and the rules on "
    "messages written by AI (for example the EU AI Act); cold emails are approved by a person or "
    "by the system within its limits, and the agent that answers replies says it is one",
    "G6": "Unsubscribe tested end to end from outside your own network: opening the link does "
    "not unsubscribe, the button does, the one-click POST does, the next send is dropped; "
    "initial suppression list loaded",
}


def test_gate_labels_are_the_head_texts_and_start_unticked(engine) -> None:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT code, label, done FROM outreach.gate_items")).all()
    assert {code: label for code, label, _ in rows} == HEAD_GATE_LABELS
    with engine.connect() as conn:
        owners = conn.execute(text("SELECT DISTINCT owner FROM outreach.gate_items")).all()
    assert [owner for (owner,) in owners] == ["Owner"]  # nobody else is named
    assert not any(done for _, _, done in rows)


LESSON_INSERT = text(
    "INSERT INTO outreach.lessons (playbook, kind, source, body, created_by) "
    "VALUES ('pb-a', :kind, :source, :body, 'test')"
)


def test_lessons_has_its_named_checks_and_refuses_bad_rows(engine) -> None:
    checks = inspect(engine).get_check_constraints("lessons", schema="outreach")
    assert sorted(check["name"] for check in checks) == [
        "ck_lessons_body_length",
        "ck_lessons_kind_value",
        "ck_lessons_source_value",
    ]
    good = {"kind": "cold", "source": "redo", "body": "x" * MAX_LESSON_CHARS}
    with engine.begin() as conn:
        conn.execute(LESSON_INSERT, good)
    for bad in (
        {**good, "body": "y" * (MAX_LESSON_CHARS + 1)},
        {**good, "body": ""},
        {**good, "kind": "otro"},
        {**good, "source": "otro"},
        good,  # the same note twice for the same playbook and kind
    ):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(LESSON_INSERT, bad)


MAILBOX_SQL = (
    "INSERT INTO outreach.mailboxes (address, display_name, domain, provider, "
    "timezone) VALUES ('m@send.example.com', 'M', 'send.example.com', 'smtp-test', "
    "'America/Chicago') RETURNING id"
)
CAMPAIGN_SQL = (
    "INSERT INTO outreach.campaigns (name, playbook, mailbox_id, status) "
    "VALUES ('accounting-us-a', 'outreach-test', :mailbox_id, 'active') RETURNING id"
)
IMPORT_SQL = (
    "INSERT INTO outreach.lead_imports (campaign_id, filename, sheet_rows, saved_rows, "
    "created_by) VALUES (:campaign_id, 'leads.xlsx', 1, 1, 'user:admin') RETURNING id"
)
IMPORT_ROW_SQL = (
    "INSERT INTO outreach.lead_import_rows (import_id, sheet_row, company, us_state, reason, link, "
    "person, email) VALUES (:import_id, 2, 'Brandco', :us_state, 'Hiring', :link, :person, "
    ":email)"
)
GOOD_IMPORT_ROW = {
    "us_state": "TX",
    "link": "https://jobs.example.com/1",
    "person": "Ana",
    "email": "ana@brandco.example.com",
}


def test_import_rows_have_their_named_checks_and_refuse_bad_rows(engine) -> None:
    checks = inspect(engine).get_check_constraints("lead_import_rows", schema="outreach")
    assert sorted(check["name"] for check in checks) == [
        "ck_lead_import_rows_country_format",
        "ck_lead_import_rows_email_has_person",
        "ck_lead_import_rows_email_normalized",
        "ck_lead_import_rows_link_http",
        "ck_lead_import_rows_us_state_format",
    ]
    with engine.begin() as conn:
        mailbox_id = conn.execute(text(MAILBOX_SQL)).scalar_one()
        campaign_id = conn.execute(text(CAMPAIGN_SQL), {"mailbox_id": mailbox_id}).scalar_one()
        import_id = conn.execute(text(IMPORT_SQL), {"campaign_id": campaign_id}).scalar_one()
        conn.execute(text(IMPORT_ROW_SQL), {"import_id": import_id, **GOOD_IMPORT_ROW})
    bad_rows = (
        {"us_state": "tx"},
        {"link": "ftp://jobs.example.com/2"},
        {"link": "https://jobs.example.com/3", "email": "Ana@Brandco.example.com"},
        {"link": "https://jobs.example.com/4", "person": None},
        {},  # the same posting twice
    )
    for change in bad_rows:
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                row = {"import_id": import_id, **GOOD_IMPORT_ROW, **change}
                conn.execute(text(IMPORT_ROW_SQL), row)
