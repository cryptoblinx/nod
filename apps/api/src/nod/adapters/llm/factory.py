"""The one place that turns settings into a model client."""

from urllib.parse import urlparse

from nod.adapters.llm.base import LLMClient
from nod.config import Settings

OPENAI_HOST = "api.openai.com"
DEFAULT_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "ollama": "http://127.0.0.1:11434/v1",
}


def build_llm_client(settings: Settings) -> LLMClient:
    """The client the settings name, or a ValueError when no provider is configured."""
    provider = settings.llm_provider
    if provider == "none":
        raise ValueError("no language model is configured: set NOD_LLM_PROVIDER")
    if provider == "anthropic":
        if settings.llm_api_key is None or not settings.llm_model:
            raise ValueError("NOD_LLM_PROVIDER=anthropic needs NOD_LLM_API_KEY and NOD_LLM_MODEL")
        # Imported here: the backend module is cheap, but the factory is imported by the CLI.
        from nod.adapters.llm.anthropic import AnthropicClient

        return AnthropicClient(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value(),
            model=settings.llm_model,
            cheap_model=settings.llm_cheap_model,
            price_strong=settings.llm_price_strong,
            price_cheap=settings.llm_price_cheap,
        )
    # openai and ollama speak the same chat-completions API; only the default URL and key differ.
    if not settings.llm_model:
        raise ValueError(f"NOD_LLM_PROVIDER={provider} needs NOD_LLM_MODEL")
    if provider == "openai" and settings.llm_api_key is None:
        raise ValueError("NOD_LLM_PROVIDER=openai needs NOD_LLM_API_KEY")
    from nod.adapters.http import shared_http_client
    from nod.adapters.llm.openai_compat import OpenAICompatClient

    base_url = settings.llm_base_url or DEFAULT_BASE_URLS[provider]
    own_api = (urlparse(base_url).hostname or "").lower() == OPENAI_HOST
    return OpenAICompatClient(
        base_url=base_url,
        max_tokens_field="max_completion_tokens" if own_api else "max_tokens",
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        cheap_model=settings.llm_cheap_model,
        price_strong=settings.llm_price_strong,
        price_cheap=settings.llm_price_cheap,
        http=shared_http_client(),
    )
