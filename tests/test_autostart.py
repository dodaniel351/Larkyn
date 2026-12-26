import sys
import uuid

import pytest

from larkyn import autostart


def test_launch_command_quotes_executable():
    cmd = autostart.launch_command()
    assert cmd.startswith('"')
    assert "--minimized" in cmd
    assert sys.executable in cmd


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_enable_disable_round_trip(monkeypatch):
    """A real registry round trip, under a key of its own: the user's actual
    sign-in entry must survive the tests."""
    import winreg

    test_key = rf"Software\LarkynTest-{uuid.uuid4().hex}"
    monkeypatch.setattr(autostart, "_RUN_KEY", test_key)
    winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, test_key))
    try:
        assert not autostart.is_enabled()
        autostart.enable()
        assert autostart.is_enabled()
        autostart.disable()
        assert not autostart.is_enabled()
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, test_key)
