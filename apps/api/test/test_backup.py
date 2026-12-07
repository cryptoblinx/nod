"""Backup and restore of the `outreach` schema.

Every database here is a throwaway one, created and dropped by the test (`nod_boot_<suffix>`): the
shared test database and any real one are never dumped into or restored over.
"""

import logging
import os
import re
import stat
import subprocess  # noqa: S404  (asks pg_dump for its version)
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from fixtures.bootstrap import DUMMY_PASSWORD, made_names, url_for
from sqlalchemy.engine import make_url

from nod.cli import main
from nod.config import get_settings
from nod.db import backup as backup_module
from nod.db.backup import (
    BackupError,
    backup,
    connection_args,
    dump_name,
    find_pg_tool,
    prune,
    restore,
    table_counts,
)
from nod.db.migrate import upgrade

NOW = datetime(2026, 11, 20, 3, 15, 0, tzinfo=UTC)


def _connect(url: str, database: str | None = None) -> psycopg.Connection:
    """Open `url` (or another database on its server) without ever echoing it.

    psycopg puts the connection string, password included, in some of its error messages, and
    pytest prints them: a failure here is reported by its class alone.
    """
    target = make_url(url).set(drivername="postgresql")
    if database is not None:
        target = target.set(database=database)
    try:
        return psycopg.connect(target.render_as_string(hide_password=False), autocommit=True)
    except psycopg.Error as exc:
        raise RuntimeError(
            f"could not open the throwaway database ({type(exc).__name__})"
        ) from None


