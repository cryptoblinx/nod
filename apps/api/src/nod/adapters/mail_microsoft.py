"""The Microsoft mailbox over Graph with the app's own token (no SDK): send, find, read.

Sending posts the MIME nod built, base64, as `text/plain` to `sendMail`: that is the only
form of the call that keeps OUR Message-ID, List-Unsubscribe and List-Unsubscribe-Post headers
(the JSON form drops them). `sendMail` answers 202 with no body, so the provider id is unknown at
send time; `find_sent` resolves it later from the Sent Items folder.

Reading uses the delta query of the inbox. The `@odata.deltaLink` is the cursor and the ack at once
(see `GraphMailReader`). A failure logs the exception type and the HTTP status
only, never an address, a body, a token or the secret.
"""

import base64
import logging
import re
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from nod import clock
from nod.adapters.dsn import DSN_SENDERS, EXCHANGE_NDR_PREFIX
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
    MICROSOFT_SCOPE,
    MICROSOFT_TOKEN_URL,
    ClientCredentials,
    OAuthError,
)
from nod.adapters.sender import (
    Accepted,
    Rejected,
    SendResult,
    SentProbe,
    Uncertain,
)
from nod.config import Settings

log = logging.getLogger("nod.graph")
silence_http_logs()

GRAPH_ORIGIN = "https://graph.microsoft.com"
GRAPH_BASE = f"{GRAPH_ORIGIN}/v1.0"

# A rejection is permanent (the address is suppressed and the lead discarded) only when Graph says
# it is about the recipient. Every other 4xx (send-as denied, a bad token, a missing mailbox, a
# mail too big) is OUR problem: it is soft, and the send path counts it as a mailbox error, so
# three in a row pause the mailbox without burning a lead.
RECIPIENT_CODES = frozenset({"ErrorInvalidRecipients", "ErrorRecipientsNotAllowed"})
ACCEPTED = 202
PAGE_SIZE = 25  # inbox delta items per page
MAX_PAGES = 4  # pages per run; what is left is read from where the last page ended
# Exchange can file its own bounce notice as junk: the Junk Email folder is
# read for bounces only, over the last two days, apart from the inbox cursor.
JUNK_LOOKBACK = timedelta(days=2)
JUNK_PAGE = 50
JUNK_ACK_PREFIX = "junk:"
CURSOR_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")


class GraphError(MailApiError):
    """Graph answered something that is not a success."""

    message = "the graph request failed"


def _is_graph_url(url: str) -> bool:
    """A link is followed only when it points at Graph: the bearer token goes with every request."""
    return url.startswith(f"{GRAPH_ORIGIN}/")


def _odata_text(value: str) -> str:
    return value.replace("'", "''")


