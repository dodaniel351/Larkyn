"""The AI cleanup page: choosing who does it, and connecting the cloud services."""

import threading
import types

import anthropic  # noqa: F401 - loading it takes seconds, which no test should wait for
import httpx2
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QDesktopServices, QWheelEvent
from PySide6.QtTest import QTest
from qfluentwidgets import MessageBox

import fakes
from larkyn.accounts import Accounts
from larkyn.config import EXACT, THIS_PC, AppConfig, config_path, history_db_path
from larkyn.core.orchestrator import Orchestrator
from larkyn.history.store import SqliteHistoryStore
from larkyn.llm.claude import Claude
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.output.sink import SystemOutputSink
from larkyn.ui.context import SignalBus, UiContext
from larkyn.ui.pages import cleanup
from larkyn.ui.pages.cleanup import CleanupPage
from larkyn.ui.pages.profiles import ProfilesPage


class FakeChatGPT(fakes.FakeService):
    def __init__(self):
        super().__init__(connected=False)
        self.new, self.forgotten, self.remembers_account = True, 0, False
        self.waits = False  # for somebody to finish in the browser
        self.stubborn = False  # too late to stop the sign-in
        self.leave = threading.Event()  # OpenAI confirms the sign-out
        self.leave.set()

    @property
    def account(self):
        return "someone@example.com" if self.connected else ""

    def connect(self, secret="", cancel=None):
        while self.waits:
            if cancel.wait(0.01) and not self.stubborn:
                raise RewriteCancelled
        super().connect()

    def disconnect(self):
        self.leave.wait(5)
        return super().disconnect()

    def forget(self):
        self.forgotten += 1
        self.remembers_account = False

    def first_time(self):
        new, self.new = self.new, False
        return new


class FakeGrok(fakes.FakeService):
    default_model = ""

    def __init__(self):
        super().__init__("grok", "Grok", connected=False)

    def models(self):
        return [("grok-4.7", "Grok 4.7")]


def _anthropic(request):
    if "good" not in request.headers.get("authorization", request.headers.get("x-api-key", "")):
        return httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error",
                                                                     "message": "invalid x-api-key"}})
    return httpx2.Response(200, json={"data": [], "has_more": False, "first_id": None, "last_id": None})


@pytest.fixture
def make(qt_app, monkeypatch):
    """Larkyn with this page open. A second one is Larkyn after a restart."""
    monkeypatch.setattr(cleanup, "find_ollama", lambda: "ollama.exe")
    chatgpt, grok = FakeChatGPT(), FakeGrok()
    claude = Claude(Accounts(), httpx2.MockTransport(_anthropic))
    pages = []

    def start(config=None):
        config = config or AppConfig.load()
        desktop, history = fakes.FakeDesktop(), SqliteHistoryStore(history_db_path())
        llm = fakes.FakeLLM()
        orch = Orchestrator(config, fakes.FakeCapture(), fakes.FakeTranscriber(), llm,
                            SystemOutputSink(0, desktop), history, desktop, (chatgpt, claude, grok))
        ctx = UiContext(config, orch, history, SignalBus())
        told = []
        ctx.bus.llmChanged.connect(lambda: told.append(config.llm.model_copy()))
        page = CleanupPage(ctx)
        page.resize(950, 670)
        page.show()
        pages.append(page)
        return types.SimpleNamespace(page=page, config=config, chatgpt=chatgpt, claude=claude,
                                     grok=grok, llm=llm, orch=orch, cards=page.cards, ctx=ctx,
                                     told=told, local=page.local)

    yield start
    for page in pages:
        page.hide()


@pytest.fixture
def page(make):
    return make(AppConfig(profile_default="auto", custom_profiles={"My notes": "Short."}))


def _pick(box, text):
    box.setCurrentIndex([box.itemText(i) for i in range(box.count())].index(text))


def _offers(box):
    return [box.itemText(i) for i in range(box.count())]


def _idle(card):
    return card._cancel is None and card._connectBtn.isEnabled()


