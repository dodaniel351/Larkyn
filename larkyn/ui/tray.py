"""The tray icon. Click it for the panel, right-click it for the menu. A dot on
the icon shows when Larkyn is listening or working."""

from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from larkyn.core.interfaces import PipelineState
from larkyn.ui.context import UiContext, hotkey_name
from larkyn.ui.icons import tray_icon


class TrayController(QObject):
    def __init__(self, ctx: UiContext, panel, window, on_quit) -> None:
        super().__init__()
        self._orch = ctx.orchestrator
        self._config = ctx.config
        self._panel = panel
        self._tray = QSystemTrayIcon(self)
        self._tray.activated.connect(self._on_activated)

        self._menu = menu = QMenu()
        self._talk = menu.addAction("Start dictating", self._orch.toggle_from_menu)
        self._pause = menu.addAction(
            "Pause", lambda: self._orch.set_paused(not self._orch.paused))
        menu.addSeparator()
        menu.addAction("Dictations", lambda: window().show_dictations())
        menu.addAction("Words", lambda: window().show_words())
        menu.addAction("AI cleanup", lambda: window().show_cleanup())
        menu.addAction("Settings", lambda: window().show_settings())
        menu.addSeparator()
        menu.addAction("Quit Larkyn", on_quit)
        self._tray.setContextMenu(menu)

        self._orch.stateChanged.connect(lambda _s: self._show_state())
        self._orch.pausedChanged.connect(lambda _p: self._show_state())
        ctx.bus.hotkeyChanged.connect(lambda _k: self._show_state())
        self._show_state()
        self._tray.show()

    def _show_state(self) -> None:
        state, paused = self._orch.state, self._orch.paused
        self._tray.setIcon(tray_icon(state, paused))
        listening = state == PipelineState.RECORDING
        self._talk.setText("Stop and use the words" if listening else "Start dictating")
        self._talk.setEnabled(not paused)
        self._pause.setText("Resume" if paused else "Pause")
        if paused:
            status = "paused"
        elif listening:
            status = "listening"
        elif state != PipelineState.IDLE:
            status = "working"
        else:
            hold = self._config.hotkey.mode == "hold"
            status = f"{'hold' if hold else 'press'} {hotkey_name(self._config.hotkey.toggle)} to talk"
        self._tray.setToolTip(f"Larkyn: {status}")

    def _on_activated(self, reason) -> None:  # noqa: ANN001
        if reason == QSystemTrayIcon.Trigger:
            self._panel.toggle()
        elif reason == QSystemTrayIcon.DoubleClick:
            self._panel.open()  # the second click had taken the focus from it

    def notify(self, message: str) -> None:
        """A Windows notification, for problems found while starting up."""
        self._tray.showMessage("Larkyn", message, QSystemTrayIcon.Warning, 8000)

    def hide(self) -> None:
        self._tray.hide()
