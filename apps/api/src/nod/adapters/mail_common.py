"""What the mail providers (Graph, Gmail) have in common: the request loop, the error type, the
read rules and the constants of the look-back windows.

Nothing here logs more than an exception type and an HTTP status.
"""

import hashlib
import logging
import math
import re
import threading
from collections.abc import Callable, Hashable
from datetime import datetime, timedelta
from typing import Any

import httpx

from nod import clock
from nod.adapters.mail_reader import CursorStore
from nod.adapters.oauth import OAuthError

log = logging.getLogger("nod.mail")

SOFT_STATUSES = frozenset({408, 429})
# A read whose only new items all fail is taken for a fault of the read (nothing moves) until the
# very same items have failed this many reads in a row; then they are passed over.
UNREADABLE_READS = 3
NO_TOKEN_STATUS = 401  # what a send that could not get a token is recorded as

# A mail the provider rewrote is looked for among what was sent around the attempt. The attempt is
# known by when the row last changed, which a sweep of stuck sends moves up to 10 minutes later
# than the send itself, hence the longer look back.
FALLBACK_BEFORE = timedelta(minutes=30)
FALLBACK_AFTER = timedelta(minutes=10)
SENT_PAGE_SIZE = 50  # sent items per run; also the cap on header lookups
FIRST_SYNC_LOOKBACK = timedelta(days=2)  # with no cursor yet, start this far back, not at the dawn
RESYNC_MAX_LOOKBACK = timedelta(days=7)  # the most a reader reads back after losing its place
PROVIDER_ID_MAX = 255  # Message.provider_id
RETRY_AFTER = re.compile(r"\d{1,6}")

# Statuses that say the provider is refusing or busy, or the mailbox is closed to us (403: an access
# policy, a revoked scope, a rate limit), not that one item is bad: they stop the whole read.
READ_ABORT_STATUSES = frozenset({401, 403, 408, 429, 502, 503, 504})


class MailApiError(RuntimeError):
    """A provider answered something that is not a success. The message is constant; `status` is
    the HTTP status (0 when the reply was not what was asked for)."""

    message = "the mail provider request failed"

    def __init__(self, status: int) -> None:
        super().__init__(self.message)
        self.status = status


def describe(exc: BaseException) -> str:
    """The exception type and, when there is one, the HTTP status: nothing else is ever logged."""
    status = getattr(exc, "status", None)
    return f"type={type(exc).__name__}" + ("" if status is None else f" status={status}")


def item_hash(item_id: str) -> str:
    """What stands for a provider's item id in a log line: the id itself is not logged."""
    return hashlib.sha256(item_id.encode("utf-8")).hexdigest()[:16]


def is_item_failure(exc: Exception) -> bool:
    """Whether the failure belongs to one item (unreadable, a 404, a 500) and not to the read."""
    if isinstance(exc, OAuthError | httpx.HTTPError):
        return False
    return not (isinstance(exc, MailApiError) and exc.status in READ_ABORT_STATUSES)


def subject_key(value: object) -> str:
    """A subject as compared: spaces collapsed, case folded, leading `Re:` dropped."""
    text = " ".join(str(value or "").split()).casefold()
    while text.startswith("re:"):
        text = text[3:].lstrip()
    return text


class MailApiClient:
    """One request at a time with the provider's bearer token; a 401 is tried once more."""

    error: type[MailApiError] = MailApiError

    def __init__(
        self,
        http: httpx.Client,
        token: Callable[[], str],
        invalidate: Callable[[], None] | None = None,
    ) -> None:
        self._http = http
        self._token = token
        self._invalidate = invalidate  # drops the cached token when the provider answers 401

    def _headers(self, **extra: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token()}", **extra}

    def _request(
        self, method: str, url: str, content: bytes | None = None, **headers: str
    ) -> httpx.Response:
        """One request; a 401 drops the cached token and is tried once more with a fresh one."""
        response = self._http.request(
            method, url, content=content, headers=self._headers(**headers)
        )
        if response.status_code == httpx.codes.UNAUTHORIZED and self._invalidate is not None:
            self._invalidate()
            response = self._http.request(
                method, url, content=content, headers=self._headers(**headers)
            )
        return response

    def _get(self, url: str, **headers: str) -> httpx.Response:
        response = self._request("GET", url, **headers)
        if response.status_code != httpx.codes.OK:
            raise self.error(response.status_code)
        return response

    def _get_json(self, url: str, **headers: str) -> dict[str, Any]:
        response = self._get(url, Accept="application/json", **headers)
        try:
            data = response.json()
        except ValueError:
            raise self.error(0) from None
        if not isinstance(data, dict):
            raise self.error(0)
        return data


