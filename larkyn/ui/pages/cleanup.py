"""AI cleanup page: who turns the spoken words into clean text, and what that needs.

One choice comes first: the AI on this PC, a cloud service, or nobody. After that the page
shows only what belongs to it. Choosing is using: nothing has to be saved, and a cloud
service is used from the moment it is connected.
"""

from __future__ import annotations

import threading

import httpx
from PySide6.QtCore import QEvent, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    FluentIcon,
    PushButton,
    RadioButton,
    StrongBodyLabel,
    TitleLabel,
    TransparentPushButton,
    setCustomStyleSheet,
    themeColor,
)

from larkyn.config import EXACT, THIS_PC
from larkyn.core.interfaces import ModelParams
from larkyn.llm.factory import build_llm
from larkyn.llm.ollama_provider import find_ollama
from larkyn.prompt.profiles import all_profiles
from larkyn.ui.context import SAME, UiContext
from larkyn.ui.pages.cloud import ServiceCard
from larkyn.ui.pages.common import (
    Card,
    WarningBox,
    caption,
    drop_down,
    line,
    number,
    row,
    scrolling,
    switch,
    try_out,
)

_CLOUD = "cloud"  # the second of the three choices; the others are THIS_PC and EXACT
_PROVIDERS = [("ollama", "Ollama (recommended)"), ("openai", "OpenAI-compatible server")]
_KEEP = [("always", "While Larkyn runs (fastest)"), ("30m", "For 30 minutes after use"),
         ("5m", "For 5 minutes after use")]


class _Tile(CardWidget):
    """A radio button with an explanation. All of it can be clicked."""

    def __init__(self, title: str, about: str) -> None:
        super().__init__()
        inside = QVBoxLayout(self)
        inside.setContentsMargins(16, 12, 16, 14)
        inside.setSpacing(4)
        self.button = RadioButton(title)
        self.button.setAccessibleDescription(about)
        self.button.toggled.connect(lambda _on: self.update())
        bold = "RadioButton { font: 600 15px 'Segoe UI'; }"
        setCustomStyleSheet(self.button, bold, bold)
        inside.addWidget(self.button)
        inside.addWidget(caption(about))
        inside.addStretch(1)
        self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.button.click()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self.button.isChecked():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(themeColor(), 2))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)


def _host(address: str) -> str:
    """The computer that a web address belongs to, or "" if it isn't one."""
    try:
        url = httpx.URL(address)
    except httpx.InvalidURL:
        return ""
    return url.host if url.scheme in ("http", "https") else ""


