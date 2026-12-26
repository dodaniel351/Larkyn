"""Larkyn application entry point.

Builds the pipeline, the panel, the overlay, the tray icon and the global hotkey,
and wires the signal bus so settings changes apply live (LLM provider, Whisper
engine, hotkey, theme) without a restart.
"""

from __future__ import annotations

import ctypes
import functools
import getpass
import logging
import sys

from PySide6.QtCore import QObject, QSharedMemory, Qt, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from larkyn import __version__
from larkyn.audio.capture import SoundDeviceCapture
from larkyn.config import AppConfig, history_db_path
from larkyn.core.orchestrator import Orchestrator
from larkyn.history.store import SqliteHistoryStore
from larkyn.hotkey import HotkeyListener
from larkyn.llm.factory import build_llm, build_services
from larkyn.llm.ollama_provider import REFRESH_S
from larkyn.logging_setup import setup_logging
from larkyn.output.sink import SystemOutputSink
from larkyn.stt.faster_whisper_engine import FasterWhisperEngine
from larkyn.ui import theme
from larkyn.ui.context import SignalBus, UiContext, hotkey_name
from larkyn.ui.icons import app_icon
from larkyn.ui.overlay import Overlay
from larkyn.ui.panel import Panel
from larkyn.ui.tray import TrayController

log = logging.getLogger("larkyn.main")


def build_transcriber(config: AppConfig) -> FasterWhisperEngine:
    return FasterWhisperEngine(
        model=config.stt.model,
        device=config.stt.device,
        compute_type=config.stt.compute_type,
        language=config.stt.language,
        beam_size=config.stt.beam_size,
        vad_filter=config.stt.vad_filter,
    )


# --- the hotkey ---------------------------------------------------------------
class Hotkey(QObject):
    """Brings the hotkey's callbacks from the keyboard hook's thread, where they
    must return at once, to the Qt thread."""

    _pressed = Signal()
    _released = Signal()
    _interrupted = Signal()
    _escaped = Signal()
    _typed = Signal()
    failed = Signal(str)

    def __init__(self, orchestrator: Orchestrator, on_typed) -> None:
        super().__init__()
        self._orch = orchestrator
        self._listener: HotkeyListener | None = None
        for signal, slot in ((self._pressed, self._on_pressed),
                             (self._released, orchestrator.on_hotkey_up),
                             (self._interrupted, orchestrator.on_hotkey_interrupted),
                             (self._escaped, orchestrator.cancel),
                             (self._typed, orchestrator.on_typed), (self._typed, on_typed)):
            signal.connect(slot, Qt.QueuedConnection)

    def listen(self, spec: str) -> None:
        self.stop()
        listener = HotkeyListener(
            spec, self._pressed.emit, self._released.emit, on_interrupt=self._interrupted.emit,
            on_escape=self._escaped.emit, wants_escape=lambda: self._orch.can_cancel,
            on_typed=self._on_any_key)
        try:
            listener.start()
        except Exception:
            log.exception("Could not listen for the hotkey %s", spec)
            self.failed.emit(f"The hotkey {hotkey_name(spec)} doesn't work. Choose another one "
                             "in Settings.")
            return
        self._listener = listener
        log.info("Listening for the hotkey %s", spec)

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def _on_any_key(self) -> None:
        # Runs for every key typed anywhere, so do nothing unless it matters.
        if self._orch.can_undo:
            self._typed.emit()

    def _on_pressed(self) -> None:
        # Pressing the keys to choose a new hotkey must not start a recording.
        if not QApplication.focusWidget() or not hasattr(QApplication.focusWidget(), "takes_hotkeys"):
            self._orch.on_hotkey_down()


# --- one Larkyn at a time -------------------------------------------------------
_GUARD = "Larkyn_singleton"  # shared with older versions, so they notice each other


def _pipe_name() -> str:
    return f"Larkyn-{getpass.getuser()}"


def open_running_larkyn() -> bool:
    """Ask the Larkyn that is already running to open its panel."""
    # Windows only lets the program the user just started pass on the front seat.
    ctypes.windll.user32.AllowSetForegroundWindow(-1)
    socket = QLocalSocket()
    socket.connectToServer(_pipe_name())
    return socket.waitForConnected(1000)


def answer_new_launches(panel: Panel) -> QLocalServer:
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)

    def on_connection() -> None:
        server.nextPendingConnection().deleteLater()
        panel.open()

    server.newConnection.connect(on_connection)
    if not server.listen(_pipe_name()):
        log.warning("Starting Larkyn again won't open the panel: %s", server.errorString())
    return server


