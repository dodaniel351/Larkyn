"""The application icon and its tray version, which shows what Larkyn is doing."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap

from larkyn.core.interfaces import PipelineState


def asset_path(name: str) -> str | None:
    """Resolve a file in the assets dir (source tree or PyInstaller bundle)."""
    bases = []
    if getattr(sys, "frozen", False):  # PyInstaller
        bases.append(os.path.join(os.path.dirname(sys.executable), "assets"))
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bases.append(os.path.join(meipass, "assets"))
    bases.append(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "assets"))
    for base in bases:
        path = os.path.join(base, name)
        if os.path.exists(path):
            return path
    return None


def app_icon() -> QIcon:
    return QIcon(asset_path("larkyn.ico") or "")


def tray_icon(state: PipelineState, paused: bool = False) -> QIcon:
    """The app icon with a red dot while listening and an amber one while
    working. Faded while paused."""
    if state == PipelineState.IDLE:
        dot = None
    else:
        dot = "#e5383b" if state == PipelineState.RECORDING else "#e08a00"
    base, icon = app_icon(), QIcon()
    for size in (16, 20, 24, 32, 40, 48):  # drawn for each, so the dot stays crisp
        picture = QPixmap(size, size)
        picture.fill(Qt.transparent)
        painter = QPainter(picture)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setOpacity(0.4 if paused else 1.0)
        base.paint(painter, picture.rect())
        if dot:
            across = size * 0.56
            painter.setPen(Qt.NoPen)
            for color, edge in (("#ffffff", 0.0), (dot, size * 0.07)):
                painter.setBrush(QColor(color))
                painter.drawEllipse(QRectF(size - across, size - across, across, across)
                                    .adjusted(edge, edge, -edge, -edge))
        painter.end()
        icon.addPixmap(picture)
    return icon
