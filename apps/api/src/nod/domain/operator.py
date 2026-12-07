"""What the operator set for the whole process: the day's time zone, who may be written to and
the cold-email guide.

Domain code deep in the stack (the caps' day, the recipient check) reads these without a
`Settings` in hand. `configure` is called wherever settings are loaded (`get_settings`, the app
factory, the worker's job list); until then the values are the settings' own defaults, so a
process that never calls it behaves like one with nothing set. Tests use `override`.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

RecipientPolicy = Literal["any", "block_eu", "us_only"]
ANY: RecipientPolicy = "any"
BLOCK_EU: RecipientPolicy = "block_eu"
US_ONLY: RecipientPolicy = "us_only"
DEFAULT_TIMEZONE = "UTC"
DEFAULT_COUNTRY = "US"


@dataclass(frozen=True)
class Operator:
    timezone: str = DEFAULT_TIMEZONE
    recipient_policy: RecipientPolicy = ANY
    default_country: str = DEFAULT_COUNTRY
    cold_guide: Path | None = None


class _HasOperatorSettings(Protocol):
    timezone: str
    recipient_policy: RecipientPolicy
    default_country: str
    cold_guide: Path | None


_current = Operator()


def configure(settings: _HasOperatorSettings) -> None:
    global _current
    _current = Operator(
        timezone=settings.timezone,
        recipient_policy=settings.recipient_policy,
        default_country=settings.default_country,
        cold_guide=settings.cold_guide,
    )


def reset() -> None:
    global _current
    _current = Operator()


@contextmanager
def override(**values: Any) -> Iterator[None]:
    """Run a block under other values (tests), then put the previous ones back."""
    global _current
    previous = _current
    _current = replace(previous, **values)
    try:
        yield
    finally:
        _current = previous


def timezone_name() -> str:
    return _current.timezone


def day_zone() -> ZoneInfo:
    """The zone whose calendar day the caps and the review use."""
    return ZoneInfo(_current.timezone)


def recipient_policy() -> RecipientPolicy:
    return _current.recipient_policy


def default_country() -> str:
    return _current.default_country


def cold_guide() -> Path | None:
    """The operator's own cold-email guide, or None for the default one."""
    return _current.cold_guide
