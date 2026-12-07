"""The Bouncer adapter, against the responses its documentation shows (never the real service)."""

import logging
from decimal import Decimal
from typing import Any

import httpx
import pytest

from nod.adapters.verifier import EmailVerifier, Verification, build_verifier
from nod.adapters.verifier_bouncer import (
    VERIFY_URL,
    BouncerBadReply,
    BouncerOutOfCredits,
    BouncerRateLimited,
    BouncerRefusedKey,
    BouncerUnavailable,
    BouncerVerifier,
)
from nod.config import Settings
from nod.domain.contacts_verification import run_verifier

URL = "postgresql+psycopg://u@localhost/x"
KEY = "bouncer-test-key-9f3a"
EMAIL = "dana.whitfield@cedarbrook.example.com"


def reply(status: str, reason: str, accept_all: str = "no", **extra: Any) -> dict[str, Any]:
    """The documented body of GET /v1.1/email/verify."""
    return {
        "email": EMAIL,
        "status": status,
        "reason": reason,
        "domain": {
            "name": "cedarbrook.example.com",
            "acceptAll": accept_all,
            "disposable": "no",
            "free": "no",
        },
        "account": {"role": "no", "disabled": "no", "fullMailbox": "no"},
        "dns": {"type": "MX", "record": "mx.cedarbrook.example.com."},
        "provider": "cedarbrook.example.com",
        "toxicity": 0,
        **extra,
    }


def verifier_answering(
    status_code: int,
    body: Any,
    captured: list[httpx.Request] | None = None,
    cost: str = "0.008",
) -> BouncerVerifier:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        return httpx.Response(status_code, json=body)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return BouncerVerifier(client, KEY, Decimal(cost))


class FakeRecorder:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def record(self, **row: Any) -> None:
        self.rows.append(row)


@pytest.mark.parametrize(
    ("body", "verdict"),
    [
        (reply("deliverable", "accepted_email", score=100), Verification.DELIVERABLE),
        (reply("undeliverable", "rejected_email"), Verification.UNDELIVERABLE),
        (reply("undeliverable", "invalid_domain"), Verification.UNDELIVERABLE),
        (reply("risky", "low_deliverability", accept_all="yes"), Verification.CATCH_ALL),
        (reply("unknown", "timeout", accept_all="unknown"), Verification.UNKNOWN),
        (reply("unknown", "unavailable_smtp", accept_all="unknown"), Verification.UNKNOWN),
    ],
)
def test_each_documented_status_maps_to_one_of_our_four(
    body: dict[str, Any], verdict: Verification
) -> None:
    assert verifier_answering(200, body).verify(EMAIL) is verdict


def test_a_deliverable_address_on_an_accept_all_domain_is_still_catch_all() -> None:
    """A server that says yes to everything proves nothing about one address."""
    body = reply("deliverable", "accepted_email", accept_all="yes")
    assert verifier_answering(200, body).verify(EMAIL) is Verification.CATCH_ALL


@pytest.mark.parametrize(
    "body",
    [
        # A full mailbox: it would bounce.
        reply("risky", "low_deliverability", accept_all="no"),
        reply("risky", "low_deliverability", accept_all="unknown"),
        # A disposable address is not somebody to write to, whatever its server accepts.
        reply("risky", "low_quality", accept_all="yes"),
        reply("risky", "low_quality"),
    ],
)
def test_a_risky_address_that_is_not_a_plain_catch_all_is_not_deliverable(
    body: dict[str, Any],
) -> None:
    assert verifier_answering(200, body).verify(EMAIL) is Verification.UNDELIVERABLE


def test_a_short_reply_without_the_domain_block_is_read_by_its_status() -> None:
    """The documented `didYouMean` reply carries only email, status and reason."""
    body = {"email": EMAIL, "status": "undeliverable", "reason": "invalid_email"}
    assert verifier_answering(200, body).verify(EMAIL) is Verification.UNDELIVERABLE


def test_the_request_is_the_documented_one_and_the_key_travels_in_a_header() -> None:
    captured: list[httpx.Request] = []
    verifier = verifier_answering(200, reply("deliverable", "accepted_email"), captured)

    verifier.verify(EMAIL)

    (request,) = captured
    assert request.method == "GET"
    assert (
        str(request.url).split("?")[0]
        == VERIFY_URL
        == "https://api.usebouncer.com/v1.1/email/verify"
    )
    assert request.url.params["email"] == EMAIL
    assert request.url.params["timeout"] == "10"
    assert request.headers["x-api-key"] == KEY
    assert KEY not in str(request.url)


def test_it_is_an_email_verifier_with_a_name_and_the_cost_it_is_given() -> None:
    verifier = verifier_answering(200, reply("deliverable", "accepted_email"), cost="0.008")
    assert isinstance(verifier, EmailVerifier)
    assert verifier.name == "bouncer"
    assert verifier.cost_usd == Decimal("0.008")


@pytest.mark.parametrize(
    ("status_code", "body", "error"),
    [
        (
            429,
            {"status": 429, "error": "Too Many Requests", "message": "too many requests"},
            BouncerRateLimited,
        ),
        (
            402,
            {"status": "402", "error": "Payment Required", "message": "0 credits left"},
            BouncerOutOfCredits,
        ),
        (401, {"status": 401, "error": "Unauthorized"}, BouncerRefusedKey),
        (403, {"status": 403, "error": "Forbidden"}, BouncerRefusedKey),
        (500, {"error": "boom"}, BouncerUnavailable),
        (302, {}, BouncerUnavailable),
    ],
)
def test_an_error_status_raises_an_error_that_names_the_cause_and_nothing_else(
    status_code: int, body: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error) as caught:
        verifier_answering(status_code, body).verify(EMAIL)
    assert EMAIL not in str(caught.value)
    assert KEY not in str(caught.value)


