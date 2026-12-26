"""Cleanups with Claude and Gemini, against pretend servers. Both are used with an API key."""

import json
import logging
import threading

import httpx2
import pytest

from larkyn.accounts import Accounts
from larkyn.config import app_data_dir
from larkyn.core.interfaces import ModelParams, Msg
from larkyn.llm.claude import Claude
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.gemini import Gemini

MESSAGES = [Msg("system", "Clean it up."), Msg("user", "um hi"), Msg("assistant", "Hi."),
            Msg("user", "um so hello")]
SAID = [{"role": "user", "content": "um hi"}, {"role": "assistant", "content": "Hi."},
        {"role": "user", "content": "um so hello"}]
KEY = "key-1234"


class Server:
    def __init__(self, models, reply):
        self.models, self.reply = models, reply
        self.asked = []  # (path, body, headers)
        self.error = None

    def __call__(self, request):
        body = json.loads(request.content) if request.content else None
        self.asked.append((request.url.path, body, request.headers))
        if self.error:
            if isinstance(self.error, Exception):
                raise self.error
            return httpx2.Response(*self.error[:1], json=self.error[1])
        if request.url.path.endswith("/models"):
            return httpx2.Response(200, json=self.models)
        return self.reply(body)


# --- Claude -------------------------------------------------------------------------
def _claude_model(name, label, effort=True):
    level = {"supported": effort}
    yes = {"supported": True}
    return {"type": "model", "id": name, "display_name": label, "created_at": "2026-01-01T00:00:00Z",
            "capabilities": {"effort": {**level, "low": level, "medium": level, "high": level,
                                        "max": level, "xhigh": level},
                             "batch": yes, "citations": yes, "code_execution": yes, "image_input": yes,
                             "pdf_input": yes, "structured_outputs": yes,
                             "thinking": {**yes, "types": {"adaptive": yes, "enabled": yes}},
                             "context_management": yes}}


