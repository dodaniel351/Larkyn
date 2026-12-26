"""LLM rewrite via Ollama's native /api/chat.

gemma4:e2b-it-qat is a reasoning model; over the OpenAI-compatible /v1 endpoint
its chain-of-thought cannot be disabled and adds 3-8s per rewrite. The native
Ollama API honors ``think: false``, cutting a short rewrite to well under one
second with no quality loss — so this provider is the default when the backend
is Ollama. Any other OpenAI-compatible server still uses OpenAIProvider.

Speed depends on the model being in memory. Ollama drops an idle model after 5
minutes and takes about 4 seconds to load it again, which is longer than most
rewrites. So requests ask Ollama to keep the model, and ``warm`` loads it before
the words are ready.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

import httpx

from larkyn.core.interfaces import LLMProvider, ModelParams, Msg
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.openai_provider import _clean, direct

log = logging.getLogger("larkyn.llm")

# "always" is a long limit that Larkyn renews every hour (REFRESH_S). Without any
# limit, a crash would leave the model in memory until Ollama is restarted.
_KEEP_ALIVE = {"always": "2h", "30m": "30m", "5m": "5m"}
REFRESH_S = 3600
# Ollama drops a model it is still loading when the request for it ends, so this has
# to outlast the slowest load. Nobody waits for it: it runs in the background.
_LOAD_LIMIT_S = 300
# Larkyn adds its own CUDA folder to PATH later on; Ollama must not inherit it.
_CLEAN_PATH = os.environ.get("PATH", "")


def native_base_url(endpoint: str) -> str:
    """Map an OpenAI-style endpoint (.../v1) to the Ollama server root."""
    base = endpoint.rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return base


def find_ollama() -> str | None:
    """Path of the ollama command-line tool, if it is installed."""
    for root in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
                 os.environ.get("ProgramFiles", "")):
        path = os.path.join(root, "Ollama", "ollama.exe")
        if os.path.isfile(path):
            return path
    return shutil.which("ollama")


class OllamaNativeProvider(LLMProvider):
    def __init__(self, endpoint: str, timeout_s: float = 30, think: bool = False,
                 keep_loaded: str = "always",
                 transport: httpx.BaseTransport | None = None) -> None:
        self._base = native_base_url(endpoint)
        self._local = urlsplit(self._base).hostname in ("localhost", "127.0.0.1", "::1")
        self._think = think
        self._keep_alive = _KEEP_ALIVE.get(keep_loaded, keep_loaded)
        # Windows spends 2 seconds on a closed local port, so a server that isn't
        # running would hold the words up. A local one that is running accepts within
        # a millisecond, however busy it is.
        self._connect_s = 0.3 if self._local else 3.0
        self._client = httpx.Client(
            base_url=direct(self._base), timeout=httpx.Timeout(timeout_s, connect=self._connect_s),
            trust_env=not self._local,  # never send a local request through a proxy
            transport=transport,
        )
        self._context = 0  # tokens the loaded model can hold, once known
        self._held: str | None = None  # model we asked Ollama to keep
        self._starting = threading.Lock()

    # --- requests -----------------------------------------------------------
    def _payload(self, messages: list[Msg], params: ModelParams, max_tokens: int,
                 stream: bool) -> dict:
        options = {
            "temperature": params.temperature,
            "top_p": params.top_p,
            "num_predict": max_tokens,
        }
        # Ollama silently drops the start of a prompt that doesn't fit. Ask for
        # more room when a very long dictation needs it (about 3 letters a token,
        # and the rewrite is about as long as the dictation).
        need = (sum(len(m.content) for m in messages) + len(messages[-1].content)) // 3 + 256
        if self._context and need > self._context:
            options["num_ctx"] = min(131072, 2 ** need.bit_length())
        return {
            "model": params.model,
            "stream": stream,
            "think": self._think,
            "keep_alive": self._keep_alive,
            "options": options,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }

    def rewrite(self, messages: list[Msg], params: ModelParams,
                cancel: threading.Event | None = None) -> str:
        payload = self._payload(messages, params, params.max_tokens, stream=True)
        parts: list[str] = []
        try:
            with self._client.stream("POST", "/api/chat", json=payload) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    raise self._http_error(resp, params.model)
                for line in resp.iter_lines():
                    if cancel is not None and cancel.is_set():
                        raise RewriteCancelled  # closing the stream stops the model
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if chunk.get("error"):
                        raise LLMError(f"Ollama returned an error: {chunk['error']}")
                    parts.append(chunk.get("message", {}).get("content", ""))
        except httpx.HTTPError as exc:
            raise self._network_error(exc) from exc
        self._held = params.model
        return _clean("".join(parts))

    def warm(self, messages: list[Msg], params: ModelParams) -> None:
        payload = self._payload(messages, params, 1, stream=False)
        try:
            resp = self._client.post("/api/chat", json=payload,
                                     timeout=httpx.Timeout(_LOAD_LIMIT_S,
                                                           connect=self._connect_s))
            if resp.status_code >= 400:
                raise self._http_error(resp, params.model)
            self._held = params.model
            self._context = self._loaded_context(params.model)
        except httpx.HTTPError as exc:
            raise self._network_error(exc) from exc

    def _loaded_context(self, model: str) -> int:
        for entry in self._client.get("/api/ps").json().get("models", []):
            if model in (entry.get("name"), entry.get("model")):
                return int(entry.get("context_length") or 0)
        return 0

    # --- errors -------------------------------------------------------------
    def _network_error(self, exc: httpx.HTTPError) -> LLMError:
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
            if not self._local:
                return LLMError(
                    f"Can't reach Ollama at {self._base}. Check that it is running there and "
                    "that the address in Settings is right.",
                    short="Can't reach Ollama",
                )
            return LLMError(
                f"Ollama doesn't appear to be running (couldn't reach {self._base}). "
                "Start Ollama, then dictate again.",
                kind="offline", short="Ollama isn't running",
            )
        if isinstance(exc, httpx.TimeoutException):
            return LLMError(
                "The AI model took too long to respond. If this keeps happening, "
                "check that Ollama is healthy and your machine isn't overloaded.",
                kind="slow", short="Cleanup took too long",
            )
        return LLMError("Ollama stopped responding partway through. Try again.",
                        short="Ollama stopped responding")

    @staticmethod
    def _http_error(resp: httpx.Response, model: str) -> LLMError:
        if resp.status_code == 404:
            return LLMError(
                f"The AI model '{model}' isn't installed in Ollama. "
                f"Open a terminal and run:  ollama pull {model}",
                kind="missing", short="The AI model isn't installed",
            )
        detail = ""
        try:
            detail = resp.json().get("error", "")
        except Exception:
            pass
        return LLMError(
            f"Ollama returned an error (HTTP {resp.status_code})"
            + (f": {detail}" if detail else "."),
            short="Ollama had a problem",
        )

    # --- the Ollama app -----------------------------------------------------
    def reachable(self) -> bool:
        try:
            return self._client.get("/api/version", timeout=2.0).status_code < 500
        except httpx.HTTPError:
            return False

    def start_server(self) -> bool:
        """Start Ollama on this PC if it isn't up. Blocks until it answers."""
        with self._starting:
            if self.reachable():
                return True
            exe = find_ollama() if self._local else None
            if exe is None:
                return False
            log.info("Ollama isn't running; starting it")
            # Any command makes the tool launch the Ollama app hidden, with the
            # options that version expects, and wait for it.
            try:
                _run_hidden([exe, "ps"], timeout=30)
            except (OSError, subprocess.SubprocessError):
                log.exception("Could not start Ollama")
                return False
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.reachable():
                    return True
                time.sleep(0.2)
            return False

    def release(self) -> None:
        """Go back to Ollama's usual 5-minute limit instead of holding on."""
        if self._held is None:
            return
        try:
            quick = httpx.Timeout(1.0)
            loaded = self._client.get("/api/ps", timeout=quick).json().get("models", [])
            if any(self._held in (m.get("name"), m.get("model")) for m in loaded):
                self._client.post("/api/generate", timeout=quick,
                                  json={"model": self._held, "keep_alive": "5m"})
        except (httpx.HTTPError, ValueError):
            pass


def _run_hidden(command: list[str], timeout: float) -> None:
    """Run another program without a console window or Larkyn's own DLL paths."""
    env = dict(os.environ, PATH=_CLEAN_PATH)
    bundle = getattr(sys, "_MEIPASS", None)
    kernel32 = None
    if bundle and sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.SetDllDirectoryW(None)  # child processes inherit this setting
    try:
        subprocess.run(command, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        if kernel32 is not None:
            kernel32.SetDllDirectoryW(ctypes.c_wchar_p(bundle))
