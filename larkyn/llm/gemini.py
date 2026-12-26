"""AI cleanup with Gemini, through an API key.

Google doesn't let other apps use a Gemini plan directly, except for a few it names. But
Google AI Pro and Ultra include API credits every month, and those can be used here:
https://aistudio.google.com/learn/claim-google-ai-plan-credits-in-ai-studio
"""

from __future__ import annotations

import re
import threading
import time

from larkyn.core.interfaces import ModelParams, Msg
from larkyn.llm.cloud import KeyService, http_client
from larkyn.llm.errors import LLMError
from larkyn.llm.openai_provider import _clean

_API = "https://generativelanguage.googleapis.com/v1beta/openai/"
# Gemini 3.5 Flash-Lite, Gemini 4 Neon. The list also has models that draw, speak or listen.
_WRITES = re.compile(r"gemini-(?:\d+(?:\.\d+)?-)?(?!live|transcribe|decision|embedding)"
                     r"[a-z]+(?:-lite)?(?:-preview)?$")


class Gemini(KeyService):
    key, name, company = "gemini", "Gemini", "Google"
    default_model = "gemini-3.5-flash-lite"
    usage_url = "https://aistudio.google.com/spend"

    def __init__(self, accounts, transport=None) -> None:
        super().__init__(accounts, transport)
        self._must_think: set[str] = set()  # models that refuse to think almost nothing

    def _make_client(self, key: str):
        from openai import OpenAI

        http = http_client(self._transport)
        client = OpenAI(api_key=key, base_url=_API, max_retries=0, timeout=http.timeout,
                        http_client=http)
        client.organization = client.project = None  # the environment may name some, for OpenAI
        return client

    def _list(self, client) -> list[tuple[str, str]]:
        import httpx2
        from openai import OpenAIError

        try:
            ids = [model.id.removeprefix("models/") for model in client.models.list()]
        except (OpenAIError, httpx2.HTTPError) as exc:
            raise self.explain(exc) from exc
        names = {name: name.replace("-", " ").title().replace("Flash Lite", "Flash-Lite")
                 for name in ids if _WRITES.match(name)}
        return list(names.items())

    def rewrite(self, messages: list[Msg], params: ModelParams,
                cancel: threading.Event | None = None) -> str:
        import httpx2
        from openai import BadRequestError, OpenAIError

        question = {
            "model": params.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        create = self._get_client().chat.completions.create
        effort = "low" if params.model in self._must_think else "minimal"
        try:
            try:
                reply = create(**question, reasoning_effort=effort)
            except BadRequestError as exc:
                if effort == "low" or _about_the_key(exc):
                    raise
                reply = create(**question, reasoning_effort="low")
                self._must_think.add(params.model)
        except (OpenAIError, httpx2.HTTPError) as exc:
            raise self.explain(exc) from exc
        self._used = time.monotonic()
        if not reply.choices or reply.choices[0].finish_reason == "content_filter":
            raise self.declined()
        if reply.choices[0].finish_reason != "stop":
            raise self.cut_off()
        return _clean(reply.choices[0].message.content or "")

    def explain(self, exc: Exception) -> LLMError:
        return self.wants_sign_in() if _about_the_key(exc) else super().explain(exc)


def _about_the_key(exc: Exception) -> bool:
    """Google answers 400 to a wrong key and 403 to a blocked one, where others say 401."""
    said = str(getattr(exc, "body", "")).lower()  # the exception's own text leaves this out
    return getattr(exc, "status_code", None) in (400, 403) and "api key" in said