def _claude_answer(*blocks, stop="end_turn"):
    events = [("message_start", {"message": {
        "id": "m", "type": "message", "role": "assistant", "model": "claude", "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}})]
    for i, block in enumerate(blocks):
        text = block if isinstance(block, str) else None
        start = {"type": "text", "text": ""} if text is not None else block
        events.append(("content_block_start", {"index": i, "content_block": start}))
        if text is not None:
            events.append(("content_block_delta", {"index": i, "delta": {"type": "text_delta",
                                                                         "text": text}}))
        events.append(("content_block_stop", {"index": i}))
    if stop:
        events += [("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None},
                                      "usage": {"output_tokens": 5}}), ("message_stop", {})]
    text = "".join(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n"
                   for kind, data in events)
    return lambda _body: httpx2.Response(200, text=text,
                                         headers={"content-type": "text/event-stream"})


@pytest.fixture
def anthropic():
    return Server({"data": [_claude_model("claude-opus-5-6", "Claude Opus 5.6"),
                            _claude_model("claude-haiku-4-5", "Claude Haiku 4.5", effort=False),
                            _claude_model("claude-haiku-5-5", "Claude Haiku 5.5")],
                   "has_more": False, "first_id": None, "last_id": None}, _claude_answer("Hello."))


@pytest.fixture
def claude(anthropic):
    service = Claude(Accounts(), httpx2.MockTransport(anthropic))
    service.connect(KEY)
    anthropic.asked.clear()
    return service


OPUS, HAIKU = ModelParams("claude-opus-5-6", temperature=0.2), ModelParams("claude-haiku-5-5")


def test_what_claude_is_asked(claude, anthropic, monkeypatch):
    # Settings for other programs, such as Claude Code, stay out of it.
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.setenv(name, "mine")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.com")
    claude = Claude(Accounts(), httpx2.MockTransport(anthropic))
    assert claude.rewrite(MESSAGES, OPUS) == "Hello."
    (path, body, headers), = anthropic.asked
    assert path == "/v1/messages" and headers["host"] == "api.anthropic.com"
    assert (headers.get("x-api-key"), headers.get("authorization")) in (
        (KEY, None), (None, f"Bearer {KEY}"))  # that is up to Anthropic's library
    assert headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert body == {"model": "claude-opus-5-6", "max_tokens": 16000, "system": "Clean it up.",
                    "messages": SAID, "stream": True, "output_config": {"effort": "low"},
                    "fallbacks": "default"}  # and no temperature, which it would refuse


def test_a_claude_model_without_a_fallback(claude, anthropic):
    assert claude.rewrite(MESSAGES, HAIKU) == "Hello."
    (_path, body, headers), = anthropic.asked
    assert "fallbacks" not in body and "anthropic-beta" not in headers


def test_another_claude_model_carries_on(claude, anthropic):
    # The first one stopped halfway; the second one was told what was there already.
    switch = {"type": "fallback", "from": {"model": "claude-opus-5-6"},
              "to": {"model": "claude-opus-5"}, "trigger": {"type": "refusal", "category": None}}
    thinking = {"type": "thinking", "thinking": "", "signature": "x"}
    anthropic.reply = _claude_answer(thinking, "Hel", switch, "lo.")
    assert claude.rewrite(MESSAGES, OPUS) == "Hello."


@pytest.mark.parametrize("stop, short", [
    ("refusal", "Claude declined to clean this up"), ("max_tokens", "Claude's answer was cut off"),
    (None, "Claude's answer was cut off")])
def test_an_answer_from_claude_that_isnt_complete(claude, anthropic, stop, short):
    anthropic.reply = _claude_answer("Hel", stop=stop)
    with pytest.raises(LLMError) as e:
        claude.rewrite(MESSAGES, OPUS)
    assert e.value.short == short


def test_cancelling_claude(claude):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(RewriteCancelled):
        claude.rewrite(MESSAGES, OPUS, cancel)


def test_only_claude_models_that_can_be_quick(claude):
    assert claude.models() == [("claude-opus-5-6", "Claude Opus 5.6"),
                               ("claude-haiku-5-5", "Claude Haiku 5.5")]


# --- Gemini -------------------------------------------------------------------------
def _gemini_answer(text="Hello.", ended="stop"):
    return lambda _body: httpx2.Response(200, json={
        "id": "1", "object": "chat.completion", "created": 1, "model": "gemini",
        "choices": [{"index": 0, "finish_reason": ended,
                     "message": {"role": "assistant", "content": text}}]})


@pytest.fixture
def google():
    names = ("gemini-3.5-flash-lite", "gemini-4-neon", "gemini-3.8-flash", "gemini-helium",
             "gemini-3-flash-preview", "gemini-3.8-flash-tts", "gemini-live-1", "gemini-4-live",
             "gemini-embedding-001", "gemini-3-pro-image", "gemini-3.5-transcribe", "gemma-4")
    return Server({"object": "list", "data": [
        {"id": f"models/{name}", "object": "model", "created": 1, "owned_by": "google"}
        for name in names]}, _gemini_answer())


@pytest.fixture
def gemini(google):
    service = Gemini(Accounts(), httpx2.MockTransport(google))
    service.connect(KEY)
    google.asked.clear()
    return service


LITE, NEON = ModelParams("gemini-3.5-flash-lite", temperature=0.2), ModelParams("gemini-4-neon")


def test_what_gemini_is_asked(gemini, google, monkeypatch):
    monkeypatch.setenv("OPENAI_ORG_ID", "mine")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.com")
    service = Gemini(Accounts(), httpx2.MockTransport(google))
    assert service.rewrite(MESSAGES, LITE) == "Hello."
    (path, body, headers), = google.asked
    assert path == "/v1beta/openai/chat/completions"
    assert headers["host"] == "generativelanguage.googleapis.com"
    assert headers["authorization"] == f"Bearer {KEY}" and "openai-organization" not in headers
    assert body == {"model": "gemini-3.5-flash-lite", "reasoning_effort": "minimal",
                    "messages": [{"role": "system", "content": "Clean it up."}, *SAID]}


def test_a_gemini_model_that_has_to_think(gemini, google):
    def picky(body):
        if body["reasoning_effort"] == "minimal":
            return httpx2.Response(400, json=[{"error": {"code": 400, "message": "Not supported",
                                                         "status": "INVALID_ARGUMENT"}}])
        return _gemini_answer()(body)

    google.reply = picky
    for _ in range(2):
        assert gemini.rewrite(MESSAGES, NEON) == "Hello."
    assert len(google.asked) == 3  # it only had to find out once


@pytest.mark.parametrize("answer, short", [
    (_gemini_answer("Hel", "length"), "Gemini's answer was cut off"),
    (_gemini_answer(None, "content_filter"), "Gemini declined to clean this up")])
def test_an_answer_from_gemini_that_isnt_complete(gemini, google, answer, short):
    google.reply = answer
    with pytest.raises(LLMError) as e:
        gemini.rewrite(MESSAGES, LITE)
    assert e.value.short == short


def test_only_gemini_models_that_write(gemini):
    assert gemini.models() == [
        ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite"), ("gemini-4-neon", "Gemini 4 Neon"),
        ("gemini-3.8-flash", "Gemini 3.8 Flash"), ("gemini-helium", "Gemini Helium"),
        ("gemini-3-flash-preview", "Gemini 3 Flash Preview")]


# --- both ---------------------------------------------------------------------------
@pytest.fixture(params=["claude", "gemini"])
def service(request):
    return request.getfixturevalue(request.param)


@pytest.fixture
def server(service, request):
    return request.getfixturevalue({"claude": "anthropic", "gemini": "google"}[service.key])


WRONG_KEY = {"claude": (401, {"type": "error", "error": {"type": "authentication_error",
                                                         "message": "invalid x-api-key"}}),
             "gemini": (400, [{"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                         "message": "Please pass a valid API key."}}])}


def test_a_key_is_checked_before_it_is_kept(service, server):
    service.disconnect()
    assert not service.connected and Accounts().get(service.key) == {}
    server.error = WRONG_KEY[service.key]
    with pytest.raises(LLMError, match="didn't accept this API key"):
        service.connect("wrong")
    assert not service.connected
    server.error = None
    for nothing in ("", "  \n", "kéy"):
        with pytest.raises(LLMError):
            service.connect(nothing)
    service.connect(f" {KEY[:4]}\n{KEY[4:]} ")  # copied with a line break
    assert Accounts().get(service.key) == {"key": KEY} and service.connected


def test_a_key_that_stops_working(service, server):
    server.error = WRONG_KEY[service.key]
    with pytest.raises(LLMError) as e:
        service.rewrite(MESSAGES, ModelParams(service.default_model))
    assert e.value.kind == "signin" and len(server.asked) == 1
    assert service.connected  # the user decides what to do with it


def test_nothing_is_asked_without_a_key(service, server):
    service.disconnect()
    for use in (service.models, lambda: service.rewrite(MESSAGES, ModelParams("x"))):
        with pytest.raises(LLMError) as e:
            use()
        assert e.value.kind == "signin"
    assert server.asked == []


@pytest.mark.parametrize("status, kind, short", [
    (429, "limit", "{}: usage limit reached"), (402, "limit", "{}: usage limit reached"),
    (404, "model", "{} doesn't offer this model"), (400, "model", "{} refused the request"),
    (500, "error", "{} had a problem"), (503, "error", "{} is too busy right now"),
    (529, "error", "{} is too busy right now")])
def test_what_the_user_is_told(service, server, status, kind, short):
    server.error = (status, {"error": {"type": "x", "message": "x"}})
    with pytest.raises(LLMError) as e:
        service.rewrite(MESSAGES, ModelParams(service.default_model))
    assert (e.value.kind, e.value.short) == (kind, short.format(service.name))
    assert e.value.link == (service.usage_url if kind == "limit" else "")


@pytest.mark.parametrize("error, kind", [
    (httpx2.ConnectError("getaddrinfo failed"), "error"), (httpx2.ReadTimeout("slow"), "slow")])
def test_no_answer_at_all(service, server, error, kind):
    server.error = error
    with pytest.raises(LLMError) as e:
        service.rewrite(MESSAGES, ModelParams(service.default_model))
    assert e.value.kind == kind


def test_used_up_credit_can_also_come_as_a_bad_request(claude, anthropic):
    anthropic.error = (400, {"type": "error", "error": {
        "type": "invalid_request_error", "message": "Your credit balance is too low."}})
    with pytest.raises(LLMError) as e:
        claude.rewrite(MESSAGES, OPUS)
    assert e.value.kind == "limit"


def test_a_blocked_gemini_key(gemini, google):
    google.error = (403, [{"error": {"code": 403, "status": "PERMISSION_DENIED",
                                     "message": "Your API key was reported as leaked."}}])
    with pytest.raises(LLMError) as e:
        gemini.rewrite(MESSAGES, LITE)
    assert e.value.kind == "signin"


def test_talking_opens_a_connection_only_if_there_is_none(service, server):
    params = ModelParams(service.default_model)
    def opened():
        return [path.rsplit("/", 1)[-1] for path, *_ in server.asked].count("models")

    service.warm(MESSAGES, params)
    assert opened() == 0  # connecting has left one open
    service._used -= 1000
    service.warm(MESSAGES, params)
    service.warm(MESSAGES, params)
    service.rewrite(MESSAGES, params)
    service.warm(MESSAGES, params)
    assert opened() == 1


def test_no_key_and_no_words_in_the_log_or_in_the_file(service, server, caplog):
    caplog.set_level(logging.DEBUG)
    params = ModelParams(service.default_model)
    service.rewrite(MESSAGES, params)
    server.error = (500, {"error": {"type": "x", "message": "um so hello"}})
    with pytest.raises(LLMError):
        service.rewrite(MESSAGES, params)
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("larkyn"))
    assert KEY not in ours and "um so hello" not in ours
    assert KEY.encode() not in (app_data_dir() / "accounts.dat").read_bytes()
