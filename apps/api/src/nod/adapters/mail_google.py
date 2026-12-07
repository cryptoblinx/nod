"""The Google Workspace mailbox over the Gmail API with a service account (no SDK).

The service account acts as the mailbox (domain-wide delegation), so the API user is always `me`.
Sending posts the MIME nod built, base64url, as the `raw` field of `messages/send`: that keeps
OUR Message-ID, List-Unsubscribe and List-Unsubscribe-Post headers. The answer carries Gmail's own
message id. `find_sent` asks the Sent label whether a mail went out, by Message-ID first, then by
recipient, subject and time.

Reading uses the mailbox history. The `historyId` is the cursor and the ack at once (see
`GmailMailReader`); no label is ever written, so the only scopes are `gmail.send` and
`gmail.readonly`. A failure logs the exception type and the HTTP status only,
never an address, a query, a body, a token or the key.
"""

import base64
import binascii
import json
import logging
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from nod import clock
from nod.adapters.http import silence_http_logs
from nod.adapters.mail_common import (
    FALLBACK_AFTER,
    FALLBACK_BEFORE,
    FIRST_SYNC_LOOKBACK,
    NO_TOKEN_STATUS,
    PROVIDER_ID_MAX,
    RETRY_AFTER,
    SENT_PAGE_SIZE,
    SOFT_STATUSES,
    BatchAck,
    MailApiClient,
    MailApiError,
    describe,
    is_item_failure,
    item_hash,
    resync_days,
    shared_credentials,
    subject_key,
)
from nod.adapters.mail_reader import (
    CursorStore,
    IncomingMail,
    SentMail,
    parse_mail,
)
from nod.adapters.oauth import (
    GMAIL_READ_SCOPE,
    GMAIL_SEND_SCOPE,
    OAuthError,
    ServiceAccountJwt,
)
from nod.adapters.sender import (
    Accepted,
    Rejected,
    SendResult,
    SentProbe,
    Uncertain,
)
from nod.config import Settings

log = logging.getLogger("nod.gmail")
silence_http_logs()

GMAIL_BASE = "https://gmail.googleapis.com/gmail/v1"
ME = "me"

# A rejection is permanent (the address is suppressed and the lead discarded) only for a 400 whose
# error reason is `invalidArgument` in the `global` domain: that is how Gmail reports a recipient
# address it cannot use ("Invalid To header"). The trade-off: a malformed MIME would be reported
# the same way, but ours is built and tested here. Every other 4xx (401, 403 insufficient
# permissions or a daily limit, 404, 429 rate limits) is OUR problem: it is soft, and the send path
# counts it as a mailbox error, so three in a row pause the mailbox without burning a lead.
# The decision never reads the message text, which can carry the address.
INVALID_ARGUMENT = "invalidArgument"
GLOBAL_DOMAIN = "global"
ACCEPTED = 200

INBOX_PAGE_SIZE = 25  # messages per page of the first read
FIRST_SYNC_MAX_PAGES = 10  # pages of the first read; what lies beyond is older than the cap
HISTORY_PAGE_SIZE = 100  # history records per page
MAX_PAGES = 4  # history pages per run; what is left is read from where the last record ended
SENT_LIST_PAGE_SIZE = 100  # sent message ids per page
SENT_LIST_MAX_PAGES = 10
HISTORY_ID = re.compile(r"\d{1,20}")
SENT_CURSOR = re.compile(r"\d{1,12}")  # epoch seconds
# What may go into a search query as an address or a message id: no space, quote or operator.
QUERY_SAFE_ADDRESS = re.compile(r"[^\s\"'()<>:{}\\]+@[^\s\"'()<>:{}\\]+")
QUERY_SAFE_MESSAGE_ID = re.compile(r"[A-Za-z0-9!#$%&*+/=?^_`|~.@-]+")


class GmailError(MailApiError):
    """Gmail answered something that is not a success."""

    message = "the gmail request failed"


def _b64url(data: bytes) -> str:
    """Base64url without padding, as the `raw` field wants it."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _from_b64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _query(path: str, params: Sequence[tuple[str, str]]) -> str:
    return f"{path}?{urlencode(params, quote_via=quote)}" if params else path


def _digits(value: object, pattern: re.Pattern[str] = HISTORY_ID) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _internal_date(item: Mapping[str, Any]) -> datetime | None:
    """When Gmail received the mail (`internalDate`, milliseconds since the epoch)."""
    value = item.get("internalDate")
    if not isinstance(value, str) or not value.isdigit():
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _message_ids(items: object) -> list[str]:
    """The ids in a `messages` list; absent means none, anything else is not what was asked."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise GmailError(0)
    return [
        item["id"]
        for item in items
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
    ]


