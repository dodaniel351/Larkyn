import types

import pytest
from pynput.keyboard import Key, KeyCode

from larkyn import win
from larkyn.hotkey import HotkeyListener, _normalize, _vks, parse_hotkey


class Keyboard:
    """Presses keys on a listener, and knows which are physically down."""

    def __init__(self, spec, **callbacks):
        self.down = set()
        self.calls = []
        note = lambda name: lambda: self.calls.append(name)  # noqa: E731
        self.listener = HotkeyListener(
            spec, note("on"), note("off"), on_interrupt=note("interrupt"),
            on_typed=note("typed"), on_escape=note("escape"),
            key_down=lambda vk: vk in self.down, **callbacks)

    def press(self, *keys):
        for key in keys:
            self.listener._on_press(key)
            self.down.update(_vks(_normalize(key)))

    def release(self, *keys):
        for key in keys:
            self.down.difference_update(_vks(_normalize(key)))
            self.listener._on_release(key)

    def event(self, vk, up=False, extra=None):
        """A raw key event, as Windows hands it to the hook. True = hidden from the app."""
        hidden = []
        self.listener._listener = types.SimpleNamespace(suppress_event=lambda: hidden.append(1))
        data = types.SimpleNamespace(vkCode=vk, dwExtraInfo=extra)
        self.seen = self.listener._filter(0x0101 if up else 0x0100, data)
        return bool(hidden)


def test_parse_default_hotkey():
    keys = parse_hotkey("<ctrl>+<alt>+<space>")
    assert keys == {Key.ctrl, Key.alt, Key.space}


def test_parse_letter_hotkey():
    keys = parse_hotkey("ctrl+alt+h")
    assert Key.ctrl in keys and Key.alt in keys
    assert KeyCode.from_char("h") in keys


def test_parse_modifier_only_combo():
    # Ctrl + Windows key
    assert parse_hotkey("<ctrl>+<cmd>") == {Key.ctrl, Key.cmd}
    assert parse_hotkey("<ctrl>+<win>") == {Key.ctrl, Key.cmd}


def test_modifier_only_combo_fires_and_rearms():
    kb = Keyboard("<ctrl>+<cmd>")
    kb.press(Key.ctrl_l)
    assert kb.calls == []
    kb.press(Key.cmd_l)             # win key completes the combo
    assert kb.calls == ["on"]
    kb.release(Key.cmd_l)           # released -> process, and re-arm
    kb.press(Key.cmd_r)             # right win key also works
    assert kb.calls == ["on", "off", "on"]


def test_release_callback_fires_once_for_push_to_talk():
    kb = Keyboard("<ctrl>+<cmd>")
    kb.press(Key.ctrl_l, Key.cmd_l)
    kb.release(Key.cmd_l, Key.ctrl_l)
    assert kb.calls == ["on", "off"]
    kb.press(Key.ctrl_l)            # ctrl alone never triggers either
    kb.release(Key.ctrl_l)
    assert kb.calls == ["on", "off"]


def test_fires_once_and_rearms_with_modifier_normalization():
    kb = Keyboard("<ctrl>+<alt>+<space>")
    kb.press(Key.ctrl_l, Key.alt_l)
    assert kb.calls == []           # combo not complete yet
    kb.press(Key.space)
    kb.press(Key.space)             # still held -> no refire
    assert kb.calls == ["on"]
    kb.release(Key.space)
    kb.press(Key.space)
    assert kb.calls == ["on", "off", "on"]


# --- other shortcuts --------------------------------------------------------
V = KeyCode.from_vk(0x56)


def test_a_longer_shortcut_interrupts():
    kb = Keyboard("<ctrl>+<alt>")
    kb.press(Key.ctrl_l, Key.alt_l, V)
    assert kb.calls == ["on", "interrupt"]


def test_a_slip_while_talking_does_not_interrupt():
    kb = Keyboard("<ctrl>+<alt>")
    kb.press(Key.ctrl_l, Key.alt_l)
    kb.listener._since -= 2
    kb.press(V)
    assert kb.calls == ["on"]


def test_a_combo_with_a_main_key_is_not_interrupted():
    kb = Keyboard("<ctrl>+<alt>+<space>")
    kb.press(Key.ctrl_l, Key.alt_l, Key.space, V)
    assert kb.calls == ["on"]


def test_typing_is_noticed_but_modifiers_are_not_typing():
    kb = Keyboard("<ctrl>+<alt>")
    kb.press(Key.shift_l)
    assert kb.calls == []
    kb.press(V)
    assert kb.calls == ["typed"]


# --- key releases Windows never reports ---------------------------------------
def test_key_released_on_the_lock_screen_does_not_count_as_held():
    kb = Keyboard("<ctrl>+<alt>")
    kb.press(Key.ctrl_l)
    kb.down.clear()                 # let go while Windows showed the lock screen
    kb.press(Key.alt_l)             # Alt+Tab, much later
    assert kb.calls == []


def run_watch(kb, checks):
    ticks = iter([False] * checks + [True])
    kb.listener._stopped = types.SimpleNamespace(wait=lambda _s: next(ticks))
    kb.listener._watch()


def test_a_lost_release_ends_the_recording():
    kb = Keyboard("<ctrl>+<alt>")
    kb.press(Key.ctrl_l, Key.alt_l)
    run_watch(kb, 10)
    assert kb.calls == ["on"]       # still held: nothing happens
    kb.down.clear()
    run_watch(kb, 3)
    assert kb.calls == ["on", "off"]


def test_a_dead_hook_is_replaced():
    kb = Keyboard("<ctrl>+<alt>")
    kb.listener._listener = types.SimpleNamespace(stop=lambda: kb.calls.append("stopped"))
    kb.listener._listen = lambda: kb.calls.append("listening")
    kb.down = {win.VK_CONTROL, win.VK_MENU}  # held, but no event ever came
    run_watch(kb, 3)
    assert kb.calls == ["stopped", "listening"]


# --- Esc and Larkyn's own keys --------------------------------------------------
ESC = 0x1B


def test_escape_is_left_alone_unless_something_can_be_cancelled():
    kb = Keyboard("<ctrl>+<alt>", wants_escape=lambda: False)
    assert not kb.event(ESC) and not kb.event(ESC, up=True)
    assert kb.calls == []


def test_escape_cancels_once_and_the_app_never_sees_that_key_press():
    busy = [True]
    kb = Keyboard("<ctrl>+<alt>", wants_escape=lambda: busy[0])
    assert kb.event(ESC)
    busy[0] = False                 # cancelled
    assert kb.event(ESC)            # the key repeats while it is held
    assert kb.event(ESC, up=True)
    assert not kb.event(ESC)        # a new press goes to the app
    assert kb.calls == ["escape"]


def test_larkyns_own_keys_are_ignored():
    kb = Keyboard("<ctrl>+<alt>")
    kb.event(0x56, extra=win.OWN_KEYS)
    assert kb.seen is False
    kb.event(0x56)
    assert kb.seen is True


@pytest.mark.parametrize("spec", ["", "nonsense"])
def test_unusable_hotkey_is_refused(spec):
    with pytest.raises(ValueError):
        HotkeyListener(spec, lambda: None).start()
