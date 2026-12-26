"""What the user sees while dictating: the voice line and the tag.

The voice line runs along the bottom edge of the window the words are for, so it
is always clear where they will go. The tag beside it says what is happening and
offers the one or two things that make sense right then.

Neither window ever takes the keyboard. The user's app must keep it, or the
paste would land somewhere else.
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QObject, QPointF, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from larkyn import win
from larkyn.config import THIS_PC
from larkyn.core.interfaces import Delivery, PipelineState, Session, Target
from larkyn.prompt.profiles import get_profile
from larkyn.ui import theme
from larkyn.ui.context import UiContext

_FLOATING = (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
             | Qt.NoDropShadowWindowHint | Qt.WindowDoesNotAcceptFocus)


class _Floating(QWidget):
    """A see-through window that fades in and out and never takes the keyboard."""

    def __init__(self, flags=Qt.WindowType(0)) -> None:
        super().__init__(None, _FLOATING | flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self._goal = 0.0
        self._fader = QTimer(self, interval=16)
        self._fader.timeout.connect(self._fade)

    def appear(self) -> None:
        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.show()
        self._goal = 1.0
        self._start_fading()

    def vanish(self) -> None:
        self._goal = 0.0
        self._start_fading()

    def _start_fading(self) -> None:
        if theme.animations_on():
            self._fader.start()
        else:
            self._fade(1.0)

    def _fade(self, step: float = 0.12) -> None:
        now = self.windowOpacity()
        now = min(self._goal, now + step) if now < self._goal else max(self._goal, now - step)
        self.setWindowOpacity(now)
        if now == self._goal:
            self._fader.stop()
            if not now:
                self.hide()


# --- the voice line ---------------------------------------------------------
_LINE_H = 80
_STEP = 16  # pixels between two points of the wave


def wave(points: int, phase: float, loud: float) -> list[float]:
    """Heights of the wave: ripples that travel, and calm down at both ends."""
    return [math.sin(i * 1.1 + phase * 0.55) * math.sin(i * 0.23 + phase * 0.12)
            * 30 * loud * math.sin(math.pi * i / (points - 1)) for i in range(points)]


class VoiceLine(_Floating):
    def __init__(self, level) -> None:
        super().__init__(Qt.WindowTransparentForInput)  # clicks go to the app below
        self._level = level
        self._mode = "listening"
        self._loud = 0.0
        self._since = 0.0
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)
        self.setWindowTitle("Larkyn voice line")

    def place(self, screen_area: QRect, work_area: QRect, window: QRect | None) -> None:
        """Centre on the window's bottom edge, but never leave the screen."""
        if window is None:
            window = QRect(work_area.center().x() - 320, work_area.top(), 640, work_area.height())
        left = max(window.left(), screen_area.left())
        right = min(window.right(), screen_area.right())
        # A full-screen app covers the taskbar, so there the screen's edge counts.
        limit = screen_area.bottom() if window.bottom() > work_area.bottom() else work_area.bottom()
        top = min(window.bottom() + 1 - _LINE_H // 2, limit + 1 - _LINE_H)
        self.setGeometry(left, top, max(120, right - left + 1), _LINE_H)

    def set_mode(self, mode: str) -> None:
        """listening, working, done or problem"""
        if mode != self._mode or not self.isVisible():
            self._mode, self._since = mode, time.monotonic()
        moving = mode in ("listening", "working") and theme.animations_on()
        self._timer.start() if moving else self._timer.stop()
        self.update()
        self.appear()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        self._loud = 0.0
        super().hideEvent(event)

    def _tick(self) -> None:
        goal = self._level()
        self._loud += (goal - self._loud) * (0.6 if goal > self._loud else 0.15)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        width, middle = self.width(), _LINE_H / 2
        flat = [QPointF(4, middle), QPointF(width - 4, middle)]
        elapsed = time.monotonic() - self._since
        line = under = flat
        if self._mode == "listening":
            count = max(8, (width - 8) // _STEP + 1)
            step = (width - 8) / (count - 1)
            # With animations off the wave keeps still; the clock shows it's recording.
            phase = elapsed * 20 if self._timer.isActive() else 3.0
            loud = 0.08 + 1.1 * self._loud if self._timer.isActive() else 0.4
            line = under = [QPointF(4 + i * step, middle + y)
                            for i, y in enumerate(wave(count, phase, loud))]
        elif self._mode == "working":
            # Fills quickly at first and never quite gets there until it's done.
            half = (width / 2 - 4) * (1 - math.exp(-elapsed / 0.7)) * 0.96
            line = [QPointF(width / 2 - half, middle), QPointF(width / 2 + half, middle)]
        ink = theme.AMBER if self._mode == "problem" else theme.SKY
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for points, thickness, opacity in ((under, 8, 0.35), (line, 4, 1.0)):
            painter.setPen(QPen(theme.color(ink, opacity), thickness, Qt.SolidLine, Qt.RoundCap,
                                Qt.RoundJoin))
            painter.drawPolyline(QPolygonF(points))


# --- the tag ----------------------------------------------------------------
_TAG_H = 52


class _Dot(QWidget):
    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setFixedSize(10, 10)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(theme.color(theme.RED))
        painter.drawEllipse(self.rect())


class Tag(_Floating):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Larkyn")
        self._dot = _Dot(self)
        self._clock = QLabel(self)
        self._clock.setFont(theme.font(16, 600))
        self._clock.setFixedWidth(42)
        self._text = QLabel(self)
        self._buttons = [theme.pill(parent=self), theme.pill(parent=self)]
        self._row = QHBoxLayout(self)
        self._row.setSpacing(12)
        for widget in (self._dot, self._clock, self._text, *self._buttons):
            self._row.addWidget(widget)
        self._actions = [None, None]
        for i, button in enumerate(self._buttons):
            button.setFocusPolicy(Qt.NoFocus)
            button.clicked.connect(lambda _checked=False, i=i: self._click(i))
        self._changed = 0.0
        self._anchor = None
        self._closing = QTimer(self, singleShot=True)
        self._closing.timeout.connect(self._close)

    def say(self, text: str, buttons=(), *, clock: str = "", quiet: bool = False,
            seconds: float = 0) -> None:
        """Show a text and up to two (label, action[, main]) buttons. ``seconds``
        is how long to stay; 0 means until something else happens."""
        self._dot.setVisible(bool(clock))
        self._clock.setVisible(bool(clock))
        self._clock.setText(clock)
        self._clock.setStyleSheet(f"color: {theme.TEXT}")
        self._text.setText(text)
        self._text.setFont(theme.font(16, 400 if quiet else 600))
        self._text.setStyleSheet(f"color: {theme.MUTED if quiet else theme.TEXT}")
        long = self._text.fontMetrics().horizontalAdvance(text) > 560
        self._text.setWordWrap(long)
        self._text.setMinimumWidth(500 if long else 0)
        self._text.setMaximumWidth(500 if long else 16777215)
        for i, button in enumerate(self._buttons):
            button.setVisible(i < len(buttons))
            if i < len(buttons):
                label, self._actions[i], *main = buttons[i]
                self._dress(button, bool(main))
                button.setText(label)
        edge = 12 if long else 4
        self._row.setContentsMargins(20 if long else 18, edge, 4 if buttons else 18, edge)
        self._changed = time.monotonic()
        self.setMinimumHeight(_TAG_H)
        self.adjustSize()
        self._settle()
        self._closing.stop()
        if seconds:
            self._closing.start(int(seconds * 1000))
        self.appear()

    @staticmethod
    def _dress(button, main: bool) -> None:
        model = theme.pill(background=theme.AMBER, hover="#ffd4a1", ink=theme.NAVY, weight=600) \
            if main else theme.pill()
        button.setStyleSheet(model.styleSheet())
        button.setFont(model.font())

    def set_clock(self, clock: str) -> None:
        self._clock.setText(clock)

    def _click(self, i: int) -> None:
        # Buttons appear without warning, possibly right under a click that was
        # meant for the app below. Nothing here is worth acting on that fast.
        if time.monotonic() - self._changed > 0.4:
            self._actions[i]()

    # --- where --------------------------------------------------------------
    def place(self, work_area: QRect, window: QRect | None) -> None:
        self._anchor = (QRect(work_area), QRect(window) if window else None)
        self._settle()

    def _settle(self) -> None:
        if self._anchor is None:
            return
        work, window = self._anchor
        if window is None:
            window = QRect(work.center().x() - 320, work.top(), 640, work.height())
        right = min(window.right(), work.right() - 16)
        top = window.bottom() + 1 + _LINE_H // 2 + 2  # just under the window
        if top + self.height() + 8 > work.bottom():
            # No room there. Go inside, above the corner where chat apps keep Send.
            right -= 24
            top = min(window.bottom(), work.bottom()) - 120 - self.height()
        left = max(work.left() + 8, right + 1 - self.width())
        self.move(left, max(work.top() + 8, top))

    # --- leaving ------------------------------------------------------------
    def _close(self) -> None:
        if self.underMouse():
            self._closing.start(1000)  # still being read or about to be clicked
        else:
            self.vanish()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(theme.color(theme.OUTLINE), 1))
        painter.setBrush(theme.color(theme.NAVY))
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), _TAG_H / 2, _TAG_H / 2)


