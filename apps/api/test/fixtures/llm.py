"""An Ollama-configured language model that answers from a script and reports no usage."""

import httpx

from nod.adapters.llm.factory import build_llm_client
from nod.adapters.llm.openai_compat import OpenAICompatClient
from nod.config import Settings


def ollama_settings(**values: object) -> Settings:
    return Settings(
        database_url="postgresql+psycopg://u@localhost/x",
        llm_provider="ollama",
        llm_model="llama-test",
        _env_file=None,
        **values,
    )


def ollama_client(replies: list[str]) -> tuple[OpenAICompatClient, list[httpx.Request]]:
    """The client the factory builds for Ollama, with the network replaced by a script."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        text = replies[min(len(seen), len(replies)) - 1]
        # No `usage` and no `model`: what a bare Ollama server may send.
        return httpx.Response(
            200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
        )

    client = build_llm_client(ollama_settings())
    assert isinstance(client, OpenAICompatClient)
    client._http = httpx.Client(transport=httpx.MockTransport(handler))
    return client, seen
