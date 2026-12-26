import json
import threading
import types

import httpx
import pytest

from larkyn.core.interfaces import ModelParams, Msg
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.ollama_provider import OllamaNativeProvider, native_base_url
from larkyn.llm.openai_provider import OpenAIProvider, _clean, direct

_MODEL = "gemma4:e2b-it-qat"
_MSGS = [Msg("user", "hello")]
_PARAMS = ModelParams(model=_MODEL)


def test_native_base_url_strips_v1():
    assert native_base_url("http://localhost:11434/v1") == "http://localhost:11434"
    assert native_base_url("http://localhost:11434/v1/") == "http://localhost:11434"
    assert native_base_url("http://localhost:11434") == "http://localhost:11434"


def test_the_name_localhost_costs_no_time():
    assert direct("http://localhost:1234/v1") == "http://127.0.0.1:1234/v1"
    assert direct("http://localhost") == "http://127.0.0.1"
    for other in ("http://localhost.example.com/v1", "https://api.example.com/localhost"):
        assert direct(other) == other
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        raise httpx.ConnectError("off")

    with pytest.raises(LLMError, match="http://localhost:11434"):  # as in Settings
        Server(handler).provider().rewrite(_MSGS, _PARAMS)
    hosts.append(OpenAIProvider("http://localhost:1234/v1")._client.base_url.host)
    assert hosts == ["127.0.0.1", "127.0.0.1"]


def test_clean_strips_think_blocks_and_our_own_tags():
    assert _clean("<think>reasoning here</think>Final text.") == "Final text."
    assert _clean("<dictation>\nFinal text.\n</dictation>") == "Final text."


def test_clean_strips_wrapping_quotes():
    assert _clean('"Hello there."') == "Hello there."
    assert _clean("Plain text.") == "Plain text."


def test_clean_keeps_quotes_that_were_dictated():
    text = '"Yes" is the answer to "are you coming"'
    assert _clean(text) == text


# --- a pretend Ollama -------------------------------------------------------
class Server:
    def __init__(self, handler=None, context=4096):
        self.requests = []
        self.handler = handler
        self.context = context

    def __call__(self, request):
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.url.path, body))
        if self.handler and request.url.path == "/api/chat":
            return self.handler(request)
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [
                {"name": _MODEL, "context_length": self.context}]})
        if request.url.path == "/api/chat" and body["stream"]:
            parts = [{"message": {"content": c}} for c in ("Hello", " there", ".")] + [{"done": True}]
            return httpx.Response(200, text="\n".join(map(json.dumps, parts)))
        return httpx.Response(200, json={})

    def provider(self, **options):
        return OllamaNativeProvider("http://localhost:11434/v1",
                                    transport=httpx.MockTransport(self), **options)

    def chat(self, i=-1):
        return [body for path, body in self.requests if path == "/api/chat"][i]


def _raises(error):
    def handler(_request):
        raise error
    return handler


def test_rewrite_joins_the_stream_without_thinking():
    server = Server()
    assert server.provider().rewrite(_MSGS, _PARAMS) == "Hello there."
    assert server.chat()["think"] is False and server.chat()["stream"] is True


def test_rewrite_stops_when_nobody_waits_for_it():
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(RewriteCancelled):
        Server().provider().rewrite(_MSGS, _PARAMS, cancel)


# --- friendly error mapping (the messages users actually see) ---------------
@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ConnectTimeout("no answer")])
def test_ollama_down_gives_actionable_message(error):
    with pytest.raises(LLMError) as e:
        Server(_raises(error)).provider().rewrite(_MSGS, _PARAMS)
    assert "Ollama doesn't appear to be running" in str(e.value)
    assert "Start Ollama" in str(e.value)
    assert e.value.kind == "offline"


def test_ollama_on_another_pc_cannot_be_started_from_here():
    server = httpx.MockTransport(_raises(httpx.ConnectError("refused")))
    provider = OllamaNativeProvider("http://192.0.2.7:11434", transport=server)
    with pytest.raises(LLMError) as e:
        provider.rewrite(_MSGS, _PARAMS)
    assert e.value.kind == "error" and "http://192.0.2.7:11434" in str(e.value)


