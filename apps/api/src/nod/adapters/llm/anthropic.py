"""The Anthropic Messages backend (also what a LiteLLM-style proxy speaks).

The SDK is imported when the client is built, never at module import: `nod.cli` stays light and
an install that does not use this provider never loads it. The cost is the proxy's
x-litellm-response-cost header when present and valid, else the configured price, else unknown.
"""

import logging
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from nod.adapters.llm.base import LLMBadReply, LLMReply, LLMUnavailable, Tier, price_cost
from nod.constants import LLM_TIMEOUT_SECONDS

if TYPE_CHECKING:
    import httpx2

log = logging.getLogger("nod.llm")

DEFAULT_BASE_URL = "https://api.anthropic.com"
COST_HEADER = "x-litellm-response-cost"
MAX_TOKENS_STOP = "max_tokens"

Price = tuple[Decimal, Decimal]


def _header_cost(raw: str | None) -> Decimal | None:
    """The proxy's cost header, or None when it is absent or not a cost."""
    if raw is None:
        return None
    try:
        cost = Decimal(raw.strip())
    except InvalidOperation:
        return None
    return cost if cost.is_finite() and cost >= 0 else None


class AnthropicClient:
    def __init__(
        self,
        *,
        base_url: str | None,
        api_key: str,
        model: str,
        cheap_model: str | None = None,
        price_strong: Price | None = None,
        price_cheap: Price | None = None,
        http_client: "httpx2.Client | None" = None,
        timeout: float = LLM_TIMEOUT_SECONDS,
    ) -> None:
        # Imported here on purpose (lazy SDK). The SDK builds on httpx2, a fork of httpx.
        import anthropic
        import httpx2

        self._anthropic = anthropic
        self._client = anthropic.Anthropic(
            base_url=base_url or DEFAULT_BASE_URL,
            api_key=api_key,
            max_retries=0,
            timeout=httpx2.Timeout(timeout),
            http_client=http_client,
        )
        cheap = cheap_model or model
        self._models: dict[Tier, str] = {"strong": model, "cheap": cheap}
        self._prices: dict[Tier, Price | None] = {"strong": price_strong, "cheap": price_cheap}

    def complete(
        self,
        *,
        tier: Tier,
        system: str,
        user: str,
        max_tokens: int,
        task: str,
        task_id: str,
    ) -> LLMReply:
        try:
            raw = self._client.messages.with_raw_response.create(
                model=self._models[tier],
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        except self._anthropic.APIError as exc:
            # Only the cause's type travels: its message may carry provider output.
            raise LLMUnavailable(f"the model call failed: {type(exc).__name__}") from exc
        try:
            reply = self._reply(raw, tier)
        except LLMBadReply as exc:
            if exc.reply is not None:  # billed but empty: still a logged, counted call
                self._log_reply(exc.reply, task, task_id, max_tokens)
            raise
        self._log_reply(reply, task, task_id, max_tokens)
        return reply

    @staticmethod
    def _log_reply(reply: LLMReply, task: str, task_id: str, max_tokens: int) -> None:
        if reply.stop_reason == MAX_TOKENS_STOP:
            # Current models always think and the thinking counts against max_tokens: a cut
            # reply is a limit too low, not a model that cannot follow the format. Never the text.
            log.warning(
                "llm reply cut at max_tokens task=%s task_id=%s max_tokens=%d tokens_out=%d",
                task,
                task_id,
                max_tokens,
                reply.output_tokens,
            )
        log.info(
            "llm call task=%s task_id=%s tokens_in=%d tokens_out=%d cost_usd=%s",
            task,
            task_id,
            reply.input_tokens,
            reply.output_tokens,
            reply.cost_usd,
        )

    def _reply(self, raw: Any, tier: Tier) -> LLMReply:
        cost_header = raw.headers.get(COST_HEADER)
        try:
            # A malformed 2xx body surfaces as JSONDecodeError (ValueError) when it is not JSON,
            # as a str when it is not JSON-typed, and as None fields (TypeError, AttributeError)
            # when the JSON is not a Message. The message never carries the body.
            message = raw.parse()
            text = "".join(block.text for block in message.content if block.type == "text")
            reply_model = message.model
            # A provider may send no usage at all (Ollama, some proxies): tokens are then 0.
            usage = getattr(message, "usage", None)
            input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
            output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
            stop_reason = message.stop_reason
        except (ValueError, TypeError, AttributeError) as exc:
            raise LLMBadReply("the reply is not a Messages response") from exc
        cost = _header_cost(cost_header)
        if cost is None and (input_tokens > 0 or output_tokens > 0):  # no usage: unknown cost
            cost = price_cost(self._prices[tier], input_tokens, output_tokens)
        reply = LLMReply(
            text=text,
            model=reply_model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            stop_reason=stop_reason,
        )
        if not text.strip():
            # The model was billed: the exception carries the reply so the recorder keeps it.
            raise LLMBadReply("the reply has no text", reply=reply)
        return reply