def _instant(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_instant(value: object) -> datetime | None:
    if not isinstance(value, str) or not CURSOR_TIME.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _query(path: str, params: Mapping[str, str]) -> str:
    return f"{path}?{urlencode(params, quote_via=quote, safe="$',:")}"


class _GraphClient(MailApiClient):
    error = GraphError

    def __init__(
        self,
        http: httpx.Client,
        token: Callable[[], str],
        user: str,
        invalidate: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(http, token, invalidate)
        self._user = user

    def _url(self, path: str, params: Mapping[str, str] | None = None) -> str:
        base = f"{GRAPH_BASE}/users/{quote(self._user, safe='@')}/{path}"
        return base if not params else _query(base, params)


def _error_code(response: httpx.Response) -> str | None:
    try:
        code = response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None
    return code if isinstance(code, str) else None


def _has_recipient(item: Mapping[str, Any], address: str) -> bool:
    recipients = item.get("toRecipients")
    if not isinstance(recipients, list):
        return False
    wanted = address.strip().casefold()
    for recipient in recipients:
        try:
            if str(recipient["emailAddress"]["address"]).strip().casefold() == wanted:
                return True
        except (KeyError, TypeError):
            continue
    return False


class GraphSender(_GraphClient):
    """Sends through `sendMail` as `user`; asks the Sent Items folder whether a mail went out."""

    def __init__(
        self,
        http: httpx.Client,
        token: Callable[[], str],
        user: str,
        invalidate: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(http, token, user, invalidate)
        # message id -> the id Graph gave a mail it rewrote; handed over by `provider_id_of`.
        self._rewritten: dict[str, str] = {}
        self._lock = threading.Lock()

    def send(self, email: EmailMessage) -> SendResult:
        try:
            response = self._request(
                "POST",
                self._url("sendMail"),
                base64.b64encode(email.as_bytes()),
                **{"Content-Type": "text/plain"},
            )
        except OAuthError as exc:  # nothing was posted: the mail is known not to have left
            log.warning("graph send failed %s", describe(exc))
            return Rejected(code=NO_TOKEN_STATUS, permanent=False)
        except httpx.HTTPError as exc:  # a timeout or a broken connection: it may have gone out
            log.warning("graph send failed %s", describe(exc))
            return Uncertain("transport")
        return self._classify(response)

    def _classify(self, response: httpx.Response) -> SendResult:
        status = response.status_code
        if status == ACCEPTED:
            return Accepted(provider_id=None)
        retry_after = response.headers.get("Retry-After", "")
        log.warning(
            "graph send rejected status=%d%s",
            status,
            f" retry_after={retry_after}" if RETRY_AFTER.fullmatch(retry_after) else "",
        )
        if status < 400 or status >= 600:  # a 2xx other than 202, a redirect: not what was asked
            return Uncertain("status")
        if status in SOFT_STATUSES or status >= 500:
            return Rejected(code=status, permanent=False)
        return Rejected(code=status, permanent=_error_code(response) in RECIPIENT_CODES)

    def find_sent(self, probe: SentProbe) -> bool | None:
        with self._lock:
            self._rewritten.pop(probe.message_id_smtp, None)
        try:
            if self._in_sent_items(probe.message_id_smtp):
                return True
            return self._find_rewritten(probe)
        except (GraphError, OAuthError, httpx.HTTPError) as exc:
            log.warning("graph sent lookup failed %s", describe(exc))
            return None

    def provider_id_of(self, probe: SentProbe) -> str | None:
        """The id Graph gave the mail when it was found under another one than ours, once."""
        with self._lock:
            return self._rewritten.pop(probe.message_id_smtp, None)

    def _in_sent_items(self, message_id: str) -> bool:
        data = self._get_json(
            self._url(
                "mailFolders/sentitems/messages",
                {
                    "$filter": f"internetMessageId eq '{_odata_text(message_id)}'",
                    "$select": "id,internetMessageId",
                    "$top": "1",
                },
            )
        )
        return bool(_items(data))

    def _find_rewritten(self, probe: SentProbe) -> bool | None:
        """The provider may rewrite the Message-ID: look for the mail by recipient, subject, time.

        Only a single mail to that recipient with that subject in the window counts as ours.
        """
        subject = subject_key(probe.subject)
        if not probe.to_address or probe.sent_around is None or not subject:
            return False
        data = self._get_json(
            self._url(
                "mailFolders/sentitems/messages",
                {
                    "$filter": (
                        f"sentDateTime ge {_instant(probe.sent_around - FALLBACK_BEFORE)}"
                        f" and sentDateTime le {_instant(probe.sent_around + FALLBACK_AFTER)}"
                    ),
                    "$select": "id,internetMessageId,toRecipients,subject",
                    "$top": str(SENT_PAGE_SIZE),
                },
            )
        )
        to_them = [item for item in _items(data) if _has_recipient(item, probe.to_address)]
        found = [item for item in to_them if subject_key(item.get("subject")) == subject]
        if len(found) > 1 or (len(found) < 2 and data.get("@odata.nextLink")):
            return None  # which one is ours, or whether any is, cannot be told
        if not found:
            return None if to_them else False  # mail to them, but not recognisably ours
        rewritten = found[0].get("internetMessageId")
        if isinstance(rewritten, str) and 0 < len(rewritten) <= PROVIDER_ID_MAX:
            with self._lock:
                self._rewritten[probe.message_id_smtp] = rewritten
        return True


def _items(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    value = data.get("value")
    if not isinstance(value, list):
        raise GraphError(0)
    return [item for item in value if isinstance(item, dict)]


def _from_daemon(item: Mapping[str, Any]) -> bool:
    """A junk item sent by a mail system (postmaster, mailer-daemon, Exchange's NDR sender)."""
    sender = item.get("from")
    address = sender.get("emailAddress", {}).get("address") if isinstance(sender, dict) else None
    local = str(address or "").strip().lower().partition("@")[0]
    return local in DSN_SENDERS or local.startswith(EXCHANGE_NDR_PREFIX)


def _received(item: Mapping[str, Any]) -> datetime:
    value = item.get("receivedDateTime")
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    return clock.now()


_SentItem = tuple[dict[str, Any], str, datetime]  # the raw item, its Message-ID, its sent instant


class GraphMailReader(_GraphClient, BatchAck):
    """Reads the inbox by delta and the Sent Items folder by time.

    The cursor of the inbox is the `@odata.deltaLink` Graph returns after the last page, kept in
    the `CursorStore`. It is also the ack: `fetch_new` holds the new link and the ids of the batch,
    and `ack` / `reject` (both mean "dealt with"; the audit row of a rejected mail is the trail)
    tick one id off. The link is stored when the last one is ticked, or at once when the batch is
    empty. A mail the worker leaves unconfirmed (a database failure) keeps the old cursor, so the
    whole batch is read again; storing a mail twice is a no-op. If the cap on pages stops the walk,
    the last `@odata.nextLink` is kept instead: it resumes exactly there.
    """

    def __init__(
        self,
        http: httpx.Client,
        token: Callable[[], str],
        user: str,
        cursor_store: CursorStore,
        invalidate: Callable[[], None] | None = None,
    ) -> None:
        _GraphClient.__init__(self, http, token, user, invalidate)
        BatchAck.__init__(self, cursor_store)
        self.skipped_last_fetch = 0  # items the last `fetch_new` passed over as unreadable
        self._junk_done: set[str] = set()  # junk bounces handled by this process

    def ack(self, token: str) -> None:
        if token.startswith(JUNK_ACK_PREFIX):  # not in the inbox batch: its cursor is untouched
            self._junk_done.add(token)
            return
        BatchAck.ack(self, token)

    def reject(self, token: str) -> None:
        self.ack(token)

    def fetch_junk_bounces(self) -> list[IncomingMail]:
        """Bounce notices filed as junk in the last two days; mail from people is never opened.

        Best effort: a failure logs and returns nothing, so it never stops the inbox. A bounce
        read twice (after a restart) is stored once, like any mail.
        """
        since = _instant(clock.now() - JUNK_LOOKBACK)
        try:
            page = self._get_json(
                self._url(
                    "mailFolders/junkemail/messages",
                    {
                        "$select": "id,receivedDateTime,from",
                        "$filter": f"receivedDateTime ge {since}",
                        "$top": str(JUNK_PAGE),
                    },
                )
            )
        except (GraphError, httpx.HTTPError) as exc:
            log.warning("graph junk read failed %s", describe(exc))
            return []
        mails: list[IncomingMail] = []
        for item in _items(page):
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id or not _from_daemon(item):
                continue
            token = JUNK_ACK_PREFIX + item_id
            if token in self._junk_done:
                continue
            try:
                raw = self._raw(item_id)
                mail = parse_mail(raw, _received(item), ack_token=token) if raw else None
            except Exception as exc:
                log.warning("graph junk item skipped hash=%s %s", item_hash(item_id), describe(exc))
                continue
            if mail is not None and mail.is_dsn:
                mails.append(mail)
        log.info("graph junk bounces read count=%d", len(mails))
        return mails

    def fetch_new(self) -> list[IncomingMail]:
        link, items = self._walk()
        mails: list[IncomingMail] = []
        failed: set[str] = set()
        for item_id, received in items.items():
            if item_id in self._done:  # confirmed already: the cursor has not caught up yet
                continue
            try:
                raw = self._raw(item_id)
                if raw is not None:
                    mails.append(parse_mail(raw, received, ack_token=item_id))
            except Exception as exc:
                if not is_item_failure(exc):
                    raise  # the token, the network or throttling: nothing is wrong with the item
                failed.add(item_hash(item_id))  # passed over: the cursor still moves beyond it
                log.warning(
                    "graph inbox item skipped hash=%s %s", item_hash(item_id), describe(exc)
                )
        skipped = len(failed)
        if skipped and not mails and not self._pass_over_unreadable("graph", frozenset(failed)):
            # Every item of the read failed: that is the read, not the items. Nothing is changed,
            # until the same items have failed three reads in a row.
            log.warning("graph inbox read aborted all items failed count=%d", skipped)
            raise GraphError(0)
        self.skipped_last_fetch = skipped
        self._hold(link, {mail.ack_token for mail in mails})
        log.info("graph inbox read count=%d skipped=%d", len(mails), skipped)
        return mails

    def _first_url(self, lookback: timedelta = FIRST_SYNC_LOOKBACK) -> str:
        since = _instant(clock.now() - lookback)
        return self._url(
            "mailFolders/inbox/messages/delta",
            {
                "$select": "id,internetMessageId,receivedDateTime",
                "$filter": f"receivedDateTime ge {since}",
            },
        )

    def _walk(self) -> tuple[str, dict[str, datetime]]:
        """Follow the delta from the stored link to its end: the link to keep and the new items."""
        stored = self._read_from = self._store.get()
        url = stored if stored and _is_graph_url(stored) else self._first_url()
        try:
            page = self._page(url)
        except GraphError as exc:
            if exc.status != httpx.codes.GONE or url != stored:
                raise
            # The delta state expired: start again, as far back as the cursor is old.
            log.warning("graph delta state expired, reading the last days again")
            days = resync_days(self._store.written_at())
            page = self._page(self._first_url(timedelta(days=days)))
        items: dict[str, datetime] = {}
        link = url
        for number in range(MAX_PAGES):
            for item in _items(page):
                item_id = item.get("id")
                if isinstance(item_id, str) and item_id and "@removed" not in item:
                    items[item_id] = _received(item)
            delta, following = page.get("@odata.deltaLink"), page.get("@odata.nextLink")
            if isinstance(delta, str) and _is_graph_url(delta):
                return delta, items
            if not (isinstance(following, str) and _is_graph_url(following)):
                raise GraphError(0)
            link = following
            if number + 1 < MAX_PAGES:
                page = self._page(following)
        return link, items

    def _page(self, url: str) -> dict[str, Any]:
        return self._get_json(url, Prefer=f"odata.maxpagesize={PAGE_SIZE}")

    def _raw(self, item_id: str) -> bytes | None:
        """The MIME of one message; None when it is gone (moved or deleted since the delta)."""
        try:
            return self._get(self._url(f"messages/{quote(item_id, safe='')}/$value")).content
        except GraphError as exc:
            if exc.status == httpx.codes.NOT_FOUND:
                return None
            raise

    def fetch_sent_since(self, cursor: str | None) -> tuple[list[SentMail], str | None]:
        since = cursor if cursor and CURSOR_TIME.fullmatch(cursor) else None
        start = since or _instant(clock.now() - FIRST_SYNC_LOOKBACK)
        operator = "gt" if since else "ge"
        page = self._get_json(
            self._url(
                "mailFolders/sentitems/messages",
                {
                    "$select": "id,internetMessageId,toRecipients,sentDateTime",
                    "$orderby": "sentDateTime",
                    "$filter": f"sentDateTime {operator} {start}",
                    "$top": str(SENT_PAGE_SIZE),
                },
            )
        )
        items = [
            (item, *fields) for item in _items(page) if (fields := _sent_fields(item)) is not None
        ]
        if page.get("@odata.nextLink"):
            items = _without_tied_tail(items)  # the next run starts after a whole second
        mails = [self._sent_mail(*entry) for entry in items]
        log.info("graph sent read count=%d", len(mails))
        return mails, (mails[-1].cursor if mails else cursor)

    def _sent_mail(self, item: Mapping[str, Any], message_id: str, instant: datetime) -> SentMail:
        recipients = item.get("toRecipients")
        to_address = ""
        if isinstance(recipients, list) and recipients and isinstance(recipients[0], dict):
            to_address = str(recipients[0].get("emailAddress", {}).get("address", ""))
        return SentMail(
            message_id_smtp=message_id,
            in_reply_to=self._in_reply_to(str(item["id"])),
            to_address=to_address,
            sent_at=instant,
            cursor=str(item["sentDateTime"]),
        )

    def _in_reply_to(self, item_id: str) -> str | None:
        """Graph's list hides the headers: one call per mail, at most SENT_PAGE_SIZE per run."""
        try:
            data = self._get_json(
                self._url(
                    f"messages/{quote(item_id, safe='')}",
                    {"$select": "internetMessageHeaders"},
                )
            )
        except GraphError as exc:
            if exc.status == httpx.codes.NOT_FOUND:
                return None
            raise
        headers = data.get("internetMessageHeaders")
        for header in headers if isinstance(headers, list) else []:
            if isinstance(header, dict) and str(header.get("name", "")).lower() == "in-reply-to":
                return str(header.get("value", "")).strip() or None
        return None


def _sent_fields(item: Mapping[str, Any]) -> tuple[str, datetime] | None:
    message_id, instant = item.get("internetMessageId"), _parse_instant(item.get("sentDateTime"))
    if not isinstance(item.get("id"), str) or not isinstance(message_id, str) or not message_id:
        return None
    return None if instant is None else (message_id, instant)


def _without_tied_tail(items: list[_SentItem]) -> list[_SentItem]:
    """Drop the trailing mails that share the last second, unless that is all there is."""
    if not items:
        return items
    kept = [entry for entry in items if entry[2] != items[-1][2]]
    return kept or items


def _credentials_for(settings: Settings, http: httpx.Client) -> ClientCredentials:
    """One token cache per app registration and client, so every sender shares its token."""
    secret = settings.mail_client_secret
    if secret is None:  # the validator forbids it; a copied Settings may be
        raise ValueError("the microsoft mail provider has no client secret")
    return shared_credentials(
        ("microsoft", str(settings.mail_tenant), str(settings.mail_client_id)),
        http,
        lambda: ClientCredentials(
            http,
            MICROSOFT_TOKEN_URL.format(tenant=settings.mail_tenant),
            str(settings.mail_client_id),
            secret.get_secret_value(),
            MICROSOFT_SCOPE,
        ),
    )


def microsoft_sender(
    settings: Settings, http: httpx.Client, mailbox: str | None = None
) -> GraphSender:
    """A sender that acts as `mailbox`, or as NOD_MAIL_USER when none is named.

    The token is the app's, the same for every mailbox; which mailboxes the app may act as is
    decided in the tenant (its application access policy), not here.
    """
    credentials = _credentials_for(settings, http)
    user = mailbox or str(settings.mail_user)
    return GraphSender(http, credentials.token, user, credentials.invalidate)


def microsoft_reader(
    settings: Settings,
    http: httpx.Client,
    cursor_store: CursorStore,
    mailbox: str | None = None,
) -> GraphMailReader:
    """A reader of `mailbox` (or of NOD_MAIL_USER), with the cursor store of that mailbox."""
    credentials = _credentials_for(settings, http)
    user = mailbox or str(settings.mail_user)
    return GraphMailReader(http, credentials.token, user, cursor_store, credentials.invalidate)
