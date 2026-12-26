"""LLM rewrite via any OpenAI-compatible chat endpoint.

Default target is Ollama at http://localhost:11434/v1 serving gemma4:e2b-it-qat,
but the same code works against LM Studio, llama.cpp, vLLM, OpenAI, etc. — only
the endpoint/model/key change (spec: swappable, no code changes).
"""

from __future__ import annotations

import re
import threading

from larkyn.core.interfaces import LLMProvider, ModelParams, Msg
from larkyn.llm.errors import LLMError

# Safety net for models that inline chain-of-thought in the content field.
# (gemma4 returns it in a separate field, which is never used: it isn't the answer.)
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"</?dictation>", re.IGNORECASE)
_QUOTES = {'"': '"', "'": "'", "“": "”"}


def _clean(text: str) -> str:
    text = _TAG_RE.sub("", _THINK_RE.sub("", text or "")).strip()
    # Some models wrap the whole answer in quotes despite instructions not to.
    # Quotes further inside mean the text itself is a quotation: leave it.
    if len(text) >= 2 and _QUOTES.get(text[0]) == text[-1]:
        inner = text[1:-1].strip()
        if inner and text[0] not in inner and text[-1] not in inner:
            text = inner
    return text


def direct(endpoint: str) -> str:
    """The same address without the name "localhost". Windows looks for that over IPv6
    first, and most local servers only answer over IPv4, so every new connection would
    take 2 seconds longer."""
    return re.sub(r"(?<=//)localhost(?=[:/]|$)", "127.0.0.1", endpoint, flags=re.IGNORECASE)


class OpenAIProvider(LLMProvider):
    def __init__(self, endpoint: str, api_key: str = "ollama", timeout_s: float = 30) -> None:
        from openai import OpenAI

        self._endpoint = endpoint
        # One attempt only: a retry would double the wait before the exact words.
        self._client = OpenAI(base_url=direct(endpoint), api_key=api_key or "ollama",
                              timeout=timeout_s, max_retries=0)

    def rewrite(self, messages: list[Msg], params: ModelParams,
                cancel: threading.Event | None = None) -> str:
        from openai import APIConnectionError, APIStatusError, APITimeoutError, NotFoundError

        try:
            resp = self._client.chat.completions.create(
                model=params.model,
                messages=[{"role": m.role, "content": m.content} for m in messages],
                temperature=params.temperature,
                top_p=params.top_p,
                max_tokens=params.max_tokens,
                stream=False,
            )
        except APITimeoutError as exc:
            raise LLMError(
                f"The AI endpoint at {self._endpoint} took too long to respond.",
                kind="slow", short="Cleanup took too long",
            ) from exc
        except APIConnectionError as exc:
            raise LLMError(
                f"Can't reach the AI endpoint at {self._endpoint}. "
                "Check that the server is running and the address under AI cleanup is right.",
                short="Can't reach the AI server",
            ) from exc
        except NotFoundError as exc:
            raise LLMError(
                f"The AI model '{params.model}' isn't available at {self._endpoint}. "
                "Check the model name under AI cleanup (for Ollama, pull it first: "
                f"ollama pull {params.model}).",
                kind="missing", short="The AI model isn't available",
            ) from exc
        except APIStatusError as exc:
            raise LLMError(
                f"The AI endpoint returned an error (HTTP {exc.status_code}). "
                "Check the AI settings.",
                short="The AI server had a problem",
            ) from exc
        return _clean(resp.choices[0].message.content or "")
