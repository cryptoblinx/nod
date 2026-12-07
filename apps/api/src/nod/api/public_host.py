"""The public name answers the unsubscribe page and nothing else.

The unsubscribe page must be reachable from the open internet, the panel must not. When
`public_host` is set, a request for that host gets `/u/<token>` and a bare 404 for any other path,
a panel host or loopback name gets everything, and every other host gets a 404 for everything.
With no `public_host` (dev and tests) nothing is restricted.
"""

import re
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response

from nod.config import LOOPBACK_HOSTS, Settings

# What the public host serves: `/u/<token>` with one path segment, never `/u/a/b` (the SPA's
# catch-all would answer that with the panel's index page).
PUBLIC_PATH = re.compile(r"/u/[^/]+")


def _name(host: str | None) -> str:
    """A bare host name (no port) in normal form: lower-case, no surrounding space, no final dot."""
    return (host or "").strip().lower().rstrip(".")


def host_of(header: str | None) -> str:
    """The normal form of a Host header: lower-case, no port, no brackets, no trailing dot."""
    value = (header or "").strip().lower()
    if value.startswith("["):  # [::1]:8400
        return _name(value[1:].partition("]")[0])
    return _name(value.partition(":")[0])


def panel_hosts(settings: Settings) -> frozenset[str]:
    """The panel's own host (from its public address) plus the loopback names."""
    panel = _name(urlsplit(settings.public_panel_url).hostname)
    return LOOPBACK_HOSTS | ({panel} if panel else frozenset())


def _not_found() -> Response:
    return Response(status_code=404, headers={"Cache-Control": "no-store"})


def install_public_host_guard(
    app: FastAPI, public_host: str | None, panel_hosts: frozenset[str]
) -> None:
    """An allow-list: with a public host set, a request is served only for a host that may have it.

    The public host gets `/u/<token>` alone; a panel host gets everything; any other host, in any
    spelling the normal form does not fold into one of those, gets the neutral 404.
    """
    if not public_host:
        return
    public = _name(public_host)
    panel = frozenset(_name(name) for name in panel_hosts)

    @app.middleware("http")
    async def _public_host_guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = host_of(request.headers.get("host"))
        if host == public:
            allowed = PUBLIC_PATH.fullmatch(request.url.path) is not None
        else:
            allowed = host in panel
        if not allowed:
            return _not_found()
        return await call_next(request)
