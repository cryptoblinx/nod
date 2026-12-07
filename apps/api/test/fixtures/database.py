import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session

from nod.db.engine import make_engine, make_session_factory
from nod.db.migrate import downgrade, upgrade

RESET_STATEMENTS = (
    "TRUNCATE outreach.users, outreach.sessions, outreach.audit_events, outreach.worker_heartbeat"
    " RESTART IDENTITY CASCADE",
    "UPDATE outreach.settings SET global_pause = false, global_pause_reason = NULL",
    "UPDATE outreach.gate_items SET done = false, done_at = NULL, note = NULL",
    "TRUNCATE outreach.contacts, outreach.campaigns, outreach.sequences,"
    " outreach.sequence_steps, outreach.footers, outreach.messages, outreach.mailboxes,"
    " outreach.send_counters, outreach.suppression, outreach.replies, outreach.outcomes,"
    " outreach.agent_calls, outreach.job_runs,"
    " outreach.lessons, outreach.lead_import_rows,"
    " outreach.lead_imports, outreach.leads RESTART IDENTITY CASCADE",
    # autonomy keeps its three seed rows (migrations 0003 and 0005). They are told apart by who
    # wrote them, not by id: a down-and-up of 0005 re-seeds the third one under a higher id.
    "DELETE FROM outreach.autonomy WHERE changed_by <> 'migration'",
    # Migration 0006 freezes the reply action at birth; tests start every case unfrozen (the
    # frozen birth state is tested through a down-and-up, see test_migrations.py).
    "UPDATE outreach.autonomy SET clean_approvals = 0, proposed_at = NULL,"
    " proposal_snoozed_at = NULL, frozen = false",
)


class MaskedUrl(str):
    """A database URL whose repr hides the password.

    pytest prints the arguments of a failing test's frames (and their locals with -l) through
    repr(), and the fixtures below hand this URL to every database test. The value itself is the
    real URL, so SQLAlchemy, Alembic, pydantic and os.environ still connect with it.

    Only repr is overridden. str() must keep returning the real URL: on Windows, os.environ hands
    values back through str(), so a masked str() would break monkeypatch.setenv. Never put the URL
    itself in an assert or an f-string message.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        try:
            return repr(make_url(str(self)).render_as_string(hide_password=True))
        except ArgumentError:
            return "'<unparseable database URL>'"


def require_test_database(url: str) -> MaskedUrl:
    """Return url masked, or fail the run unless it names a database ending in "_test".

    The fixtures below downgrade to base and TRUNCATE tables, so they must never reach a real
    database. Only the database name is ever reported: the URL carries the password, and pytest
    prints a failing frame's arguments, so this frame is hidden from tracebacks.
    """
    __tracebackhide__ = True
    try:
        database: str | None = make_url(url).database or ""
    except ArgumentError:
        database = None
    # Fail outside the except block: a chained ArgumentError traceback would show the raw URL.
    if database is None:
        pytest.fail("NOD_TEST_DATABASE_URL is not a valid database URL")
    if not database.endswith("_test"):
        pytest.fail(
            f"NOD_TEST_DATABASE_URL names database {database!r}; destructive tests only run "
            "against a database whose name ends in '_test'"
        )
    return MaskedUrl(url)


@pytest.fixture(scope="session")
def test_db_url() -> MaskedUrl:
    url = os.environ.get("NOD_TEST_DATABASE_URL")
    if not url:
        pytest.fail("NOD_TEST_DATABASE_URL is not set - see CONTRIBUTING.md")
    return require_test_database(url)


@pytest.fixture
def admin_url() -> MaskedUrl:
    """The postgres superuser URL the bootstrap tests create databases and roles with.

    Masked like test_db_url: a failing bootstrap test's long traceback prints its arguments.
    """
    url = os.environ.get("NOD_TEST_ADMIN_URL")
    if not url:
        pytest.fail("NOD_TEST_ADMIN_URL is not set - see CONTRIBUTING.md")
    return MaskedUrl(url)


# The rows the baseline downgrade refuses to drop (verifier calls, answers to replies, lessons,
# uploaded sheets). The local e2e journey (dev-setup section 5) runs against this same disposable
# database with the dry-run verifier and leaves such rows behind; the session starts from
# nothing anyway.
EMPTY_BEFORE_DOWNGRADE = """
DO $$ BEGIN
  IF to_regclass('outreach.agent_calls') IS NOT NULL THEN
    TRUNCATE outreach.agent_calls, outreach.messages RESTART IDENTITY CASCADE;
  END IF;
  IF to_regclass('outreach.lessons') IS NOT NULL THEN
    TRUNCATE outreach.lessons RESTART IDENTITY;
  END IF;
  IF to_regclass('outreach.lead_imports') IS NOT NULL THEN
    TRUNCATE outreach.lead_import_rows, outreach.lead_imports RESTART IDENTITY;
  END IF;
END $$
"""


@pytest.fixture(scope="session")
def migrated_engine(test_db_url: MaskedUrl) -> Iterator[Engine]:
    cleaner = make_engine(test_db_url)
    try:
        with cleaner.begin() as conn:
            conn.execute(text(EMPTY_BEFORE_DOWNGRADE))
    finally:
        cleaner.dispose()
    downgrade(test_db_url, "base")
    upgrade(test_db_url, "head")
    engine = make_engine(test_db_url)
    # The upgrade leaves the state a real database is born with (0006 freezes the reply action);
    # the first test of a session must see the same reset state as every later one.
    reset_database(engine)
    yield engine
    engine.dispose()


def reset_database(engine: Engine) -> None:
    with engine.begin() as conn:
        for statement in RESET_STATEMENTS:
            conn.execute(text(statement))


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    yield migrated_engine
    reset_database(migrated_engine)


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    session = make_session_factory(engine)()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
