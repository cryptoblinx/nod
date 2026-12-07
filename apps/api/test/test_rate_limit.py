from datetime import timedelta

from nod.domain.auth.rate_limit import LoginRateLimiter


def test_five_per_minute_then_blocked(frozen_clock) -> None:
    limiter = LoginRateLimiter(5)
    assert [limiter.allow() for _ in range(5)] == [True] * 5
    assert limiter.allow() is False


def test_window_boundary(frozen_clock) -> None:
    limiter = LoginRateLimiter(5)
    for _ in range(5):
        limiter.allow()
    frozen_clock.advance(timedelta(seconds=59))
    assert limiter.allow() is False
    frozen_clock.advance(timedelta(seconds=1))
    assert limiter.allow() is True