def _choose(page, choice):
    """Click one of the three big choices, or the name of a service."""
    tiles = {"pc": THIS_PC, "cloud": "cloud", "off": EXACT}
    (page.page.tiles[tiles[choice]].button if choice in tiles else page.page.names[choice]).click()


def _shows(page):
    """The parts of the page that somebody sees now."""
    parts = {"pc": page.local, "cloud": page.page.cloud, "warning": page.page.warning,
             "more": page.page.more, "options": page.page.options, **page.cards}
    return {name for name, part in parts.items() if part.isVisible()}


def _says(page):
    return page.page.now.text().removeprefix("In use now: "), page.page.note.text()


# --- the choice -------------------------------------------------------------------
def test_at_first_the_ai_on_this_pc_does_it(page):
    assert _shows(page) == {"pc", "more"} and _says(page) == ("the AI on this PC", "")
    assert page.page.tiles[THIS_PC].button.isChecked()


def test_a_cloud_service_is_used_from_the_moment_it_is_connected(page, wait_for):
    _choose(page, "cloud")
    assert _shows(page) == {"cloud", "warning", "chatgpt"}
    assert _says(page) == ("the AI on this PC", "Connect ChatGPT below, and it takes over.")
    assert page.config.ai == THIS_PC
    page.cards["chatgpt"]._connectBtn.click()
    wait_for(lambda: page.config.ai == "chatgpt")
    assert _says(page) == ("ChatGPT", "Clinical Documentation stays on this PC.")
    assert page.cards["chatgpt"]._message.text() == \
        "Connected. From now on, ChatGPT cleans up what you dictate."
    assert _shows(page) == {"cloud", "warning", "chatgpt", "more"}
    assert AppConfig.load().ai == "chatgpt"
    wait_for(lambda: page.chatgpt.held and not _offers(page.cards["chatgpt"]._model) == [])


def test_it_always_says_that_a_cloud_ai_isnt_private(page, wait_for):
    warning = page.page.warning
    _choose(page, "cloud")
    said = " ".join(warning.contentLabel.text().split())
    assert warning.titleLabel.text() == "A cloud AI isn't private"
    assert "can store them" in said and "never for patient details" in said
    page.cards["chatgpt"]._connectBtn.click()
    wait_for(lambda: page.chatgpt.connected)
    for service in page.cards:
        _choose(page, service)
        assert warning.isVisible() and warning.closeButton.isHidden()


def test_changing_back_and_forth(make, page):
    page.chatgpt.is_connected = page.grok.is_connected = True
    _choose(page, "cloud")
    _choose(page, "grok")
    assert page.config.ai == "grok" and _shows(page) == {"cloud", "warning", "grok", "more"}
    _choose(page, "pc")
    assert _says(page) == ("the AI on this PC", "") and _shows(page) == {"pc", "more"}
    assert AppConfig.load().ai == THIS_PC and page.grok.connected  # it stays signed in

    later = make()
    assert _shows(later) == {"pc", "more"}
    _choose(later, "cloud")
    assert later.config.ai == "grok" and later.page.names["grok"].isChecked()
    assert make().page.tiles["cloud"].button.isChecked()


def test_off_is_the_same_as_my_exact_words(page):
    _choose(page, "off")
    assert page.ctx.style == EXACT and AppConfig.load().output.raw_mode
    assert _shows(page) == set() and _says(page)[0] == "no AI, only your exact words"
    _choose(page, "pc")
    assert page.ctx.style == "auto" and _shows(page) == {"pc", "more"}
    # The same with the drop-down in the panel.
    page.ctx.set_style(EXACT)
    assert page.page.tiles[EXACT].button.isChecked() and _shows(page) == set()
    page.ctx.set_style("email")
    assert page.page.tiles[THIS_PC].button.isChecked() and _shows(page) == {"pc", "more"}


def test_it_stays_off_until_a_cloud_service_is_connected(page, wait_for):
    _choose(page, "off")
    _choose(page, "cloud")
    assert page.ctx.style == EXACT
    assert _says(page) == ("no AI, only your exact words",
                           "Connect ChatGPT below, and it takes over.")
    page.cards["chatgpt"]._connectBtn.click()
    wait_for(lambda: page.config.ai == "chatgpt")
    assert page.ctx.style == "auto" and _says(page)[0] == "ChatGPT"


