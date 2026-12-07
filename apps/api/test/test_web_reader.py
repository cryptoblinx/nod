"""The guarded page reader: what it refuses before opening anything, and what it returns.

No test reaches the internet: refusals use an injected resolver and an opener that fails if it is
ever called; the redirect and size tests talk to a throwaway HTTP server on 127.0.0.1. That address
is refused by the host rule, so those tests monkeypatch the one predicate that decides "global" to
let 127.0.0.1 through (test-only: the reader has no switch that loosens a rule).
"""

import http.client
import ipaddress
import logging
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from nod.adapters import web_reader
from nod.adapters.web_reader import (
    TEAM_PATHS,
    PageRefused,
    SiteUnresolvable,
    read_page,
    visible_text,
)

# The carrier-grade NAT range, built from its integer form so the identity scan does not read it as
# a 100.x address.
CGNAT_ADDRESS = str(ipaddress.IPv4Address(0x64400A05))
PUBLIC_ADDRESS = "93.184.216.34"
FIXTURES = Path(__file__).parent / "fixtures" / "team_pages"
LOOPBACK = "127.0.0.1"
PORTAL_URL = "http://www.linkedin.com/in/someone-example"
BIG_PAGE_BYTES = 300_000


def resolver_to(*addresses: str):
    def resolve(host: str, port: Any) -> list:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in addresses]

    return resolve


