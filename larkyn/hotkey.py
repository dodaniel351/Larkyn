"""Robust global hotkey detection.

pynput's ``GlobalHotKeys`` proved unreliable for modifier combos like
Ctrl+Alt+Space on Windows. Instead we run a raw keyboard ``Listener`` (which
does receive the events) and track a normalized set of pressed keys, firing on
the rising edge when the target combo becomes fully held. Left/right modifier
variants are normalized, and letter/digit keys are normalized by virtual-key
code so combos work even while Ctrl is held (which otherwise mangles ``char``).

The listener only ever keeps which keys are down at this moment. It never records
or passes on what was typed.
"""

from __future__ import annotations

import logging
import threading
import time

from pynput import keyboard
from pynput.keyboard import Key, KeyCode

from larkyn import win

log = logging.getLogger("larkyn.hotkey")

_MOD_ALIASES = {
    "ctrl": Key.ctrl, "control": Key.ctrl,
    "alt": Key.alt, "alt_gr": Key.alt, "option": Key.alt,
    "shift": Key.shift,
    "cmd": Key.cmd, "win": Key.cmd, "super": Key.cmd, "meta": Key.cmd,
    "space": Key.space, "enter": Key.enter, "return": Key.enter,
    "tab": Key.tab, "esc": Key.esc, "escape": Key.esc,
}


def _normalize(key):
    if key in (Key.ctrl_l, Key.ctrl_r):
        return Key.ctrl
    if key in (Key.alt_l, Key.alt_r, Key.alt_gr):
        return Key.alt
    if key in (Key.shift_l, Key.shift_r):
        return Key.shift
    if key in (Key.cmd_l, Key.cmd_r):
        return Key.cmd
    if isinstance(key, KeyCode):
        vk = key.vk
        if vk is not None:
            if 0x41 <= vk <= 0x5A:           # A-Z
                return KeyCode.from_char(chr(vk).lower())
            if 0x30 <= vk <= 0x39:           # 0-9
                return KeyCode.from_char(chr(vk))
        if key.char:
            return KeyCode.from_char(key.char.lower())
    return key


def parse_hotkey(spec: str) -> set:
    """Parse '<ctrl>+<alt>+<space>' (or 'ctrl+alt+h', '<f9>', ...) into keys."""
    keys: set = set()
    for raw in spec.split("+"):
        tok = raw.strip().lower().strip("<>")
        if not tok:
            continue
        if tok in _MOD_ALIASES:
            keys.add(_MOD_ALIASES[tok])
        elif len(tok) == 1:
            keys.add(KeyCode.from_char(tok))
        elif hasattr(Key, tok):              # f1..f24, home, end, etc.
            keys.add(getattr(Key, tok))
        else:
            log.warning("Unrecognized hotkey token: %r", raw)
    return keys


_MODIFIERS = {Key.ctrl, Key.alt, Key.shift, Key.cmd}
_MODIFIER_VKS = {
    Key.ctrl: (win.VK_CONTROL,), Key.alt: (win.VK_MENU,), Key.shift: (win.VK_SHIFT,),
    Key.cmd: (win.VK_LWIN, win.VK_RWIN),
}
_KEY_UP_MESSAGES = (0x0101, 0x0105)  # WM_KEYUP, WM_SYSKEYUP
_VK_ESCAPE = 0x1B


def _vks(key) -> tuple[int, ...]:
    """Windows' codes for a key from ``parse_hotkey``."""
    if key in _MODIFIER_VKS:
        return _MODIFIER_VKS[key]
    if isinstance(key, Key):
        return (key.value.vk,)
    vk = win.vk_for_char(key.char)
    return (vk,) if vk else ()