def test_another_service_takes_over_once_it_is_connected(page, wait_for):
    page.chatgpt.is_connected = True
    _choose(page, "cloud")
    _choose(page, "claude")
    assert page.config.ai == "chatgpt" and _shows(page) == {"cloud", "warning", "claude"}
    assert _says(page) == ("ChatGPT", "Connect Claude below, and it takes over.")
    page.cards["claude"]._key.setText("good-key")
    page.cards["claude"]._connectBtn.click()
    wait_for(lambda: page.config.ai == "claude")
    assert _says(page)[0] == "Claude"
    wait_for(lambda: not page.chatgpt.held)
    _choose(page, "chatgpt")
    assert page.config.ai == "chatgpt" and _says(page)[0] == "ChatGPT"


def test_choosing_something_else_ends_a_sign_in(page, wait_for):
    card = page.cards["chatgpt"]
    _choose(page, "cloud")
    page.chatgpt.waits = True
    card._connectBtn.click()
    page.page.follow()  # opening the page again from the tray changes nothing
    assert _shows(page) >= {"cloud", "chatgpt"} and card.connecting
    _choose(page, "pc")
    wait_for(lambda: _idle(card))
    assert not page.chatgpt.connected and page.config.ai == THIS_PC
    # If it is too late for that, at least nothing goes there.
    _choose(page, "cloud")
    page.chatgpt.stubborn = True
    card._connectBtn.click()
    _choose(page, "pc")
    page.chatgpt.waits = False
    wait_for(lambda: page.chatgpt.connected and _idle(card))
    assert page.config.ai == THIS_PC and _says(page)[0] == "the AI on this PC"


def test_all_of_a_choice_can_be_clicked(page):
    tile = page.page.tiles[EXACT]
    corner = tile.rect().bottomRight() - QPoint(12, 8)
    QTest.mouseClick(tile, Qt.RightButton, pos=corner)
    assert page.ctx.style == "auto"
    QTest.mouseClick(tile, Qt.LeftButton, pos=corner)
    assert page.ctx.style == EXACT


# --- single writing styles ------------------------------------------------------
def test_single_writing_styles_can_have_something_else(page):
    page.chatgpt.is_connected = True
    _choose(page, "cloud")
    assert "options" not in _shows(page)
    page.page.more.click()
    assert "options" in _shows(page) and not page.local.running.isVisible()
    boxes = page.page.boxes
    assert _offers(boxes["email"]) == ["ChatGPT", "The AI on this PC", "My exact words"]
    assert _offers(boxes["clinical"]) == ["The AI on this PC", "My exact words"]
    assert {box.currentText() for key, box in boxes.items() if key != "clinical"} == {"ChatGPT"}
    _pick(boxes["email"], "The AI on this PC")
    _pick(boxes["chat"], "My exact words")
    saved = AppConfig.load()
    assert saved.style_ai == {"email": THIS_PC, "chat": EXACT}
    assert [saved.ai_for(style) for style in ("general", "email", "chat", "clinical")] == \
        ["chatgpt", THIS_PC, EXACT, THIS_PC]
    assert _says(page)[1] == ("Email and Clinical Documentation stay on this PC. "
                              "Chat Message keeps your exact words.")
    _pick(boxes["email"], "ChatGPT")
    assert AppConfig.load().style_ai == {"chat": EXACT}
    page.page.refresh()
    boxes = page.page.boxes
    page.page.refresh()
    assert page.page.boxes is boxes  # one of them could be open


def test_nothing_leaves_this_pc_when_it_does_the_cleanup(page):
    page.chatgpt.is_connected = True
    page.config.style_ai = {"email": THIS_PC, "chat": EXACT, "general": "chatgpt"}
    _choose(page, "cloud")
    _choose(page, "pc")
    boxes = page.page.boxes
    assert all(_offers(box) == ["The AI on this PC", "My exact words"] for box in boxes.values())
    assert boxes["email"].currentText() == boxes["general"].currentText() == "The AI on this PC"
    assert {page.config.ai_for(style) for style in boxes} == {THIS_PC, EXACT}
    assert _says(page) == ("the AI on this PC", "Chat Message keeps your exact words.")