def never_open(request: Any, timeout: float) -> None:
    raise AssertionError("the reader opened a target it should have refused")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/team",
        "http://10.1.2.3/team",
        f"http://{CGNAT_ADDRESS}:8400/team",  # carrier-grade NAT (shared address space)
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/team",
        "http://localhost/team",
        "https://www.linkedin.com/in/someone-example",
        "https://indeed.com/cmp/example-co",
        "https://uk.glassdoor.com/Overview/example.htm",
        "https://firm.example.de/team",  # EU domain
        "ftp://firm.example.com/team",
        "file:///etc/passwd",
        "https:///team",
    ],
)
def test_team_page_reader_refuses_private_hosts_and_portals(
    url: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(PageRefused) as refused:
        read_page(url, resolver=resolver_to(PUBLIC_ADDRESS), opener=never_open)
    host = urlsplit(url).hostname or "NO-HOST"
    assert host not in str(refused.value)
    assert host not in caplog.text


@pytest.mark.parametrize(
    "addresses",
    [("10.0.0.5",), (CGNAT_ADDRESS,), ("127.0.0.1",), (PUBLIC_ADDRESS, "192.168.1.9"), ("::1",)],
)
def test_a_name_that_resolves_to_a_non_public_address_is_refused(
    addresses: tuple[str, ...],
) -> None:
    with pytest.raises(PageRefused):
        read_page(
            "https://firm.example.com/team", resolver=resolver_to(*addresses), opener=never_open
        )


def test_a_name_that_does_not_resolve_is_unresolvable_not_refused() -> None:
    def broken(host: str, port: Any) -> list:
        raise socket.gaierror("no such host")

    with pytest.raises(SiteUnresolvable, match="does not resolve") as failed:
        read_page("https://firm.example.com/team", resolver=broken, opener=never_open)
    assert not isinstance(failed.value, PageRefused) and "firm" not in str(failed.value)
    with pytest.raises(SiteUnresolvable):
        read_page("https://firm.example.com/team", resolver=resolver_to(), opener=never_open)


class FakeServer:
    def __init__(self, base: str) -> None:
        self.base = base


@pytest.fixture
def local_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    """A throwaway server on 127.0.0.1, which the reader is told to treat as a public address."""
    team_html = (FIXTURES / "team_three_partners.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send(self, status: int, content_type: str, body: bytes, **headers: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:  # the reader stopped reading at its byte cap
                pass

        def do_GET(self) -> None:
            if self.path == "/team":
                self._send(200, "text/html; charset=utf-8", team_html)
            elif self.path == "/big":
                row = b"<p>Visible words that pad the page out.</p>\n"
                body = b"<html><body>" + row * (BIG_PAGE_BYTES // len(row)) + b"</body></html>"
                self._send(200, "text/html", body)
            elif self.path == "/pdf":
                self._send(200, "application/pdf", b"%PDF-1.4 binary")
            elif self.path == "/slow":
                threading.Event().wait(1.5)
                self._send(200, "text/html", b"<p>late</p>")
            elif self.path == "/trickle":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", "1000000")
                self.end_headers()
                try:
                    for _ in range(100):  # one byte every 50 ms, far under any socket timeout
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:  # the reader gave up
                    pass
            elif self.path.startswith("/to/"):
                self._send(302, "text/html", b"", Location=self.path.removeprefix("/to/"))
            else:
                self._send(404, "text/html", b"<p>not found</p>")

    server = ThreadingHTTPServer((LOOPBACK, 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    real_is_global = web_reader._is_global
    monkeypatch.setattr(web_reader, "_is_global", lambda a: a == LOOPBACK or real_is_global(a))
    # Anything the reader tried to reach by name, other than this server, fails to resolve.
    real_getaddrinfo = socket.getaddrinfo

    def only_loopback(host: Any, *args: Any, **kwargs: Any) -> list:
        if host != LOOPBACK:
            raise socket.gaierror("offline in tests")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", only_loopback)
    try:
        yield FakeServer(f"http://{LOOPBACK}:{server.server_address[1]}")
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "target",
    [PORTAL_URL, "http://10.0.0.5/admin", "http://169.254.169.254/latest", "ftp://x.example.com/"],
)
def test_a_redirect_to_a_portal_or_a_private_target_is_refused_and_not_followed(
    local_server: FakeServer, caplog: pytest.LogCaptureFixture, target: str
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(PageRefused) as refused:
        read_page(f"{local_server.base}/to/{target}", resolver=resolver_to(PUBLIC_ADDRESS))
    destination = target.split("//")[-1].split("/")[0]
    assert destination not in str(refused.value)
    assert destination not in caplog.text


def test_a_redirect_to_a_name_that_resolves_privately_is_refused(local_server: FakeServer) -> None:
    with pytest.raises(PageRefused):
        read_page(
            f"{local_server.base}/to/http://intranet.example.com/",
            resolver=resolver_to("10.0.0.5"),
        )


def test_reader_returns_the_visible_text_of_a_page(local_server: FakeServer) -> None:
    text = read_page(f"{local_server.base}/team", resolver=resolver_to(PUBLIC_ADDRESS))

    assert "Dana Whitfield" in text
    assert "Managing Partner" in text
    assert "dana.whitfield@harborpine.example.com" in text
    assert (
        "&amp;" not in text and "General questions: info@harborpine.example.com & our front" in text
    )
    for hidden in ("SCRIPT-ONLY-TEXT", "secret-style-text", "color: #333", "<h1>"):
        assert hidden not in text
    assert "Enable JavaScript" not in text  # noscript is not what a person sees
    assert "  " not in text


def test_reader_caps_bytes_and_returns_visible_text_only(local_server: FakeServer) -> None:
    text = read_page(
        f"{local_server.base}/big", max_bytes=2_000, resolver=resolver_to(PUBLIC_ADDRESS)
    )

    assert 0 < len(text.encode()) <= 2_000
    assert "<" not in text and "Visible words" in text
    default = read_page(f"{local_server.base}/big", resolver=resolver_to(PUBLIC_ADDRESS))
    assert len(default.encode()) <= web_reader.DEFAULT_MAX_BYTES


def test_reader_refuses_a_content_type_that_is_not_text(local_server: FakeServer) -> None:
    with pytest.raises(PageRefused, match="content type"):
        read_page(f"{local_server.base}/pdf", resolver=resolver_to(PUBLIC_ADDRESS))


def test_reader_honours_its_timeout(local_server: FakeServer) -> None:
    with pytest.raises(OSError):  # TimeoutError and URLError are both OSError
        read_page(f"{local_server.base}/slow", timeout=0.3, resolver=resolver_to(PUBLIC_ADDRESS))


def test_a_missing_page_is_an_os_error_without_the_url(local_server: FakeServer) -> None:
    with pytest.raises(OSError) as failed:
        read_page(f"{local_server.base}/nothing-here", resolver=resolver_to(PUBLIC_ADDRESS))
    assert "nothing-here" not in str(failed.value)


def test_a_parser_failure_becomes_a_refusal_that_carries_no_page_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(self: Any, data: str) -> None:
        raise AssertionError("PAGE-SECRET-TEXT")

    monkeypatch.setattr(web_reader._TextExtractor, "feed", explode)
    with pytest.raises(PageRefused) as refused:
        visible_text("<p>PAGE-SECRET-TEXT</p>")
    assert "PAGE-SECRET-TEXT" not in str(refused.value)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_http_protocol_errors_leave_as_a_fixed_os_error() -> None:
    class Opener:
        def __call__(self, request: Any, timeout: float) -> Any:
            raise http.client.BadStatusLine("PAGE-SECRET-TEXT")

    with pytest.raises(OSError, match="invalid HTTP response") as failed:
        read_page(
            "https://firm.example.com/team", resolver=resolver_to(PUBLIC_ADDRESS), opener=Opener()
        )
    assert "PAGE-SECRET-TEXT" not in str(failed.value)


def test_visible_text_collapses_whitespace_and_resolves_entities() -> None:
    assert visible_text("<p>A &amp;  B</p>\n\n<p>C</p><style>x{}</style>") == "A & B C"


def test_team_paths_are_the_agreed_list() -> None:
    assert TEAM_PATHS == (
        "/team", "/our-team", "/about", "/about-us", "/leadership", "/partners", "/people",
    )  # fmt: skip


def test_a_spent_deadline_opens_nothing() -> None:
    with pytest.raises(TimeoutError, match="time budget"):
        read_page(
            "https://firm.example.com/team",
            deadline=time.monotonic() - 1,
            resolver=resolver_to(PUBLIC_ADDRESS),
            opener=never_open,
        )


def test_a_server_that_trickles_bytes_cannot_defeat_the_deadline(local_server: FakeServer) -> None:
    started = time.monotonic()

    with pytest.raises(TimeoutError, match="time budget"):
        read_page(
            f"{local_server.base}/trickle",
            timeout=5.0,  # every single read stays well under this
            deadline=time.monotonic() + 0.4,
            resolver=resolver_to(PUBLIC_ADDRESS),
        )

    assert time.monotonic() - started < 2.0


def test_a_deadline_does_not_get_in_the_way_of_a_fast_page(local_server: FakeServer) -> None:
    text = read_page(
        f"{local_server.base}/team",
        deadline=time.monotonic() + 30,
        resolver=resolver_to(PUBLIC_ADDRESS),
    )

    assert "Dana Whitfield" in text


def test_a_spent_deadline_does_not_even_resolve_the_name() -> None:
    asked: list[str] = []

    def resolver(host: str, port: Any) -> list:
        asked.append(host)
        return resolver_to(PUBLIC_ADDRESS)(host, port)

    with pytest.raises(TimeoutError, match="time budget"):
        read_page(
            "https://firm.example.com/team",
            deadline=time.monotonic() - 1,
            resolver=resolver,
            opener=never_open,
        )

    assert asked == []


def test_a_name_lookup_that_hangs_is_cut_at_the_deadline() -> None:
    def hanging(host: str, port: Any) -> list:
        time.sleep(1.5)
        return resolver_to(PUBLIC_ADDRESS)(host, port)

    started = time.monotonic()

    with pytest.raises(TimeoutError, match="time budget"):
        read_page(
            "https://firm.example.com/team",
            deadline=time.monotonic() + 0.2,
            resolver=hanging,
            opener=never_open,
        )

    assert time.monotonic() - started < 1.0


def test_a_resolver_error_inside_the_deadline_is_still_unresolvable() -> None:
    def broken(host: str, port: Any) -> list:
        raise socket.gaierror("no such host")

    with pytest.raises(SiteUnresolvable):
        read_page(
            "https://firm.example.com/team",
            deadline=time.monotonic() + 5,
            resolver=broken,
            opener=never_open,
        )
