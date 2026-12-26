"""Cloud AI page: connect an AI you already pay for, and choose what it cleans up.

Every service is used only in the way its company allows for an app like this one, which
is why they aren't all connected alike. The README has the sources.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QPushButton, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    FluentIcon,
    HyperlinkButton,
    MessageBox,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    TitleLabel,
    isDarkTheme,
    qconfig,
)

from larkyn.config import AUTO_PROFILE, EXACT, THIS_PC
from larkyn.core.interfaces import ModelParams
from larkyn.llm.cloud import CloudService, KeyService
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.grok import INSTALL_PAGE
from larkyn.prompt.profiles import all_profiles
from larkyn.ui.context import UiContext
from larkyn.ui.icons import asset_path
from larkyn.ui.pages.common import Card, WarningBox, caption, fill, scrolling, try_out

log = logging.getLogger("larkyn.ui")


@dataclass(frozen=True)
class _Texts:
    about: str                                # before it is connected
    using: str                                # while it is
    links: tuple[tuple[str, str], ...] = ()
    hint: str = ""                            # about the choice of a model
    leave: str = "Sign out"
    busy: str = "Finish signing in in your browser."


_TEXTS = {
    "chatgpt": _Texts(
        about="Uses your ChatGPT plan. OpenAI offers this for Plus and Pro.",
        using="Using ChatGPT plan"),
    "claude": _Texts(
        about="Anthropic doesn't let other apps sign in with a Claude plan. But Max, Ultra and "
              "Team include API credits every month, and those work here. Claim them once, then "
              "create an API key and paste it.",
        using="Using your API key",
        links=(("Claim the credits", "https://platform.claude.com/docs/en/about-claude/"
                                     "api-credits-for-subscribers"),
               ("Create an API key", "https://platform.claude.com/keys/api-keys")),
        hint="Haiku is Claude's fastest model. Your words appear sooner with it.",
        leave="Remove the key", busy="Checking the key."),
    "gemini": _Texts(
        about="Google lets only a few apps use a Gemini plan directly. But Google AI Pro and "
              "Ultra include API credits every month, and those work here. Claim them once "
              "(Google asks for a first deposit, usually $5), then create an API key and paste "
              "it. A key without credits or billing is free, but Google may then read what you "
              "send and use it to improve its products.",
        using="Using your API key",
        links=(("Claim the credits", "https://aistudio.google.com/learn/"
                                     "claim-google-ai-plan-credits-in-ai-studio"),
               ("Create an API key", "https://aistudio.google.com/apikey")),
        hint="Flash-Lite is Gemini's fastest model. Your words appear sooner with it.",
        leave="Remove the key", busy="Checking the key."),
    "grok": _Texts(
        about="Uses your Grok plan through xAI's own program, Grok Build, which has to be "
              "installed first. It takes about 400 MB of memory while a writing style uses it.",
        using="Using your Grok plan", links=(("Get Grok Build", INSTALL_PAGE),),
        busy="Finish signing in in your browser. Grok Build's own window shows if there is a "
             "problem."),
}


class _ChatGPTButton(QPushButton):
    """OpenAI's rules for this button: black or white, and the logo as it is."""

    def __init__(self) -> None:
        super().__init__("Continue with ChatGPT")
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(18, 18))
        qconfig.themeChanged.connect(self._dress)
        self._dress()

    def _dress(self, *_theme) -> None:
        back, ink, logo = (("#ffffff", "#000000", "black") if isDarkTheme()
                           else ("#000000", "#ffffff", "white"))
        self.setIcon(QIcon(asset_path(f"chatgpt-logo-{logo}.svg") or ""))
        self.setStyleSheet(
            f"QPushButton {{ background: {back}; color: {ink}; border: 2px solid {back}; "
            "border-radius: 6px; padding: 6px 14px; font: 600 14px 'Segoe UI'; }"
            "QPushButton:hover, QPushButton:focus { border-color: #8a8a8a; }"
            "QPushButton:disabled { color: #8a8a8a; }")


