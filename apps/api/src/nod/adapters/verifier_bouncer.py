"""Bouncer (usebouncer.com) as the real email verifier: one address, one HTTP call.

The request and the replies are the documented ones of `GET /v1.1/email/verify`
(docs.usebouncer.com). The key travels in the `x-api-key` header, never in the
URL, so it cannot end in an access log.

How Bouncer's verdict becomes one of ours:

| Bouncer `status` | condition                                       | ours                 |
|------------------|-------------------------------------------------|----------------------|
| `deliverable`    | `domain.acceptAll` is not `yes`                 | `deliverable`        |
| `deliverable`    | `domain.acceptAll` is `yes`                     | `accept_all`         |
| `risky`          | `low_deliverability` and `acceptAll` is `yes`   | `accept_all`         |
| `risky`          | anything else (full mailbox, disposable)        | `undeliverable`      |
| `undeliverable`  |                                                 | `undeliverable`      |
| `unknown`        |                                                 | `unknown`            |

A call that fails (no credits, rate limit, a refused key, a timeout, a reply that is not the
documented one) raises a BouncerError. `domain.contacts_verification.run_verifier` turns any error
into `unknown`, records the call as failed at no cost, and logs the name of the error: that
name is how a 402 is told from a 429 in the log. No error text carries the address, the key or
the provider's body (a body can echo the request).
"""

from decimal import Decimal
from typing import Any

import httpx

from nod.adapters.verifier import Verification

VERIFY_URL = "https://api.usebouncer.com/v1.1/email/verify"
# What Bouncer is given to answer (its default, and its documented maximum is 30).
PROVIDER_TIMEOUT_SECONDS = 10
# Our own bound on the request: the provider's time plus room for the connection.
REQUEST_TIMEOUT_SECONDS = 20

ACCEPTS_ALL = "yes"
CATCH_ALL_REASON = "low_deliverability"


class BouncerError(RuntimeError):
    """A check that gave no verdict. The message never holds the address or the key."""


class BouncerOutOfCredits(BouncerError):
    """402: the account has no credits left. The owner buys more."""


class BouncerRateLimited(BouncerError):
    """429: more than the account's requests per minute."""


class BouncerRefusedKey(BouncerError):
    """401 or 403: the key is wrong, revoked or not allowed to verify."""


class BouncerUnavailable(BouncerError):
    """No answer in time, a network failure, or a status that is not a verdict."""


class BouncerBadReply(BouncerError):
    """A 200 whose body is not the documented reply."""


_ERROR_BY_STATUS: dict[int, type[BouncerError]] = {
    401: BouncerRefusedKey,
    402: BouncerOutOfCredits,
    403: BouncerRefusedKey,
    429: BouncerRateLimited,
}


def _verdict(body: Any) -> Verification:
    if not isinstance(body, dict):
        raise BouncerBadReply("the reply is not a JSON object")
    status = body.get("status")
    domain = body.get("domain")
    accepts_all = isinstance(domain, dict) and domain.get("acceptAll") == ACCEPTS_ALL
    if status == "deliverable":
        return Verification.CATCH_ALL if accepts_all else Verification.DELIVERABLE
    if status == "risky":
        if accepts_all and body.get("reason") == CATCH_ALL_REASON:
            return Verification.CATCH_ALL
        return Verification.UNDELIVERABLE
    if status == "undeliverable":
        return Verification.UNDELIVERABLE
    if status == "unknown":
        return Verification.UNKNOWN
    raise BouncerBadReply("the reply has no status we know")


class BouncerVerifier:
    """`cost_usd` is what one check costs (NOD_EMAIL_VERIFIER_COST_USD); Bouncer does not say."""

    name = "bouncer"

    def __init__(self, http: httpx.Client, key: str, cost_usd: Decimal = Decimal(0)) -> None:
        self._http = http
        self._key = key
        self.cost_usd = cost_usd

    def __repr__(self) -> str:
        return f"BouncerVerifier(cost_usd={self.cost_usd})"

    def verify(self, email: str) -> Verification:
        try:
            response = self._http.get(
                VERIFY_URL,
                params={"email": email, "timeout": PROVIDER_TIMEOUT_SECONDS},
                headers={"x-api-key": self._key},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            # `from None`: the original error holds the request, and with it the address.
            raise BouncerUnavailable(f"no answer ({type(exc).__name__})") from None
        if response.status_code != httpx.codes.OK:
            error = _ERROR_BY_STATUS.get(response.status_code, BouncerUnavailable)
            raise error(f"status {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise BouncerBadReply("the reply is not JSON") from None
        return _verdict(body)