class _LocalAI(Card):
    """The AI on this PC. What most people never need is on cards of its own, which the
    page keeps folded away. Everything applies as soon as it is changed."""

    _tested = Signal(str)

    def __init__(self, ctx: UiContext) -> None:
        super().__init__("The AI on this PC")
        self._ctx = ctx
        self._typed: list = []  # these take over what stands in the text fields
        self._later = QTimer(self, singleShot=True, interval=400)
        self._later.timeout.connect(self._apply)
        self._tested.connect(self._show_test)

        self.about, self.missing, self.result = caption(), caption(), caption()
        for text in (self.missing, self.result):  # they can have a command in them
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.result.hide()
        self.getBtn = PushButton(FluentIcon.DOWNLOAD, "Get Ollama")
        self.getBtn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://ollama.com/download")))
        self.model = self._text("model")
        self.model.setMinimumWidth(240)
        self.model.setAccessibleName("Model")
        self.testBtn = PushButton(FluentIcon.SYNC, "Test it")
        self.testBtn.clicked.connect(self._test)
        for widget in (self.about, self.missing, row(self.getBtn),
                       row(BodyLabel("Model"), self.model), row(self.testBtn), self.result):
            self.outer.addWidget(widget)

        self.patience = Card("If the AI takes too long")
        self.timeout = self.patience.add(
            "Use my exact words after", self._amount("timeout_s", 2, 300, suffix=" seconds"))

        self.running = card = Card("How the AI runs on this PC")
        self.provider = card.add("Runs on", self._choice("provider", _PROVIDERS))
        self.endpoint = card.add("Address", self._text("endpoint"))
        self.keep = card.add("Keep the model in memory", self._choice("keep_loaded", _KEEP))
        self.start = card.add("Start Ollama when it's needed", self._switch("start_ollama"))

        self.tuning = card = Card("Fine tuning", "The defaults suit dictation. Change them only "
                                                 "if you use a different model.")
        self.temperature = card.add("Temperature", self._amount("temperature", 0.0, 2.0, 0.1))
        card.add("Top-P", self._amount("top_p", 0.0, 1.0, 0.05))
        card.add("Longest answer", self._amount("max_tokens", 64, 32768, suffix=" tokens"))
        self.think = card.add("Let the model think first (much slower)", self._switch("think"))
        self.refresh()

    @property
    def place(self) -> str:
        """Where the AI runs: "this PC", unless the address is of another one."""
        host = _host(self._ctx.config.llm.endpoint)
        return "this PC" if host in ("", "localhost", "127.0.0.1", "::1") else host

    def refresh(self) -> None:
        llm, here = self._ctx.config.llm, self.place == "this PC"
        ollama = llm.provider == "ollama"
        self.about.setText(
            f"It runs on {self.place}, so that's where your words go." if not here else
            "It runs in Ollama, a free program for AI models on your own PC." if ollama else
            "It runs on the AI server you have set up on this PC.")
        missing = ollama and here and find_ollama() is None
        self.missing.setText(
            "Larkyn can't find Ollama on this PC. Install it, then open PowerShell and run this "
            f"to download the AI: ollama pull {llm.model}")
        self.missing.setVisible(missing)
        self.getBtn.parentWidget().setVisible(missing)
        for control in (self.keep, self.start, self.think):
            control.setEnabled(ollama)

    # --- changing something ---------------------------------------------------
    def _text(self, name: str):
        llm = self._ctx.config.llm
        field = line(getattr(llm, name))

        def take() -> None:
            text = field.text().strip()
            if name == "endpoint":
                text = text if "://" in text else f"http://{text}"
                text = text if _host(text) else ""
            if text:
                self._set(name, text)

        field.editingFinished.connect(take)
        # As it is used now. That's the old text if the new one can't work.
        field.editingFinished.connect(lambda: field.setText(getattr(llm, name)))
        self._typed.append(take)
        return field

    def _choice(self, name: str, choices):
        box = drop_down(choices, getattr(self._ctx.config.llm, name))
        box.currentIndexChanged.connect(lambda index: self._set(name, box.itemData(index)))
        return box

    def _switch(self, name: str):
        button = switch(getattr(self._ctx.config.llm, name))
        button.checkedChanged.connect(lambda on: self._set(name, on))
        return button

    def _amount(self, name: str, low, high, step=1, suffix=""):
        box = number(low, high, getattr(self._ctx.config.llm, name), step, suffix)
        box.setKeyboardTracking(False)  # not at every digit
        box.valueChanged.connect(lambda value: self._set(name, round(value, 2)))
        return box

    def _set(self, name: str, value) -> None:
        if getattr(self._ctx.config.llm, name) != value:
            setattr(self._ctx.config.llm, name, value)
            self._later.start()  # another click on the same arrow may follow

    def _apply(self) -> None:
        self._later.stop()
        self._ctx.config.save()
        self._ctx.bus.llmChanged.emit()
        self.refresh()

    def finish(self) -> None:
        """The user goes to another window, perhaps to dictate there. By then, everything has
        to be in use."""
        for take in self._typed:
            take()
        if self._later.isActive():
            self._apply()

    # --- trying it out --------------------------------------------------------
    def _test(self) -> None:
        self.finish()
        self.testBtn.setEnabled(False)
        self.result.setText("Testing. If the model has to be loaded, this takes a few seconds.")
        self.result.show()
        llm, vocabulary = self._ctx.config.llm.model_copy(), self._ctx.config.vocabulary
        params = ModelParams(llm.model, llm.temperature, llm.top_p, llm.max_tokens)
        threading.Thread(target=lambda: self._tested.emit(
            try_out(build_llm(llm), params, vocabulary)), daemon=True).start()

    def _show_test(self, message: str) -> None:
        self.result.setText(message)
        self.testBtn.setEnabled(True)


