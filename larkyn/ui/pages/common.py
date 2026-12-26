"""Small pieces the pages share."""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    DoubleSpinBox,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    LineEdit,
    ScrollArea,
    SpinBox,
    StrongBodyLabel,
    SwitchButton,
)

from larkyn.core.interfaces import LLMProvider, ModelParams
from larkyn.llm.errors import LLMError
from larkyn.prompt.profiles import build_messages, build_prefix, get_profile

log = logging.getLogger("larkyn.ui")

_TEST_SENTENCE = "um so this is just a a quick test of the the cleanup"


def caption(text: str = "") -> CaptionLabel:
    label = CaptionLabel(text)
    label.setWordWrap(True)
    return label


def row(*widgets: QWidget) -> QWidget:
    """Widgets side by side, as wide as they need to be."""
    holder = QWidget()
    layout = QHBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(10)
    for widget in widgets:
        layout.addWidget(widget)
    layout.addStretch(1)
    return holder


class Card(CardWidget):
    """A titled group of labelled controls."""

    def __init__(self, title: str, about: str = "") -> None:
        super().__init__()
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(24, 18, 24, 18)
        self.outer.setSpacing(10)
        self.outer.addWidget(StrongBodyLabel(title))
        if about:
            self.outer.addWidget(caption(about))
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(18)
        self._grid.setVerticalSpacing(10)
        self._grid.setColumnStretch(0, 2)
        self._grid.setColumnStretch(1, 3)
        self.outer.addLayout(self._grid)

    def add(self, label: str, control: QWidget) -> QWidget:
        row = self._grid.rowCount()
        if label:
            name = BodyLabel(label)
            name.setWordWrap(True)
            self._grid.addWidget(name, row, 0)
            control.setAccessibleName(label)
        self._grid.addWidget(control, row, 1)
        return control


class WarningBox(InfoBar):
    """A warning that stays on the page."""

    def __init__(self, title: str, text: str) -> None:
        super().__init__(InfoBarIcon.WARNING, title, text, orient=Qt.Vertical, isClosable=False,
                         duration=-1, position=InfoBarPosition.NONE)
        self.contentLabel.setWordWrap(True)
        self.hBoxLayout.setStretch(1, 1)  # without this, a gap opens between icon and text

    def _adjustText(self) -> None:  # noqa: N802
        """InfoBar breaks the lines after a guessed number of letters. The label does it better."""
        self.titleLabel.setText(self.title)
        self.contentLabel.setText(self.content)


def scrolling(page: QVBoxLayout) -> QVBoxLayout:
    """Add a part that scrolls to a page. Returns the layout for its cards."""
    scroll, container = ScrollArea(), QWidget()
    cards = QVBoxLayout(container)
    cards.setContentsMargins(36, 4, 36, 28)
    cards.setSpacing(16)
    scroll.setWidget(container)
    scroll.setWidgetResizable(True)
    scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
    container.setObjectName("cards")
    container.setStyleSheet("QWidget#cards { background: transparent; }")
    page.addWidget(scroll, 1)
    return cards


def try_out(llm: LLMProvider, params: ModelParams, vocabulary: list[str]) -> str:
    """Do a small cleanup of a made-up sentence. Blocks. Says how it went."""
    try:
        llm.warm(build_prefix(vocabulary), params)
        start = time.perf_counter()
        answer = llm.rewrite(
            build_messages(_TEST_SENTENCE, get_profile("general"), vocabulary), params)
        took = time.perf_counter() - start
        return (f"It works. A short cleanup took {took:.1f} seconds." if answer
                else "The model answered with nothing. Try another model.")
    except LLMError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 — a wrong address can fail in many ways
        log.warning("The AI test failed (%s)", type(exc).__name__)
        return f"That didn't work: {exc}"


class _Number(SpinBox):
    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()  # scrolling the page must not change a setting


class _Decimal(DoubleSpinBox):
    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


def number(low, high, value, step=1, suffix="") -> SpinBox | DoubleSpinBox:
    box = _Decimal() if isinstance(step, float) else _Number()
    box.setRange(min(low, value), max(high, value))  # keep a value set in the file
    box.setSingleStep(step)
    box.setSuffix(suffix)
    box.setValue(value)
    return box


def switch(on: bool) -> SwitchButton:
    button = SwitchButton()
    button.setChecked(on)
    return button


def line(text: str) -> LineEdit:
    field = LineEdit()
    field.setText(text)
    return field


def drop_down(choices: list[tuple[str, str]], current: str) -> ComboBox:
    box = ComboBox()
    fill(box, choices, current)
    return box


def fill(box: ComboBox, choices: list[tuple[str, str]], current: str) -> None:
    """Show (value, name) pairs in a drop-down. A current value that isn't among
    them is added, so that saving can never replace it."""
    if current not in [value for value, _name in choices]:
        choices = [*choices, (current, current)]
    box.blockSignals(True)
    box.clear()
    for value, name in choices:
        box.addItem(name, userData=value)
    box.setCurrentIndex([value for value, _name in choices].index(current))
    box.blockSignals(False)


def say(parent: QWidget, text: str, problem: bool = False) -> None:
    """A message that floats over the page for a moment."""
    bar = InfoBar.error if problem else InfoBar.success
    bar(text, "", duration=6000 if problem else 2500, position=InfoBarPosition.TOP, parent=parent)