def test_a_style_takes_its_ai_along_when_it_is_renamed(page):
    styles = ProfilesPage(page.ctx)
    page.config.style_ai = {"My notes": EXACT, "email": EXACT}
    styles._list.setCurrentRow(styles._keys.index("My notes"))
    styles._nameEdit.setText("Diary")
    styles._save()
    renamed = styles._keys[styles._list.currentRow()]
    assert page.config.style_ai == {renamed: EXACT, "email": EXACT} and renamed != "My notes"
    assert page.page.boxes[renamed].currentText() == "My exact words"
    styles._delete()
    assert AppConfig.load().style_ai == {"email": EXACT} and renamed not in page.page.boxes


def test_new_styles_show_up(page):
    page.config.custom_profiles["Letters"] = "Formal."
    page.ctx.bus.profilesEdited.emit()
    assert "Letters" in page.page.boxes


# --- the AI on this PC --------------------------------------------------------------
def _type(field, text):
    field.setText(text)
    field.editingFinished.emit()


def test_changes_apply_by_themselves(page, wait_for):
    local = page.local
    _type(local.model, " my-model ")
    wait_for(lambda: page.told)
    assert AppConfig.load().llm.model == page.told[-1].model == local.model.text() == "my-model"
    for _ in range(3):  # several clicks on an arrow are one change
        local.timeout.stepUp()
    local.temperature.stepUp()
    wait_for(lambda: len(page.told) == 2)
    assert AppConfig.load().llm.timeout_s == 33 and page.told[-1].temperature == 0.3
    _pick(local.provider, "OpenAI-compatible server")
    wait_for(lambda: len(page.told) == 3)
    assert not local.keep.isEnabled() and not local.start.isEnabled()


@pytest.mark.parametrize("leave", ["close", "switch"])
def test_what_was_typed_counts_when_the_user_leaves(page, qt_app, leave):
    def go():
        if leave == "close":
            page.page.hide()
        else:
            qt_app.sendEvent(page.page, QEvent(QEvent.WindowDeactivate))

    page.local.model.setText("")  # to paste a name from the other window
    go()
    assert page.local.model.text() == "" and page.config.llm.model == "gemma4:e2b-it-qat"
    page.page.show()
    page.local.model.setText("my-model")  # without Enter
    go()
    assert AppConfig.load().llm.model == "my-model" and len(page.told) == 1


@pytest.mark.parametrize("typed, used", [
    ("localhost:1234/v1", "http://localhost:1234/v1"), ("https://ai.example/v1",) * 2,
    ("", "http://localhost:11434/v1"), ("http://", "http://localhost:11434/v1"),
    ("ftp://localhost", "http://localhost:11434/v1")])
def test_only_an_address_that_can_work_is_used(page, typed, used):
    _type(page.local.endpoint, typed)
    assert page.local.endpoint.text() == page.config.llm.endpoint == used
    _type(page.local.model, "  ")
    assert page.local.model.text() == page.config.llm.model == "gemma4:e2b-it-qat"


def test_values_the_page_does_not_know_are_kept(make):
    config = AppConfig()
    config.llm.timeout_s, config.llm.temperature = 900, 0.123
    config.llm.keep_loaded, config.llm.provider = "1h", "vllm"
    before = config.model_dump()
    page = make(config)
    page.page.more.click()
    page.page.hide()
    assert config.model_dump() == before and not page.told


def test_an_address_elsewhere_is_pointed_out(page, wait_for):
    assert "on your own PC" in page.local.about.text()
    _type(page.local.endpoint, "http://192.168.1.5:11434/v1")
    wait_for(lambda: page.told)
    assert page.local.about.text() == "It runs on 192.168.1.5, so that's where your words go."
    assert _says(page)[0] == "the AI on 192.168.1.5"


