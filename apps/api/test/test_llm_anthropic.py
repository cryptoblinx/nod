import json
from decimal import Decimal

import httpx2
import pytest

from nod.adapters.llm.anthropic import AnthropicClient
from nod.adapters.llm.base import LLMBadReply, LLMError, LLMReply, LLMUnavailable, price_cost


def messages_json(text: str = "hello", **over: object) -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-test",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 12, "output_tokens": 34},
        **over,
    }


def make_client(
    captured: list[httpx2.Request] | None = None,
    *,
    cost: str | None = None,
    body: dict | None = None,
    status: int = 200,
    **kwargs: object,
) -> AnthropicClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if captured is not None:
            captured.append(request)
        headers = {} if cost is None else {"x-litellm-response-cost": cost}
        return httpx2.Response(status, json=body or messages_json(), headers=headers)

    options: dict = {
        "base_url": "https://llm.example.com",
        "api_key": "test-key",
        "model": "strong-model",
        "cheap_model": "cheap-model",
        "http_client": httpx2.Client(transport=httpx2.MockTransport(handler)),
    }
    return AnthropicClient(**{**options, **kwargs})


def complete(client: AnthropicClient, tier: str = "strong") -> LLMReply:
    return client.complete(
        tier=tier,  # type: ignore[arg-type]
        system="system text",
        user="user text",
        max_tokens=300,
        task="draft_email",
        task_id="42",
    )


def test_strong_and_cheap_tiers_send_the_configured_models() -> None:
    captured: list[httpx2.Request] = []
    client = make_client(captured)
    complete(client, "strong")
    complete(client, "cheap")
    assert [json.loads(r.content)["model"] for r in captured] == ["strong-model", "cheap-model"]
    request = captured[0]
    body = json.loads(request.content)
    assert body["system"] == "system text"
    assert body["messages"] == [{"role": "user", "content": "user text"}]
    assert request.headers["authorization"] == "Bearer test-key"
    assert request.url.host == "llm.example.com"


def test_the_cheap_model_defaults_to_the_strong_one() -> None:
    captured: list[httpx2.Request] = []
    complete(make_client(captured, cheap_model=None), "cheap")
    assert json.loads(captured[0].content)["model"] == "strong-model"


def test_no_metadata_is_sent() -> None:
    captured: list[httpx2.Request] = []
    complete(make_client(captured))
    body = json.loads(captured[0].content)
    assert set(body) == {"model", "max_tokens", "system", "messages"}


def test_reply_without_cost_header_has_cost_from_price() -> None:
    client = make_client(
        price_strong=(Decimal("3"), Decimal("15")),
        body=messages_json(usage={"input_tokens": 1000, "output_tokens": 500}),
    )
    assert complete(client).cost_usd == Decimal("0.0105")


def test_the_cheap_tier_uses_the_cheap_price() -> None:
    client = make_client(
        price_strong=(Decimal("3"), Decimal("15")),
        price_cheap=(Decimal("1"), Decimal("2")),
        body=messages_json(usage={"input_tokens": 1000, "output_tokens": 500}),
    )
    assert complete(client, "cheap").cost_usd == Decimal("0.002")


def test_reply_without_cost_header_and_no_price_has_cost_none() -> None:
    reply = complete(make_client())
    assert reply == LLMReply(
        text="hello",
        model="claude-test",
        input_tokens=12,
        output_tokens=34,
        cost_usd=None,
        stop_reason="end_turn",
    )


def test_litellm_cost_header_still_wins_when_present() -> None:
    client = make_client(cost="0.002", price_strong=(Decimal("3"), Decimal("15")))
    assert complete(client).cost_usd == Decimal("0.002")


@pytest.mark.parametrize("cost", ["", "abc", "-0.5", "nan", "inf"])
def test_an_invalid_cost_header_falls_back_to_the_price(cost: str) -> None:
    assert complete(make_client(cost=cost)).cost_usd is None
    priced = make_client(cost=cost, price_strong=(Decimal("1"), Decimal("1")))
    assert complete(priced).cost_usd == Decimal("0.000046")