class CleanupPage(QWidget):
    def __init__(self, ctx: UiContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("cleanupPage")
        self._ctx = ctx
        # What the page shows. That can be a cloud service that isn't connected yet, while
        # something else is still in use. At first it's the last one, or one that is connected.
        connected = [key for key, service in ctx.services.items() if service.connected]
        self._kind = THIS_PC
        self._service = next(key for key in (ctx.config.cloud_service, *connected, *ctx.services)
                             if key in ctx.services)

        page = QVBoxLayout(self)
        page.setContentsMargins(0, 28, 0, 0)
        page.setSpacing(8)
        top = QVBoxLayout()
        top.setContentsMargins(36, 0, 36, 0)
        top.addWidget(TitleLabel("AI cleanup"))
        page.addLayout(top)
        body = scrolling(page)
        intro = BodyLabel("After you speak, an AI can take out the filler words, fix the grammar "
                          "and fit the text to the app you're in. Who should do that?")
        intro.setWordWrap(True)
        body.addWidget(intro)

        # --- the choice -------------------------------------------------------
        self.tiles = {
            THIS_PC: _Tile("On this PC", "Private and fastest. Nothing you dictate leaves this "
                                         "PC. Needs Ollama, a free program."),
            _CLOUD: _Tile("In the cloud", "With your ChatGPT, Claude, Gemini or Grok account. "
                                          "Often writes better, but is slower and isn't private."),
            EXACT: _Tile("Off", "No AI. You get your exact words, right away."),
        }
        tiles, group = QHBoxLayout(), QButtonGroup(self)
        tiles.setSpacing(12)
        for kind, tile in self.tiles.items():
            group.addButton(tile.button)
            tile.button.clicked.connect(lambda _on, kind=kind: self._choose(kind, self._service))
            tiles.addWidget(tile, 1)
        body.addLayout(tiles)
        status = QVBoxLayout()
        status.setSpacing(2)
        self.now, self.note = StrongBodyLabel(), caption()
        self.now.setWordWrap(True)
        status.addWidget(self.now)
        status.addWidget(self.note)
        body.addLayout(status)

        # --- on this PC -------------------------------------------------------
        self.local = _LocalAI(ctx)
        body.addWidget(self.local)

        # --- in the cloud -----------------------------------------------------
        self.cloud = QWidget()
        cloud = QVBoxLayout(self.cloud)
        cloud.setContentsMargins(0, 0, 0, 0)
        cloud.setSpacing(12)
        self.warning = WarningBox(
            "A cloud AI isn't private",
            "It gets the text of your dictations and your list of words. The company can store "
            "them and, depending on the company and your account, may use them to train its AI. "
            "Don't use it for anything confidential, and never for patient details: none of "
            "these plans covers them. Your recording always stays here.")
        cloud.addWidget(self.warning)
        self.names, group = {}, QButtonGroup(self)
        for key, service in ctx.services.items():
            self.names[key] = button = RadioButton(service.name)
            group.addButton(button)
            button.clicked.connect(lambda _on, key=key: self._choose(_CLOUD, key))
        cloud.addWidget(row(StrongBodyLabel("Which one?"), *self.names.values()))
        self.cards = {key: ServiceCard(ctx, service) for key, service in ctx.services.items()}
        for card in self.cards.values():
            card.changed.connect(self.refresh)
            cloud.addWidget(card)
        body.addWidget(self.cloud)

        # --- what most people never need ----------------------------------------
        self.more = TransparentPushButton(FluentIcon.CHEVRON_RIGHT_MED, "More options")
        self.more.clicked.connect(self._fold)
        body.addWidget(self.more, 0, Qt.AlignLeft)
        self.options = QWidget()
        self._options = QVBoxLayout(self.options)
        self._options.setContentsMargins(0, 0, 0, 0)
        self._options.setSpacing(16)
        self.styles, self._rows = QWidget(), None
        for card in (self.local.patience, self.styles, self.local.running, self.local.tuning):
            self._options.addWidget(card)
        self._open = False
        body.addWidget(self.options)
        body.addStretch(1)

        ctx.bus.rawModeChanged.connect(lambda _on: self.follow())
        ctx.bus.profilesEdited.connect(self.refresh)
        ctx.bus.llmChanged.connect(self._say_who)
        self.follow()

    # --- choosing -------------------------------------------------------------
    @property
    def _shown(self) -> str:
        return self._service if self._kind == _CLOUD else self._kind

    def _choose(self, kind: str, service: str) -> None:
        self._kind, self._service = kind, service
        for key, card in self.cards.items():
            if key != self._shown:
                card.give_up()  # nobody waits for this one any more
        if self._shown != self._ctx.ai and (kind != _CLOUD or self.cards[service].ready):
            self._ctx.use_ai(self._shown)
        self.refresh()

    def follow(self) -> None:
        """Show what is in use, unless somebody is just connecting something else."""
        if not any(card.connecting for card in self.cards.values()):
            ai = self._ctx.ai
            self._kind = _CLOUD if ai in self.cards else ai
            if ai in self.cards:
                self._service = ai
        self.refresh()

    def _choose_for(self, style: str, ai: str) -> None:
        self._ctx.set_ai_for(style, ai)
        self._say_who()

    def _fold(self) -> None:
        self._open = not self._open
        self.more.setIcon(FluentIcon.CHEVRON_DOWN_MED if self._open else
                          FluentIcon.CHEVRON_RIGHT_MED)
        self.options.setVisible(self._open)

    # --- showing how things are -------------------------------------------------
    def refresh(self) -> None:
        self.tiles[self._kind].button.setChecked(True)
        self.names[self._service].setChecked(True)
        self.local.setVisible(self._kind == THIS_PC)
        self.cloud.setVisible(self._kind == _CLOUD)
        for key, card in self.cards.items():
            card.setVisible(key == self._service)
        self.cards[self._service].refresh()  # its sign-in may have run out
        self.local.refresh()
        in_use = self._shown == self._ctx.ai != EXACT
        self.more.setVisible(in_use)
        self.options.setVisible(in_use and self._open)
        for card in (self.local.running, self.local.tuning):
            card.setVisible(self._kind == THIS_PC)
        self._show_styles()
        self._say_who()

    def _say_who(self) -> None:
        """What is in use, and how to get what the page shows if that is something else."""
        ai, services = self._ctx.ai, self._ctx.services
        if ai == EXACT:
            now = "no AI, only your exact words"
        elif ai == THIS_PC:
            now = f"the AI on {self.local.place}"
        elif services[ai].connected:
            now = services[ai].name
        else:
            now = f"your exact words, until you connect {services[ai].name} again"
        self.now.setText(f"In use now: {now}")
        if self._shown != ai:
            note = f"Connect {services[self._service].name} below, and it takes over."
        elif ai == EXACT:
            note = "The same as the writing style “My exact words” in the panel by the clock."
        else:
            note = self._exceptions()
        self.note.setText(note)
        self.note.setVisible(bool(note))

    def _exceptions(self) -> str:
        config, others = self._ctx.config, {THIS_PC: [], EXACT: []}
        for key, style in all_profiles(config.custom_profiles).items():
            ai = config.ai_for(key)
            if ai in others and ai != self._ctx.ai:
                others[ai].append(style.name)
        here, exact = others.values()
        return " ".join(filter(None, (
            here and f"{_and(here)} {'stay' if here[1:] else 'stays'} on this PC.",
            exact and f"{_and(exact)} {'keep' if exact[1:] else 'keeps'} your exact words.")))

    def _show_styles(self) -> None:
        """The list of writing styles, which people can add to and rename."""
        ctx = self._ctx
        rows = [(key, style.name, ctx.ais(key), ctx.config.style_ai.get(key, SAME))
                for key, style in all_profiles(ctx.config.custom_profiles).items()]
        if rows == self._rows:
            return  # somebody could just be choosing from one of the lists
        self._rows = rows
        card = Card(
            "Writing styles",
            "Normally they all use your choice above. Here you can choose something else for "
            "single ones. “Match the app” uses General Writing, Email and Chat Message."
            + (" Clinical Documentation never goes to a cloud AI." if self._kind == _CLOUD else ""))
        self.boxes = {}
        for key, name, choices, chosen in rows:
            box = drop_down(choices, chosen if chosen in dict(choices) else choices[0][0])
            box.currentIndexChanged.connect(
                lambda index, key=key, box=box: self._choose_for(key, box.itemData(index)))
            self.boxes[key] = card.add(name, box)
        self._options.replaceWidget(self.styles, card)
        self.styles.hide()
        self.styles.deleteLater()
        self.styles = card

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.local.finish()
        super().hideEvent(event)

    def event(self, event) -> bool:
        if event.type() == QEvent.WindowDeactivate:
            self.local.finish()
        return super().event(event)


def _and(names: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
