"""The Cloud AI page: connecting services and choosing what they clean up."""

import types

import anthropic  # noqa: F401 - loading it takes seconds, which no test should wait for
import httpx2
import pytest
from PySide6.QtWidgets import QPushButton
from qfluentwidgets import MessageBox

import fakes
from larkyn.accounts import Accounts
from larkyn.config import EXACT, THIS_PC, AppConfig, config_path, history_db_path
from larkyn.core.interfaces import PipelineState
from larkyn.core.orchestrator import Orchestrator
from larkyn.history.store import SqliteHistoryStore
from larkyn.llm.claude import Claude
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.output.sink import SystemOutputSink
from larkyn.ui.context import SignalBus, UiContext
from larkyn.ui.pages.cloud import CloudPage
from larkyn.ui.pages.profiles import ProfilesPage


class FakeChatGPT(fakes.FakeService):
    def __init__(self):
        super().__init__(connected=False)
        self.new, self.forgotten, self.remembers_account = True, 0, False
        self.waits = False  # for somebody to finish in the browser

    @property
    def account(self):
        return "someone@example.com" if self.connected else ""

    def connect(self, secret="", cancel=None):
        while self.waits:
            if cancel.wait(0.01):
                raise RewriteCancelled
        super().connect()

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
def page(qt_app, wait_for):
    config = AppConfig(profile_default="auto", custom_profiles={"My notes": "Short."})
    desktop, history = fakes.FakeDesktop(), SqliteHistoryStore(history_db_path())
    chatgpt, grok = FakeChatGPT(), FakeGrok()
    claude = Claude(Accounts(), httpx2.MockTransport(_anthropic))
    llm = fakes.FakeLLM()
    orch = Orchestrator(config, fakes.FakeCapture(), fakes.FakeTranscriber(), llm,
                        SystemOutputSink(0, desktop), history, desktop, (chatgpt, claude, grok))
    page = CloudPage(UiContext(config, orch, history, SignalBus()))
    page.show()
    yield types.SimpleNamespace(page=page, config=config, chatgpt=chatgpt, claude=claude, grok=grok,
                                llm=llm, orch=orch, cards=page.cards, choices=page.choices,
                                ctx=page.choices._ctx)
    page.hide()


def _pick(box, text):
    box.setCurrentIndex([box.itemText(i) for i in range(box.count())].index(text))


def _offers(box):
    return [box.itemText(i) for i in range(box.count())]


def _idle(card):
    return card._cancel is None and card._connectBtn.isEnabled()


def test_it_always_says_that_a_cloud_ai_isnt_private(page, wait_for):
    warning = page.page.warning
    assert warning.isVisible() and warning.titleLabel.text() == "A cloud AI isn't private"
    said = " ".join(warning.contentLabel.text().split())
    assert "nothing you dictate leaves it" in said and "can store them" in said
    page.cards["chatgpt"]._connectBtn.click()
    wait_for(lambda: page.chatgpt.connected)
    assert warning.isVisible() and warning.closeButton.isHidden()


# --- connecting -------------------------------------------------------------------
def test_connecting_chatgpt_and_using_it_for_emails(page, wait_for):
    card, box = page.cards["chatgpt"], page.choices.boxes["email"]
    assert card._out.isVisibleTo(card) and not card._in.isVisibleTo(card)
    assert _offers(box) == ["This PC", "My exact words"]
    card._connectBtn.click()
    wait_for(lambda: card._in.isVisibleTo(card))
    assert card._using.text() == "Using ChatGPT plan: someone@example.com"
    assert "Choose below" in card._message.text()
    wait_for(lambda: _offers(card._model) == ["Small", "Large"])
    assert card._model.currentText() == "Small"  # the usual one

    box = page.choices.boxes["email"]
    assert _offers(box) == ["This PC", "ChatGPT", "My exact words"]
    _pick(box, "ChatGPT")
    assert AppConfig.load().style_ai == {"email": "chatgpt"}
    wait_for(lambda: page.chatgpt.held)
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


def test_a_sign_in_that_ran_out_says_so_but_keeps_the_choice(page, wait_for):
    page.config.style_ai = {"email": "chatgpt"}
    page.chatgpt.has_expired = True
    page.page.hide()
    page.page.show()
    assert page.cards["chatgpt"]._message.text() == "ChatGPT needs you to sign in again."
    box = page.choices.boxes["email"]
    assert box.currentText() == "ChatGPT (not connected)" and page.config.ai_for("email") == "chatgpt"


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


def test_leaving_a_service_brings_its_styles_home(page, wait_for):
    card = page.cards["chatgpt"]
    page.chatgpt.is_connected = True
    page.config.style_ai = {"email": "chatgpt", "chat": "chatgpt", "general": EXACT}
    page.config.cloud_models = {"chatgpt": "large"}
    page.page.hide()
    page.page.show()
    card._leaveBtn.click()
    wait_for(lambda: card._out.isVisibleTo(card))
    assert card._message.text() == \
        "Disconnected. Email and Chat Message will be cleaned up on this PC again."
    assert AppConfig.load().style_ai == {"general": EXACT} and not page.config.cloud_models
    assert _offers(page.choices.boxes["email"]) == ["This PC", "My exact words"]


# --- who cleans up what -------------------------------------------------------------
def test_patient_details_have_no_cloud_to_choose(page):
    page.chatgpt.is_connected = True
    page.choices.refresh()
    assert _offers(page.choices.boxes["clinical"]) == ["This PC", "My exact words"]
    assert "ChatGPT" in _offers(page.choices.boxes["My notes"])
    _pick(page.choices.all, "ChatGPT")
    chosen = {style: page.config.ai_for(style) for style in page.choices.boxes}
    assert chosen.pop("clinical") == THIS_PC and set(chosen.values()) == {"chatgpt"}
    assert page.choices.boxes["email"].currentText() == "ChatGPT"
    assert page.choices.all.currentIndex() == -1  # it can be used again
    _pick(page.choices.all, "This PC")
    assert page.config.style_ai == {}


def test_exact_words_for_everything_is_pointed_out(page):
    assert not page.choices._off.isVisibleTo(page.choices)
    page.ctx.set_style(EXACT)
    assert page.choices._off.isVisibleTo(page.choices)
    page.choices._off.findChild(QPushButton).click()
    assert page.ctx.style == "auto" and not page.choices._off.isVisibleTo(page.choices)
    assert page.orch.state == PipelineState.IDLE


def test_a_style_takes_its_ai_along_when_it_is_renamed(page):
    styles = ProfilesPage(page.ctx)
    page.config.style_ai = {"My notes": "chatgpt", "email": EXACT}
    styles._list.setCurrentRow(styles._keys.index("My notes"))
    styles._nameEdit.setText("Diary")
    styles._save()
    renamed = styles._keys[styles._list.currentRow()]
    assert page.config.style_ai == {renamed: "chatgpt", "email": EXACT} and renamed != "My notes"
    assert page.choices.boxes[renamed].currentText() == "ChatGPT (not connected)"
    styles._delete()
    assert AppConfig.load().style_ai == {"email": EXACT} and renamed not in page.choices.boxes


def test_new_styles_show_up(page):
    page.config.custom_profiles["Letters"] = "Formal."
    page.ctx.bus.profilesEdited.emit()
    assert "Letters" in page.choices.boxes