def test_a_timeout_raises_unavailable_without_the_address_or_the_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    verifier = BouncerVerifier(httpx.Client(transport=httpx.MockTransport(handler)), KEY)

    with pytest.raises(BouncerUnavailable) as caught:
        verifier.verify(EMAIL)
    assert EMAIL not in str(caught.value)
    assert KEY not in str(caught.value)
    # The cause would carry the request, and with it the address: it is cut.
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    "body",
    [
        {"email": EMAIL, "status": "great", "reason": "accepted_email"},
        {"email": EMAIL, "reason": "accepted_email"},
        {"email": EMAIL, "status": None},
        ["deliverable"],
        "deliverable",
    ],
)
def test_a_reply_that_is_not_the_documented_one_is_a_bad_reply(body: Any) -> None:
    with pytest.raises(BouncerBadReply) as caught:
        verifier_answering(200, body).verify(EMAIL)
    assert EMAIL not in str(caught.value)


def test_a_reply_that_is_not_json_is_a_bad_reply() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>maintenance</html>")

    verifier = BouncerVerifier(httpx.Client(transport=httpx.MockTransport(handler)), KEY)
    with pytest.raises(BouncerBadReply):
        verifier.verify(EMAIL)


@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        (429, {"status": 429, "error": "Too Many Requests", "message": "too many requests"}),
        (402, {"status": "402", "error": "Payment Required", "message": "0 credits left"}),
    ],
)
def test_through_the_door_a_failed_check_reads_as_unknown_and_costs_nothing(
    status_code: int, body: dict[str, Any]
) -> None:
    recorder = FakeRecorder()
    verifier = verifier_answering(status_code, body)

    verdict = run_verifier(verifier, recorder, EMAIL)  # type: ignore[arg-type]

    assert verdict is Verification.UNKNOWN
    (row,) = recorder.rows
    assert (row["command"], row["model"], row["ok"]) == ("verify", "bouncer", False)
    assert row["cost_usd"] == Decimal(0)


def test_through_the_door_a_timeout_reads_as_unknown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    verifier = BouncerVerifier(httpx.Client(transport=httpx.MockTransport(handler)), KEY)
    recorder = FakeRecorder()

    assert run_verifier(verifier, recorder, EMAIL) is Verification.UNKNOWN  # type: ignore[arg-type]
    assert recorder.rows[0]["ok"] is False


def test_through_the_door_a_good_check_is_recorded_with_its_price() -> None:
    recorder = FakeRecorder()
    verifier = verifier_answering(200, reply("deliverable", "accepted_email"), cost="0.008")

    assert run_verifier(verifier, recorder, EMAIL) is Verification.DELIVERABLE  # type: ignore[arg-type]
    (row,) = recorder.rows
    assert (row["model"], row["ok"], row["cost_usd"]) == ("bouncer", True, Decimal("0.008"))


def test_neither_the_key_nor_the_address_reaches_a_log(caplog) -> None:
    answers = [
        (200, reply("deliverable", "accepted_email")),
        (429, {"status": 429, "error": "Too Many Requests", "message": "too many requests"}),
        (402, {"status": "402", "error": "Payment Required", "message": "0 credits left"}),
        (401, {"status": 401, "error": "Unauthorized", "message": f"bad key {KEY}"}),
        (200, {"email": EMAIL, "status": "great"}),
    ]
    with caplog.at_level(logging.DEBUG):
        for status_code, body in answers:
            run_verifier(verifier_answering(status_code, body), FakeRecorder(), EMAIL)  # type: ignore[arg-type]

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        timing_out = BouncerVerifier(httpx.Client(transport=httpx.MockTransport(handler)), KEY)
        run_verifier(timing_out, FakeRecorder(), EMAIL)  # type: ignore[arg-type]

    assert KEY not in caplog.text
    assert EMAIL not in caplog.text
    # The failures are told apart in the log by the name of their error.
    for name in ("BouncerRateLimited", "BouncerOutOfCredits", "BouncerRefusedKey"):
        assert name in caplog.text


def test_the_verifier_does_not_show_its_key() -> None:
    verifier = verifier_answering(200, reply("deliverable", "accepted_email"))
    assert KEY not in repr(verifier)
    assert KEY not in str(vars(verifier).keys())


def settings(**overrides: Any) -> Settings:
    return Settings(database_url=URL, _env_file=None, **overrides)


def test_build_verifier_builds_bouncer_with_the_key_and_the_configured_price() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    built = build_verifier(
        settings(
            email_verifier="bouncer",
            email_verifier_key=KEY,
            email_verifier_cost_usd="0.008",
        ),
        http=client,
    )
    assert isinstance(built, BouncerVerifier)
    assert built.cost_usd == Decimal("0.008")
    with pytest.raises(BouncerUnavailable):
        built.verify(EMAIL)


@pytest.mark.parametrize("key", [None, "", "   "])
def test_bouncer_without_its_key_is_refused_and_the_error_names_the_variable(key) -> None:
    with pytest.raises(ValueError) as caught:
        settings(email_verifier="bouncer", email_verifier_key=key)
    assert "NOD_EMAIL_VERIFIER_KEY" in str(caught.value)


def test_the_settings_error_never_echoes_the_key() -> None:
    with pytest.raises(ValueError) as caught:
        settings(email_verifier="mystery", email_verifier_key=KEY)
    assert KEY not in str(caught.value)
