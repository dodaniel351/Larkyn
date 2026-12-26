"""The entry point: the hotkey's way to the pipeline, starting Larkyn twice, and the
whole app from start to quit."""

import os
import subprocess
import sys
import threading
import types

import pytest

import larkyn.__main__ as app
from larkyn.hotkey import HotkeyListener


class FakeListener:
    made = []

    def __init__(self, spec, on_activate, on_deactivate, **callbacks):
        if spec == "broken":
            raise ValueError("no such key")
        self.spec, self.running = spec, False
        self.press, self.release = on_activate, on_deactivate
        self.__dict__.update(callbacks)
        FakeListener.made.append(self)

    def start(self):
        self.running = True

    def stop(self):
        self.running = False


@pytest.fixture
def hotkey(qt_app, monkeypatch):
    monkeypatch.setattr(app, "HotkeyListener", FakeListener)
    FakeListener.made = []
    calls = []
    orch = types.SimpleNamespace(can_cancel=False, can_undo=False)
    for name in ("on_hotkey_down", "on_hotkey_up", "on_hotkey_interrupted", "cancel", "on_typed"):
        setattr(orch, name, lambda name=name: calls.append((name, threading.current_thread())))
    bridge = app.Hotkey(orch, on_typed=lambda: calls.append(("tag", threading.current_thread())))
    return types.SimpleNamespace(bridge=bridge, orch=orch, calls=calls)


def test_the_callbacks_arrive_on_the_qt_thread(hotkey, wait_for):
    hotkey.bridge.listen("<f9>")
    listener, = FakeListener.made
    hotkey.orch.can_undo = True

    def hook():
        for callback in (listener.press, listener.on_interrupt, listener.release,
                         listener.on_escape, listener.on_typed):
            callback()

    thread = threading.Thread(target=hook)
    thread.start()
    thread.join()
    assert hotkey.calls == []  # the hook's thread is never held up
    wait_for(lambda: len(hotkey.calls) == 6)
    assert [name for name, _ in hotkey.calls] == [
        "on_hotkey_down", "on_hotkey_interrupted", "on_hotkey_up", "cancel", "on_typed", "tag"]
    assert {thread for _, thread in hotkey.calls} == {threading.main_thread()}


def test_ordinary_typing_is_ignored(hotkey, qt_app):
    hotkey.bridge.listen("<f9>")
    FakeListener.made[0].on_typed()
    qt_app.processEvents()
    assert hotkey.calls == []
    assert FakeListener.made[0].wants_escape() is False
    hotkey.orch.can_cancel = True
    assert FakeListener.made[0].wants_escape() is True


def test_changing_the_hotkey_ends_the_old_one(hotkey):
    problems = []
    hotkey.bridge.failed.connect(problems.append)
    hotkey.bridge.listen("<f9>")
    hotkey.bridge.listen("<ctrl>+<alt>")
    old, new = FakeListener.made
    assert not old.running and new.running and new.spec == "<ctrl>+<alt>"
    assert problems == []


def test_a_hotkey_that_cannot_work_is_reported(hotkey, monkeypatch, qt_app):
    monkeypatch.setattr(app, "HotkeyListener", HotkeyListener)
    problems = []
    hotkey.bridge.failed.connect(problems.append)
    hotkey.bridge.listen("<nonsense>")
    assert problems and "Choose another one" in problems[0]


def test_choosing_a_new_hotkey_does_not_record(hotkey, wait_for, monkeypatch):
    from larkyn.ui.pages.settings import HotkeyEdit

    edit = HotkeyEdit("<ctrl>+<alt>")
    monkeypatch.setattr(app.QApplication, "focusWidget", lambda: edit)
    hotkey.bridge.listen("<ctrl>+<alt>")
    FakeListener.made[0].press()
    FakeListener.made[0].release()
    wait_for(lambda: hotkey.calls)
    assert [name for name, _ in hotkey.calls] == ["on_hotkey_up"]  # nothing to stop: harmless


def test_starting_larkyn_again_opens_the_panel(wait_for, monkeypatch):
    monkeypatch.setattr(app, "_pipe_name", lambda: f"Larkyn-test-{os.getpid()}")
    opened = []
    assert not app.open_running_larkyn()  # nobody there
    server = app.answer_new_launches(types.SimpleNamespace(open=lambda: opened.append(1)))
    assert app.open_running_larkyn()
    wait_for(lambda: opened == [1])
    server.close()


def test_the_whole_app_from_start_to_quit():
    """Quitting is part of it: Qt may refuse to quit, or crash, over open windows."""
    here = os.path.dirname(os.path.abspath(__file__))
    run = subprocess.run([sys.executable, os.path.join(here, "whole_app.py")], timeout=20,
                         env=dict(os.environ, PYTHONPATH=os.path.dirname(here)),
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert run.returncode == 0, run.stderr
    assert "wrote: Hello world." in run.stdout and "Larkyn stopped" in run.stderr
    assert "ERROR" not in run.stderr and "Traceback" not in run.stderr