def _row(*widgets: QWidget) -> QWidget:
    row = QWidget()
    line = QHBoxLayout(row)
    line.setContentsMargins(0, 0, 0, 0)
    line.setSpacing(10)
    for widget in widgets:
        line.addWidget(widget)
    line.addStretch(1)
    return row


class _ServiceCard(Card):
    """One company's AI: how to connect it, or what can be set once it is."""

    changed = Signal()  # connected or no longer connected
    _back = Signal(object)  # something to do on the Qt thread

    def __init__(self, ctx: UiContext, service: CloudService) -> None:
        super().__init__(service.name)
        self._ctx, self._service = ctx, service
        self._texts = texts = _TEXTS[service.key]
        self._cancel: threading.Event | None = None
        self._models_known = False
        self._back.connect(lambda work: work())

        # --- not connected ---
        self._out = QWidget()
        out = QVBoxLayout(self._out)
        out.setContentsMargins(0, 0, 0, 0)
        out.setSpacing(10)
        out.addWidget(caption(texts.about))
        links = [HyperlinkButton(url, text) for text, url in texts.links]
        self._key: PasswordLineEdit | None = None
        self._other: PushButton | None = None
        if isinstance(service, KeyService):
            self._key = PasswordLineEdit()
            self._key.setPlaceholderText("API key")
            self._key.setAccessibleName(f"API key for {service.name}")
            self._key.setMinimumWidth(300)
            self._key.returnPressed.connect(self._connect)
            self._connectBtn = PrimaryPushButton("Connect")
            out.addWidget(_row(self._key, self._connectBtn, *links))
        elif service.key == "chatgpt":
            self._connectBtn = _ChatGPTButton()
            self._other = PushButton("Use another account")
            self._other.clicked.connect(self._forget)
            out.addWidget(_row(self._connectBtn, self._other))
        else:
            self._connectBtn = PrimaryPushButton("Sign in")
            out.addWidget(_row(self._connectBtn, *links))
        self._connectBtn.clicked.connect(self._connect)
        self.outer.addWidget(self._out)

        # --- connected ---
        self._in = QWidget()
        inside = QVBoxLayout(self._in)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.setSpacing(10)
        self._using = BodyLabel()
        self._using.setWordWrap(True)
        inside.addWidget(self._using)
        self._model = ComboBox()
        self._model.setMinimumWidth(240)
        self._model.setAccessibleName(f"Model of {service.name}")
        self._model.currentIndexChanged.connect(self._choose_model)
        inside.addWidget(_row(BodyLabel("Model"), self._model,
                              HyperlinkButton(service.usage_url, "Manage usage")))
        if texts.hint:
            inside.addWidget(caption(texts.hint))
        self._testBtn = PushButton(FluentIcon.SYNC, "Test it")
        self._testBtn.clicked.connect(self._test)
        self._leaveBtn = PushButton(texts.leave)
        self._leaveBtn.clicked.connect(self._disconnect)
        inside.addWidget(_row(self._testBtn, self._leaveBtn))
        self.outer.addWidget(self._in)

        # --- both ---
        self._message = caption()
        self._cancelBtn = PushButton("Cancel")
        self._cancelBtn.clicked.connect(lambda: self._cancel and self._cancel.set())
        self.outer.addWidget(_row(self._cancelBtn))
        self.outer.addWidget(self._message)
        self._say("")
        self.refresh()

    # --- showing how things are ----------------------------------------------
    def refresh(self) -> None:
        service, busy = self._service, self._cancel is not None
        self._out.setVisible(not service.connected)
        self._in.setVisible(service.connected)
        self._cancelBtn.parentWidget().setVisible(busy)
        for control in (self._connectBtn, self._testBtn, self._leaveBtn):
            control.setEnabled(not busy)
        if self._other is not None:
            self._other.setVisible(service.remembers_account and not busy)
        if service.connected:
            self._using.setText(self._texts.using + (f": {service.account}" if service.account
                                                     else ""))
            self._show_models(service.models() if service.key == "grok" else None)
            if self.isVisible() and not self._models_known:
                self._models_known = True
                self._run(service.models, self._show_models,
                          lambda _error: setattr(self, "_models_known", False))
        elif service.expired and not busy and not self._message.text():
            self._say(f"{service.name} needs you to sign in again.")

    def _say(self, text: str) -> None:
        self._message.setText(text)
        self._message.setVisible(bool(text))

    def _show_models(self, models: list[tuple[str, str]] | None) -> None:
        service = self._service
        choices = models if models is not None else [
            (self._model.itemData(i), self._model.itemText(i)) for i in range(self._model.count())]
        if not service.default_model and "" not in dict(choices):
            choices = [("", "Grok Build's own choice"), *choices]
        fill(self._model, choices,
             self._ctx.config.cloud_models.get(service.key) or service.default_model)

    # --- what the buttons do ---------------------------------------------------
    def _run(self, work, then, failed) -> None:
        """Do something slow on its own thread, then go on with the result here."""
        def run() -> None:
            try:
                result = work()
                answer = lambda: then(result)  # noqa: E731
            except RewriteCancelled:
                answer = lambda: failed("")  # noqa: E731
            except LLMError as exc:
                error = str(exc)
                answer = lambda: failed(error)  # noqa: E731
            except Exception:
                log.exception("%s: something went wrong", self._service.name)
                answer = lambda: failed(  # noqa: E731
                    "That didn't work. The details are in Larkyn's log.")
            try:
                self._back.emit(answer)
            except RuntimeError:
                pass  # the window is gone

        threading.Thread(target=run, daemon=True, name="larkyn-cloud").start()

    def _connect(self) -> None:
        if self._cancel is not None:
            return
        self._cancel = cancel = threading.Event()
        secret = self._key.text() if self._key is not None else ""
        self._say(self._texts.busy)
        self.refresh()
        self._run(lambda: self._service.connect(secret, cancel),
                  lambda _nothing: self._connected(), self._not_connected)

    def _connected(self) -> None:
        self._cancel, self._models_known = None, False
        if self._key is not None:
            self._key.clear()
        self._say("Connected. Choose below what it should clean up."
                  if self._service.key not in self._ctx.config.style_ai.values() else "Connected.")
        self.refresh()
        self._ctx.orchestrator.prepare_ai()
        self.changed.emit()
        if self._service.key == "chatgpt" and self._service.first_time():
            box = MessageBox(
                "You're using your ChatGPT plan",
                "When ChatGPT cleans up your words, that counts towards your ChatGPT plan. In "
                "ChatGPT's settings you can see your usage and disconnect Larkyn.", self.window())
            box.yesButton.setText("Got it")
            box.cancelButton.hide()
            box.setAttribute(Qt.WA_DeleteOnClose)
            box.show()

    def _not_connected(self, why: str) -> None:
        self._cancel = None
        self._say(why)
        self.refresh()
        self.changed.emit()

    def _forget(self) -> None:
        self._service.forget()
        self._connect()

    def _disconnect(self) -> None:
        names = all_profiles(self._ctx.config.custom_profiles)
        styles = [names[style].name for style in self._ctx.stop_using(self._service.key)
                  if style in names]
        self._leaveBtn.setEnabled(False)

        def done(note: str) -> None:
            home = (f" {_and(styles)} will be cleaned up on this PC again." if styles else "")
            self._say(f"Disconnected.{home} {note}".strip())
            self.refresh()
            self.changed.emit()

        self._run(self._service.disconnect, done, done)

    def _choose_model(self, index: int) -> None:
        self._ctx.set_model(self._service.key, self._model.itemData(index))

    def _test(self) -> None:
        ctx, service = self._ctx, self._service
        params = ModelParams(ctx.config.cloud_models.get(service.key) or service.default_model)
        self._testBtn.setEnabled(False)
        self._say("Testing.")

        def done(message: str) -> None:
            self._say(message)
            self.refresh()
            ctx.orchestrator.prepare_ai()  # it may have been started only for this
            self.changed.emit()

        self._run(lambda: try_out(service, params, ctx.config.vocabulary), done, done)


