"""Writing styles page: choose one, read the built-in ones, make your own.

The styles differ in what the AI is told. Which AI that is can be chosen on the AI
cleanup page. Built-ins are read-only. Custom styles are stored in config as "custom_profiles".
"""

from __future__ import annotations

import re

from PySide6.QtWidgets import QHBoxLayout, QListWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon,
    LineEdit,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TextEdit,
    TitleLabel,
)

from larkyn.config import AUTO_PROFILE, EXACT
from larkyn.prompt.profiles import BUILTIN_PROFILES, all_profiles
from larkyn.ui.context import UiContext
from larkyn.ui.pages.common import fill, say


def _slug(name: str) -> str:
    return re.sub(r"\W+", "_", name.lower()).strip("_") or "custom"


class ProfilesPage(QWidget):
    def __init__(self, ctx: UiContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("profilesPage")
        self._ctx = ctx
        self._keys: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(36, 28, 36, 28)
        root.setSpacing(12)
        root.addWidget(TitleLabel("Writing styles"))

        choice = QHBoxLayout()
        choice.setSpacing(12)
        choice.addWidget(StrongBodyLabel("Use"))
        self._inUse = ComboBox()
        self._inUse.setMinimumWidth(240)
        self._inUse.currentIndexChanged.connect(lambda i: ctx.set_style(self._inUse.itemData(i)))
        choice.addWidget(self._inUse)
        choice.addStretch(1)
        root.addLayout(choice)
        intro = BodyLabel(
            "“Match the app” writes an email in Outlook or Gmail, a chat message in Teams or "
            "Slack, and general text everywhere else. “My exact words” leaves out the AI and "
            "is the fastest.")
        intro.setWordWrap(True)
        root.addWidget(intro)

        body = QHBoxLayout()
        body.setSpacing(16)

        left = QVBoxLayout()
        self._list = ListWidget()
        self._list.currentRowChanged.connect(self._on_select)
        left.addWidget(self._list, 1)

        lbtns = QHBoxLayout()
        self._addBtn = PushButton(FluentIcon.ADD, "New")
        self._addBtn.clicked.connect(self._add)
        self._delBtn = PushButton(FluentIcon.DELETE, "Delete")
        self._delBtn.clicked.connect(self._delete)
        lbtns.addWidget(self._addBtn)
        lbtns.addWidget(self._delBtn)
        left.addLayout(lbtns)
        body.addLayout(left, 2)

        right = QVBoxLayout()
        right.setSpacing(8)
        self._nameEdit = LineEdit()
        self._nameEdit.setPlaceholderText("Name")
        right.addWidget(self._nameEdit)
        self._badge = CaptionLabel("")
        right.addWidget(self._badge)
        self._guidance = TextEdit()
        self._guidance.setPlaceholderText(
            "Tell the AI how to write, for example:\n"
            "“Write a friendly message to a patient. Use simple words and short sentences.”"
        )
        right.addWidget(self._guidance, 1)
        self._saveBtn = PrimaryPushButton(FluentIcon.SAVE, "Save style")
        self._saveBtn.clicked.connect(self._save)
        right.addWidget(self._saveBtn)
        body.addLayout(right, 3)

        root.addLayout(body, 1)
        for signal in (ctx.bus.profileChanged, ctx.bus.rawModeChanged, ctx.bus.profilesEdited):
            signal.connect(lambda *_: self._show_in_use())
        self._show_in_use()
        self._reload()

    # ------------------------------------------------------------------
    def _show_in_use(self) -> None:
        fill(self._inUse, self._ctx.styles(), self._ctx.style)

    def _reload(self, select_key: str | None = None) -> None:
        profiles = all_profiles(self._ctx.config.custom_profiles)
        self._keys = list(profiles.keys())
        self._list.blockSignals(True)
        self._list.clear()
        for key in self._keys:
            suffix = "" if key in BUILTIN_PROFILES else "   (yours)"
            self._list.addItem(QListWidgetItem(profiles[key].name + suffix))
        self._list.blockSignals(False)
        row = self._keys.index(select_key) if select_key in self._keys else 0
        self._list.setCurrentRow(row)

    def _on_select(self, row: int) -> None:
        if not (0 <= row < len(self._keys)):
            return
        key = self._keys[row]
        profile = all_profiles(self._ctx.config.custom_profiles)[key]
        builtin = key in BUILTIN_PROFILES
        self._nameEdit.setText(profile.name)
        self._guidance.setPlainText(
            profile.guidance or ("Clean, natural writing without a special form." if builtin else ""))
        self._nameEdit.setReadOnly(builtin)
        self._guidance.setReadOnly(builtin)
        self._saveBtn.setEnabled(not builtin)
        self._delBtn.setEnabled(not builtin)
        self._badge.setText("Built in, can't be changed" if builtin else "Your own style")

    def _add(self) -> None:
        base = "My style"
        key, n = _slug(base), 2
        while key in self._keys:
            key = _slug(f"{base} {n}")
            n += 1
        self._ctx.config.custom_profiles[key] = ""
        self._ctx.config.save()
        self._ctx.bus.profilesEdited.emit()
        self._reload(select_key=key)
        self._nameEdit.setFocus()
        self._nameEdit.selectAll()

    def _save(self) -> None:
        old_key = self._keys[self._list.currentRow()]
        new_key = _slug(self._nameEdit.text())
        if new_key != old_key and new_key in (*self._keys, AUTO_PROFILE, EXACT):
            say(self, "That name is already taken", problem=True)
            return
        # Built again to keep the order when the name changes.
        guidance = self._guidance.toPlainText().strip()
        self._ctx.config.custom_profiles = {
            (new_key if key == old_key else key): (guidance if key == old_key else text)
            for key, text in self._ctx.config.custom_profiles.items()}
        styles = self._ctx.config.style_ai
        if old_key in styles:
            styles[new_key] = styles.pop(old_key)
        self._replace_in_use(old_key, new_key)
        self._ctx.config.save()
        self._ctx.bus.profilesEdited.emit()
        self._reload(select_key=new_key)
        say(self, "Style saved")

    def _delete(self) -> None:
        key = self._keys[self._list.currentRow()]
        self._ctx.config.custom_profiles.pop(key, None)
        self._ctx.config.style_ai.pop(key, None)
        self._replace_in_use(key, "general")
        self._ctx.config.save()
        self._ctx.bus.profilesEdited.emit()
        self._reload()

    def _replace_in_use(self, old: str, new: str) -> None:
        if self._ctx.config.profile_default == old:
            self._ctx.config.profile_default = new
        if self._ctx.orchestrator.profile_key == old:
            self._ctx.orchestrator.set_profile(new)