def main() -> int:
    log_path = setup_logging()

    def _excepthook(exc_type, exc, tb):
        log.critical("Unhandled exception", exc_info=(exc_type, exc, tb))
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _excepthook
    minimized = "--minimized" in sys.argv  # started by Windows at sign-in

    app = QApplication(sys.argv)
    app.setApplicationName("Larkyn")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())

    # Single-instance guard so we don't register the hotkey twice.
    guard = QSharedMemory(_GUARD)
    if not guard.create(1):
        log.info("Larkyn is already running")
        if not minimized and not open_running_larkyn():  # an older version, or one that hangs
            QMessageBox.information(None, "Larkyn", "Larkyn is already running.")
        return 0
    log.info("=" * 60)
    log.info("Larkyn %s starting | python=%s | log=%s", __version__, sys.executable, log_path)

    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.error("No system tray available.")
        QMessageBox.critical(None, "Larkyn", "No system tray is available on this system.")
        return 1

    config = AppConfig.load()
    log.info("Config loaded | provider=%s model=%s whisper=%s hotkey=%s exact words=%s",
             config.llm.provider, config.llm.model, config.stt.model, config.hotkey.toggle,
             config.output.raw_mode)
    theme.load_fonts()

    # --- pipeline -----------------------------------------------------------
    capture = SoundDeviceCapture(sample_rate=16000, microphone=config.stt.microphone)
    sink = SystemOutputSink(paste_delay_ms=config.output.paste_delay_ms)
    history = SqliteHistoryStore(history_db_path())
    orchestrator = Orchestrator(
        config, capture, build_transcriber(config), build_llm(config.llm), sink, history,
        services=build_services())

    # --- UI -------------------------------------------------------------------
    bus = SignalBus()
    ctx = UiContext(config=config, orchestrator=orchestrator, history=history, bus=bus)
    overlay = Overlay(ctx)
    panel = Panel(ctx)

    @functools.cache
    def window():
        """The big window is only built when somebody opens it."""
        from larkyn.ui.mainwindow import MainWindow

        theme.apply(config.theme)
        bus.themeChanged.connect(theme.apply)
        return MainWindow(ctx)

    # Not app.quit(), which Qt gives up when a window, like the big one, stays alive.
    tray = TrayController(ctx, panel, window, on_quit=lambda: app.exit(0))
    panel.dictationsWanted.connect(lambda: window().show_dictations())
    panel.settingsWanted.connect(lambda: window().show_settings())
    overlay.settingsWanted.connect(lambda: window().show_settings())
    overlay.cloudWanted.connect(lambda: window().show_cloud())
    server = answer_new_launches(panel)

    # --- hotkey -----------------------------------------------------------------
    hotkey = Hotkey(orchestrator, on_typed=overlay.on_typed)
    hotkey.failed.connect(tray.notify)
    hotkey.listen(config.hotkey.toggle)
    # Load the models in the background now so the first dictation is instant.
    orchestrator.warm_up()

    # --- live-apply handlers ---------------------------------------------------
    def on_stt_changed() -> None:
        orchestrator.set_transcriber(build_transcriber(config))
        orchestrator.warm_up()  # load the new model before the next dictation

    bus.hotkeyChanged.connect(hotkey.listen)
    bus.llmChanged.connect(lambda: orchestrator.set_llm_provider(build_llm(config.llm)))
    bus.sttChanged.connect(on_stt_changed)
    bus.microphoneChanged.connect(lambda name: setattr(capture, "microphone", name))
    bus.outputChanged.connect(
        lambda: setattr(sink, "paste_delay_ms", config.output.paste_delay_ms))

    def keep_ai_loaded() -> None:
        if config.llm.keep_loaded == "always":
            orchestrator.warm_ai()

    refresh = QTimer(interval=REFRESH_S * 1000)
    refresh.timeout.connect(keep_ai_loaded)
    refresh.start()

    def on_quit() -> None:
        tray.hide()
        for widget in app.topLevelWidgets():
            widget.hide()  # the rest can take a moment
        hotkey.stop()
        orchestrator.shut_down()
        log.info("Larkyn stopped")

    app.aboutToQuit.connect(on_quit)

    if config.load_problem:
        panel.notify(config.load_problem)
        if minimized:
            tray.notify(config.load_problem)
    if not minimized:
        panel.open()
    # Keep everything alive for the lifetime of the app.
    app._larkyn_refs = (overlay, server, guard)  # type: ignore[attr-defined]
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
