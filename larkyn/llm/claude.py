"""AI cleanup with Claude, through an API key.

Anthropic doesn't let other apps sign in with a Claude plan. But the Max, Ultra and Team
plans include API credits every month, and those can be used here:
https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers
"""

from __future__ import annotations

import threading
import time

from larkyn.core.interfaces import ModelParams, Msg
from larkyn.llm.cloud import KeyService, http_client
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.openai_provider import _clean

_API = "https://api.anthropic.com"
# Room for the longest dictation, and for the thinking that comes before the answer.
_MAX_TOKENS = 16000
# These can hand a request they decline to another Claude model within the same call.
_FALLBACK = "server-side-fallback-2026-07-01"
_WITH_FALLBACK = ("claude-opus-5", "claude-fable-5-", "claude-sonnet-5-5", "claude-sonnet-5-6")


class Claude(KeyService):
    key, name, company = "claude", "Claude", "Anthropic"
    default_model = "claude-opus-5-6"
    usage_url = "https://platform.claude.com/spending/billing"

    def _make_client(self, key: str):
        from anthropic import Anthropic

        http = http_client(self._transport)
        return Anthropic(api_key=key, base_url=_API, max_retries=0, timeout=http.timeout,
                         http_client=http)

    def _list(self, client) -> list[tuple[str, str]]:
        import httpx2
        from anthropic import AnthropicError

        try:
            # Only those that can be asked to keep their thinking short.
            return [(model.id, model.display_name) for model in client.models.list()
                    if model.capabilities and model.capabilities.effort.supported]
        except (AnthropicError, httpx2.HTTPError) as exc:
            raise self.explain(exc) from exc

    def rewrite(self, messages: list[Msg], params: ModelParams,
                cancel: threading.Event | None = None) -> str:
        import httpx2
        from anthropic import AnthropicError

        question = {
            "model": params.model, "max_tokens": _MAX_TOKENS, "system": messages[0].content,
            "messages": [{"role": m.role, "content": m.content} for m in messages[1:]],
            "output_config": {"effort": "low"},  # a cleanup needs little thought
        }
        if params.model.startswith(_WITH_FALLBACK):
            question.update(betas=[_FALLBACK], fallbacks="default")
        self._used = float("-inf")  # an answer that isn't read to its end costs the connection
        try:
            with self._get_client().beta.messages.stream(**question) as stream:
                for _event in stream:
                    if cancel is not None and cancel.is_set():
                        raise RewriteCancelled
                answer = stream.get_final_message()
        except (AnthropicError, httpx2.HTTPError) as exc:
            raise self.explain(exc) from exc
        self._used = time.monotonic()
        if answer.stop_reason == "refusal":
            raise self.declined()
        if answer.stop_reason != "end_turn":
            raise self.cut_off()
        return _clean("".join(block.text for block in answer.content if block.type == "text"))

    def explain(self, exc: Exception) -> LLMError:
        if "credit balance" in str(exc).lower():  # can come as 400 instead of 402
            return self.used_up()
        return super().explain(exc)
