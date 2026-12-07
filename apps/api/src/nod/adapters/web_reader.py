"""Guarded reader of public web pages: one page per call, never a banned site or a private network.

Its rules:
public hosts only, resolve-then-check for any address that is not global (private, CGNAT,
loopback, link-local), a list of banned hosts (professional networks and job portals), every
redirect checked again, a timeout, a byte cap, visible text only through the standard HTML parser.

The guard is a security boundary: a lead's website is data, and it may point at a banned site or at
an internal address (a service on the operator's own network). Nothing is opened for such a target,
directly or through a redirect or a name that resolves to a non-public address.

Under `block_eu` a host on an EU domain is not read either.

No third-party packages. Nothing here logs, and no error carries the URL or any text of the page.
Known limit: the name is resolved once to check it and once again to
connect, so a hostile DNS server could answer differently the second time.
"""

import http.client
import ipaddress
import re
import socket
import threading
import time
import urllib.request
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from nod.domain.legal.region import EU_TLDS

BANNED_HOSTS = (
    "linkedin.com",
    "indeed.com",
    "infojobs.net",
    "glassdoor.com",
    "ziprecruiter.com",
    "monster.com",
    "simplyhired.com",
    "careerbuilder.com",
)
TEAM_PATHS = ("/team", "/our-team", "/about", "/about-us", "/leadership", "/partners", "/people")
DEFAULT_MAX_BYTES = 200_000
DEFAULT_TIMEOUT_SECONDS = 10.0
USER_AGENT = "nod/0.1"
CHUNK_BYTES = 8192
MIN_TIMEOUT_SECONDS = 0.05
TIME_SPENT = "time budget spent"

_SCHEMES = ("http", "https")
_READABLE_TYPES = ("text/html", "text/plain")
_SILENT_TAGS = ("script", "style", "noscript")
_CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w.:-]+)", re.IGNORECASE)

Resolver = Callable[..., list]


class SiteUnresolvable(OSError):
    """The target's name does not resolve to any address. The message is constant."""

    def __init__(self) -> None:
        super().__init__("the name does not resolve")


class PageRefused(ValueError):
    """The page cannot be read. The message is constant: never the URL, never page text."""


