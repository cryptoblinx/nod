import argparse
import getpass
import os

from sqlalchemy.exc import IntegrityError

from nod.cli.common import db_session
from nod.cli.errors import CliError
from nod.domain.auth import users

ADMIN_MISSING_EXIT = 3
CONFLICT_MESSAGE = "Could not create the admin account: it conflicts with an existing account."


def register(sub: argparse._SubParsersAction) -> None:
    create = sub.add_parser("create-admin", help="Create the admin account (--reset: new password)")
    create.add_argument("--username", default="admin")
    create.add_argument("--password-env", help="Read the password from this env var (CI only)")
    create.add_argument("--reset", action="store_true")
    create.set_defaults(handler=create_admin)

    exists = sub.add_parser("admin-exists", help="Exit 0 if the admin exists, 3 if not")
    exists.set_defaults(handler=admin_exists)


def _read_password(args: argparse.Namespace) -> str:
    if args.password_env:
        value = os.environ.get(args.password_env, "")
        if not value:
            raise CliError(f"environment variable {args.password_env} is empty")
        return value
    first = getpass.getpass("New admin password (at least 12 characters): ")
    if first != getpass.getpass("Repeat the password: "):
        raise CliError("passwords do not match")
    return first


def create_admin(args: argparse.Namespace) -> int:
    password = _read_password(args)
    with db_session() as db:
        try:
            if args.reset:
                users.reset_admin_password(db, args.username, password)
            else:
                users.create_admin(db, args.username, password)
            db.commit()
        except (users.AdminExistsError, ValueError) as exc:
            raise CliError(str(exc)) from exc
        except IntegrityError:
            # from None: the driver's message echoes the SQL parameters, including the hash.
            raise CliError(CONFLICT_MESSAGE) from None
    print(f"Admin '{args.username}' {'updated' if args.reset else 'created'}.")
    return 0


def admin_exists(_args: argparse.Namespace) -> int:
    with db_session() as db:
        return 0 if users.admin_exists(db) else ADMIN_MISSING_EXIT