# --- what to show when --------------------------------------------------------
_WORKING = (PipelineState.TRANSCRIBING, PipelineState.REWRITING, PipelineState.STARTING_AI)


class Overlay(QObject):
    settingsWanted = Signal()
    cloudWanted = Signal()

    def __init__(self, ctx: UiContext, desktop=win) -> None:
        super().__init__()
        self._desktop = desktop
        self._config = ctx.config
        self._orch = orch = ctx.orchestrator
        self._target: Target | None = None
        self._result = False  # the tag shows how a dictation ended
        self.line = VoiceLine(lambda: orch.level)
        self.tag = Tag()
        self._every = QTimer(self, interval=100)
        self._every.timeout.connect(self._refresh)
        self._patience = QTimer(self, singleShot=True, interval=1000)
        self._patience.timeout.connect(self._offer_exact_words)
        orch.stateChanged.connect(self._on_state)
        orch.finished.connect(self._on_finished)
        orch.swapped.connect(self._on_swapped)
        orch.failed.connect(self.warn)
        orch.cleanupFailed.connect(self._on_cleanup_failed)
        orch.cancelled.connect(self._on_nothing)
        orch.undone.connect(lambda: self._on_nothing("Taken back"))

    # --- while working ------------------------------------------------------
    def _on_state(self, value: str) -> None:
        state = PipelineState(value)
        self._patience.stop()
        if state in _WORKING and self._is_quiet():
            return
        if state == PipelineState.RECORDING:
            job = self._orch.active_job
            self._target, self._result = job.target, False
            self._place()
            self.line.set_mode("listening")
            self.tag.say(self._style(job), [("Esc to cancel", self._orch.cancel)],
                         clock=self._clock(), quiet=True)
            self._every.start()
        elif state in _WORKING:
            self._result = False
            self._place()
            self.line.set_mode("working")
            self.tag.say(self._doing(state))
            self._every.start()
            if state == PipelineState.REWRITING:
                self._patience.start()
        elif state == PipelineState.IDLE:
            self._every.stop()
            if not self._result:
                self.line.vanish()
                self.tag.vanish()

    def _is_quiet(self) -> bool:
        """The panel asked for this cleanup and shows the result itself."""
        job = self._orch.active_job
        return job is not None and job.quiet

    def _style(self, job) -> str:
        if job.exact_only:
            return "My exact words"
        style = f"{get_profile(job.profile, self._config.custom_profiles).label} style"
        service = self._orch.services.get(job.ai)
        return f"{style}, {service.name}" if service else style

    def _doing(self, state: PipelineState) -> str:
        if state == PipelineState.STARTING_AI:
            return "Starting Ollama"
        if state == PipelineState.TRANSCRIBING:
            if not self._orch.speech_ready:
                return "Loading the speech model"
            job = self._orch.active_job
            if job is not None and job.exact_only:
                return "Writing it down"
        return self._cleaning()

    def _cleaning(self) -> str:
        job = self._orch.active_job
        service = self._orch.services.get(job.ai) if job is not None else None
        return f"Cleaning up with {service.name}" if service else "Cleaning up"

    def _offer_exact_words(self) -> None:
        if self._orch.state == PipelineState.REWRITING:
            self.tag.say(self._cleaning(), [("Use my exact words", self._orch.skip_cleanup)])

    def _clock(self) -> str:
        minutes, seconds = divmod(int(self._orch.recording_seconds), 60)
        return f"{minutes}:{seconds:02d}"

    def _refresh(self) -> None:
        if self._orch.state == PipelineState.RECORDING:
            self.tag.set_clock(self._clock())
        self._place()

    def _place(self) -> None:
        """Stay with the window, also while it is moved. If the user has switched to
        another app, the line would only cross out something unrelated."""
        screen, window = theme.locate(self._target, self._desktop)
        front = self._desktop.foreground_target()
        if self._target and front and front.process != self._target.process:
            self.line.hide()
            screen, window = theme.locate(front, self._desktop)
        else:
            self.line.place(screen.geometry(), screen.availableGeometry(), window)
        self.tag.place(screen.availableGeometry(), window)

    # --- how it ended -------------------------------------------------------
    def _end(self, line: str, text: str, buttons=(), **options) -> None:
        if self._orch.state == PipelineState.RECORDING:
            return  # the next dictation has already begun, and matters more
        self._result = True
        self._every.stop()
        self._patience.stop()
        self._place()
        if line:
            self.line.set_mode(line)
            QTimer.singleShot(1500 if line == "problem" else 700, self._finish_line)
        else:
            self.line.vanish()
        self.tag.say(text, buttons, **options)

    def _finish_line(self) -> None:
        if self._result:
            self.line.vanish()

    def _problem(self, session: Session) -> tuple[str, list]:
        """Why there is no clean version, and what the user can do about it."""
        orch, kind = self._orch, session.problem_kind
        again = lambda: orch.clean_up(session, here=session.asked == THIS_PC)  # noqa: E731
        here = ("Use this PC's AI", lambda: orch.clean_up(session, here=True))
        if kind == "offline":
            return "Cleanup is off", [("Start Ollama and retry", again, True)]
        if kind in ("slow", "error"):
            cloud = session.asked != THIS_PC
            return session.problem, [("Try again", again, True), *([here] if cloud else [])]
        if kind == "missing":
            return session.problem, [("Open settings", self.settingsWanted.emit, True)]
        if kind == "limit":
            usage = lambda: QDesktopServices.openUrl(QUrl(session.problem_link))  # noqa: E731
            return session.problem, [("Manage usage", usage, True), here]
        if kind in ("signin", "model"):
            return session.problem, [("Open Cloud AI", self.cloudWanted.emit, True), here]
        return session.problem, []

    def _on_finished(self, session: Session) -> None:
        where = session.delivery
        if where == Delivery.KEPT and not session.problem and session.output_mode != "draft":
            return  # cleaned up from the panel
        if where == Delivery.MOVED:
            self._end("", "Copied. Press Ctrl+V where you want it.", seconds=6)
        elif session.problem:
            words = ("Pasted" if where == Delivery.PASTED else
                     "Copied" if where == Delivery.COPIED else "Saved") + " your exact words."
            if session.problem_kind == "clipboard":
                words = "Your words are in Dictations."
            why, buttons = self._problem(session)
            self._end("problem", f"{why}. {words}", buttons, seconds=8)
        elif where == Delivery.PASTED:
            self._pasted(session, exact=not session.model)
        else:
            text = "Copied" if where == Delivery.COPIED else "Saved in Dictations"
            self._end("done", text, seconds=2.5)

    def _on_cleanup_failed(self, session: Session) -> None:
        self._look_here()
        why, buttons = self._problem(session)
        self._end("problem", f"{why}. Your exact words are still there.", buttons, seconds=8)

    def _pasted(self, session: Session, exact: bool) -> None:
        orch, buttons = self._orch, []
        if orch.can_undo:
            if not session.model:
                buttons.append(("Clean it up", lambda: orch.clean_up(session)))
            elif exact:
                buttons.append(("Use the clean version", lambda: orch.use_version(session, False)))
            elif orch.exact_words(session.raw_transcript) != session.rewritten:
                buttons.append(("Use my exact words", lambda: orch.use_version(session, True)))
            buttons.append(("Undo", orch.undo))
        self._end("done", "Pasted", buttons, seconds=4 if buttons else 2)

    def _on_swapped(self, session: Session, exact: bool, delivery: str) -> None:
        if delivery == Delivery.PASTED:
            self._pasted(session, exact)
        else:
            self._end("", "Copied. Press Ctrl+V where you want it.", seconds=6)

    def _on_nothing(self, text: str) -> None:
        self._end("", text, quiet=True, seconds=1.2)

    def warn(self, message: str) -> None:
        self._look_here()
        self._end("problem", message, seconds=8)

    def _look_here(self) -> None:
        if not self._every.isActive():  # nothing was going on: this is about now
            self._target = self._desktop.foreground_target()

    def on_typed(self) -> None:
        """The user has moved on, so taking the paste back is no longer safe."""
        if self._result and self.tag.isVisible() and not self.line._mode == "problem":
            self.tag.vanish()
