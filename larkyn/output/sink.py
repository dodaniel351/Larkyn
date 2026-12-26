"""Deliver final text to the user.

- PASTE: copy to clipboard, then press Ctrl+V in the window the user spoke into.
- CLIPBOARD: copy only.
- DRAFT: keep it in history only; the clipboard is left untouched.

Larkyn's own windows never take the keyboard, so the user's app (Outlook, Teams,
Word, a browser, ...) still has it when the words are ready. If the user has
moved to another app meanwhile, the text is only copied: typing it into the
wrong place could put it in front of the wrong person.
"""

from __future__ import annotations

import time

from larkyn import win
from larkyn.core.interfaces import Delivery, OutputMode, OutputSink, Target

# Ctrl+Z doesn't take back a paste here (it can even stop a running program).
_TERMINALS = {
    "windowsterminal.exe", "conhost.exe", "openconsole.exe", "cmd.exe", "powershell.exe",
    "pwsh.exe", "mintty.exe", "putty.exe", "kitty.exe", "alacritty.exe", "wezterm-gui.exe",
}
# These send the clipboard to another computer, which takes a moment.
_REMOTE = {
    "mstsc.exe", "msrdc.exe", "msrdcw.exe", "vmconnect.exe", "wfica32.exe", "cdviewer.exe",
    "vmware-view.exe", "horizon-client.exe", "teamviewer.exe", "anydesk.exe",
    "screenconnect.windowsclient.exe",
}
_REMOTE_DELAY_S = 0.3
_KEYS_UP_S = 3.0  # longest wait for the user to let go of Ctrl, Alt, Shift or Win


class SystemOutputSink(OutputSink):
    def __init__(self, paste_delay_ms: int = 30, desktop=win) -> None:
        self.paste_delay_ms = paste_delay_ms
        self._desktop = desktop
        self._pasted_into: Target | None = None  # set while the last paste can be undone

    def deliver(self, text: str, mode: OutputMode, target: Target | None = None) -> Delivery:
        self._pasted_into = None
        if mode == OutputMode.DRAFT or not text:
            return Delivery.KEPT
        self._desktop.set_clipboard(text)
        if mode == OutputMode.CLIPBOARD:
            return Delivery.COPIED
        time.sleep(max(0, self.paste_delay_ms) / 1000)
        if target is not None and target.exe in _REMOTE:
            time.sleep(_REMOTE_DELAY_S)
        # With Ctrl+Alt still held, Ctrl+V would arrive as Ctrl+Alt+V.
        if not self._keys_are_up() or not self._in_front(target):
            return Delivery.MOVED
        self._desktop.send_ctrl("v")
        self._pasted_into = target
        return Delivery.PASTED

    @property
    def can_undo(self) -> bool:
        target = self._pasted_into
        return target is not None and target.exe not in _TERMINALS and self._in_front(target)

    def undo(self) -> bool:
        ok = self.can_undo and self._keys_are_up()
        self._pasted_into = None
        if ok:
            self._desktop.send_ctrl("z")
        return ok

    def replace(self, text: str) -> Delivery:
        target = self._pasted_into
        if self.undo():
            time.sleep(0.05)
            return self.deliver(text, OutputMode.PASTE, target)
        self._desktop.set_clipboard(text)
        return Delivery.MOVED

    def keep(self) -> None:
        self._pasted_into = None

    def _keys_are_up(self) -> bool:
        deadline = time.monotonic() + _KEYS_UP_S
        while self._desktop.modifiers_down():
            if time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True

    def _in_front(self, target: Target | None) -> bool:
        if target is None:
            return True
        now = self._desktop.foreground_target()
        return now is not None and now.process == target.process
