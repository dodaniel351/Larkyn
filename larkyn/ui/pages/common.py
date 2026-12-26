"""Small pieces the pages share."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget
from qfluentwidgets import ComboBox, InfoBar, InfoBarPosition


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