def test_ollama_missing_model_tells_user_to_pull():
    server = Server(lambda _r: httpx.Response(404, json={"error": "model not found"}))
    with pytest.raises(LLMError) as e:
        server.provider().rewrite(_MSGS, _PARAMS)
    assert "isn't installed in Ollama" in str(e.value)
    assert f"ollama pull {_MODEL}" in str(e.value)
    assert e.value.kind == "missing"


def test_ollama_other_http_error_is_concise():
    server = Server(lambda _r: httpx.Response(500, json={"error": "out of memory"}))
    with pytest.raises(LLMError) as e:
        server.provider().rewrite(_MSGS, _PARAMS)
    assert "HTTP 500" in str(e.value) and "out of memory" in str(e.value)


def test_ollama_error_in_the_middle_of_the_stream():
    server = Server(lambda _r: httpx.Response(200, text='{"message": {"content": "He"}}\n'
                                                        '{"error": "model crashed"}'))
    with pytest.raises(LLMError, match="model crashed"):
        server.provider().rewrite(_MSGS, _PARAMS)


def test_ollama_timeout_message():
    with pytest.raises(LLMError) as e:
        Server(_raises(httpx.ReadTimeout("slow"))).provider().rewrite(_MSGS, _PARAMS)
    assert "took too long" in str(e.value) and e.value.kind == "slow"


# --- keeping the model ready ----------------------------------------------------
def test_warm_reads_the_prompt_but_writes_almost_nothing():
    server = Server()
    server.provider().warm(_MSGS, _PARAMS)
    assert server.chat()["options"]["num_predict"] == 1
    assert server.chat()["messages"] == [{"role": "user", "content": "hello"}]


def test_loading_a_model_may_take_minutes():
    limits = []

    def handler(request):
        limits.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={})

    # Ollama drops a half-loaded model when the request for it ends.
    Server(handler).provider(timeout_s=5).warm(_MSGS, _PARAMS)
    assert limits[0] >= 120


@pytest.mark.parametrize("setting, sent", [("always", "2h"), ("30m", "30m"), ("5m", "5m")])
def test_keep_loaded_setting(setting, sent):
    server = Server()
    server.provider(keep_loaded=setting).rewrite(_MSGS, _PARAMS)
    assert server.chat()["keep_alive"] == sent


def test_release_lets_ollama_unload_the_model():
    server = Server()
    provider = server.provider()
    provider.release()
    assert server.requests == []  # never used: nothing to let go of
    provider.warm(_MSGS, _PARAMS)
    provider.release()
    assert server.requests[-1] == ("/api/generate", {"model": _MODEL, "keep_alive": "5m"})


def test_long_dictation_gets_enough_room():
    server = Server()
    provider = server.provider()
    provider.warm(_MSGS, _PARAMS)
    provider.rewrite(_MSGS, _PARAMS)
    assert "num_ctx" not in server.chat()["options"]  # changing it would reload the model
    provider.rewrite([Msg("user", "word " * 4000)], _PARAMS)
    assert server.chat()["options"]["num_ctx"] >= 13000


def test_openai_compatible_endpoint_down():
    provider = OpenAIProvider("http://127.0.0.1:9/v1", timeout_s=1)
    with pytest.raises(LLMError) as e:
        provider.rewrite(_MSGS, _PARAMS)
    assert e.value.kind in ("error", "slow")  # "offline" would offer to start Ollama
    provider.warm(_MSGS, _PARAMS)  # nothing to keep ready, and nothing to start
    assert provider.start_server() is False


def test_the_models_reasoning_is_never_used_as_the_text(monkeypatch):
    provider = OpenAIProvider("http://127.0.0.1:9/v1")
    message = types.SimpleNamespace(content="", reasoning="The user wants me to...")
    reply = types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])
    monkeypatch.setattr(provider._client.chat.completions, "create", lambda **_: reply)
    assert provider.rewrite(_MSGS, _PARAMS) == ""
