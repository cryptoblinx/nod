import argparse
import getpass
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TextIO
from urllib.parse import quote

from dotenv import dotenv_values

from nod.cli.errors import CliError
from nod.config import ENV_FILE, ENV_PREFIX, MIGRATIONS_ENV_FILE, get_migration_settings
from nod.db import bootstrap, migrate

MIGRATIONS_FILE_MISSING = "etc/migrations.env is missing; the database owner login lives there"


def register(sub: argparse._SubParsersAction) -> None:
    boot = sub.add_parser(
        "bootstrap-db",
        help=(
            "Create the outreach schema and its two roles inside an existing database; "
            "write etc/nod.env (app login) and etc/migrations.env (owner login)"
        ),
    )
    boot.add_argument(
        "--admin-url-env",
        help="Env var holding a superuser URL (default: prompt for the postgres password)",
    )
    boot.add_argument("--env-out", type=Path, default=ENV_FILE)
    boot.add_argument("--migrations-env-out", type=Path, default=MIGRATIONS_ENV_FILE)
    boot.add_argument("--database", default="nod", help="An existing database")
    boot.add_argument("--owner-role", default="outreach_owner")
    boot.add_argument("--app-role", default="outreach_app")
    boot.add_argument(
        "--reader-role", default=None, help="Optional existing role that may read the schema"
    )
    boot.add_argument("--host", default="127.0.0.1")
    boot.add_argument("--port", type=int, default=5432)
    boot.set_defaults(handler=bootstrap_db)

    mig = sub.add_parser("migrate", help="Apply database migrations")
    mig.set_defaults(handler=run_migrations)


def _admin_url(args: argparse.Namespace) -> str:
    if args.admin_url_env:
        url = os.environ.get(args.admin_url_env, "")
        if not url:
            raise CliError(f"environment variable {args.admin_url_env} is empty")
        return url
    password = getpass.getpass('Password of the PostgreSQL "postgres" superuser: ')
    return f"postgresql://postgres:{quote(password, safe='')}@{args.host}:{args.port}/postgres"


def _open_new(path: Path) -> TextIO:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CliError(f"cannot create {path.parent}: {exc.strerror}") from exc
    try:
        return path.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise CliError(f"{path} already exists; refusing to overwrite credentials") from exc
    except OSError as exc:
        raise CliError(f"cannot create {path}: {exc.strerror}") from exc


@contextmanager
def _new_output_file(path: Path) -> Iterator[TextIO]:
    """Create `path` exclusively and delete it again unless the block finishes normally.

    Creating it before any server work means an existing or uncreatable file stops the command
    while nothing exists yet, and mode "x" makes the refuse-to-overwrite check atomic.
    """
    handle = _open_new(path)
    finished = False
    try:
        yield handle
        finished = True
    finally:
        handle.close()
        if not finished:
            path.unlink(missing_ok=True)


def bootstrap_db(args: argparse.Namespace) -> int:
    # Both files are created before any server work. If anything fails after that, the stack
    # removes both. A file that already exists makes _open_new refuse before its cleanup is armed,
    # so a pre-existing file is never touched, and the other one is removed again.
    with ExitStack() as stack:
        env_out = stack.enter_context(_new_output_file(args.env_out))
        migrations_out = stack.enter_context(_new_output_file(args.migrations_env_out))
        try:
            result = bootstrap.bootstrap_schema(
                _admin_url(args),
                database=args.database,
                owner_role=args.owner_role,
                app_role=args.app_role,
                reader_role=args.reader_role,
            )
        except bootstrap.BootstrapError as exc:
            raise CliError(str(exc)) from exc
        env_out.write(bootstrap.render_env_file(result, host=args.host, port=args.port))
        migrations_out.write(
            bootstrap.render_migrations_env_file(result, host=args.host, port=args.port)
        )
    print(
        f"Schema 'outreach' and its roles created in database '{result.database}'; "
        f"app login written to {args.env_out}, "
        f"owner login written to {args.migrations_env_out}"
    )
    return 0


def _holds_the_app_login(path: Path) -> bool:
    return path.is_file() and bool(dotenv_values(path).get(f"{ENV_PREFIX}DATABASE_URL"))


def _owner_url() -> str:
    """The database owner's URL, from the migration settings (only owner-level commands use it)."""
    settings = get_migration_settings()
    # After the credential split, the app env file holds only the app login. Without the owner
    # file the fallback to the app URL would act as the app role and fail with a bare
    # permission error. A settings file with no database login in it (a copy of the template,
    # with the login in the environment) is not that layout.
    if (
        settings.migrations_database_url is None
        and _holds_the_app_login(ENV_FILE)
        and not MIGRATIONS_ENV_FILE.exists()
    ):
        raise CliError(MIGRATIONS_FILE_MISSING)
    return settings.effective_migrations_url


def run_migrations(_args: argparse.Namespace) -> int:
    migrate.upgrade(_owner_url())
    print("Migrations applied.")
    return 0
