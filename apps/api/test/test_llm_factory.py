import httpx
import pytest

from nod.adapters.llm.factory import build_llm_client
from nod.adapters.llm.openai_compat import OpenAICompatClient
from nod.config import Settings

DB = "postgresql+psycopg://u@localhost/x"


def settings(**values: object) -> Settings:
    return Settings(database_url=DB, _env_file=None, **values)


def captured_post(client: OpenAICompatClient) -> httpx.Request:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
        )

    client._http.close()  # the real client the factory made, never used here
    client._http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        client.complete(
            tier="strong", system="s", user="u", max_tokens=10, task="draft", task_id="1"
        )
    finally:
        client._http.close()
    return seen[0]


def test_factory_builds_ollama_without_a_key_on_the_local_default_url() -> None:
    client = build_llm_client(settings(llm_provider="ollama", llm_model="llama3"))
    assert isinstance(client, OpenAICompatClient)
    request = captured_post(client)
    assert str(request.url) == "http://127.0.0.1:11434/v1/chat/completions"
    assert "authorization" not in request.headers


def test_factory_builds_openai_on_the_default_url_with_the_key() -> None:
    client = build_llm_client(settings(llm_provider="openai", llm_model="m", llm_api_key="sk-test"))
    assert isinstance(client, OpenAICompatClient)
    request = captured_post(client)
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"


def test_a_base_url_setting_overrides_the_default() -> None:
    client = build_llm_client(
        settings(llm_provider="ollama", llm_model="m", llm_base_url="http://box:9999/v1")
    )
    assert str(captured_post(client).url) == "http://box:9999/v1/chat/completions"


def test_openai_needs_a_key_at_startup() -> None:
    with pytest.raises(ValueError, match="NOD_LLM_API_KEY"):
        settings(llm_provider="openai", llm_model="m")


def test_the_factory_refuses_a_missing_model() -> None:
    with pytest.raises(ValueError, match="NOD_LLM_MODEL"):
        build_llm_client(settings(llm_provider="ollama"))


def sent_body(client: OpenAICompatClient) -> dict:
    import json

    return json.loads(captured_post(client).content)


def test_openai_own_api_sends_max_completion_tokens() -> None:
    client = build_llm_client(settings(llm_provider="openai", llm_model="m", llm_api_key="k"))
    body = sent_body(client)  # type: ignore[arg-type]
    assert body["max_completion_tokens"] == 10
    assert "max_tokens" not in body


def test_ollama_and_other_compatible_urls_keep_max_tokens() -> None:
    for values in (
        {"llm_provider": "ollama"},
        {"llm_provider": "openai", "llm_api_key": "k", "llm_base_url": "https://proxy.example/v1"},
    ):
        client = build_llm_client(settings(llm_model="m", **values))
        body = sent_body(client)  # type: ignore[arg-type]
        assert body["max_tokens"] == 10
        assert "max_completion_tokens" not in body
