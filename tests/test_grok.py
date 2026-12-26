"""Cleanups through Grok Build's program, with a stand-in for it: fake_grok.py."""

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from larkyn import programs
from larkyn.accounts import Accounts
from larkyn.config import app_data_dir
from larkyn.core.interfaces import ModelParams, Msg
from larkyn.llm import grok
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.grok import Grok

PROGRAM = [sys._base_executable, "-I", str(Path(__file__).with_name("fake_grok.py"))]
MESSAGES = [Msg("system", "Clean it up."), Msg("user", "um hi"), Msg("assistant", "Hi."),
            Msg("user", "um so hello")]
PARAMS = ModelParams("")


@pytest.fixture
def make(monkeypatch):
    made, real = [], programs.start
    monkeypatch.setattr(programs, "start", lambda command, window=False, **options: real(
        command, **options))  # no window for the pretend sign-in

    def make():
        made.append(Grok(Accounts(), PROGRAM))
        return made[-1]

    yield make
    for service in made:
        service.release()


@pytest.fixture
def signed_in(make):
    service = make()
    service.connect()
    service.release()
    _asked(clear=True)
    return service


def _plan(**what):
    (app_data_dir() / "plan.json").write_text(json.dumps(what))


def _asked(name=None, clear=False):
    path = app_data_dir() / "asked.jsonl"
    lines = [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []
    if clear:
        path.unlink()
    return [line["params"] for line in lines if line.get("method") == name] if name else lines


def _settle(wait_for):
    wait_for(lambda: not any(t.name == "larkyn-grok-after" for t in threading.enumerate()))


# --- signing in ----------------------------------------------------------------------
def test_signing_in_and_out(make):
    service = make()
    assert not service.connected and service.models() == []
    service.connect()
    assert service.connected and make().connected  # also after a restart
    # Its own sign-in opens the browser, which must not get a pretend home folder.
    login = next(line for line in _asked() if line.get("login"))
    assert login["userprofile"] == os.environ["USERPROFILE"]
    # Models of other companies would cost extra.
    assert service.models() == [("grok-4.7", "Grok 4.7"), ("composer-2.5", "Composer 2.5")]
    folder = app_data_dir() / "grok"
    assert (folder / "home" / "auth.json").exists()
    assert service.disconnect() == ""
    assert not service.connected and not folder.exists() and _asked()[-1] == {"logout": True}


def test_a_sign_in_that_fails(make):
    _plan(login_fails=True)
    service = make()
    with pytest.raises(LLMError, match="didn't work"):
        service.connect()
    assert not service.connected and not service.expired


def test_giving_up_on_a_sign_in(make):
    _plan(login_takes=30)
    service, cancel, start = make(), threading.Event(), time.monotonic()
    threading.Timer(0.5, cancel.set).start()
    with pytest.raises(RewriteCancelled):
        service.connect(cancel=cancel)
    assert time.monotonic() - start < 5 and not service.connected


def test_without_the_program(monkeypatch):
    monkeypatch.setattr(grok, "find_grok", lambda: None)
    service = Grok(Accounts())
    assert not service.installed
    with pytest.raises(LLMError, match="isn't installed") as e:
        service.connect()
    assert e.value.link == grok.INSTALL_PAGE


@pytest.mark.parametrize("plan", [{"version": "grok 1.0.3 (1a29d5bc12)"},
                                  {"modes": ["default", "plan"]}])
def test_a_version_that_cant_be_kept_from_acting(make, plan):
    _plan(**plan)
    service = make()
    with pytest.raises(LLMError, match="too old"):
        service.connect()
    assert not service.connected and not _asked("session/prompt")


# --- cleanups -------------------------------------------------------------------------
def test_what_grok_is_asked(signed_in, monkeypatch):
    for name in ("XAI_API_KEY", "GROK_SANDBOX", "OPENAI_API_KEY", "CLAUDE_CONFIG_DIR"):
        monkeypatch.setenv(name, "mine")
    assert signed_in.rewrite(MESSAGES, PARAMS) == "Hello there."
    start = next(line for line in _asked() if "start" in line)
    folder = app_data_dir() / "grok"
    assert start["start"] == ["--no-auto-update", "agent", "--no-leader", "stdio"]
    assert Path(start["cwd"]) == folder / "work"
    assert 'rules = [{ action = "deny", tool = "any" }]' in start["settings"]
    assert start["env"]["GROK_HOME"] == str(folder / "home")
    assert start["env"]["USERPROFILE"] == start["env"]["HOME"] == str(folder / "user")
    assert not {"XAI_API_KEY", "GROK_SANDBOX", "OPENAI_API_KEY", "CLAUDE_CONFIG_DIR"} & set(start["env"])

    new = _asked("session/new")[0]
    assert new["mcpServers"] == [] and Path(new["cwd"]) == folder / "work"
    rules = new["_meta"]["systemPromptOverride"]
    assert rules.startswith("Clean it up.") and "um hi" in rules and "\nHi." in rules
    assert "um so hello" not in rules
    assert _asked("session/set_mode")[0] == {"sessionId": "session-1", "modeId": "ask"}
    assert _asked("session/set_config_option")[:2] == [
        {"sessionId": "session-1", "configId": "model", "value": "grok-4.7"},
        {"sessionId": "session-1", "configId": "reasoning_effort", "value": "low"}]
    assert _asked("session/prompt") == [{"sessionId": "session-1", "prompt": [
        {"type": "text", "text": "um so hello"}]}]


def test_the_next_session_is_ready_before_it_is_needed(signed_in, wait_for):
    signed_in.warm(MESSAGES, PARAMS)
    signed_in.warm(MESSAGES, PARAMS)
    assert len(_asked("session/new")) == 1
    signed_in.rewrite(MESSAGES, PARAMS)
    _settle(wait_for)
    assert len(_asked("session/new")) == 2 and _asked("session/close") == [{"sessionId": "session-1"}]
    signed_in.rewrite(MESSAGES, PARAMS)
    assert _asked("session/prompt")[-1]["sessionId"] == "session-2"
    assert sum("start" in line for line in _asked()) == 1
    _settle(wait_for)
    # Other rules, for example a new word to spell right, need another session.
    signed_in.warm([Msg("system", "New rules."), *MESSAGES[1:]], PARAMS)
    assert _asked("session/new")[-1]["_meta"]["systemPromptOverride"].startswith("New rules.")
    wait_for(lambda: {"sessionId": "session-3"} in _asked("session/close"))  # the unused one


def test_nothing_said_stays_behind(signed_in, wait_for):
    signed_in.rewrite(MESSAGES, PARAMS)
    _settle(wait_for)
    home = app_data_dir() / "grok"
    assert not [p for p in home.rglob("*") if p.is_file() and b"um so hello" in p.read_bytes()]
    # What a crash left there goes when the program starts the next time.
    signed_in.release()
    left = home / "home" / "sessions" / "old"
    left.mkdir(parents=True)
    (left / "x.jsonl").write_text("um so hello")
    signed_in.warm(MESSAGES, PARAMS)
    assert [line["leftovers"] for line in _asked() if "start" in line][-1] == []


@pytest.mark.parametrize("chosen, used", [("composer-2.5", "composer-2.5"), ("grok-4.7", "grok-4.7")])
def test_choosing_a_model(signed_in, chosen, used):
    signed_in.rewrite(MESSAGES, ModelParams(chosen))
    assert _asked("session/set_config_option")[0]["value"] == used


def test_a_model_that_is_gone_or_costs_extra(signed_in):
    for name in ("grok-3", "claude-opus"):
        with pytest.raises(LLMError) as e:
            signed_in.rewrite(MESSAGES, ModelParams(name))
        assert e.value.kind == "model"
    assert not _asked("session/prompt")


def test_a_plan_with_a_fixed_effort(signed_in):
    _plan(errors={"session/set_config_option": {"code": -32602, "message": "not on this plan"}},
          model="grok-4.7")
    assert signed_in.rewrite(MESSAGES, PARAMS) == "Hello there."


# --- it must only write ------------------------------------------------------------------
def test_an_answer_with_a_tool_is_thrown_away(signed_in, wait_for):
    _plan(tool=True)
    start = time.monotonic()
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert e.value.short == "Grok's answer couldn't be used"
    assert time.monotonic() - start < 4  # it isn't waited for either
    signed_in.release()
    assert _asked("session/cancel") == [{"sessionId": "session-1"}] or not _asked("session/cancel")


@pytest.mark.parametrize("wish, reply", [
    ("session/request_permission", {"result": {"outcome": {"outcome": "cancelled"}}}),
    ("fs/write_text_file", {"error": {"code": -32601, "message": "Not available here"}})])
def test_nothing_it_asks_for_is_allowed(signed_in, wish, reply):
    _plan(asks=wish)
    with pytest.raises(LLMError):
        signed_in.rewrite(MESSAGES, PARAMS)
    said = [line for line in _asked() if line.get("id") == "a1"]
    assert len(said) == 1 and {k: said[0][k] for k in reply} == reply


def test_the_rules_cant_be_set(signed_in):
    _plan(errors={"session/set_mode": {"code": -32602, "message": "no"}})
    with pytest.raises(LLMError):
        signed_in.rewrite(MESSAGES, PARAMS)
    assert not _asked("session/prompt")  # it is never asked without them


# --- what can go wrong ---------------------------------------------------------------------
def _failed(status, message="API error"):
    return {"code": -32603, "message": "Internal error",
            "data": {"message": f"{message} (status {status})", "http_status": status}}


@pytest.mark.parametrize("error, kind", [
    (_failed(401, "Unauthorized"), "signin"), ({"code": -32000, "message": "auth"}, "signin"),
    (_failed(402), "limit"), ({"code": -32003, "message": "Rate limited", "data":
                               "API error (status 429 Too Many Requests)"}, "limit"),
    (_failed(500), "error"), (_failed(403), "error")])
def test_what_the_user_is_told(signed_in, error, kind):
    _plan(errors={"session/prompt": error})
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert e.value.kind == kind
    assert (signed_in.connected, signed_in.expired) == ((False, True) if kind == "signin"
                                                        else (True, False))
    assert e.value.link == (signed_in.usage_url if kind == "limit" else "")


def test_a_sign_in_that_is_over(signed_in):
    (app_data_dir() / "grok" / "home" / "auth.json").unlink()
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert e.value.kind == "signin" and signed_in.expired and not signed_in.connected
    signed_in.connect()
    assert signed_in.connected and not signed_in.expired
    assert signed_in.rewrite(MESSAGES, PARAMS) == "Hello there."


@pytest.mark.parametrize("stop, short", [("refusal", "Grok declined to clean this up"),
                                         ("max_tokens", "Grok's answer was cut off"),
                                         ("cancelled", "Grok's answer was cut off")])
def test_an_answer_that_isnt_complete(signed_in, stop, short):
    _plan(stop=stop)
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert e.value.short == short


def test_the_program_crashes_and_comes_back(signed_in, wait_for):
    _plan(crash=True)
    with pytest.raises(LLMError, match="had a problem"):
        signed_in.rewrite(MESSAGES, PARAMS)
    _settle(wait_for)
    _plan()
    assert signed_in.rewrite(MESSAGES, PARAMS) == "Hello there."


def test_cancelling(signed_in):
    _plan(slow={"session/prompt": 4})
    signed_in.warm(MESSAGES, PARAMS)
    cancel, start = threading.Event(), time.monotonic()
    threading.Timer(0.2, cancel.set).start()
    with pytest.raises(RewriteCancelled):
        signed_in.rewrite(MESSAGES, PARAMS, cancel)
    assert time.monotonic() - start < 2


def test_letting_go_ends_the_program_also_while_it_starts(signed_in):
    _plan(slow={"initialize": 20})
    problems = []

    def warm():
        try:
            signed_in.warm(MESSAGES, PARAMS)
        except LLMError as exc:
            problems.append(exc)

    starting = threading.Thread(target=warm)
    starting.start()
    while signed_in._program is None:
        time.sleep(0.01)
    process, start = signed_in._program._process, time.monotonic()
    signed_in.release()
    starting.join(5)
    process.wait(3)  # Windows takes a moment to end it
    assert time.monotonic() - start < 3
    assert problems and signed_in._program is None


def test_no_words_in_the_log(signed_in, caplog, wait_for):
    caplog.set_level(logging.DEBUG)
    signed_in.rewrite(MESSAGES, PARAMS)
    _settle(wait_for)
    _plan(errors={"session/prompt": _failed(500, "um so hello")})
    signed_in.release()
    with pytest.raises(LLMError):
        signed_in.rewrite(MESSAGES, PARAMS)
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("larkyn")]
    assert ours and not any("um so hello" in line for line in ours)