def resync_days(written_at: datetime | None) -> int:
    """How many whole days back a reader that lost its place reads again.

    The time since the cursor was last written, rounded up, never less than the first-sync
    lookback and never more than a week; a cursor whose age is unknown is read back a week.
    """
    floor, ceiling = FIRST_SYNC_LOOKBACK.days, RESYNC_MAX_LOOKBACK.days
    if written_at is None:
        return ceiling
    age = (clock.now() - written_at) / timedelta(days=1)
    return min(max(math.ceil(age), floor), ceiling)


class BatchAck:
    """The ack of a mail reader whose cursor is also its ack.

    `fetch_new` holds the new cursor and the ack tokens of the batch (`_hold`); `ack` / `reject`
    (both mean "dealt with"; the audit row of a rejected mail is the trail) tick one token off. The
    cursor is stored when the last one is ticked, or at once when the batch is empty. A mail the
    worker leaves unconfirmed (a database failure) keeps the old cursor, so the whole batch is read
    again; the tokens ticked off meanwhile (`_done`) are left out of that second read. A cursor
    equal to the one the batch was read from is not written again.
    """

    def __init__(self, cursor_store: CursorStore) -> None:
        self._store = cursor_store
        self._read_from: str | None = None  # what the store held when the batch was read
        self._next_cursor: str | None = None
        self._waiting: set[str] = set()
        self._done: set[str] = set()  # acked or rejected since the cursor was last written
        # The hashes of the items that alone made the last read fail, and how many reads in a row.
        self._unreadable: tuple[frozenset[str], int] = (frozenset(), 0)

    def _hold(self, cursor: str, tokens: set[str]) -> None:
        self._unreadable = (frozenset(), 0)  # a read went through: the count starts again
        self._next_cursor = cursor
        self._waiting = tokens
        self._commit_if_done()

    def _pass_over_unreadable(self, provider: str, hashes: frozenset[str]) -> bool:
        """Whether a read whose new items ALL failed passes over them now.

        Such a read is first taken for a fault of the read, not of the items, and changes nothing.
        When the very same items have failed `UNREADABLE_READS` reads in a row, they are passed
        over for good, with their hashes logged at error level, so the inbox never stalls on them.
        """
        last, count = self._unreadable
        count = count + 1 if hashes == last else 1
        self._unreadable = (hashes, count)
        if count < UNREADABLE_READS:
            return False
        log.error(
            "%s inbox items passed over after %d failed reads hashes=%s",
            provider,
            count,
            ",".join(sorted(hashes)),
        )
        return True

    def ack(self, token: str) -> None:
        if self._next_cursor is not None:
            self._done.add(token)
        self._waiting.discard(token)
        self._commit_if_done()

    def reject(self, token: str) -> None:
        self.ack(token)  # moving past it is all there is to do; the audit row is the trail

    def _commit_if_done(self) -> None:
        if self._waiting or self._next_cursor is None:
            return
        if self._next_cursor != self._read_from:  # an idle mailbox does not rewrite its cursor
            self._store.set(self._next_cursor)
        self._next_cursor = None
        self._done.clear()


_credentials_lock = threading.Lock()
_credentials: dict[Hashable, tuple[httpx.Client, Any]] = {}


def shared_credentials[T](key: Hashable, http: httpx.Client, build: Callable[[], T]) -> T:
    """One token source per `key` (the provider and what identifies the app) and http client, so
    every sender and reader of a mailbox shares its token."""
    with _credentials_lock:
        cached = _credentials.get(key)
        if cached is None or cached[0] is not http:
            cached = _credentials[key] = (http, build())
        return cached[1]
