"""Larkyn's own look, used by everything that floats over other apps: the voice
line, the tag and the panel by the clock. The main window uses Fluent widgets,
which follow the light or dark theme from the settings."""

from __future__ import annotations

import ctypes
import logging
import os

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QScreen
from PySide6.QtWidgets import QPushButton

from larkyn import win
from larkyn.core.interfaces import Target
from larkyn.ui.icons import asset_path

log = logging.getLogger("larkyn.ui")

NAVY = "#0b1730"
FIELD = "#12233f"
BUTTON = "#1b3a63"
HOVER = "#254a7a"
OUTLINE = "#2a4d7c"
BORDER = "#46638a"
SKY = "#8cc4e8"
LIGHT_SKY = "#c5e2f5"
TEXT = "#eef5fb"
MUTED = "#b5c8dc"
AMBER = "#ffc27a"
RED = "#ff5a5f"


def load_fonts() -> None:
    for weight in ("Regular", "Medium", "SemiBold", "Bold"):
        path = asset_path(os.path.join("fonts", f"Figtree-{weight}.ttf"))
        if path is None or QFontDatabase.addApplicationFont(path) < 0:
            log.warning("Font Figtree %s is missing; using Segoe UI", weight)


def apply(name: str) -> None:
    """Set the main window's theme: "light", "dark", or "auto" for the same as Windows."""
    from qfluentwidgets import Theme, setTheme, setThemeColor

    setThemeColor("#2a6fad")
    setTheme({"light": Theme.LIGHT, "auto": Theme.AUTO}.get(name, Theme.DARK))


def font(size: int, weight: int = 400) -> QFont:
    f = QFont(["Figtree", "Segoe UI"])
    f.setPixelSize(size)
    f.setWeight(QFont.Weight(weight))
    return f


def color(name: str, opacity: float = 1.0) -> QColor:
    c = QColor(name)
    c.setAlphaF(opacity)
    return c


def pill(text: str = "", *, background: str = BUTTON, hover: str = HOVER, ink: str = TEXT,
         size: int = 15, weight: int = 400, height: int = 44, padding: int = 16,
         border: str = "", focus: str = SKY, parent=None) -> QPushButton:
    """A rounded button. The focus ring shows for the keyboard, not for clicks."""
    button = QPushButton(text, parent)
    button.setFont(font(size, weight))
    button.setFixedHeight(height)
    button.setCursor(Qt.PointingHandCursor)
    button.setFocusPolicy(Qt.TabFocus)
    button.setStyleSheet(
        f"QPushButton {{ background: {background}; color: {ink}; border-radius: {height // 2}px; "
        f"padding: 0 {padding}px; border: 2px solid {border or background}; }}"
        f"QPushButton:hover {{ background: {hover}; border-color: {border or hover}; }}"
        f"QPushButton:focus {{ border-color: {focus}; }}"
        f"QPushButton:disabled {{ color: {color_mix(ink, background)}; }}"
    )
    return button


def color_mix(a: str, b: str, share: float = 0.5) -> str:
    x, y = QColor(a), QColor(b if b != "transparent" else NAVY)
    return QColor(*(round(p * share + q * (1 - share)) for p, q in
                    zip(x.getRgb()[:3], y.getRgb()[:3]))).name()


def animations_on() -> bool:
    """Windows' own setting: Accessibility, Visual effects, Animation effects."""
    enabled = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


def locate(target: Target | None, desktop=win) -> tuple[QScreen, QRect | None]:
    """The screen a window is on, and the window in Qt's coordinates (which differ
    from real pixels when Windows scales a screen)."""
    frame = desktop.window_frame(target.window) if target else None
    if frame:
        left, top, right, bottom = frame
        x, y = (left + right) // 2, (top + bottom) // 2
        for screen in QGuiApplication.screens():
            area, scale = screen.geometry(), screen.devicePixelRatio()
            if QRect(area.topLeft(), area.size() * scale).contains(x, y):
                return screen, QRect(
                    round(area.x() + (left - area.x()) / scale),
                    round(area.y() + (top - area.y()) / scale),
                    round((right - left) / scale), round((bottom - top) / scale))
    return QGuiApplication.primaryScreen(), None
