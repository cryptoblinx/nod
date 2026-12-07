"""The only source of "now". Tests replace clock.now to force time."""

from datetime import UTC, datetime


def now() -> datetime:
    return datetime.now(UTC)