class HotkeyListener:
    """Fires ``on_activate`` when the combo becomes fully held, and
    ``on_deactivate`` (if given) when any combo key is then released —
    enabling push-to-talk (hold to record, release to process).

    The other callbacks are optional:

    * ``on_interrupt`` — the combo was the start of another shortcut. With the
      hotkey Ctrl+Alt, pressing Ctrl+Alt+V must not leave a recording behind.
    * ``on_escape`` — Esc was pressed while ``wants_escape()`` was true. The app
      in front doesn't see that Esc.
    * ``on_typed`` — some other key was pressed.

    They run on the keyboard hook's thread, so they must return at once: Windows
    holds every keystroke until the hook is done.
    """

    INTERRUPT_S = 1.5  # after this, another key is a slip and not a shortcut

    def __init__(self, spec: str, on_activate, on_deactivate=None, *, on_interrupt=None,
                 on_escape=None, wants_escape=None, on_typed=None, key_down=win.key_down) -> None:
        self.spec = spec
        self._target = parse_hotkey(spec)
        self._on_activate = on_activate
        self._on_deactivate = on_deactivate
        self._on_interrupt = on_interrupt
        self._on_escape = on_escape
        self._wants_escape = wants_escape
        self._on_typed = on_typed
        self._key_down = key_down
        self._pressed: set = set()
        self._active = False
        self._since = 0.0
        self._escape_at: float | None = None  # last event of an Esc we swallowed
        self._lock = threading.Lock()
        self._listener = None
        self._stopped = threading.Event()

    def start(self) -> None:
        if not self._target:
            raise ValueError(f"Could not parse hotkey: {self.spec!r}")
        self._listen()
        threading.Thread(target=self._watch, daemon=True, name="hotkey-watch").start()

    def _listen(self) -> None:
        self._listener = keyboard.Listener(
            on_press=self._on_press, on_release=self._on_release,
            win32_event_filter=self._filter,
        )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        self._stopped.set()
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    # --- events -------------------------------------------------------------
    def _filter(self, message, data) -> bool:
        """Sees each key before the app does. False hides it from the listener."""
        if data.dwExtraInfo == win.OWN_KEYS:
            return False  # Larkyn's own Ctrl+V or Ctrl+Z
        if data.vkCode == _VK_ESCAPE and self._takes_escape(message not in _KEY_UP_MESSAGES):
            self._listener.suppress_event()
        return True

    def _takes_escape(self, pressed: bool) -> bool:
        """Should this Esc event be kept from the app? Once an Esc has cancelled
        something, its repeats and its release belong to the same key press."""
        now = time.monotonic()
        ours = self._escape_at is not None and now - self._escape_at < 1.2
        if not ours and pressed and Key.esc not in self._target and self._wants_escape \
                and self._wants_escape():
            ours = True
            self._call(self._on_escape)
        self._escape_at = now if ours and pressed else None
        return ours

    def _on_press(self, key) -> None:
        norm = _normalize(key)
        self._pressed.add(norm)
        if norm not in self._target:
            if self._active:
                if self._target <= _MODIFIERS and time.monotonic() - self._since < self.INTERRUPT_S:
                    self._call(self._on_interrupt)
            elif norm not in _MODIFIERS:
                self._call(self._on_typed)
            return
        if self._active or not self._target <= self._pressed:
            return
        # Windows never reports a key let go on its own screens (Ctrl+Alt+Del, the
        # lock screen). Without this check, Alt+Tab afterwards would start recording.
        gone = {k for k in self._target - {norm} if not self._held(k)}
        if gone:
            self._pressed -= gone
            return
        self._active = True
        self._since = time.monotonic()
        self._call(self._on_activate)

    def _on_release(self, key) -> None:
        norm = _normalize(key)
        self._pressed.discard(norm)
        if norm in self._target:
            self._deactivate()  # re-arm once any combo key is released

    def _deactivate(self) -> None:
        with self._lock:
            if not self._active:
                return
            self._active = False
        self._call(self._on_deactivate)

    @staticmethod
    def _call(callback) -> None:
        if callback is None:
            return
        try:
            callback()
        except Exception:  # an error here would end the listener for good
            log.exception("Hotkey callback raised")

    # --- missed events ------------------------------------------------------
    def _held(self, key) -> bool:
        return any(self._key_down(vk) for vk in _vks(key))

    def _watch(self) -> None:
        """Compare what the listener believes with the keys' real state."""
        wrong = 0
        while not self._stopped.wait(0.25):
            held = all(self._held(k) for k in self._target)
            wrong = wrong + 1 if held != self._active else 0
            if wrong < 3:
                continue
            wrong = 0
            if self._active:
                log.info("The hotkey was let go without Windows saying so")
                self._pressed -= self._target
                self._deactivate()
            else:
                # Windows drops a hook that once answered too slowly.
                log.warning("The hotkey stopped responding; listening again")
                self._listener.stop()
                self._pressed.clear()
                self._listen()
