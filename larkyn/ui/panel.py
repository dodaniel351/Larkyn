"""The panel by the clock: the last few dictations and the settings that change
from day to day. It opens from the tray icon and closes by itself."""

from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QFontMetrics,
    QGuiApplication,
    QKeyEvent,
    QPainter,
    QPen,
    QTextBlockFormat,
    QTextCursor,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QStyleFactory,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from larkyn import win
from larkyn.core.interfaces import PipelineState, Session
from larkyn.ui import theme
from larkyn.ui.context import UiContext, hotkey_name, when

_WIDTH = 432
_SHADOW = 24
_CARD_INK = "#17335a"


def _label(text: str = "", size: int = 14, weight: int = 400, ink: str = theme.MUTED) -> QLabel:
    label = QLabel(text)
    label.setFont(theme.font(size, weight))
    label.setStyleSheet(f"color: {ink}; background: transparent;")
    return label


class _Select(QComboBox):
    """A drop-down in Larkyn's colours."""

    def __init__(self) -> None:
        super().__init__()
        style = QStyleFactory.create("Fusion")
        style.setParent(self)  # it has to outlive this, or Qt crashes when Larkyn quits
        self.setStyle(style)
        self.setFont(theme.font(15))
        self.setFixedHeight(44)
        self.setMinimumContentsLength(1)  # a long device name must not widen the panel
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setStyleSheet(
            f"QComboBox QAbstractItemView {{ background: {theme.FIELD}; color: {theme.TEXT}; "
            f"border: 1px solid {theme.BORDER}; selection-background-color: {theme.BUTTON}; "
            f"selection-color: {theme.TEXT}; outline: 0; padding: 4px; }}"
            "QComboBox QAbstractItemView::item { min-height: 32px; }")

    def fill(self, choices: list[tuple[str, str]], current: str) -> None:
        self.blockSignals(True)
        self.clear()
        for key, name in choices:
            self.addItem(name, key)
        self.setCurrentIndex(max(0, self.findData(current)))
        self.blockSignals(False)

    def showPopup(self) -> None:  # noqa: N802
        metrics = QFontMetrics(self.font())
        widest = max((metrics.horizontalAdvance(self.itemText(i)) for i in range(self.count())),
                     default=0)
        self.view().setMinimumWidth(min(380, max(self.width(), widest + 40)))
        super().showPopup()

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()  # scrolling past must not change a setting

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        focus = self.hasFocus()
        painter.setPen(QPen(theme.color(theme.SKY if focus else theme.BORDER), 2 if focus else 1))
        painter.setBrush(theme.color(theme.FIELD))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)
        painter.setPen(theme.color(theme.TEXT))
        room = self.rect().adjusted(12, 0, -32, 0)
        text = painter.fontMetrics().elidedText(self.currentText(), Qt.ElideRight, room.width())
        painter.drawText(room, Qt.AlignVCenter | Qt.AlignLeft, text)
        painter.setPen(QPen(theme.color(theme.MUTED), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        x, y = self.width() - 20, self.height() // 2
        painter.drawPolyline([QPoint(x - 5, y - 2), QPoint(x, y + 3), QPoint(x + 5, y - 2)])


class _Row(QAbstractButton):
    """One earlier dictation: the time and how it begins."""

    def __init__(self) -> None:
        super().__init__()
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAttribute(Qt.WA_Hover)
        self._time = ""

    def show_session(self, session: Session, chosen: bool) -> None:
        self._time = when(session.timestamp)
        text = " ".join(session.rewritten.split())
        self.setText(text[:200])
        self.setAccessibleName(f"{self._time}, {text[:80]}")
        self.setChecked(chosen)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(100, 46)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.isChecked() or self.underMouse() or self.hasFocus():
            painter.setPen(QPen(theme.color(theme.SKY), 2) if self.hasFocus() else Qt.NoPen)
            painter.setBrush(theme.color(theme.BUTTON))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)
        painter.setPen(theme.color(theme.MUTED))
        painter.setFont(theme.font(14))
        painter.drawText(QRect(12, 0, 72, self.height()), Qt.AlignVCenter, self._time)
        painter.setPen(theme.color(theme.TEXT))
        painter.setFont(theme.font(15))
        room = self.rect().adjusted(90, 0, -12, 0)
        text = painter.fontMetrics().elidedText(self.text(), Qt.ElideRight, room.width())
        painter.drawText(room, Qt.AlignVCenter, text)


class Panel(QWidget):
    dictationsWanted = Signal()
    settingsWanted = Signal()

    def __init__(self, ctx: UiContext, desktop=win) -> None:
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("Larkyn")
        self.setFixedWidth(_WIDTH + 2 * _SHADOW)
        self._ctx = ctx
        self._desktop = desktop
        self._sessions: list[Session] = []
        self._current: Session | None = None
        self._exact = False
        self.hidden_at = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(_SHADOW, _SHADOW, _SHADOW, _SHADOW)
        root.setSpacing(0)
        root.addLayout(self._build_header())
        self._notice = _label(ink=theme.AMBER)
        self._notice.setWordWrap(True)
        self._notice.setContentsMargins(22, 0, 22, 12)
        self._notice.hide()
        root.addWidget(self._notice)
        holder = QHBoxLayout()
        holder.setContentsMargins(10, 0, 10, 0)
        self._card = self._build_card()
        holder.addWidget(self._card)
        root.addLayout(holder)
        root.addLayout(self._build_rows())
        root.addWidget(self._build_choices())

        self._copied = QTimer(self, singleShot=True, interval=1600)
        self._copied.timeout.connect(lambda: self._copy.setText("Copy"))
        orch, bus = ctx.orchestrator, ctx.bus
        for signal in (orch.stateChanged, orch.pausedChanged):
            signal.connect(lambda _now: self._show_status())
        orch.stateChanged.connect(lambda _s: self._show_buttons())
        orch.finished.connect(self._on_finished)
        for signal in (bus.profileChanged, bus.profilesEdited, bus.rawModeChanged):
            signal.connect(lambda *_: self._fill_styles())
        bus.hotkeyChanged.connect(lambda _k: self._show_status())
        bus.historyEdited.connect(self.refresh)
        self._show_status()
        self._fill_styles()

    # --- building -----------------------------------------------------------
    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setContentsMargins(22, 18, 12, 14)
        words = QVBoxLayout()
        words.setSpacing(2)
        self._status = _label(size=18, weight=700, ink=theme.TEXT)
        self._hint = _label()
        words.addWidget(self._status)
        words.addWidget(self._hint)
        header.addLayout(words, 1)
        self._pause = theme.pill("Pause", background="transparent", hover=theme.FIELD,
                                 border=theme.BORDER, padding=18)
        self._pause.clicked.connect(
            lambda: self._ctx.orchestrator.set_paused(not self._ctx.orchestrator.paused))
        header.addWidget(self._pause)
        return header

    def _build_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        card.setStyleSheet(f"#card {{ background: {theme.SKY}; border-radius: 12px; }}")
        inner = QVBoxLayout(card)
        inner.setContentsMargins(14, 16, 14, 14)
        inner.setSpacing(0)
        self._text = QTextEdit()
        self._text.setReadOnly(True)
        self._text.setFrameShape(QFrame.NoFrame)
        self._text.setFont(theme.font(20, 500))
        self._text.setTabChangesFocus(True)
        self._text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._text.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self._text.setAccessibleName("Dictation")
        self._text.document().setDocumentMargin(0)
        self._text.setStyleSheet(
            f"QTextEdit {{ background: transparent; color: {theme.NAVY}; "
            f"selection-background-color: {theme.BUTTON}; selection-color: {theme.TEXT}; }}"
            "QScrollBar:vertical { background: transparent; width: 16px; }"
            f"QScrollBar::handle:vertical {{ background: {theme.BORDER}; border-radius: 4px; "
            "min-height: 24px; margin-left: 8px; }"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }")
        inner.addWidget(self._text)
        self._meta = _label(ink=_CARD_INK)
        self._meta.setContentsMargins(0, 10, 0, 12)
        inner.addWidget(self._meta)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        light = dict(background=theme.LIGHT_SKY, hover="#dbeef9", ink=theme.NAVY, weight=600,
                     height=46, padding=6, focus=theme.NAVY)
        self._paste = theme.pill("Paste again", hover=theme.BUTTON, background=theme.NAVY,
                                 weight=600, height=46, padding=6, focus=theme.LIGHT_SKY)
        self._copy = theme.pill("Copy", **light)
        self._swap = theme.pill("Exact words", **light)
        for button, share, action in ((self._paste, 4, self._paste_again), (self._copy, 4, self._copy_text),
                                      (self._swap, 5, self._other_version)):
            button.clicked.connect(action)
            buttons.addWidget(button, share)
        inner.addLayout(buttons)
        return card

    def _build_rows(self) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setContentsMargins(10, 12, 10, 8)
        box.setSpacing(2)
        self._rows = [_Row() for _ in range(4)]
        for i, row in enumerate(self._rows):
            row.clicked.connect(lambda _c=False, i=i: self._pick(i))
            box.addWidget(row)
        return box

    def _build_choices(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("choices")
        frame.setStyleSheet("#choices { border: none; border-top: 1px solid #22406b; }")
        grid = QGridLayout(frame)
        grid.setContentsMargins(22, 12, 22, 18)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        self._style, self._mic = _Select(), _Select()
        for column, (name, select) in enumerate((("Writing style", self._style),
                                                 ("Microphone", self._mic))):
            label = _label(name)
            label.setBuddy(select)
            select.setAccessibleName(name)
            grid.addWidget(label, 0, column)
            grid.addWidget(select, 1, column)
            grid.setColumnStretch(column, 1)
        self._style.activated.connect(lambda i: self._ctx.set_style(self._style.itemData(i)))
        self._mic.activated.connect(lambda i: self._ctx.set_microphone(self._mic.itemData(i)))
        grid.setRowMinimumHeight(2, 8)
        for column, (name, signal) in enumerate((("All dictations", self.dictationsWanted),
                                                 ("Words and settings", self.settingsWanted))):
            button = theme.pill(name, background=theme.FIELD, hover=theme.BUTTON, padding=8)
            button.setStyleSheet(button.styleSheet().replace("border-radius: 22px", "border-radius: 8px"))
            button.clicked.connect(self.hide)
            button.clicked.connect(signal)
            grid.addWidget(button, 3, column)
        return frame

    # --- content ------------------------------------------------------------
    def notify(self, message: str) -> None:
        """Something to read the next time the panel is open."""
        self._notice.setText(message)
        self._notice.setVisible(bool(message))

    def _show_status(self) -> None:
        orch, hotkey = self._ctx.orchestrator, self._ctx.config.hotkey
        keys = hotkey_name(hotkey.toggle)
        if orch.paused:
            status, hint = "Paused", "The hotkey is off and the microphone stays closed"
        else:
            status = {PipelineState.IDLE: "Ready", PipelineState.RECORDING: "Listening",
                      PipelineState.STARTING_AI: "Starting Ollama"}.get(orch.state, "Working")
            hint = (f"Hold {keys} and talk" if hotkey.mode == "hold"
                    else f"Press {keys} to start and stop")
        self._status.setText(status)
        self._hint.setText(hint)
        self._pause.setText("Resume" if orch.paused else "Pause")

    def _fill_styles(self) -> None:
        self._style.fill(self._ctx.styles(), self._ctx.style)

    def _fill_microphones(self) -> None:
        self._mic.fill(self._ctx.microphones(), self._ctx.config.stt.microphone)

    def refresh(self) -> None:
        self._sessions = self._ctx.history.recent(len(self._rows))
        self._pick(0)

    def _on_finished(self, session: Session) -> None:
        if not self.isVisible():
            return  # everything is read again when it opens
        known = next((s for s in self._sessions if s.id == session.id), None)
        if known is None:
            self.refresh()  # a new dictation
            return
        known.rewritten, known.model = session.rewritten, session.model
        self._show_rows()
        if known is self._current:
            self._show_current()

    def _pick(self, index: int) -> None:
        self._current = self._sessions[index] if index < len(self._sessions) else None
        self._exact = False
        self._show_rows()
        self._show_current()

    def _show_rows(self) -> None:
        for i, row in enumerate(self._rows):
            row.setVisible(i < len(self._sessions) and i < self._room_for_rows())
            if i < len(self._sessions):
                row.show_session(self._sessions[i], self._sessions[i] is self._current)

    def _room_for_rows(self) -> int:
        height = QGuiApplication.primaryScreen().availableGeometry().height()
        return 4 if height >= 720 else 2 if height >= 620 else 0

    def _show_current(self) -> None:
        session = self._current
        if session is None:
            text, meta = "Your dictations show up here.", ""
        else:
            text = (self._ctx.orchestrator.exact_words(session.raw_transcript) if self._exact
                    else session.rewritten)
            meta = self._ctx.describe(session, self._exact)
        self._show_buttons()
        self._meta.setText(meta)
        self._set_text(text)

    def _show_buttons(self) -> None:
        session = self._current
        busy = session is not None and self._ctx.orchestrator.is_cleaning_up(session)
        for button in (self._paste, self._copy, self._swap):
            button.setEnabled(session is not None)
        if busy:
            self._swap.setEnabled(False)
            self._swap.setText("Cleaning up")
        elif session is not None and not session.model:
            self._swap.setText("Clean it up")
        else:
            self._swap.setText("Clean version" if self._exact else "Exact words")

    def _set_text(self, text: str) -> None:
        self._text.setPlainText(text)
        spacing = QTextBlockFormat()
        spacing.setLineHeight(120, QTextBlockFormat.ProportionalHeight.value)
        cursor = QTextCursor(self._text.document())
        cursor.select(QTextCursor.Document)
        cursor.mergeBlockFormat(spacing)
        self._text.document().setTextWidth(_WIDTH - 20 - 28)
        height = round(self._text.document().size().height())
        self._text.setFixedHeight(max(112, min(200, height + 2)))
        self._fit()

    def _fit(self) -> None:
        for widget in (self._card, self):  # inside out, or the old card height is used
            widget.layout().invalidate()
            widget.layout().activate()
        self.setFixedHeight(self.sizeHint().height())
        if self.isVisible():
            self._move_to_corner()

    # --- actions --------------------------------------------------------------
    def _paste_again(self) -> None:
        text = self._text.toPlainText()
        self.hide()
        self._ctx.orchestrator.paste(text, self._desktop.last_app_target())

    def _copy_text(self) -> None:
        try:
            self._desktop.set_clipboard(self._text.textCursor().selection().toPlainText()
                                        or self._text.toPlainText())
            self._copy.setText("Copied")
        except win.ClipboardBusy:
            self._copy.setText("Try again")
        self._copied.start()

    def _other_version(self) -> None:
        if self._current.model:
            self._exact = not self._exact
            self._show_current()
        else:
            self._ctx.orchestrator.clean_up(self._current, replace=False)
            self._show_buttons()

    # --- window ---------------------------------------------------------------
    def toggle(self) -> None:
        """For a click on the tray icon. That click has already closed an open panel
        by taking the focus away, so one that closed just now stays closed."""
        if self.isVisible():
            self.hide()
        elif time.monotonic() - self.hidden_at > 0.3:
            self.open()

    def open(self) -> None:
        self._fill_styles()
        self._fill_microphones()
        self._show_status()
        self.refresh()
        self._move_to_corner()
        self.setFocus()  # not the first button, where a stray space would press it
        self.show()
        self.raise_()
        self.activateWindow()

    def _move_to_corner(self) -> None:
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(area.right() + 1 - self.width() + _SHADOW - 12,
                  area.bottom() + 1 - self.height() + _SHADOW - 12)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.ActivationChange and not self.isActiveWindow():
            # Close for another app and for Larkyn's big window, not for a drop-down.
            if QGuiApplication.focusWindow() is None or QApplication.activePopupWidget() is None:
                self.hide()
        super().changeEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.hidden_at = time.monotonic()
        self.notify("")
        super().hideEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        body = self.rect().adjusted(_SHADOW, _SHADOW, -_SHADOW, -_SHADOW)
        painter.setPen(Qt.NoPen)
        for i in range(_SHADOW, 0, -2):  # a soft shadow, a little lower than the panel
            painter.setBrush(theme.color("#030814", 0.035))
            painter.drawRoundedRect(body.adjusted(-i, -i + 6, i, i), 16 + i, 16 + i)
        painter.setPen(QPen(theme.color(theme.OUTLINE), 1))
        painter.setBrush(theme.color(theme.NAVY))
        painter.drawRoundedRect(body, 16, 16)
