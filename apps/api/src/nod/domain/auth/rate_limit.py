"""In-memory sliding-window limit on sign-in attempts (single admin, single API process)."""

from collections import deque
from datetime import datetime, timedelta
from threading import Lock

from nod import clock


class LoginRateLimiter:
    def __init__(self, max_attempts: int, window: timedelta = timedelta(minutes=1)) -> None:
        self._max = max_attempts
        self._window = window
        self._attempts: deque[datetime] = deque()
        self._lock = Lock()

    def allow(self) -> bool:
        """Record an attempt; False when the limit for the window is already used up."""
        now = clock.now()
        with self._lock:
            while self._attempts and now - self._attempts[0] >= self._window:
                self._attempts.popleft()
            if len(self._attempts) >= self._max:
                return False
            self._attempts.append(now)
            return True
