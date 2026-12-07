"""Backup and restore of the `outreach` schema with PostgreSQL's own tools.

nod owns one schema, `outreach`, in the database it is installed in. A backup is one
`pg_dump` of that schema in the custom format, written to a folder under a name that carries the
UTC time. A restore reads such a file into a database that has NO `outreach` schema: it never
writes over one. That is the whole safety rule, and it has no override: to restore over a damaged
schema, a person moves it out of the way first (docs/linux-server.md).

Secrets: the password goes to the tools in the PGPASSWORD environment variable of the child
process, never in its arguments, and no error or log line carries the URL. What the tools print on
failure is kept to its own first `error:` line, with the password masked if it ever appeared: the
DETAIL and CONTEXT lines under it can quote a row of data, so they are never repeated.
"""

import logging
import os
import re
import shutil
import subprocess  # noqa: S404  (runs pg_dump and pg_restore with arguments built here)
import sys
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg import sql
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from nod.constants import OUTREACH_SCHEMA

log = logging.getLogger("nod.backup")

DUMP_PREFIX = "outreach-"
DUMP_SUFFIX = ".dump"
# outreach-20261120T031500Z.dump: only files with this exact shape are ever pruned.
DUMP_NAME = re.compile(r"outreach-\d{8}T\d{6}Z\.dump")
PG_BIN_ENV = "NOD_PG_BIN"
TOOL_TIMEOUT_SECONDS = 1800
# A table-of-contents line of `pg_restore --list`, like "230; 1259 16600 TABLE outreach contacts".
TOC_ENTRY = re.compile(r"^\d+; \d+ \d+ (?P<rest>.+)$")
# What a tool says about its own failure. Lines that quote data (DETAIL, CONTEXT, "Command was")
# do not start like this.
TOOL_ERROR = re.compile(r"^pg_(?:dump|restore): (?:error|fatal): ")
# A database is named, never described: pg_restore reads --dbname as a whole connection string.
DATABASE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,62}")
# URL options the tools must honour too, as the libpq variable each one has.
URL_OPTIONS = {"sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT"}


class BackupError(RuntimeError):
    """A backup or a restore that did not happen. The message never holds a URL or a password."""


def dump_name(now: datetime) -> str:
    return f"{DUMP_PREFIX}{now.astimezone(UTC):%Y%m%dT%H%M%SZ}{DUMP_SUFFIX}"


def _parse(url: str) -> URL:
    try:
        return make_url(url)
    except ArgumentError:
        raise BackupError("the database URL is not valid") from None


def connection_args(url: str, database: str | None = None) -> tuple[list[str], dict[str, str]]:
    """The connection as tool arguments and environment; the password only in the environment."""
    parsed = _parse(url)
    args: list[str] = []
    if parsed.host:
        args += ["--host", parsed.host]
    if parsed.port:
        args += ["--port", str(parsed.port)]
    if parsed.username:
        args += ["--username", parsed.username]
    env = {"PGDATABASE": database or parsed.database or ""}
    if parsed.password:
        env["PGPASSWORD"] = str(parsed.password)
    for option, variable in URL_OPTIONS.items():
        value = parsed.query.get(option)
        if isinstance(value, str) and value:
            env[variable] = value
    return args, env


def _dsn(url: str, database: str | None = None) -> str:
    parsed = _parse(url).set(drivername="postgresql")
    if database is not None:
        parsed = parsed.set(database=database)
    return parsed.render_as_string(hide_password=False)


def _windows_installs() -> list[Path]:
    root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL"
    if not root.is_dir():
        return []
    versions = [p for p in root.iterdir() if p.name.isdigit() and (p / "bin").is_dir()]
    return [p / "bin" for p in sorted(versions, key=lambda p: int(p.name), reverse=True)]


def find_pg_tool(name: str) -> str:
    """The path of `pg_dump` or `pg_restore`: NOD_PG_BIN if set, else PATH, else a known install."""
    exe = f"{name}.exe" if sys.platform == "win32" else name
    configured = os.environ.get(PG_BIN_ENV)
    if configured:
        candidate = Path(configured) / exe
        if candidate.is_file():
            return str(candidate)
        raise BackupError(f"{name} is not in the folder {PG_BIN_ENV} names")
    found = shutil.which(name)
    if found:
        return found
    if sys.platform == "win32":
        for folder in _windows_installs():
            if (folder / exe).is_file():
                return str(folder / exe)
    raise BackupError(
        f"{name} is not installed or not on PATH: install the PostgreSQL client tools, or set "
        f"{PG_BIN_ENV} to the folder that holds them"
    )


def failure_line(stderr: str, env: dict[str, str]) -> str:
    """The tool's own first error line, or a fixed text; never a line that can quote a row."""
    line = next(
        (text.strip() for text in stderr.splitlines() if TOOL_ERROR.match(text.strip())),
        "no message",
    )
    password = env.get("PGPASSWORD")
    if password:
        line = line.replace(password, "***")
    return line[:300]


