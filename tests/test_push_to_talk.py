"""The dictation pipeline, from hotkey to pasted text, with fake components."""

import logging
import time

import pytest

import fakes
from larkyn import win
from larkyn.audio.capture import MicrophoneError
from larkyn.config import AppConfig
from larkyn.core import orchestrator
from larkyn.core.interfaces import PipelineState
from larkyn.llm.errors import LLMError


class Rig:
    """An orchestrator with fakes around it, and everything it told the UI."""

    def __init__(self, wait_for, raw=False, texts=("hello world",), reply="Hello world."):
        from larkyn.core.orchestrator import Orchestrator
        from larkyn.output.sink import SystemOutputSink

        self.cfg = AppConfig(vocabulary=["Phreesia"], profile_default="general")
        self.cfg.output.raw_mode = raw
        self.cfg.output.paste_delay_ms = 0
        self.mic, self.stt = fakes.FakeCapture(), fakes.FakeTranscriber(*texts)
        self.llm, self.desktop = fakes.FakeLLM(reply), fakes.FakeDesktop()
        self.history = fakes.FakeHistory()
        self.orch = Orchestrator(self.cfg, self.mic, self.stt, self.llm,
                                 SystemOutputSink(0, self.desktop), self.history, self.desktop)
        self.sessions, self.failures, self.states, self.cancels = [], [], [], []
        self.swaps, self.undos = [], []
        self.orch.finished.connect(self.sessions.append)
        self.orch.failed.connect(self.failures.append)
        self.orch.stateChanged.connect(self.states.append)
        self.orch.cancelled.connect(self.cancels.append)
        self.orch.swapped.connect(lambda *a: self.swaps.append(a))
        self.orch.undone.connect(lambda: self.undos.append(1))
        self._wait_for = wait_for

    def speak(self, seconds=2.0):
        """Hold the hotkey for this long, without really waiting."""
        self.orch.on_hotkey_down()
        if self.orch._recording:
            self.orch._recording.started -= seconds
        self.orch.on_hotkey_up()

    def settle(self):
        self._wait_for(lambda: self.orch.state == PipelineState.IDLE
                       and not self.orch._tasks.unfinished_tasks, what="idle")

    def dictate(self, seconds=2.0):
        self.speak(seconds)
        self.settle()
        return self.sessions[-1] if self.sessions else None


@pytest.fixture
def rig(wait_for):
    return lambda **kw: Rig(wait_for, **kw)


# --- the hotkey -------------------------------------------------------------
def test_hold_records_while_held_and_processes_on_release(rig):
    r = rig()
    r.orch.on_hotkey_down()
    assert r.orch.state == PipelineState.RECORDING and r.mic.started == 1
    time.sleep(0.4)  # exceed the short-tap guard
    r.orch.on_hotkey_up()
    r.settle()
    assert r.mic.stopped == 1
    assert r.desktop.text == "Hello world."
    assert r.states[0] == "recording" and r.states[-1] == "idle"


def test_short_tap_is_discarded(rig):
    r = rig()
    r.orch.on_hotkey_down()
    r.orch.on_hotkey_up()  # released almost immediately
    assert r.orch.state == PipelineState.IDLE and r.mic.stopped == 1
    r.settle()
    assert r.desktop.text == "" and not r.sessions and not r.failures


def test_toggle_mode_ignores_release(rig):
    r = rig()
    r.cfg.hotkey.mode = "toggle"
    r.orch.on_hotkey_down()  # acts as toggle -> start
    r.orch.on_hotkey_up()    # ignored in toggle mode
    assert r.orch.state == PipelineState.RECORDING
    r.orch.on_hotkey_down()  # second press -> stop & process
    r.settle()
    assert r.desktop.text == "Hello world."


def test_another_shortcut_leaves_no_recording_behind(rig):
    r = rig()
    r.orch.on_hotkey_down()         # Ctrl+Alt ...
    r.orch.on_hotkey_interrupted()  # ... V
    r.orch.on_hotkey_up()
    r.settle()
    assert r.mic.stopped == 1 and not r.sessions and not r.failures


def test_pause_keeps_the_microphone_closed(rig):
    r = rig()
    r.orch.set_paused(True)
    r.speak()
    assert r.mic.started == 0
    r.orch.set_paused(False)
    assert r.dictate().rewritten == "Hello world."


# --- words are never lost -----------------------------------------------------
@pytest.mark.parametrize("error, kind", [
    (LLMError("Ollama is off", kind="offline", short="Ollama isn't running"), "offline"),
    (LLMError("pull it", kind="missing"), "missing"),
    (ValueError("a bug"), "error"),
])
def test_failed_cleanup_pastes_and_saves_the_exact_words(rig, error, kind):
    r = rig(texts=["there is no phreesia record"])
    r.cfg.llm.start_ollama = False
    r.llm.error = error
    session = r.dictate()
    assert r.desktop.text == session.rewritten == "there is no Phreesia record"
    assert r.history.rows == [session]
    assert session.problem and session.problem_kind == kind and session.model == ""