def test_without_ollama_it_says_how_to_get_it(page, monkeypatch):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    assert not page.local.missing.isVisible() and not page.local.getBtn.isVisible()
    monkeypatch.setattr(cleanup, "find_ollama", lambda: None)
    page.page.refresh()
    assert page.local.missing.isVisible()
    assert page.local.missing.text().endswith("ollama pull gemma4:e2b-it-qat")
    page.local.getBtn.click()
    assert opened == ["https://ollama.com/download"]
    page.config.llm.endpoint = "http://192.168.1.5:11434/v1"  # there it doesn't matter
    page.page.refresh()
    assert not page.local.missing.isVisible()


@pytest.mark.parametrize("error, message", [
    (None, "It works. A short cleanup took 0.0 seconds."),
    (LLMError("The AI model 'x' isn't installed in Ollama."),
     "The AI model 'x' isn't installed in Ollama."),
    (ValueError("bad address"), "That didn't work: bad address")])
def test_trying_out_the_ai_on_this_pc(page, monkeypatch, wait_for, error, message):
    asked, llm = [], fakes.FakeLLM()
    llm.error = error
    monkeypatch.setattr(cleanup, "build_llm", lambda config: asked.append(config.model) or llm)
    page.local.model.setText("just-typed")
    page.local.testBtn.click()
    assert not page.local.testBtn.isEnabled()
    wait_for(page.local.testBtn.isEnabled)
    assert page.local.result.text() == message and asked == ["just-typed"]


def test_scrolling_the_page_changes_no_number(page, qt_app):
    for box in (page.local.timeout, page.local.temperature):
        before = box.value()
        qt_app.sendEvent(box, QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, 120), Qt.NoButton, Qt.NoModifier,
            Qt.NoScrollPhase, False))
        assert box.value() == before


# --- connecting -------------------------------------------------------------------
def test_the_account_and_its_models(page, wait_for):
    card = page.cards["chatgpt"]
    _choose(page, "cloud")
    assert card._out.isVisibleTo(card) and not card._in.isVisibleTo(card)
    card._connectBtn.click()
    wait_for(lambda: card._in.isVisibleTo(card))
    assert card._using.text() == "Using ChatGPT plan: someone@example.com"
    wait_for(lambda: _offers(card._model) == ["Small", "Large"])
    assert card._model.currentText() == "Small"  # the usual one
    _pick(card._model, "Large")
    assert AppConfig.load().cloud_models == {"chatgpt": "large"}


def test_the_message_about_the_plan_comes_only_once(page, wait_for):
    card = page.cards["chatgpt"]
    card._connectBtn.click()
    wait_for(lambda: page.page.findChildren(MessageBox))
    box, = page.page.findChildren(MessageBox)
    assert box.titleLabel.text() == "You're using your ChatGPT plan"
    assert box.yesButton.text() == "Got it" and box.cancelButton.isHidden()
    box.yesButton.click()
    wait_for(lambda: not page.page.findChildren(MessageBox))
    card._leaveBtn.click()
    wait_for(lambda: card._out.isVisibleTo(card))
    card._connectBtn.click()
    wait_for(lambda: card._in.isVisibleTo(card))
    assert not page.page.findChildren(MessageBox)


def test_changing_ones_mind_while_the_browser_is_open(page, wait_for):
    card = page.cards["chatgpt"]
    page.chatgpt.waits = True
    card._connectBtn.click()
    assert "in your browser" in card._message.text() and card._cancelBtn.isVisibleTo(card)
    assert not card._connectBtn.isEnabled()
    card._cancelBtn.click()
    wait_for(lambda: _idle(card))
    assert not card._message.text() and not card._cancelBtn.isVisibleTo(card)
    assert not page.chatgpt.connected


def test_a_sign_in_that_fails_says_why(page, wait_for):
    card = page.cards["chatgpt"]
    page.chatgpt.connect_error = LLMError("That didn't work because of X.")
    card._connectBtn.click()
    wait_for(lambda: _idle(card))
    assert card._message.text() == "That didn't work because of X."
    page.chatgpt.connect_error = ValueError("secret detail")
    card._connectBtn.click()
    wait_for(lambda: _idle(card) and "log" in card._message.text())
    assert "secret detail" not in card._message.text()


