"""`backup` and `restore`: the `outreach` schema to a file and back (db/backup.py).

Both use the database owner's login, like `migrate`, so on a server install they run as root.
Neither prints a URL or a password.
"""

import argparse
from pathlib import Path

from nod import clock
from nod.cli.db_commands import _owner_url
from nod.cli.errors import CliError
from nod.config import REPO_ROOT
from nod.db.backup import BackupError, backup, restore

DEFAULT_OUT = REPO_ROOT / "var" / "backups"
DEFAULT_KEEP = 14


def register(sub: argparse._SubParsersAction) -> None:
    make = sub.add_parser(
        "backup", help="Dump the outreach schema to var/backups and prune older dumps"
    )
    make.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Folder for the dumps")
    make.add_argument(
        "--keep", type=int, default=DEFAULT_KEEP, help="How many dumps to keep (default 14)"
    )
    make.set_defaults(handler=run_backup)

    back = sub.add_parser(
        "restore",
        help=(
            "Restore a dump into a database that has no outreach schema; it never writes over one"
        ),
    )
    back.add_argument("dump", type=Path, help="A file written by `backup`")
    back.add_argument(
        "--database",
        required=True,
        help="The database to restore into, on the same server and with the same owner login",
    )
    back.set_defaults(handler=run_restore)


def run_backup(args: argparse.Namespace) -> int:
    try:
        path = backup(_owner_url(), args.out, clock.now(), keep=args.keep)
    except BackupError as exc:
        raise CliError(str(exc)) from None
    print(f"Backup written: {path.name} ({path.stat().st_size} bytes) in {path.parent}")
    return 0


def run_restore(args: argparse.Namespace) -> int:
    try:
        counts = restore(_owner_url(), args.dump, database=args.database)
    except BackupError as exc:
        raise CliError(str(exc)) from None
    print(f"Restored into database {args.database}. Rows per table:")
    for name, rows in counts.items():
        print(f"  {name}: {rows}")
    return 0
