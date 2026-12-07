"""The one language-model seam: what every backend returns and which errors callers handle.

Callers ask for a tier (`strong` writes and humanizes, `cheap` classifies and extracts); the
backend maps the tier to the operator's configured model. Logs carry ids, the task, token counts
and the cost. Never a prompt, a reply, lead data or a key.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

Tier = Literal["strong", "cheap"]
TOKENS_PER_PRICE_UNIT = Decimal(1_000_000)  # prices are USD per million tokens


class LLMError(Exception):
    """A model call that gave no usable answer. Callers catch this one type.

    `reply` is set when the provider answered and billed the call but the answer is unusable
    (a thinking model cut at max_tokens): the recorder keeps that call's tokens and cost.
    """

    reply: "LLMReply | None" = None

    def __init__(self, message: str = "", *, reply: "LLMReply | None" = None) -> None:
        super().__init__(message)
        self.reply = reply


class LLMUnavailable(LLMError):
    """Network failure, timeout, 429, 5xx, or the provider refused our key."""


class LLMBadReply(LLMError):
    """The provider answered 2xx but the body has no usable text."""


@dataclass(frozen=True)
class LLMReply:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None  # None: the provider reported none and no price is configured
    stop_reason: str | None = None  # max_tokens: the reply was cut, thinking included


class LLMClient(Protocol):
    def complete(
        self,
        *,
        tier: Tier,
        system: str,
        user: str,
        max_tokens: int,
        task: str,
        task_id: str,
    ) -> LLMReply: ...


def price_cost(
    price: tuple[Decimal, Decimal] | None, input_tokens: int, output_tokens: int
) -> Decimal | None:
    """USD for a call from a (input, output) price per million tokens; None without a price."""
    if price is None:
        return None
    per_input, per_output = price
    return (per_input * input_tokens + per_output * output_tokens) / TOKENS_PER_PRICE_UNIT
