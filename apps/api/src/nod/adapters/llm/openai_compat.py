"""The OpenAI chat-completions backend, which OpenAI, Ollama, vLLM and most proxies speak.

One POST to `{base_url}/chat/completions` over the shared httpx client. The key is sent as a
bearer token only when one is configured (a local Ollama has none). A provider that reports no
usage (Ollama, some proxies) gives 0 tokens and an unknown cost; the cost is otherwise the
configured price. Errors carry the status code at most, never provider output or the key.
"""

import logging
from decimal import Decimal
from typing import Any

import httpx
from pydantic import SecretStr

from nod.adapters.llm.base import LLMBadReply, LLMReply, LLMUnavailable, Tier, price_cost
from nod.constants import LLM_TIMEOUT_SECONDS

log = logging.getLogger("nod.llm")

LENGTH_STOP = "length"
UNAUTHORIZED = (401, 403)

Price = tuple[Decimal, Decimal]


def _count(usage: Any, field: str) -> int:
    value = usage.get(field) if isinstance(usage, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


class OpenAICompatClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr | None,
        model: str,
        cheap_model: str | None = None,
        price_strong: Price | None = None,
        price_cheap: Price | None = None,
        http: httpx.Client,
        max_tokens_field: str = "max_tokens",
    ) -> None:
        # OpenAI's own API wants `max_completion_tokens` (reasoning models refuse `max_tokens`);
        # every other compatible server still speaks `max_tokens`.
        self._max_tokens_field = max_tokens_field
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._key = api_key
        self._http = http
        self._models: dict[Tier, str] = {"strong": model, "cheap": cheap_model or model}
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
        headers = {}
        if self._key is not None:
            headers["Authorization"] = f"Bearer {self._key.get_secret_value()}"
        body = {
            "model": self._models[tier],
            self._max_tokens_field: max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        try:
            response = self._http.post(
                self._url, json=body, headers=headers, timeout=LLM_TIMEOUT_SECONDS
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # Only the cause's type travels: its message may carry the URL or provider output.
            raise LLMUnavailable(f"the model call failed: {type(exc).__name__}") from exc
        self._check_status(response.status_code)
        try:
            reply = self._reply(response, tier)
        except LLMBadReply as exc:
            if exc.reply is not None:  # billed but empty: still a logged, counted call
                self._log_reply(exc.reply, task, task_id, max_tokens)
            raise
        self._log_reply(reply, task, task_id, max_tokens)
        return reply

    @staticmethod
    def _check_status(status: int) -> None:
        if status in UNAUTHORIZED:
            raise LLMUnavailable(
                f"the model provider refused the key (HTTP {status}): check NOD_LLM_API_KEY"
            )
        if status >= 400:
            raise LLMUnavailable(f"the model call failed: HTTP {status}")

    def _reply(self, response: httpx.Response, tier: Tier) -> LLMReply:
        try:
            data = response.json()
            choice = data["choices"][0]
            content = choice["message"]["content"]
            stop_reason = choice.get("finish_reason")
            reply_model = data.get("model")
            usage = data.get("usage")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMBadReply("the reply is not a chat completion") from exc
        text = content if isinstance(content, str) else ""
        has_usage = isinstance(usage, dict)
        input_tokens = _count(usage, "prompt_tokens")
        output_tokens = _count(usage, "completion_tokens")
        # Only a real token count times a price is a cost: no usage means an unknown one.
        has_tokens = has_usage and (input_tokens > 0 or output_tokens > 0)
        cost = price_cost(self._prices[tier], input_tokens, output_tokens) if has_tokens else None
        reply = LLMReply(
            text=text,
            model=reply_model
            if isinstance(reply_model, str) and reply_model
            else self._models[tier],
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            stop_reason=stop_reason if isinstance(stop_reason, str) else None,
        )
        if not text.strip():
            # The model may have been billed: the exception carries the reply so it is kept.
            raise LLMBadReply("the reply has no text", reply=reply)
        return reply

    @staticmethod
    def _log_reply(reply: LLMReply, task: str, task_id: str, max_tokens: int) -> None:
        if reply.stop_reason == LENGTH_STOP:
            # A cut reply is a limit too low, not a model that cannot follow the format.
            # Never the text.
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
