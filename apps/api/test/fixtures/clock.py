from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

DEFAULT_NOW = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)


@dataclass
class FrozenClock:
    current: datetime

    def set(self, value: datetime) -> None:
        self.current = value

    def advance(self, delta: timedelta) -> None:
        self.current += delta

    def now(self) -> datetime:
        return self.current


@pytest.fixture
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> FrozenClock:
    frozen = FrozenClock(DEFAULT_NOW)
    monkeypatch.setattr("nod.clock.now", frozen.now)
    return frozen