def test_a_reply_without_usage_has_zero_tokens() -> None:
    body = messages_json()
    del body["usage"]
    reply = complete(make_client(body=body))
    assert (reply.input_tokens, reply.output_tokens, reply.cost_usd) == (0, 0, None)


def test_a_reply_without_usage_and_a_price_has_no_cost() -> None:
    body = messages_json()
    del body["usage"]
    reply = complete(make_client(body=body, price_strong=(Decimal("3"), Decimal("15"))))
    assert (reply.input_tokens, reply.output_tokens, reply.cost_usd) == (0, 0, None)


@pytest.mark.parametrize("status", [500, 502, 429, 401])
def test_5xx_and_refusals_raise_llm_unavailable(status: int) -> None:
    client = make_client(
        status=status, body={"type": "error", "error": {"type": "x", "message": "m"}}
    )
    with pytest.raises(LLMUnavailable) as caught:
        complete(client)
    assert isinstance(caught.value, LLMError)
    assert caught.value.__cause__ is not None


def test_a_timeout_raises_llm_unavailable() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    client = AnthropicClient(
        base_url="https://llm.example.com",
        api_key="k",
        model="m",
        http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )
    with pytest.raises(LLMUnavailable):
        complete(client)


def test_empty_content_raises_llm_bad_reply() -> None:
    with pytest.raises(LLMBadReply):
        complete(make_client(body=messages_json(content=[])))


def test_empty_text_carries_the_billed_reply_on_the_exception() -> None:
    client = make_client(body=messages_json(content=[], stop_reason="max_tokens"), cost="0.01")
    with pytest.raises(LLMBadReply) as caught:
        complete(client)
    reply = caught.value.reply
    assert reply is not None
    assert (reply.input_tokens, reply.output_tokens, reply.cost_usd) == (12, 34, Decimal("0.01"))
    assert reply.model == "claude-test"


def test_a_body_that_is_not_a_messages_response_raises_llm_bad_reply() -> None:
    with pytest.raises(LLMBadReply):
        complete(make_client(body={"hello": "world"}))


def test_the_default_base_url_is_anthropic() -> None:
    client = AnthropicClient(base_url=None, api_key="k", model="m")
    assert str(client._client.base_url).startswith("https://api.anthropic.com")


def test_client_sets_a_timeout_of_120_seconds() -> None:
    assert make_client()._client.timeout.read == 120


def test_client_takes_its_timeout_from_the_argument() -> None:
    client = AnthropicClient(base_url="https://x.example.com", api_key="k", model="m", timeout=7)
    assert client._client.timeout.read == 7


def test_a_reply_cut_at_max_tokens_is_logged_as_a_warning(caplog) -> None:
    """Current models always think, and thinking counts against max_tokens."""
    client = make_client(body=messages_json("Subject: half", stop_reason="max_tokens"))
    with caplog.at_level("WARNING", logger="nod.llm"):
        reply = complete(client)

    assert reply.stop_reason == "max_tokens"
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("max_tokens" in w and "task_id=42" in w for w in warnings), warnings
    assert all("half" not in w for w in warnings)  # never the model's text


def test_price_cost_is_per_million_tokens_and_none_without_a_price() -> None:
    assert price_cost(None, 10, 10) is None
    assert price_cost((Decimal("3"), Decimal("15")), 1_000_000, 1_000_000) == Decimal("18")


def test_every_model_call_leaves_room_for_thinking() -> None:
    from nod.adapters import classifier_llm, contacts_web
    from nod.domain.drafting import drafter

    assert drafter.DRAFT_MAX_TOKENS >= 8000
    assert drafter.HUMANIZE_MAX_TOKENS >= 8000
    assert classifier_llm.MAX_TOKENS >= 4000
    assert contacts_web.MAX_TOKENS >= 4000