def test_slow_cleanup_gives_up_and_uses_the_exact_words(rig):
    r = rig()
    r.cfg.llm.timeout_s = 1
    r.llm.gate.clear()  # never answers
    session = r.dictate()
    assert r.desktop.text == "hello world" and session.problem_kind == "slow"


@pytest.mark.parametrize("said, wrote", [
    ("treated with point one percent cream", "Treated with 1% cream."),
    ("what's the capital of france", ""),
])
def test_untrustworthy_cleanup_is_not_pasted(rig, said, wrote):
    r = rig(texts=[said], reply=wrote)
    session = r.dictate()
    assert r.desktop.text == said and session.problem_kind == "rejected"


def test_words_survive_a_blocked_clipboard(rig):
    r = rig()
    r.desktop.busy = win.ClipboardBusy()
    session = r.dictate()
    assert r.history.rows == [session] and session.delivery == "kept"
    assert "clipboard" in session.problem


def test_text_is_only_copied_if_another_app_came_to_the_front(rig):
    r = rig()
    r.stt.gate.clear()
    r.speak()
    r.desktop.front = fakes.OUTLOOK
    r.stt.gate.set()
    r.settle()
    assert r.desktop.text == "" and r.desktop.clipboard == "Hello world."
    assert r.sessions[0].delivery == "moved" and r.sessions[0].app == "Notepad"


def test_talking_while_busy_keeps_both_dictations_in_order(rig):
    r = rig(raw=True, texts=["first ", "second"])
    r.stt.gate.clear()
    r.speak()
    r.speak()  # the first is still being transcribed
    assert r.mic.started == 2
    r.stt.gate.set()
    r.settle()
    assert [s.raw_transcript for s in r.sessions] == ["first", "second"]


def test_nothing_is_typed_while_the_hotkey_is_held_again(rig):
    r = rig(raw=True, texts=["first", "second"])
    r.stt.gate.clear()
    r.speak()
    r.orch.on_hotkey_down()  # talking again
    r.desktop.held = True    # the fake desktop fails if keys are sent now
    r.stt.gate.set()
    time.sleep(0.1)
    assert r.desktop.text == ""
    r.desktop.held = False
    r.orch._recording.started -= 2
    r.orch.on_hotkey_up()
    r.settle()
    assert r.desktop.text == "firstsecond"


# --- nothing goes wrong silently ------------------------------------------------
def test_a_dead_microphone_is_reported(rig):
    r = rig()
    r.mic.error = MicrophoneError("No microphone found. Plug one in and try again.")
    r.speak()
    assert r.failures == ["No microphone found. Plug one in and try again."]
    assert r.orch.state == PipelineState.IDLE
    r.mic.error = None
    assert r.dictate().rewritten == "Hello world."  # and the next one works


def test_no_speech_is_reported_unless_the_recording_was_very_short(rig):
    r = rig(texts=[""])
    r.dictate(seconds=1.0)
    assert not r.failures
    r.dictate(seconds=3.0)
    assert r.failures == ["I didn't hear any words."]
    r.mic.audio = r.mic.audio * 0
    r.dictate(seconds=3.0)
    assert "muted" in r.failures[-1]


def test_speech_recognition_failure_is_reported(rig):
    r = rig()
    r.stt.error = RuntimeError("boom")
    r.dictate()
    assert "Speech recognition failed" in r.failures[0]


def test_dictated_text_never_reaches_the_log(rig, caplog):
    caplog.set_level(logging.DEBUG, logger="larkyn")
    r = rig(texts=["zanzibar marmalade"], reply="Zanzibar marmalade.")
    r.dictate()
    r.llm.error = LLMError("off", kind="error")
    r.dictate()
    assert len(r.sessions) == 2 and caplog.text
    assert "zanzibar" not in caplog.text.lower()


# --- exact words --------------------------------------------------------------
def test_raw_mode_never_asks_the_ai_but_applies_names_and_commands(rig):
    r = rig(raw=True, texts=["ask freesia about it new line then a new line of products"])
    session = r.dictate()
    assert r.llm.asked == r.llm.warmed == 0
    assert r.desktop.text == "Ask Phreesia about it\nThen a new line of products"
    assert session.model == "" and not session.problem


def test_whisper_is_told_the_users_names(rig):
    r = rig()
    r.dictate()
    assert r.stt.hints == ["Phreesia"]


# --- cancel, skip, undo, swap -----------------------------------------------------
def test_escape_drops_the_recording(rig):
    r = rig()
    r.orch.on_hotkey_down()
    assert r.orch.can_cancel
    r.orch.cancel()
    r.orch.on_hotkey_up()
    r.settle()
    assert r.cancels == ["Nothing pasted"] and not r.sessions and not r.orch.can_cancel


