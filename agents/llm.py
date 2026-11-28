"""Configurable LLM provider layer.

Agents never construct model clients themselves; they receive one from
`build_model_client()`. Adding a provider = registering one factory function.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from autogen_core.models import ChatCompletionClient, ModelFamily, ModelInfo
from autogen_ext.models.openai import OpenAIChatCompletionClient

from config import Settings, get_settings
from utils.logging_config import get_logger

log = get_logger(__name__)

# Used when the configured model name is not in AutoGen's built-in registry
# (newer OpenAI models, or OpenAI-compatible endpoints). Capabilities are the
# conservative minimum the agents need: plain text chat, no vision/tools.
FALLBACK_MODEL_INFO = ModelInfo(
    vision=False, function_calling=False, json_output=True,
    family=ModelFamily.UNKNOWN, structured_output=False, multiple_system_messages=True,
)


DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"


class LLMConfigurationError(RuntimeError):
    """Raised when the LLM cannot be configured (e.g. missing API key). User-facing."""


_KEY_CHARS = re.compile(r"[A-Za-z0-9_\-]")


def check_api_key_format(key: str) -> None:
    """Catch copy/paste damage (stray '/', quotes, spaces) with a message that never reveals the key."""
    bad = [i + 1 for i, c in enumerate(key) if not _KEY_CHARS.fullmatch(c)]
    if bad:
        raise LLMConfigurationError(
            f"The OpenAI API key contains {len(bad)} unexpected character(s) at position(s) "
            f"{', '.join(map(str, bad[:5]))} of {len(key)}. Re-paste the key into "
            "secrets/openai_api_key.txt as a single line (no quotes or extra characters).")


def _openai_factory(settings: Settings) -> ChatCompletionClient:
    if settings.openai_api_key is None:
        raise LLMConfigurationError(
            "OPENAI_API_KEY is not set. Paste your key into secrets/openai_api_key.txt.")
    check_api_key_format(settings.openai_api_key.get_secret_value())
    kwargs: dict = dict(
        model=settings.openai_model,
        api_key=settings.openai_api_key.get_secret_value(),
        temperature=settings.llm_temperature,
        seed=42,  # best-effort determinism on the provider side
        timeout=120,
        max_retries=2,
    )
    # Always explicit: otherwise the OpenAI SDK falls back to the OPENAI_BASE_URL environment variable, and an
    # empty value (e.g. `OPENAI_BASE_URL=` injected by Docker Compose env_file) breaks every request.
    kwargs["base_url"] = settings.openai_base_url or DEFAULT_OPENAI_BASE_URL
    try:
        return OpenAIChatCompletionClient(**kwargs)
    except ValueError as exc:
        if "model_info is required" not in str(exc):
            raise
        log.info("Model %r not in AutoGen registry; using fallback model_info", settings.openai_model)
        return OpenAIChatCompletionClient(**kwargs, model_info=FALLBACK_MODEL_INFO)


PROVIDERS: dict[str, Callable[[Settings], ChatCompletionClient]] = {
    "openai": _openai_factory,
}


def build_model_client(settings: Settings | None = None) -> ChatCompletionClient:
    settings = settings or get_settings()
    try:
        factory = PROVIDERS[settings.llm_provider]
    except KeyError as exc:
        raise LLMConfigurationError(f"Unknown LLM_PROVIDER {settings.llm_provider!r}. "
                                    f"Available: {', '.join(PROVIDERS)}") from exc
    return factory(settings)
