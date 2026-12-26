"""The cloud services on the AI cleanup page: how each one is connected.

Every service is used only in the way its company allows for an app like this one, which
is why they aren't all connected alike. The README has the sources.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    FluentIcon,
    HyperlinkButton,
    MessageBox,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    isDarkTheme,
    qconfig,
)

from larkyn.core.interfaces import ModelParams
from larkyn.llm.cloud import CloudService, KeyService
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.grok import INSTALL_PAGE
from larkyn.ui.context import UiContext
from larkyn.ui.icons import asset_path
from larkyn.ui.pages.common import Card, caption, fill, row, try_out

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
              "installed first. It takes about 400 MB of memory while it's in use.",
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


class ServiceCard(Card):
    """One company's AI: how to connect it, or what can be set once it is. It is used from
    the moment it is connected."""

    changed = Signal()  # connected or no longer connected
    _back = Signal(object)  # something to do on the Qt thread

    def __init__(self, ctx: UiContext, service: CloudService) -> None:
        super().__init__(service.name)
        self._ctx, self._service = ctx, service
        self._texts = texts = _TEXTS[service.key]
        self._cancel: threading.Event | None = None  # while connecting
        self._leaving = False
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
            out.addWidget(row(self._key, self._connectBtn, *links))
        elif service.key == "chatgpt":
            self._connectBtn = _ChatGPTButton()
            self._other = PushButton("Use another account")
            self._other.clicked.connect(self._forget)
            out.addWidget(row(self._connectBtn, self._other))
        else:
            self._connectBtn = PrimaryPushButton("Sign in")
            out.addWidget(row(self._connectBtn, *links))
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
        inside.addWidget(row(BodyLabel("Model"), self._model,
                             HyperlinkButton(service.usage_url, "Manage usage")))
        if texts.hint:
            inside.addWidget(caption(texts.hint))
        self._testBtn = PushButton(FluentIcon.SYNC, "Test it")
        self._testBtn.clicked.connect(self._test)
        self._leaveBtn = PushButton(texts.leave)
        self._leaveBtn.clicked.connect(self._disconnect)
        inside.addWidget(row(self._testBtn, self._leaveBtn))
        self.outer.addWidget(self._in)

        # --- both ---
        self._message = caption()
        self._cancelBtn = PushButton("Cancel")
        self._cancelBtn.clicked.connect(self.give_up)
        self.outer.addWidget(row(self._cancelBtn))
        self.outer.addWidget(self._message)
        self._say("")
        self.refresh()

    # --- showing how things are ----------------------------------------------
    @property
    def ready(self) -> bool:
        return self._service.connected and not self._leaving

    @property
    def connecting(self) -> bool:
        return self._cancel is not None

    def give_up(self) -> None:
        """The user wants something else now."""
        if self._cancel is not None:
            self._cancel.set()

    def refresh(self) -> None:
        service, busy = self._service, self.connecting or self._leaving
        self._out.setVisible(not service.connected)
        self._in.setVisible(service.connected)
        self._cancelBtn.parentWidget().setVisible(self.connecting)
        for control in (self._connectBtn, self._model, self._testBtn, self._leaveBtn):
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
        wanted = not self._cancel.is_set()
        self._cancel, self._models_known = None, False
        if self._key is not None:
            self._key.clear()
        self._say(f"Connected. From now on, {self._service.name} cleans up what you dictate."
                  if wanted else "Connected.")
        if wanted:
            self._ctx.use_ai(self._service.key)
        self.refresh()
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
        self._leaving = True
        self._ctx.stop_using(self._service.key)
        self._say("Disconnecting.")
        self.refresh()
        self.changed.emit()

        def done(message: str) -> None:
            self._leaving = False
            self._say(message)
            self.refresh()
            self.changed.emit()

        self._run(self._service.disconnect,
                  lambda note: done(f"Disconnected. {note}".strip()), done)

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