def _host(url: str) -> str | None:
    """Lower-case host without a trailing dot, or None when the URL cannot be parsed."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.rstrip(".") if host else None


def _is_global(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return (
            ":" in host
        )  # an IPv6 with a zone (fe80::1%eth0) is not parsed: treated as non-global
    return True


def is_allowed(url: str) -> bool:
    """Only http(s) with a host, not banned, not EU, not localhost, not a non-global IP literal."""
    try:
        scheme = urlsplit(url).scheme
    except ValueError:
        return False
    host = _host(url)
    if scheme not in _SCHEMES or not host:
        return False
    if host == "localhost" or any(host == d or host.endswith("." + d) for d in BANNED_HOSTS):
        return False
    if host.rpartition(".")[2] in EU_TLDS:
        return False
    if _is_ip_literal(host):
        return _is_global(host)
    return True


def _resolve_within(host: str, resolver: Resolver, deadline: float | None) -> list:
    """The resolver's answer, waiting no longer than the deadline.

    `getaddrinfo` has no timeout of its own, so with a deadline it runs in a daemon thread that we
    stop waiting for (TimeoutError). The thread ends when the operating system gives up.
    """
    if deadline is None:
        return resolver(host, None)
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError(TIME_SPENT)
    outcome: dict[str, Any] = {}

    def work() -> None:
        try:
            outcome["entries"] = resolver(host, None)
        except BaseException as exc:  # noqa: BLE001 - handed to the waiting thread
            outcome["error"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(left)
    if thread.is_alive():
        raise TimeoutError(TIME_SPENT)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["entries"]


def _resolves_to_public(host: str, resolver: Resolver, deadline: float | None = None) -> bool:
    """True when the host resolves and EVERY address it resolves to is global; False otherwise.

    A name that does not resolve (or cannot be encoded) raises SiteUnresolvable: nothing answers
    there, which is a fact about the site and not a policy refusal. Running out of time raises
    TimeoutError.
    """
    try:
        entries = _resolve_within(host, resolver, deadline)
    except TimeoutError:
        raise
    except (OSError, UnicodeError):
        raise SiteUnresolvable from None
    addresses = [entry[4][0] for entry in entries]
    if not addresses:
        raise SiteUnresolvable
    return all(_is_global(a) for a in addresses)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._silent = 0
        self.pieces: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in _SILENT_TAGS:
            self._silent += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _SILENT_TAGS and self._silent:
            self._silent -= 1

    def handle_data(self, data: str) -> None:
        if not self._silent:
            self.pieces.append(data)


def visible_text(html: str) -> str:
    """What a person sees: no script/style/noscript, entities resolved, whitespace collapsed."""
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        extractor.close()
    except Exception:  # noqa: BLE001 - the parser's own message carries pieces of the page
        raise PageRefused("page could not be parsed") from None
    return " ".join(" ".join(extractor.pieces).split())


class _GuardedRedirects(urllib.request.HTTPRedirectHandler):
    """Stops any redirect to a target that is not allowed or not publicly resolvable."""

    def __init__(self, resolver: Resolver, deadline: float | None = None) -> None:
        self._resolver = resolver
        self._deadline = deadline

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        host = _host(newurl)
        if not is_allowed(newurl) or host is None:
            raise PageRefused("redirect to a target that is not allowed")
        if not _is_ip_literal(host) and not _resolves_to_public(
            host, self._resolver, self._deadline
        ):
            raise PageRefused("redirect to a target that is not public")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _decode(body: bytes, content_type: str) -> str:
    found = _CHARSET.search(content_type)
    try:
        return body.decode(found.group(1) if found else "utf-8", errors="replace")
    except (LookupError, UnicodeError):
        return body.decode("utf-8", errors="replace")


def _spent(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline


def _read_body(response, max_bytes: int, deadline: float | None) -> bytes:  # noqa: ANN001
    """The body up to `max_bytes`, in chunks of one network read each, checking the deadline.

    One `read1` is at most one socket read, so a server that trickles bytes cannot hold the
    reader past the deadline by staying under the socket timeout on every read.
    """
    chunks: list[bytes] = []
    total = 0
    while total < max_bytes:
        if _spent(deadline):
            raise TimeoutError(TIME_SPENT)
        chunk = response.read1(min(CHUNK_BYTES, max_bytes - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _read_response(response, max_bytes: int, deadline: float | None) -> str:  # noqa: ANN001
    content_type = response.headers.get("Content-Type", "")
    if content_type.split(";")[0].strip().lower() not in _READABLE_TYPES:
        raise PageRefused("content type not allowed")
    return visible_text(_decode(_read_body(response, max_bytes, deadline), content_type))


def read_page(
    url: str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    deadline: float | None = None,
    resolver: Resolver = socket.getaddrinfo,
    opener: Callable[..., object] | None = None,
) -> str:
    """Visible text of one public page; PageRefused before opening anything if the target is not ok.

    `deadline` is a `time.monotonic()` instant shared by the pages of one lead: nothing is opened
    once it has passed (TimeoutError), the socket timeout never exceeds what is left of it, and the
    body is read in chunks that check it, so a trickling server cannot defeat the timeout. Our own
    name checks (the target's and each redirect's) wait for the resolver no longer than the
    deadline. Not covered: the second resolution inside `http.client` when it connects (the
    standard library offers no timeout there; the first lookup has normally warmed the cache),
    and the abandoned lookup thread, which lives until the operating system gives up.

    Only PageRefused, OSError (URLError, TimeoutError and SiteUnresolvable included) or
    ValueError come out. HTTP
    protocol errors leave as an OSError with a fixed message. `resolver` and `opener` exist so
    tests never touch the network; they do not loosen any rule.
    """
    host = _host(url)
    if not is_allowed(url) or host is None:
        raise PageRefused("target not allowed")
    if _spent(deadline):
        raise TimeoutError(TIME_SPENT)
    if not _is_ip_literal(host) and not _resolves_to_public(host, resolver, deadline):
        raise PageRefused("target does not resolve to a public address")
    if deadline is not None:
        timeout = max(min(timeout, deadline - time.monotonic()), MIN_TIMEOUT_SECONDS)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    if opener is None:
        opener = urllib.request.build_opener(_GuardedRedirects(resolver, deadline)).open
    try:
        with opener(request, timeout=timeout) as response:  # type: ignore[attr-defined]
            return _read_response(response, max_bytes, deadline)
    except http.client.HTTPException:
        raise OSError("invalid HTTP response") from None
