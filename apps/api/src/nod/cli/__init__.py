"""Entry point: `nod <command>` or `python -m nod.cli <command>`."""

import argparse
import sys
from collections.abc import Sequence

from nod.cli import (
    admin_commands,
    backup_commands,
    db_commands,
    demo_commands,
    run_commands,
)
from nod.cli.errors import CliError

COMMAND_MODULES = (db_commands, admin_commands, run_commands, backup_commands, demo_commands)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nod")
    sub = parser.add_subparsers(dest="command", required=True)
    for module in COMMAND_MODULES:
        module.register(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
