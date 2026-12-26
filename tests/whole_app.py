"""The whole app, with stand-ins for the keyboard, the microphone, the models and the
desktop: start it, open two pages of the big window, dictate, and quit from the tray menu.

test_app.py runs this in a process of its own, since there can be only one QApplication.
"""

import os

import fakes
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QSystemTrayIcon, QWidget

import larkyn.__main__ as app
from larkyn.core.orchestrator import Orchestrator
from larkyn.output.sink import SystemOutputSink

desktop, trays = fakes.FakeDesktop(), []


class Tray(app.TrayController):
    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        trays.append(self)


class App(app.QApplication):
    def exec(self):
        QTimer.singleShot(0, use_it)
        return super().exec()


class Stubborn(QWidget):
    """Doesn't close, like the big window. Qt closes windows in a random order, so
    that one alone would get in the way of quitting only now and then."""

    def closeEvent(self, event):
        event.ignore()


def use_it():
    tray, = trays
    stubborn = Stubborn()
    menu = {action.text(): action for action in tray._menu.actions()}

    def leave(_session):
        print("wrote:", desktop.text, flush=True)
        stubborn.show()
        QTimer.singleShot(100, menu["Quit Larkyn"].trigger)

    menu["AI cleanup"].trigger()
    menu["Dictations"].trigger()
    tray._orch.finished.connect(leave)
    tray._orch.on_hotkey_down()
    QTimer.singleShot(400, tray._orch.on_hotkey_up)


app._GUARD = f"Larkyn_test_{os.getpid()}"  # leaves a Larkyn that is running alone
app._pipe_name = lambda: app._GUARD
app.QApplication, app.TrayController = App, Tray
app.HotkeyListener.start = lambda self: None
app.build_transcriber = lambda config: fakes.FakeTranscriber("um hello the the world")
app.build_llm = lambda config: fakes.FakeLLM("Hello world.")
app.SoundDeviceCapture = lambda **options: fakes.FakeCapture()
app.SystemOutputSink = lambda **options: SystemOutputSink(0, desktop)
app.Orchestrator = lambda *parts, **more: Orchestrator(*parts, desktop, **more)
QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: True)

raise SystemExit(app.main())