def test_escape_stops_a_cleanup_at_once(rig):
    r = rig()
    r.llm.gate.clear()
    r.speak()
    r._wait_for(lambda: r.llm.asked)
    assert r.orch.can_cancel
    t0 = time.monotonic()
    r.orch.cancel()
    r.settle()
    assert time.monotonic() - t0 < 0.5
    assert r.cancels == ["Nothing pasted"] and r.desktop.text == "" and not r.history.rows


def test_skip_uses_the_exact_words_without_waiting(rig):
    r = rig()
    r.llm.gate.clear()
    r.speak()
    r._wait_for(lambda: r.orch.state == PipelineState.REWRITING)
    r.orch.skip_cleanup()
    r.settle()
    assert r.desktop.text == "hello world" and not r.sessions[0].problem


def test_undo_takes_the_paste_back(rig):
    r = rig()
    r.dictate()
    assert r.orch.can_undo
    r.orch.undo()
    r.settle()
    assert r.desktop.text == "" and r.undos == [1] and not r.orch.can_undo


def test_undo_is_withdrawn_once_the_user_types(rig):
    r = rig()
    r.dictate()
    r.orch.on_typed()
    assert not r.orch.can_undo
    r.orch.undo()
    r.settle()
    assert r.desktop.text == "Hello world." and r.failures


def test_no_undo_in_a_terminal_or_after_switching_apps(rig):
    r = rig()
    r.desktop.front = fakes.TERMINAL
    r.dictate()
    assert r.desktop.text and not r.orch.can_undo
    r.desktop.front = fakes.NOTEPAD
    r.dictate()
    r.desktop.front = fakes.OUTLOOK
    assert not r.orch.can_undo


def test_swap_to_the_exact_words_and_back(rig):
    r = rig()
    session = r.dictate()
    r.orch.use_version(session, exact=True)
    r.settle()
    assert r.desktop.text == "hello world"
    r.orch.use_version(session, exact=False)
    r.settle()
    assert r.desktop.text == "Hello world."
    assert [(exact, how) for _s, exact, how in r.swaps] == [(True, "pasted"), (False, "pasted")]


def test_retry_starts_ollama_and_swaps_in_the_clean_text(rig):
    r = rig()
    r.cfg.llm.start_ollama = False
    r.llm.error = LLMError("off", kind="offline", short="Ollama isn't running")
    session = r.dictate()
    assert r.desktop.text == "hello world" and r.llm.started == 0
    r.orch.clean_up(session)
    r.settle()
    assert r.llm.started == 1 and r.desktop.text == "Hello world."
    assert r.history.updated is session and session.model and not session.problem


def test_late_cleanup_is_only_copied_if_the_user_typed_on(rig):
    r = rig(raw=True)
    session = r.dictate()
    r.orch.on_typed()
    r.orch.clean_up(session)
    r.settle()
    assert r.desktop.text == "hello world" and r.desktop.clipboard == "Hello world."
    assert session.delivery == "moved"


@pytest.mark.parametrize("allowed", [True, False])
def test_a_late_cleanup_starts_ollama_if_it_may(rig, allowed):
    r = rig(raw=True)
    r.cfg.llm.start_ollama = allowed
    session = r.dictate()
    r.llm.error = LLMError("off", kind="offline", short="Ollama isn't running")
    r.orch.clean_up(session)
    r.settle()
    assert r.llm.started == allowed
    assert r.desktop.text == ("Hello world." if allowed else "hello world")
    assert r.failures == ([] if allowed else
                          ["Ollama isn't running. Your exact words are still there."])
    # It was an exception: with exact words chosen, the model isn't kept in memory.
    assert r.llm.released and not r.llm.held


@pytest.mark.parametrize("replace, message", [(True, ["Kept your exact words"]), (False, [])])
def test_stopping_a_late_cleanup(rig, replace, message):
    r = rig(raw=True)
    session = r.dictate()
    r.llm.gate.clear()
    r.orch.clean_up(session, replace)
    r._wait_for(lambda: r.llm.asked)
    assert r.orch.is_cleaning_up(session)
    r.orch.cancel()
    r.settle()
    assert r.cancels == message and not r.orch.is_cleaning_up(session)
    assert r.desktop.text == "hello world" and not r.failures


def test_new_dictation_drops_a_late_cleanup(rig):
    r = rig(raw=True)
    session = r.dictate()
    r.llm.gate.clear()
    r.orch.clean_up(session)
    r._wait_for(lambda: r.llm.asked)
    r.dictate()
    assert r.desktop.text == "hello worldhello world" and len(r.sessions) == 2


