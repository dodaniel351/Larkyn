"""Builds the AI backends: the one on this PC that the settings ask for, and the cloud
services the user can connect."""

from __future__ import annotations

from larkyn.accounts import Accounts
from larkyn.config import LLMConfig
from larkyn.core.interfaces import LLMProvider
from larkyn.llm.chatgpt import ChatGPT
from larkyn.llm.claude import Claude
from larkyn.llm.cloud import CloudService
from larkyn.llm.gemini import Gemini
from larkyn.llm.grok import Grok


def build_services() -> tuple[CloudService, ...]:
    accounts = Accounts()
    return ChatGPT(accounts), Claude(accounts), Gemini(accounts), Grok(accounts)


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