def _run(tool: str, args: list[str], env: dict[str, str], what: str) -> str:
    """Run a PostgreSQL tool; its stdout on success, a BackupError naming `what` otherwise."""
    try:
        done = subprocess.run(  # noqa: S603
            [find_pg_tool(tool), *args],
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            check=False,
            timeout=TOOL_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise BackupError(f"{what}: {tool} did not finish in time") from None
    except OSError as exc:
        raise BackupError(f"{what}: {tool} could not be started ({type(exc).__name__})") from None
    if done.returncode != 0:
        raise BackupError(f"{what}: {tool} failed: {failure_line(done.stderr, env)}")
    return done.stdout


def prune(out_dir: Path, *, keep: int, protect: str | None = None) -> list[str]:
    """Delete all but the `keep` newest dumps of ours; the names removed, oldest first.

    `protect` is a dump that is never removed, whatever its name sorts as: the one just written
    (a clock that went back, or a dump copied in with a later name, would make it the oldest).
    Only regular files with a dump's exact name are ever touched.
    """
    if keep < 1:
        raise BackupError("keep must be at least 1: a backup run never leaves no backup")
    ours = sorted(p.name for p in out_dir.iterdir() if DUMP_NAME.fullmatch(p.name) and p.is_file())
    removed = [name for name in ours[:-keep] if name != protect]
    for name in removed:
        (out_dir / name).unlink()
    return removed


def backup(url: str, out_dir: Path, now: datetime, *, keep: int) -> Path:
    """Dump the `outreach` schema to `out_dir` and prune older dumps; the path written.

    The dump is written under a temporary name and renamed once `pg_restore --list` has read it
    back, so a file with a dump's name is always a whole, readable dump.
    """
    if keep < 1:
        raise BackupError("keep must be at least 1: a backup run never leaves no backup")
    args, env = connection_args(url)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / dump_name(now)
    partial = target.with_name(target.name + ".part")
    try:
        # Created empty with the owner's rights only, before any data is written to it.
        partial.touch(mode=0o600, exist_ok=True)
        _run(
            "pg_dump",
            [*args, f"--schema={OUTREACH_SCHEMA}", "--format=custom", f"--file={partial}"],
            env,
            "backup",
        )
        listing = _run("pg_restore", ["--list", str(partial)], {}, "backup check")
        if not any(TOC_ENTRY.match(line) for line in listing.splitlines()):
            raise BackupError("backup check: the dump holds nothing")
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    removed = prune(out_dir, keep=keep, protect=target.name)
    log.info("backup written file=%s pruned=%d", target.name, len(removed))
    return target


def _schema_exists(dsn: str) -> bool:
    # pg_namespace, not information_schema: that view hides a schema this login has no rights on.
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s", (OUTREACH_SCHEMA,)
        ).fetchone()
    return row is not None


def _connect_error(exc: psycopg.Error) -> BackupError:
    # psycopg echoes the connection string in some messages: only the class and the SQLSTATE.
    state = f", SQLSTATE {exc.sqlstate}" if exc.sqlstate else ""
    return BackupError(f"could not read the database ({type(exc).__name__}{state})")


def table_counts(url: str, database: str | None = None) -> dict[str, int]:
    """Rows per table of the `outreach` schema, by table name."""
    try:
        with psycopg.connect(_dsn(url, database)) as conn:
            tables = conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name",
                (OUTREACH_SCHEMA,),
            ).fetchall()
            counts = {}
            for (name,) in tables:
                query = sql.SQL("SELECT count(*) FROM {}.{}").format(
                    sql.Identifier(OUTREACH_SCHEMA), sql.Identifier(name)
                )
                counts[name] = conn.execute(query).fetchone()[0]
    except psycopg.Error as exc:
        raise _connect_error(exc) from None
    return counts


def restore(url: str, dump: Path, *, database: str) -> dict[str, int]:
    """Restore `dump` into `database` (same server and login as `url`); rows per table restored.

    Refused when that database already has an `outreach` schema. The restore is one transaction:
    it brings back everything or leaves the database as it was.
    """
    database = database.strip()
    if not database:
        raise BackupError("restore needs the name of the database to restore into")
    if not DATABASE_NAME.fullmatch(database):
        raise BackupError(
            "restore takes the plain name of a database (letters, digits, _ and -): not a "
            "connection string"
        )
    if not dump.is_file():
        raise BackupError("the dump file does not exist")
    try:
        if _schema_exists(_dsn(url, database)):
            raise BackupError(
                f"database {database} already has an {OUTREACH_SCHEMA} schema: a restore never "
                "writes over one (docs/linux-server.md)"
            )
    except psycopg.Error as exc:
        raise _connect_error(exc) from None
    args, env = connection_args(url, database)
    _run(
        "pg_restore",
        [*args, f"--dbname={database}", "--single-transaction", "--exit-on-error", str(dump)],
        env,
        "restore",
    )
    try:
        counts = table_counts(url, database)
    except BackupError:
        # The data is in and committed: saying "failed" would send someone to restore again.
        raise BackupError(
            f"the restore finished, but the rows of database {database} could not be counted: "
            "check it by hand before using it"
        ) from None
    log.info("restore done database=%s tables=%d", database, len(counts))
    return counts
