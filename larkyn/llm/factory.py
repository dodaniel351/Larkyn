"""Builds the AI backend that the settings ask for."""

from __future__ import annotations

from larkyn.config import LLMConfig
from larkyn.core.interfaces import LLMProvider


def build_llm(config: LLMConfig) -> LLMProvider:
    if config.provider == "ollama":
        from larkyn.llm.ollama_provider import OllamaNativeProvider

        return OllamaNativeProvider(
            endpoint=config.endpoint, timeout_s=config.timeout_s, think=config.think,
            keep_loaded=config.keep_loaded,
        )
    from larkyn.llm.openai_provider import OpenAIProvider

    return OpenAIProvider(
        endpoint=config.endpoint, api_key=config.api_key, timeout_s=config.timeout_s)