class _Choices(Card):
    """Which AI cleans up which writing style."""

    def __init__(self, ctx: UiContext) -> None:
        super().__init__(
            "Who cleans up what",
            "“Match the app” chooses between Email, Chat and General. Clinical Documentation "
            "never goes to a cloud service, because none of these plans covers patient details. "
            "Keep them out of the other styles too if those use one.")
        self._ctx = ctx
        self._off = _row(
            BodyLabel("“My exact words” is on for everything, so no AI is used right now."),
            PushButton("Switch to “Match the app”"))
        self._off.findChild(PushButton).clicked.connect(lambda: ctx.set_style(AUTO_PROFILE))
        self.outer.insertWidget(2, self._off)
        self._table: QWidget | None = None
        for signal in (ctx.bus.profilesEdited, ctx.bus.rawModeChanged):
            signal.connect(lambda *_: self.refresh())
        self.refresh()

    def refresh(self) -> None:
        ctx = self._ctx
        self._off.setVisible(ctx.style == EXACT)
        if self._table is not None:
            self._table.hide()
            self._table.deleteLater()
        self._table = QWidget()
        grid = QGridLayout(self._table)
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 2)
        grid.setColumnStretch(1, 3)
        styles = all_profiles(ctx.config.custom_profiles)
        everything = [(THIS_PC, "This PC"), *((key, service.name) for key, service in
                                              ctx.services.items() if service.connected),
                      (EXACT, "My exact words")]
        self.boxes: dict[str, ComboBox] = {}
        self.all = self._add(grid, "Set them all to", everything, None, list(styles))
        for key, style in styles.items():
            self.boxes[key] = self._add(grid, style.name, ctx.ais(key),
                                        ctx.config.ai_for(key), [key])
        self.outer.addWidget(self._table)

    def _add(self, grid: QGridLayout, name: str, choices, current: str | None,
             styles: list[str]) -> ComboBox:
        box, row = ComboBox(), grid.rowCount()
        if current is None:
            for value, label in choices:
                box.addItem(label, userData=value)
            box.setPlaceholderText("Choose")
            box.setCurrentIndex(-1)
        else:
            fill(box, choices, current)
        box.setAccessibleName(name)
        grid.addWidget(BodyLabel(name), row, 0)
        grid.addWidget(box, row, 1)

        def choose(index: int) -> None:
            if index < 0:
                return
            self._ctx.set_ai(styles, box.itemData(index))
            if current is None:
                self.refresh()

        box.currentIndexChanged.connect(choose)
        return box