# --- speed ----------------------------------------------------------------------
def test_everything_is_woken_while_the_user_talks(rig):
    r = rig()
    r.orch.on_hotkey_down()
    r._wait_for(lambda: r.stt.nudged and r.llm.warmed)
    r.orch.cancel()


def test_ollama_is_started_when_talking_begins_but_not_again_if_that_failed(rig):
    r = rig()
    r.llm.error = LLMError("off", kind="offline")
    r.llm.server_starts = False
    r.dictate()
    r.dictate()
    assert r.llm.started == 1
    assert r.desktop.text == "hello worldhello world"


def test_warm_up_loads_the_ai_only_if_it_is_used(rig):
    r = rig(raw=True)
    r.orch.warm_up()
    r._wait_for(lambda: r.stt.preloaded)
    time.sleep(0.05)
    assert r.llm.warmed == 0
    r = rig()
    r.orch.warm_up()
    r._wait_for(lambda: r.stt.preloaded and r.llm.warmed == 1)


def test_the_ai_is_loaded_as_soon_as_ollama_is_up(rig, monkeypatch):
    monkeypatch.setattr(orchestrator, "_RETRY_S", 0.01)
    r = rig()
    r.llm.error = LLMError("off", kind="offline")
    r.orch.warm_up()  # with Windows, Larkyn can be the first to start
    r._wait_for(lambda: r.llm.warmed >= 3)
    r.llm.error = None
    r._wait_for(lambda: r.llm.held)
    times = r.llm.warmed
    time.sleep(0.1)
    assert r.llm.warmed == times and r.llm.started == 0


def test_words_do_not_wait_for_a_model_that_loads_for_long(rig, monkeypatch):
    monkeypatch.setattr(orchestrator, "_LOADING_S", 0.1)
    r = rig()
    r.llm.loading.clear()
    session = r.dictate()
    assert r.desktop.text == "hello world" and session.problem == "The AI is still loading"
    # The next one isn't held up at all.
    monkeypatch.setattr(orchestrator, "_LOADING_S", 60)
    r.dictate()
    assert r.desktop.text == "hello worldhello world"
    assert r.llm.warmed == 1 and r.llm.asked == 0
    # Whoever asks for the cleanup does wait, and gets it.
    r.orch.clean_up(r.sessions[-1])
    r._wait_for(lambda: r.orch.state == PipelineState.REWRITING)
    r.llm.loading.set()
    r.settle()
    assert r.desktop.text == "hello worldHello world." and not r.failures


def test_a_late_cleanup_loads_the_model_in_its_own_time(rig):
    r = rig(raw=True)
    r.cfg.llm.timeout_s = 0.1
    session = r.dictate()
    r.llm.loading.clear()
    r.orch.clean_up(session)
    r._wait_for(lambda: r.failures)
    assert r.failures == ["The AI is still loading. Your exact words are still there."]
    r.llm.loading.set()  # giving up on it didn't stop it
    r.orch.clean_up(session)
    r.settle()
    assert r.desktop.text == "Hello world." and r.llm.asked == 1


def test_a_new_model_does_not_wait_for_the_old_one(rig):
    r = rig()
    r.llm.loading.clear()
    r.orch.warm_ai()
    new = fakes.FakeLLM("Hello, world.")
    r.orch.set_llm_provider(new)
    r._wait_for(lambda: new.held)
    assert r.dictate().rewritten == "Hello, world."
    r.llm.loading.set()


def test_a_model_that_finishes_loading_too_late_is_let_go(rig):
    r = rig()
    r.llm.loading.clear()
    r.orch.warm_ai()
    r.orch.set_raw_mode(True)
    r._wait_for(lambda: r.llm.released == 1)
    r.llm.loading.set()
    r._wait_for(lambda: r.llm.released == 2)
    assert not r.llm.held


def test_turning_cleanup_off_frees_the_model(rig):
    r = rig()
    r.orch.set_raw_mode(True)
    r._wait_for(lambda: r.llm.released)
    r.orch.set_raw_mode(False)
    r._wait_for(lambda: r.llm.warmed)


@pytest.mark.parametrize("allowed", [True, False])
def test_turning_cleanup_on_starts_ollama_if_it_may(rig, allowed):
    r = rig(raw=True)
    r.cfg.llm.start_ollama = allowed
    r.llm.error = LLMError("off", kind="offline")
    r.orch.set_raw_mode(False)
    r._wait_for(lambda: not r.orch._warming.is_alive())
    assert r.llm.started == allowed and r.llm.held == allowed


# --- writing style --------------------------------------------------------------
def test_style_follows_the_app(rig):
    r = rig()
    r.orch.set_profile("auto")
    r.desktop.front = fakes.OUTLOOK
    assert r.dictate().profile == "email"
    assert "professional email" in r.llm.messages[-1].content
    r.desktop.front = fakes.NOTEPAD
    assert r.dictate().profile == "general"
