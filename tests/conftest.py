"""Shared fixtures. No test may touch the real settings, history or registry."""

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(__file__))


@pytest.fixture(autouse=True)
def private_app_data(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))


@pytest.fixture(scope="session")
def qt_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def wait_for(qt_app):
    """Run the event loop until a condition holds."""

    def wait(condition, timeout=5.0, what="condition"):
        deadline = time.monotonic() + timeout
        while not condition():
            assert time.monotonic() < deadline, f"timed out waiting for {what}"
            qt_app.processEvents()
            time.sleep(0.005)
        qt_app.processEvents()

    return wait
