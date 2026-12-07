import json
import logging
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from nod.adapters.llm.base import LLMBadReply, LLMError, LLMReply, LLMUnavailable
from nod.adapters.llm.openai_compat import OpenAICompatClient

KEY = "sk-secret-value"


def chat_json(text: str | None = "hello", **over: object) -> dict:
    return {
        "id": "chatcmpl-1",
        "model": "served-model",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 34},
        **over,
    }


def make_client(
    captured: list[httpx.Request] | None = None,
    *,
    body: object = None,
    status: int = 200,
    error: Exception | None = None,
    **kwargs: object,
) -> OpenAICompatClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        if error is not None:
            raise error
        payload = chat_json() if body is None else body
        return httpx.Response(status, json=payload)

    options: dict = {
        "base_url": "https://llm.example.com/v1",
        "api_key": SecretStr(KEY),
        "model": "strong-model",
        "cheap_model": "cheap-model",
        "price_strong": None,
        "price_cheap": None,
        "http": httpx.Client(transport=httpx.MockTransport(handler)),
    }
    return OpenAICompatClient(**{**options, **kwargs})


def complete(client: OpenAICompatClient, tier: str = "strong") -> LLMReply:
    return client.complete(
        tier=tier,  # type: ignore[arg-type]
        system="be brief",
        user="say hi",
        max_tokens=100,
        task="draft",
        task_id="t-1",
    )


def test_posts_chat_completions_with_system_and_user_messages() -> None:
    seen: list[httpx.Request] = []
    reply = complete(make_client(seen))
    assert reply.text == "hello"
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == "https://llm.example.com/v1/chat/completions"
    body = json.loads(request.content)
    assert body["model"] == "strong-model"
    assert body["max_tokens"] == 100
    assert body["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "say hi"},
    ]


def test_openai_own_api_gets_max_completion_tokens() -> None:
    seen: list[httpx.Request] = []
    complete(make_client(seen, max_tokens_field="max_completion_tokens"))
    body = json.loads(seen[0].content)
    assert body["max_completion_tokens"] == 100
    assert "max_tokens" not in body


def test_missing_usage_with_a_price_gives_no_cost() -> None:
    body = chat_json(usage={})
    reply = complete(make_client(body=body, price_strong=(Decimal("3"), Decimal("15"))))
    assert (reply.input_tokens, reply.output_tokens, reply.cost_usd) == (0, 0, None)


def test_the_cheap_tier_uses_the_cheap_model() -> None:
    seen: list[httpx.Request] = []
    complete(make_client(seen), tier="cheap")
    assert json.loads(seen[0].content)["model"] == "cheap-model"


@pytest.mark.parametrize("base", ["https://h/v1/", "https://h/v1"])
def test_the_base_url_is_joined_without_doubling_slashes(base: str) -> None:
    seen: list[httpx.Request] = []
    complete(make_client(seen, base_url=base))
    assert str(seen[0].url) == "https://h/v1/chat/completions"


def test_bearer_key_is_sent_only_when_configured() -> None:
    with_key: list[httpx.Request] = []
    complete(make_client(with_key))
    assert with_key[0].headers["authorization"] == f"Bearer {KEY}"
    without: list[httpx.Request] = []
    complete(make_client(without, api_key=None))
    assert "authorization" not in without[0].headers


def test_usage_maps_to_tokens_and_price_gives_cost() -> None:
    client = make_client(price_strong=(Decimal("3"), Decimal("15")))
    reply = complete(client)
    assert (reply.input_tokens, reply.output_tokens) == (12, 34)
    assert reply.cost_usd == (Decimal(3) * 12 + Decimal(15) * 34) / Decimal(1_000_000)
    assert reply.model == "served-model"


def test_the_cost_is_unknown_without_a_price() -> None:
    assert complete(make_client()).cost_usd is None


def test_missing_usage_gives_zero_tokens_and_no_cost() -> None:
    body = chat_json()
    del body["usage"]
    reply = complete(make_client(body=body, price_strong=(Decimal("3"), Decimal("15"))))
    assert (reply.input_tokens, reply.output_tokens) == (0, 0)
    assert reply.cost_usd is None


def test_the_model_falls_back_to_the_requested_one() -> None:
    body = chat_json()
    del body["model"]
    assert complete(make_client(body=body)).model == "strong-model"


def test_finish_reason_length_returns_text_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    body = chat_json("cut off")
    body["choices"][0]["finish_reason"] = "length"
    with caplog.at_level(logging.INFO, logger="nod.llm"):
        reply = complete(make_client(body=body))
    assert reply.text == "cut off"
    assert reply.stop_reason == "length"
    assert "cut at max_tokens" in caplog.text
    assert "cut off" not in caplog.text


def test_a_call_is_logged_without_prompt_or_reply(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="nod.llm"):
        complete(make_client())
    assert "task=draft" in caplog.text
    assert "tokens_in=12" in caplog.text
    assert "hello" not in caplog.text and "say hi" not in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize(
    "body",
    [
        {"choices": []},
        {},
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"message": {"content": "   "}}]},
        {"choices": ["nope"]},
        {"choices": [{"message": None}]},
        ["not", "an", "object"],
    ],
)
def test_empty_or_missing_choice_raises_bad_reply(body: object) -> None:
    with pytest.raises(LLMBadReply):
        complete(make_client(body=body))


def test_a_non_json_2xx_body_raises_bad_reply() -> None:
    client = make_client(
        http=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>"))
        )
    )
    with pytest.raises(LLMBadReply):
        complete(client)


def test_a_billed_empty_reply_keeps_its_tokens_and_cost() -> None:
    client = make_client(body=chat_json(None), price_strong=(Decimal("1"), Decimal("1")))
    with pytest.raises(LLMBadReply) as caught:
        complete(client)
    kept = caught.value.reply
    assert kept is not None
    assert (kept.input_tokens, kept.output_tokens) == (12, 34)
    assert kept.cost_usd == Decimal(46) / Decimal(1_000_000)


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_429_5xx_raise_unavailable(status: int) -> None:
    with pytest.raises(LLMUnavailable):
        complete(make_client(status=status, body={"error": {"message": "secret prompt echo"}}))


@pytest.mark.parametrize(
    "error",
    [httpx.ReadTimeout("slow"), httpx.ConnectError("refused"), httpx.RemoteProtocolError("eof")],
)
def test_timeout_and_connection_errors_raise_unavailable(error: Exception) -> None:
    with pytest.raises(LLMUnavailable):
        complete(make_client(error=error))


def test_an_invalid_base_url_raises_unavailable() -> None:
    with pytest.raises(LLMUnavailable):
        complete(make_client(base_url="http://[::1"))


def test_errors_never_carry_provider_output_or_the_key() -> None:
    with pytest.raises(LLMError) as caught:
        complete(make_client(status=500, body={"error": {"message": "echo say hi"}}))
    assert "echo" not in str(caught.value) and KEY not in str(caught.value)


@pytest.mark.parametrize("status", [401, 403])
def test_401_raises_unavailable_with_a_message_that_names_the_key_setting(status: int) -> None:
    with pytest.raises(LLMUnavailable) as caught:
        complete(make_client(status=status))
    assert "NOD_LLM_API_KEY" in str(caught.value)
    assert KEY not in str(caught.value)


def test_a_400_is_unavailable_with_the_status_only() -> None:
    with pytest.raises(LLMUnavailable, match="400"):
        complete(make_client(status=400, body={"error": {"message": "bad model say hi"}}))
