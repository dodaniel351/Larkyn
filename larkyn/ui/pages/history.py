"""Dictations page: search, read, copy and delete everything dictated so far."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QHBoxLayout, QListWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon,
    ListWidget,
    MessageBox,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    TextEdit,
    TitleLabel,
)

from larkyn import win
from larkyn.core.interfaces import Session
from larkyn.ui.context import UiContext, when
from larkyn.ui.pages.common import say

_LIMIT = 200  # entries shown at once; the search looks through all of them


class HistoryPage(QWidget):
    def __init__(self, ctx: UiContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("historyPage")
        self._ctx = ctx
        self._sessions: list[Session] = []
        self._current: Session | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(36, 28, 36, 28)
        root.setSpacing(12)
        root.addWidget(TitleLabel("Dictations"))

        self._search = SearchLineEdit()
        self._search.setPlaceholderText("Search all dictations")
        self._search.textChanged.connect(self._reload)
        root.addWidget(self._search)

        body = QHBoxLayout()
        body.setSpacing(16)

        self._list = ListWidget()
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # "…" instead
        self._list.currentRowChanged.connect(self._on_select)
        body.addWidget(self._list, 2)

        right = QVBoxLayout()
        right.setSpacing(8)
        self._meta = CaptionLabel("")
        right.addWidget(self._meta)

        self._version = SegmentedWidget()
        self._version.addItem("clean", "Clean version")
        self._version.addItem("exact", "Exact words")
        self._version.setCurrentItem("clean")
        self._version.currentItemChanged.connect(lambda _k: self._show_text())
        right.addWidget(self._version)

        self._text = TextEdit()
        self._text.setReadOnly(True)
        right.addWidget(self._text, 1)

        buttons = QHBoxLayout()
        self._copyBtn = PushButton(FluentIcon.COPY, "Copy")
        self._copyBtn.clicked.connect(self._copy)
        self._cleanBtn = PushButton(FluentIcon.EDIT, "Clean it up")
        self._cleanBtn.clicked.connect(self._clean_up)
        self._deleteBtn = PushButton(FluentIcon.DELETE, "Delete")
        self._deleteBtn.clicked.connect(self._delete)
        for button in (self._copyBtn, self._cleanBtn, self._deleteBtn):
            buttons.addWidget(button)
        buttons.addStretch(1)
        right.addLayout(buttons)

        body.addLayout(right, 3)
        root.addLayout(body, 1)

        ctx.orchestrator.finished.connect(self._on_finished)
        ctx.orchestrator.stateChanged.connect(lambda _s: self._show_buttons())
        self._reload()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._reload()

    # ------------------------------------------------------------------
    def _on_finished(self, _session: Session) -> None:
        if self.isVisible():  # otherwise it is read again when it opens
            self._reload()

    def _reload(self) -> None:
        """Read the list again and stay on the entry that was being read."""
        query = self._search.text().strip()
        history = self._ctx.history
        self._sessions = history.search(query, _LIMIT) if query else history.recent(_LIMIT)
        ids = [session.id for session in self._sessions]
        reading = self._current.id if self._current else None
        row = ids.index(reading) if reading in ids else 0

        scrolled = self._list.verticalScrollBar().value()
        self._list.blockSignals(True)
        self._list.clear()
        for session in self._sessions:
            snippet = " ".join(session.rewritten.split())[:120]
            place = "   ".join(filter(None, (when(session.timestamp, clock=True), session.app)))
            item = QListWidgetItem(f"{place}\n{snippet}")
            item.setSizeHint(QSize(0, 52))
            self._list.addItem(item)
        if ids:
            self._list.setCurrentRow(row)
        self._list.blockSignals(False)
        if reading in ids:
            self._list.verticalScrollBar().setValue(scrolled)
        self._on_select(row)

    def _on_select(self, row: int) -> None:
        self._current = self._sessions[row] if 0 <= row < len(self._sessions) else None
        self._show_text()

    def _show_text(self) -> None:
        session = self._current
        self._show_buttons()
        if session is None:
            self._meta.setText("Nothing found." if self._search.text().strip()
                               else "Your dictations show up here.")
            self._text.setPlainText("")
            return
        exact = self._version.currentRouteKey() == "exact"
        self._meta.setText(self._ctx.describe(session, exact, clock=True))
        self._text.setPlainText(
            self._ctx.orchestrator.exact_words(session.raw_transcript)
            if exact and session.model else session.rewritten)

    def _show_buttons(self) -> None:
        session = self._current
        self._version.setVisible(session is not None and bool(session.model))
        self._cleanBtn.setVisible(session is not None and not session.model)
        busy = session is not None and self._ctx.orchestrator.is_cleaning_up(session)
        self._cleanBtn.setEnabled(not busy)
        self._cleanBtn.setText("Cleaning up" if busy else "Clean it up")
        self._copyBtn.setEnabled(session is not None)
        self._deleteBtn.setEnabled(session is not None)

    # ------------------------------------------------------------------
    def _copy(self) -> None:
        try:
            win.set_clipboard(self._text.toPlainText())
            say(self, "Copied")
        except win.ClipboardBusy as exc:
            say(self, str(exc), problem=True)

    def _clean_up(self) -> None:
        self._ctx.orchestrator.clean_up(self._current, replace=False)
        self._show_buttons()

    def _delete(self) -> None:
        box = MessageBox("Delete this dictation?",
                         "Its words are removed from this PC and can't be brought back.",
                         self.window())
        box.yesButton.setText("Delete")
        if box.exec():
            self._remove_current()

    def _remove_current(self) -> None:
        row = self._list.currentRow()
        self._ctx.history.delete(self._current.id)
        self._sessions.pop(row)
        # Go on with the entry that takes its place, not with the first one.
        self._current = self._sessions[min(row, len(self._sessions) - 1)] if self._sessions else None
        self._reload()
        self._ctx.bus.historyEdited.emit()
