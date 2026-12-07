"""The one HTTP client the mail providers share: built once per process, 30 s per request."""

import logging
from functools import lru_cache

import httpx

MAIL_TIMEOUT_SECONDS = 30


def silence_http_logs() -> None:
    """httpx logs every request URL at INFO; ours carry the mailbox address and message ids."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


silence_http_logs()


def build_http_client() -> httpx.Client:
    """A client with a bound on every phase of a request. Redirects are not followed."""
    return httpx.Client(timeout=MAIL_TIMEOUT_SECONDS, follow_redirects=False)


@lru_cache(maxsize=1)
def shared_http_client() -> httpx.Client:
    return build_http_client()