def _header(item: Mapping[str, Any], name: str) -> str | None:
    payload = item.get("payload")
    headers = payload.get("headers") if isinstance(payload, dict) else None
    for header in headers if isinstance(headers, list) else []:
        if isinstance(header, dict) and str(header.get("name", "")).lower() == name.lower():
            return str(header.get("value", "")).strip() or None
    return None


def _invalid_argument(response: httpx.Response) -> bool:
    """Whether the error body names `invalidArgument` in the `global` domain (the codes only)."""
    try:
        errors = response.json()["error"]["errors"]
    except (ValueError, KeyError, TypeError):
        return False
    return isinstance(errors, list) and any(
        isinstance(error, dict)
        and error.get("reason") == INVALID_ARGUMENT
        and error.get("domain") == GLOBAL_DOMAIN
        for error in errors
    )


class _GmailClient(MailApiClient):
    error = GmailError

    def __init__(
        self,
        http: httpx.Client,
        token: Callable[[], str],
        user: str = ME,
        invalidate: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(http, token, invalidate)
        self._user = user

    def _url(self, path: str, params: Sequence[tuple[str, str]] = ()) -> str:
        return _query(f"{GMAIL_BASE}/users/{quote(self._user, safe='@')}/{path}", params)

    def _metadata(self, message_id: str, names: Sequence[str]) -> dict[str, Any]:
        params = [("format", "metadata"), *(("metadataHeaders", name) for name in names)]
        return self._get_json(self._url(f"messages/{quote(message_id, safe='')}", params))


class GmailSender(_GmailClient):
    """Sends through `messages/send` as the mailbox; asks the Sent label whether a mail went out."""

    def __init__(
        self,
        http: httpx.Client,
        token: Callable[[], str],
        user: str = ME,
        invalidate: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(http, token, user, invalidate)
        # message id -> the id Gmail gave a mail it rewrote; handed over by `provider_id_of`.
        self._rewritten: dict[str, str] = {}
        self._lock = threading.Lock()

    def send(self, email: EmailMessage) -> SendResult:
        try:
            response = self._request(
                "POST",
                self._url("messages/send"),
                json.dumps({"raw": _b64url(email.as_bytes())}).encode("ascii"),
                **{"Content-Type": "application/json"},
            )
        except OAuthError as exc:  # nothing was posted: the mail is known not to have left
            log.warning("gmail send failed %s", describe(exc))
            return Rejected(code=NO_TOKEN_STATUS, permanent=False)
        except httpx.HTTPError as exc:  # a timeout or a broken connection: it may have gone out
            log.warning("gmail send failed %s", describe(exc))
            return Uncertain("transport")
        return self._classify(response)

    def _classify(self, response: httpx.Response) -> SendResult:
        status = response.status_code
        if status == ACCEPTED:
            return Accepted(provider_id=_sent_id(response))
        retry_after = response.headers.get("Retry-After", "")
        log.warning(
            "gmail send rejected status=%d%s",
            status,
            f" retry_after={retry_after}" if RETRY_AFTER.fullmatch(retry_after) else "",
        )
        if status < 400 or status >= 600:  # a 2xx other than 200, a redirect: not what was asked
            return Uncertain("status")
        if status in SOFT_STATUSES or status >= 500:
            return Rejected(code=status, permanent=False)
        return Rejected(code=status, permanent=status == 400 and _invalid_argument(response))

    def find_sent(self, probe: SentProbe) -> bool | None:
        with self._lock:
            self._rewritten.pop(probe.message_id_smtp, None)
        try:
            found = self._in_sent_by_id(probe.message_id_smtp)
            return found if found is not False else self._find_rewritten(probe)
        except (GmailError, OAuthError, httpx.HTTPError) as exc:
            log.warning("gmail sent lookup failed %s", describe(exc))
            return None

    def provider_id_of(self, probe: SentProbe) -> str | None:
        """The Message-ID Gmail kept on the mail when it was found under another one than ours."""
        with self._lock:
            return self._rewritten.pop(probe.message_id_smtp, None)

    def _in_sent_by_id(self, message_id: str) -> bool | None:
        """True for exactly one mail under our Message-ID, None for several, False for none."""
        bare = message_id.strip().removeprefix("<").removesuffix(">")
        if not QUERY_SAFE_MESSAGE_ID.fullmatch(bare):
            return None  # an id that cannot be put in a query cannot be looked for
        data = self._get_json(
            self._url("messages", [("q", f"in:sent rfc822msgid:{bare}"), ("maxResults", "2")])
        )
        found = _message_ids(data.get("messages"))
        return None if len(found) > 1 else bool(found)

    def _find_rewritten(self, probe: SentProbe) -> bool | None:
        """The provider may rewrite the Message-ID: look for the mail by recipient, subject, time.

        Only a single mail to that recipient with that subject in the window counts as ours.
        """
        subject = " ".join(probe.subject.replace('"', " ").split())
        if not probe.to_address or probe.sent_around is None or not subject_key(subject):
            return False
        address = probe.to_address.strip()
        if not QUERY_SAFE_ADDRESS.fullmatch(address):
            return None  # an address that cannot be put in a query cannot be looked for
        after = int((probe.sent_around - FALLBACK_BEFORE).timestamp())
        before = int((probe.sent_around + FALLBACK_AFTER).timestamp())
        data = self._get_json(
            self._url(
                "messages",
                [
                    (
                        "q",
                        f'in:sent to:{address} subject:"{subject}" after:{after} before:{before}',
                    ),
                    ("maxResults", "2"),
                ],
            )
        )
        found = _message_ids(data.get("messages"))
        if len(found) > 1 or (len(found) < 2 and data.get("nextPageToken")):
            return None  # which one is ours, or whether any is, cannot be told
        if not found:
            return False
        item = self._metadata(found[0], ("Message-ID", "To", "Subject"))
        if not _is_to(item, probe.to_address) or subject_key(_header(item, "Subject")) != (
            subject_key(probe.subject)
        ):
            return None  # the search is loose: a mail that is not recognisably ours
        rewritten = _header(item, "Message-ID")
        if rewritten is not None and len(rewritten) <= PROVIDER_ID_MAX:
            with self._lock:
                self._rewritten[probe.message_id_smtp] = rewritten
        return True


def _sent_id(response: httpx.Response) -> str | None:
    """The id Gmail gave the mail it accepted, when the reply says one."""
    try:
        sent_id = response.json()["id"]
    except (ValueError, KeyError, TypeError):
        return None
    return sent_id if isinstance(sent_id, str) and 0 < len(sent_id) <= PROVIDER_ID_MAX else None


def _is_to(item: Mapping[str, Any], address: str) -> bool:
    wanted = address.strip().casefold()
    return any(found.casefold() == wanted for _, found in getaddresses([_header(item, "To") or ""]))


class GmailMailReader(_GmailClient, BatchAck):
    """Reads the inbox by history and the Sent label by time.

    The cursor of the inbox is a `historyId`, kept in the `CursorStore`. It is also the ack:
    `fetch_new` holds the new id and the ids of the batch, and `ack` / `reject` (both mean "dealt
    with"; the audit row of a rejected mail is the trail) tick one id off. The new id is stored when
    the last one is ticked, or at once when the batch is empty. A mail the worker leaves
    unconfirmed (a database failure) keeps the old cursor, so the whole batch is read again; storing
    a mail twice is a no-op. If the cap on pages stops the walk, the id of the last history record
    read is kept instead: the next read resumes right after it.

    With no cursor the first read lists the last two days of the inbox and then keeps the mailbox's
    current `historyId`, taken before the list so that nothing falls in between. A history id that
    Gmail no longer knows (404) starts the same read again, but back as far as the cursor was last
    written (`CursorStore.written_at`, rounded up to days, at most a week; a week if unknown).
    """

    def __init__(
        self,
        http: httpx.Client,
        token: Callable[[], str],
        cursor_store: CursorStore,
        user: str = ME,
        invalidate: Callable[[], None] | None = None,
    ) -> None:
        _GmailClient.__init__(self, http, token, user, invalidate)
        BatchAck.__init__(self, cursor_store)
        self.skipped_last_fetch = 0  # items the last `fetch_new` passed over as unreadable

    def fetch_new(self) -> list[IncomingMail]:
        cursor, ids = self._walk()
        mails: list[IncomingMail] = []
        failed: set[str] = set()
        for item_id in ids:
            if item_id in self._done:  # confirmed already: the cursor has not caught up yet
                continue
            try:
                mail = self._mail(item_id)
                if mail is not None:
                    mails.append(mail)
            except Exception as exc:
                if not is_item_failure(exc):
                    raise  # the token, the network or throttling: nothing is wrong with the item
                failed.add(item_hash(item_id))  # passed over: the cursor still moves beyond it
                log.warning(
                    "gmail inbox item skipped hash=%s %s", item_hash(item_id), describe(exc)
                )
        skipped = len(failed)
        if skipped and not mails and not self._pass_over_unreadable("gmail", frozenset(failed)):
            # Every item of the read failed: that is the read, not the items. Nothing is changed,
            # until the same items have failed three reads in a row.
            log.warning("gmail inbox read aborted all items failed count=%d", skipped)
            raise GmailError(0)
        self.skipped_last_fetch = skipped
        self._hold(cursor, {mail.ack_token for mail in mails})
        log.info("gmail inbox read count=%d skipped=%d", len(mails), skipped)
        return mails

    def _walk(self) -> tuple[str, list[str]]:
        """From the stored history id to the end: the cursor to keep and the new message ids."""
        stored = self._store.get()
        self._read_from = stored
        if stored is None:
            return self._first_read(FIRST_SYNC_LOOKBACK.days)
        start = _digits(stored)
        if start is not None:
            try:
                return self._history(start)
            except GmailError as exc:
                if exc.status != httpx.codes.NOT_FOUND:
                    raise
                log.warning("gmail history id expired, reading the last days again")
        # The place is lost: read back as far as the cursor is old (a week at most).
        return self._first_read(resync_days(self._store.written_at()))

    def _first_read(self, days: int) -> tuple[str, list[str]]:
        profile = self._get_json(self._url("profile"))
        history_id = _digits(profile.get("historyId"))
        if history_id is None:
            raise GmailError(0)
        ids: list[str] = []
        token: str | None = None
        query = f"in:inbox newer_than:{days}d"
        for _ in range(FIRST_SYNC_MAX_PAGES):
            params = [("q", query), ("maxResults", str(INBOX_PAGE_SIZE))]
            page = self._get_json(self._url("messages", [*params, *_page_token(token)]))
            ids.extend(_message_ids(page.get("messages")))
            token = _next_token(page)
            if token is None:
                break
        else:
            log.warning("gmail first read stopped at the page cap count=%d", len(ids))
        return history_id, list(dict.fromkeys(reversed(ids)))  # oldest first, once each

    def _history(self, start: str) -> tuple[str, list[str]]:
        ids: dict[str, None] = {}
        last_record = start
        token: str | None = None
        for _ in range(MAX_PAGES):
            params = [
                ("startHistoryId", start),
                ("labelId", "INBOX"),
                ("historyTypes", "messageAdded"),
                ("maxResults", str(HISTORY_PAGE_SIZE)),
            ]
            page = self._get_json(self._url("history", [*params, *_page_token(token)]))
            records = page.get("history")
            for record in records if isinstance(records, list) else []:
                record_id = _digits(record.get("id")) if isinstance(record, dict) else None
                if record_id is None:
                    raise GmailError(0)
                last_record = record_id
                ids.update(dict.fromkeys(_added_ids(record)))
            token = _next_token(page)
            if token is None:
                newest = _digits(page.get("historyId"))
                if newest is None:
                    raise GmailError(0)
                return newest, list(ids)
        return last_record, list(ids)  # the cap stopped the walk: resume right after this record

    def _mail(self, message_id: str) -> IncomingMail | None:
        """One message in full; None when it is gone (deleted or moved since the history)."""
        try:
            data = self._get_json(
                self._url(f"messages/{quote(message_id, safe='')}", [("format", "raw")])
            )
        except GmailError as exc:
            if exc.status == httpx.codes.NOT_FOUND:
                return None
            raise
        raw = data.get("raw")
        if not isinstance(raw, str):
            raise GmailError(0)
        try:
            decoded = _from_b64url(raw)
        except (binascii.Error, ValueError):
            raise GmailError(0) from None
        return parse_mail(decoded, _internal_date(data) or clock.now(), ack_token=message_id)

    def fetch_sent_since(self, cursor: str | None) -> tuple[list[SentMail], str | None]:
        since = int(cursor) if _digits(cursor, SENT_CURSOR) else None
        start = since if since is not None else int((clock.now() - FIRST_SYNC_LOOKBACK).timestamp())
        ids = self._sent_ids(start)  # oldest first
        entries = [
            entry
            for message_id in ids[:SENT_PAGE_SIZE]
            if (entry := self._sent_entry(message_id)) is not None
            and (
                since is None or entry[0] >= (since + 1) * 1000
            )  # `after:` may include that second
        ]
        entries.sort(key=lambda entry: entry[0])
        if len(ids) > SENT_PAGE_SIZE:
            entries = _without_tied_tail(entries)  # the next run starts after a whole second
        mails = [mail for _, mail in entries]
        log.info("gmail sent read count=%d", len(mails))
        return mails, (mails[-1].cursor if mails else cursor)

    def _sent_ids(self, after: int) -> list[str]:
        """Every id in the Sent label after `after` (epoch seconds), the oldest first."""
        ids: list[str] = []
        token: str | None = None
        for _ in range(SENT_LIST_MAX_PAGES):
            params = [("q", f"in:sent after:{after}"), ("maxResults", str(SENT_LIST_PAGE_SIZE))]
            page = self._get_json(self._url("messages", [*params, *_page_token(token)]))
            ids.extend(_message_ids(page.get("messages")))
            token = _next_token(page)
            if token is None:
                break
        else:
            log.warning("gmail sent read stopped at the page cap count=%d", len(ids))
        return list(dict.fromkeys(reversed(ids)))  # Gmail lists the newest first

    def _sent_entry(self, message_id: str) -> tuple[int, SentMail] | None:
        try:
            item = self._metadata(message_id, ("Message-ID", "In-Reply-To", "To", "Date"))
        except GmailError as exc:
            if exc.status == httpx.codes.NOT_FOUND:
                return None
            raise
        sent_at, smtp_id = _internal_date(item), _header(item, "Message-ID")
        if sent_at is None or smtp_id is None:
            return None
        addresses = getaddresses([_header(item, "To") or ""])
        return int(sent_at.timestamp() * 1000), SentMail(
            message_id_smtp=smtp_id,
            in_reply_to=_header(item, "In-Reply-To"),
            to_address=addresses[0][1] if addresses else "",
            sent_at=sent_at,
            cursor=str(int(sent_at.timestamp())),
        )


def _page_token(token: str | None) -> list[tuple[str, str]]:
    return [] if token is None else [("pageToken", token)]


def _next_token(page: Mapping[str, Any]) -> str | None:
    token = page.get("nextPageToken")
    return token if isinstance(token, str) and token else None


def _added_ids(record: Mapping[str, Any]) -> list[str]:
    added = record.get("messagesAdded")
    return _message_ids(
        [entry.get("message") for entry in added if isinstance(entry, dict)]
        if isinstance(added, list)
        else None
    )


_SentEntry = tuple[int, SentMail]


def _without_tied_tail(entries: list[_SentEntry]) -> list[_SentEntry]:
    """Drop the trailing mails that share the last second, unless that is all there is."""
    if not entries:
        return entries
    last = entries[-1][1].cursor
    kept = [entry for entry in entries if entry[1].cursor != last]
    return kept or entries


def _credentials_for(
    settings: Settings, http: httpx.Client, mailbox: str | None = None
) -> ServiceAccountJwt:
    """One token cache per key file and mailbox, so every sender and reader shares its token.

    The token is asked for one mailbox (the delegated user): `mailbox`, or NOD_MAIL_USER when none
    is named. A token of one mailbox is never used to act as another.
    """
    path, user = settings.mail_service_account_json, mailbox or settings.mail_user
    if path is None or not user:  # the validator forbids it; a copied Settings may be
        raise ValueError("the google mail provider has no service account")
    return shared_credentials(
        ("google", path, user),
        http,
        lambda: ServiceAccountJwt(http, path, user, (GMAIL_SEND_SCOPE, GMAIL_READ_SCOPE)),
    )


def google_sender(
    settings: Settings, http: httpx.Client, mailbox: str | None = None
) -> GmailSender:
    credentials = _credentials_for(settings, http, mailbox)
    return GmailSender(http, credentials.token, ME, credentials.invalidate)


def google_reader(
    settings: Settings,
    http: httpx.Client,
    cursor_store: CursorStore,
    mailbox: str | None = None,
) -> GmailMailReader:
    credentials = _credentials_for(settings, http, mailbox)
    return GmailMailReader(http, credentials.token, cursor_store, ME, credentials.invalidate)