def _major_version(tool: str) -> int:
    """`pg_dump (PostgreSQL) 17.2` -> 17; 0 when it cannot be read."""
    try:
        done = subprocess.run(  # noqa: S603
            [tool, "--version"], capture_output=True, text=True, check=False, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    match = re.search(r"(\d+)(?:\.\d+)*\s*$", done.stdout.strip().split("\n")[0])
    return int(match.group(1)) if match else 0


def _tools_fit_the_server() -> str | None:
    """Why the tests that really dump cannot run here, or None when they can."""
    admin = os.environ.get("NOD_TEST_ADMIN_URL")
    if not admin:
        return None  # the fixtures fail loudly on their own
    try:
        tool = find_pg_tool("pg_dump")
        find_pg_tool("pg_restore")
    except BackupError:
        return "pg_dump and pg_restore are not installed (set NOD_PG_BIN to their folder)"
    try:
        with _connect(admin) as conn:
            server = conn.info.server_version // 10000
    except RuntimeError:
        return None  # the fixtures fail loudly on their own
    client = _major_version(tool)
    if client < server:
        return f"pg_dump {client} cannot dump a PostgreSQL {server} server"
    return None


_WHY_NOT = _tools_fit_the_server()
needs_pg_tools = pytest.mark.skipif(_WHY_NOT is not None, reason=_WHY_NOT or "")


# --- pure pieces ---------------------------------------------------------------------------------


def test_the_password_travels_in_the_environment_never_in_the_arguments() -> None:
    url = f"postgresql+psycopg://owner:{DUMMY_PASSWORD}@db.example.test:6543/appdb"

    args, env = connection_args(url)

    assert args == ["--host", "db.example.test", "--port", "6543", "--username", "owner"]
    assert env["PGPASSWORD"] == DUMMY_PASSWORD
    assert env["PGDATABASE"] == "appdb"
    assert DUMMY_PASSWORD not in " ".join(args)
    # Another database on the same server, with the same login.
    _, other = connection_args(url, database="scratch")
    assert other["PGDATABASE"] == "scratch"


def test_a_url_without_a_password_sets_none() -> None:
    _, env = connection_args("postgresql://owner@localhost/appdb")
    assert "PGPASSWORD" not in env


def test_a_bad_url_is_refused_without_echoing_it() -> None:
    with pytest.raises(BackupError) as caught:
        connection_args(f"not a url {DUMMY_PASSWORD}")
    assert DUMMY_PASSWORD not in str(caught.value)


def test_dump_names_carry_the_utc_time_and_sort_by_it() -> None:
    assert dump_name(NOW) == "outreach-20261120T031500Z.dump"
    later = dump_name(NOW.replace(day=21))
    assert sorted([later, dump_name(NOW)]) == [dump_name(NOW), later]


def test_prune_keeps_the_newest_dumps_and_touches_nothing_else(tmp_path: Path) -> None:
    names = [dump_name(NOW.replace(day=day)) for day in (1, 2, 3, 4)]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("keep me", encoding="utf-8")
    (tmp_path / "outreach-manual.dump").write_bytes(b"x")  # not one of ours: no time in its name
    (tmp_path / (names[0] + ".part")).write_bytes(b"x")

    removed = prune(tmp_path, keep=2)

    assert sorted(removed) == names[:2]
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == sorted([*names[2:], "notes.txt", "outreach-manual.dump", names[0] + ".part"])


def test_prune_refuses_to_keep_nothing(tmp_path: Path) -> None:
    with pytest.raises(BackupError):
        prune(tmp_path, keep=0)


def test_a_missing_tool_is_an_error_that_says_what_to_set(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOD_PG_BIN", str(tmp_path))
    with pytest.raises(BackupError) as caught:
        find_pg_tool("pg_dump")
    assert "NOD_PG_BIN" in str(caught.value)


def test_restore_refuses_a_file_that_is_not_there(tmp_path: Path) -> None:
    with pytest.raises(BackupError):
        restore("postgresql://owner@localhost/appdb", tmp_path / "none.dump", database="x")


def test_restore_needs_the_name_of_the_database(tmp_path: Path) -> None:
    dump = tmp_path / "a.dump"
    dump.write_bytes(b"x")
    with pytest.raises(BackupError) as caught:
        restore("postgresql://owner@localhost/appdb", dump, database="  ")
    assert "database" in str(caught.value)


def test_prune_never_removes_the_dump_it_is_told_to_protect(tmp_path: Path) -> None:
    """A clock that went back, or a dump copied in from elsewhere, can sort after the new one."""
    new = dump_name(NOW)
    later = [dump_name(NOW.replace(year=2027, day=day)) for day in (1, 2)]
    for name in (new, *later):
        (tmp_path / name).write_bytes(b"x")

    removed = prune(tmp_path, keep=1, protect=new)

    assert new not in removed
    assert (tmp_path / new).is_file()
    assert sorted(p.name for p in tmp_path.iterdir()) == [new, later[1]]


def test_prune_leaves_a_folder_that_happens_to_have_a_dump_name(tmp_path: Path) -> None:
    names = [dump_name(NOW.replace(day=day)) for day in (1, 2, 3)]
    (tmp_path / names[0]).mkdir()
    for name in names[1:]:
        (tmp_path / name).write_bytes(b"x")

    removed = prune(tmp_path, keep=1)

    assert removed == [names[1]]
    assert (tmp_path / names[0]).is_dir()


def test_the_ssl_mode_of_the_url_reaches_the_tools() -> None:
    _, env = connection_args("postgresql://owner@db.example.test/appdb?sslmode=require")
    assert env["PGSSLMODE"] == "require"
    _, plain = connection_args("postgresql://owner@db.example.test/appdb")
    assert "PGSSLMODE" not in plain


def test_what_a_failed_tool_said_never_carries_a_row_of_data() -> None:
    stderr = (
        "pg_restore: connecting to database for restore\n"
        'pg_restore: error: COPY failed for table "contacts": ERROR:  duplicate key value\n'
        "DETAIL:  Key (email)=(ana@brandco.example.com) already exists.\n"
        'CONTEXT:  COPY contacts, line 3: "7\tana@brandco.example.com"\n'
        "Command was: COPY outreach.contacts (id, email) FROM stdin;\n"
    )

    line = backup_module.failure_line(stderr, {"PGPASSWORD": DUMMY_PASSWORD})

    assert "COPY failed" in line
    assert "ana@brandco" not in line
    assert "Command was" not in line


def test_a_failed_tool_that_said_nothing_usable_gives_a_fixed_text() -> None:
    env = {"PGPASSWORD": DUMMY_PASSWORD}
    assert backup_module.failure_line("", env) == "no message"
    only_detail = "DETAIL:  Key (email)=(ana@brandco.example.com) already exists.\n"
    assert backup_module.failure_line(only_detail, env) == "no message"
    echoed = f"pg_dump: error: connection failed for password {DUMMY_PASSWORD}\n"
    assert DUMMY_PASSWORD not in backup_module.failure_line(echoed, env)


@pytest.mark.parametrize(
    "database",
    ["x host=other.example.test", "postgresql://u@h/db", "two words", "db;drop", "-d", "a/b"],
)
def test_restore_takes_a_plain_database_name_and_nothing_else(
    database: str, tmp_path: Path
) -> None:
    """pg_restore reads --dbname as a connection string: only a bare name may reach it."""
    dump = tmp_path / "a.dump"
    dump.write_bytes(b"x")
    with pytest.raises(BackupError) as caught:
        restore("postgresql://owner@localhost/appdb", dump, database=database)
    assert "name" in str(caught.value)


def test_a_restore_that_cannot_count_its_rows_says_it_did_restore(
    monkeypatch, tmp_path: Path
) -> None:
    dump = tmp_path / "a.dump"
    dump.write_bytes(b"x")
    monkeypatch.setattr(backup_module, "_schema_exists", lambda dsn: False)
    monkeypatch.setattr(backup_module, "_run", lambda *args, **kwargs: "")

    def cannot(url, database=None):
        raise BackupError("could not read the database (OperationalError)")

    monkeypatch.setattr(backup_module, "table_counts", cannot)

    with pytest.raises(BackupError) as caught:
        restore("postgresql://owner@localhost/appdb", dump, database="scratch")

    assert "restore finished" in str(caught.value)


# --- against throwaway databases -----------------------------------------------------------------


def _fill(url: str) -> None:
    """A few rows that only exist in this database."""
    with _connect(url) as conn:
        conn.execute(
            "INSERT INTO outreach.suppression (kind, value, reason, source) "
            "VALUES ('email', 'stop@backup.example.com', 'unsubscribed', 'test'), "
            "('email', 'gone@backup.example.com', 'hard_bounce', 'test')"
        )
        conn.execute("UPDATE outreach.gate_items SET done = true, note = 'kept' WHERE code = 'G2'")


@pytest.fixture
def source(admin_url: str) -> Iterator[str]:
    """A throwaway database with the outreach schema at head, with rows."""
    for names in made_names(admin_url):
        url = url_for(admin_url, names["database"], driver="postgresql+psycopg")
        upgrade(url, "head")
        _fill(url)
        yield url


@pytest.fixture
def blank(admin_url: str) -> Iterator[str]:
    """A throwaway database with nothing in it: a restore target."""
    for names in made_names(admin_url):
        yield names["database"]


@needs_pg_tools
def test_backup_writes_one_readable_dump_named_by_time(source: str, tmp_path: Path) -> None:
    out = tmp_path / "backups"

    path = backup(source, out, NOW, keep=14)

    assert path == out / "outreach-20261120T031500Z.dump"
    assert path.stat().st_size > 1000
    assert [p.name for p in out.iterdir()] == [path.name]  # no half-written file is left
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@needs_pg_tools
def test_backup_prunes_older_dumps(source: str, tmp_path: Path) -> None:
    for day in (1, 2, 3):
        (tmp_path / dump_name(NOW.replace(day=day))).write_bytes(b"old")

    path = backup(source, tmp_path, NOW, keep=2)

    assert sorted(p.name for p in tmp_path.iterdir()) == [dump_name(NOW.replace(day=3)), path.name]


@needs_pg_tools
def test_a_backup_never_prunes_the_dump_it_has_just_written(source: str, tmp_path: Path) -> None:
    later = dump_name(NOW.replace(year=2027))
    (tmp_path / later).write_bytes(b"from a clock that was ahead")

    path = backup(source, tmp_path, NOW, keep=1)

    assert path.is_file() and path.stat().st_size > 1000
    # The later-named file is the one `keep` keeps; the new dump stays because it is protected.
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([path.name, later])


@needs_pg_tools
def test_a_restore_brings_back_every_table_with_its_rows(
    source: str, blank: str, tmp_path: Path
) -> None:
    path = backup(source, tmp_path, NOW, keep=14)
    before = table_counts(source)

    counts = restore(source, path, database=blank)

    assert counts == before
    assert counts["suppression"] == 2 and counts["gate_items"] == 6
    assert counts["alembic_version"] == 1
    with _connect(source, blank) as conn:
        kept = conn.execute(
            "SELECT done, note FROM outreach.gate_items WHERE code = 'G2'"
        ).fetchone()
        emails = conn.execute("SELECT value FROM outreach.suppression ORDER BY value").fetchall()
    assert tuple(kept) == (True, "kept")
    assert [row[0] for row in emails] == ["gone@backup.example.com", "stop@backup.example.com"]


@needs_pg_tools
def test_a_restore_never_writes_over_an_existing_outreach_schema(
    source: str, tmp_path: Path
) -> None:
    path = backup(source, tmp_path, NOW, keep=14)
    before = table_counts(source)

    with pytest.raises(BackupError) as caught:
        restore(source, path, database=make_url(source).database)

    assert "already has" in str(caught.value)
    assert table_counts(source) == before


@needs_pg_tools
def test_a_blank_database_restores_the_whole_schema(
    source: str, blank: str, tmp_path: Path
) -> None:
    path = backup(source, tmp_path, NOW, keep=14)

    restore(source, path, database=blank)

    with _connect(source, blank) as conn:
        exists = conn.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = 'outreach'"
        ).fetchone()
    assert exists is not None


@needs_pg_tools
def test_a_database_without_the_schema_cannot_be_backed_up(
    source: str, blank: str, tmp_path: Path
) -> None:
    url = make_url(source).set(database=blank).render_as_string(hide_password=False)

    with pytest.raises(BackupError):
        backup(url, tmp_path, NOW, keep=14)

    assert list(tmp_path.iterdir()) == []


@needs_pg_tools
def test_a_failure_never_shows_the_password(source: str, tmp_path: Path, caplog) -> None:
    wrong = make_url(source).set(username="nobody_here", password=DUMMY_PASSWORD)

    with caplog.at_level(logging.DEBUG), pytest.raises(BackupError) as caught:
        backup(wrong.render_as_string(hide_password=False), tmp_path, NOW, keep=14)

    assert DUMMY_PASSWORD not in str(caught.value)
    assert DUMMY_PASSWORD not in caplog.text
    assert list(tmp_path.iterdir()) == []


# --- the commands --------------------------------------------------------------------------------


@pytest.fixture
def cli_source(monkeypatch, source: str, tmp_path: Path) -> Iterator[str]:
    """The CLI's settings point at the throwaway source database."""
    monkeypatch.setenv("NOD_DATABASE_URL", source)
    monkeypatch.setenv("NOD_MIGRATIONS_DATABASE_URL", source)
    monkeypatch.setenv("NOD_LOG_DIR", str(tmp_path / "logs"))
    get_settings.cache_clear()
    yield source
    get_settings.cache_clear()


@needs_pg_tools
def test_the_backup_and_restore_commands_say_what_they_did_and_no_secret(
    cli_source: str, blank: str, tmp_path: Path, capsys
) -> None:
    out = tmp_path / "backups"

    assert main(["backup", "--out", str(out), "--keep", "3"]) == 0

    [dump] = list(out.iterdir())
    said = capsys.readouterr()
    assert dump.name in said.out
    password = make_url(cli_source).password or ""

    assert main(["restore", str(dump), "--database", blank]) == 0

    said_restore = capsys.readouterr()
    assert "suppression: 2" in said_restore.out
    assert blank in said_restore.out
    for text in (said.out, said.err, said_restore.out, said_restore.err):
        assert not password or password not in text
        assert "postgresql" not in text  # no URL either


@needs_pg_tools
def test_the_restore_command_reports_a_refusal_as_an_error(
    cli_source: str, tmp_path: Path, capsys
) -> None:
    out = tmp_path / "backups"
    main(["backup", "--out", str(out)])
    [dump] = list(out.iterdir())
    capsys.readouterr()

    code = main(["restore", str(dump), "--database", make_url(cli_source).database])

    assert code == 1
    assert "already has" in capsys.readouterr().err


def test_the_restore_command_needs_a_database_name(capsys) -> None:
    with pytest.raises(SystemExit):
        main(["restore", "some.dump"])
    assert "--database" in capsys.readouterr().err