def test_another_chatgpt_account(page, wait_for):
    card = page.cards["chatgpt"]
    assert not card._other.isVisibleTo(card)
    page.chatgpt.remembers_account = True
    card.refresh()
    assert card._other.isVisibleTo(card)
    card._other.click()
    wait_for(lambda: page.chatgpt.connected)
    assert page.chatgpt.forgotten == 1


def test_a_key_for_claude(page, wait_for):
    card = page.cards["claude"]
    card._key.setText("bad")
    card._connectBtn.click()
    wait_for(lambda: _idle(card))
    assert "didn't accept this API key" in card._message.text() and card._key.text() == "bad"
    card._key.setText("good-key")
    card._key.returnPressed.emit()
    wait_for(lambda: card._in.isVisibleTo(card))
    assert card._key.text() == ""  # nobody needs to see it again
    assert Accounts().get("claude") == {"key": "good-key"}
    page.config.save()
    assert "good-key" not in config_path().read_text("utf-8")
    card._leaveBtn.click()
    wait_for(lambda: card._out.isVisibleTo(card))
    assert Accounts().get("claude") == {}


def test_a_sign_in_that_ran_out(make):
    page = make(AppConfig(ai="chatgpt", cloud_service="chatgpt"))
    page.chatgpt.has_expired = True
    page.page.hide()
    page.page.show()
    assert _says(page)[0] == "your exact words, until you connect ChatGPT again"
    assert page.cards["chatgpt"]._message.text() == "ChatGPT needs you to sign in again."
    assert page.config.ai == "chatgpt"  # nothing is switched without asking


def test_grok_can_choose_the_model_itself(page, wait_for):
    card = page.cards["grok"]
    card._connectBtn.click()
    wait_for(lambda: card._in.isVisibleTo(card))
    assert _offers(card._model) == ["Grok Build's own choice", "Grok 4.7"]
    assert card._model.currentIndex() == 0
    _pick(card._model, "Grok 4.7")
    _pick(card._model, "Grok Build's own choice")
    assert page.config.cloud_models == {"grok": ""}


def test_trying_it_out(page, wait_for):
    card = page.cards["chatgpt"]
    page.chatgpt.is_connected = True
    card.refresh()
    card._testBtn.click()
    wait_for(lambda: card._testBtn.isEnabled())
    assert card._message.text().startswith("It works. A short cleanup took 0.")
    assert page.chatgpt.params.model == "small"
    wait_for(lambda: not page.chatgpt.held)  # no style uses it
    page.chatgpt.error = LLMError("ChatGPT is on holiday.")
    card._testBtn.click()
    wait_for(lambda: card._message.text() == "ChatGPT is on holiday.")


def test_after_signing_out_this_pc_does_it_again(page, wait_for):
    card = page.cards["chatgpt"]
    page.chatgpt.is_connected = True
    page.config.cloud_models = {"chatgpt": "large"}
    _choose(page, "cloud")
    page.chatgpt.leave.clear()
    card._leaveBtn.click()
    saved = AppConfig.load()  # at once, however long OpenAI takes to confirm it
    assert saved.ai == THIS_PC and not saved.cloud_models
    _choose(page, "chatgpt")
    assert page.config.ai == THIS_PC and card._message.text() == "Disconnecting."
    page.chatgpt.leave.set()
    wait_for(lambda: card._out.isVisible())
    assert card._message.text() == "Disconnected."
    assert _says(page) == ("the AI on this PC", "Connect ChatGPT below, and it takes over.")


def test_a_sign_out_that_fails(page, monkeypatch, wait_for):
    card = page.cards["chatgpt"]
    page.chatgpt.is_connected = True
    _choose(page, "cloud")

    def disconnect():
        raise OSError("secret detail")

    monkeypatch.setattr(page.chatgpt, "disconnect", disconnect)
    card._leaveBtn.click()
    wait_for(lambda: card._leaveBtn.isEnabled())
    assert card._message.text() == "That didn't work. The details are in Larkyn's log."
    assert page.config.ai == THIS_PC