class CloudPage(QWidget):
    def __init__(self, ctx: UiContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("cloudPage")
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 28, 0, 0)
        page.setSpacing(12)
        top = QVBoxLayout()
        top.setContentsMargins(36, 0, 36, 0)
        top.setSpacing(12)
        top.addWidget(TitleLabel("Cloud AI"))
        intro = BodyLabel(
            "Larkyn cleans up your words on this PC, which is the fastest and most private way. "
            "If you like, an AI you already pay for can do it for the writing styles you choose. "
            "It often writes better, but takes a second or two longer.")
        intro.setWordWrap(True)
        top.addWidget(intro)
        # Not among the cards, where it could be scrolled away before somebody connects one.
        self.warning = WarningBox(
            "A cloud AI isn't private",
            "With the AI on this PC, nothing you dictate leaves it. A cloud AI gets the text of "
            "your dictations and your list of words. The company can store them and, depending "
            "on the company and your account, may use them to train its AI. Don't use it for "
            "anything confidential. Your recording always stays here.")
        top.addWidget(self.warning)
        page.addLayout(top)

        cards = scrolling(page)
        self.choices = _Choices(ctx)
        self.cards = {key: _ServiceCard(ctx, service) for key, service in ctx.services.items()}
        for card in self.cards.values():
            card.changed.connect(self.choices.refresh)
            cards.addWidget(card)
        cards.addWidget(self.choices)
        cards.addStretch(1)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        for card in self.cards.values():
            card.refresh()  # a sign-in may have run out meanwhile
        self.choices.refresh()


def _and(names: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
