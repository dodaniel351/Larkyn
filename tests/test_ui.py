"""The tag, the voice line, the panel, the tray icon and the pages, with fakes
behind them. Nothing here touches the real desktop, clipboard or microphone."""

import types

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QDesktopServices, QWheelEvent
from PySide6.QtWidgets import QStyle, QSystemTrayIcon, QWidget

import fakes
from larkyn import autostart
from larkyn.audio.capture import MicrophoneError
from larkyn.config import AppConfig, history_db_path
from larkyn.core.interfaces import PipelineState, Session
from larkyn.core.orchestrator import Orchestrator
from larkyn.history.store import SqliteHistoryStore
from larkyn.llm.errors import LLMError
from larkyn.output.sink import SystemOutputSink
from larkyn.ui import context, theme
from larkyn.ui.context import EXACT, SignalBus, UiContext, hotkey_name, when
from larkyn.ui.overlay import Overlay
from larkyn.ui.pages.history import HistoryPage
from larkyn.ui.panel import Panel

SAID, WROTE = "um hello the the world", "Hello world."


@pytest.fixture
def ui(qt_app, monkeypatch):
    monkeypatch.setattr(context, "microphones", lambda: ["Headset", "Webcam"])
    monkeypatch.setattr(theme, "animations_on", lambda: False)
    monkeypatch.setattr(autostart, "is_enabled", lambda: False)
    config = AppConfig(profile_default="general")
    capture, desktop = fakes.FakeCapture(), fakes.FakeDesktop()
    speech, llm = fakes.FakeTranscriber(SAID), fakes.FakeLLM(WROTE)
    history, cloud = SqliteHistoryStore(history_db_path()), fakes.FakeService()
    orch = Orchestrator(config, capture, speech, llm, SystemOutputSink(0, desktop), history, desktop,
                        services=(cloud,))
    ctx = UiContext(config, orch, history, SignalBus())
    return types.SimpleNamespace(ctx=ctx, config=config, orch=orch, desktop=desktop, llm=llm,
                                 capture=capture, speech=speech, history=history, bus=ctx.bus,
                                 cloud=cloud)


def _dictate(ui, seconds=2.0):
    ui.orch.on_hotkey_down()
    ui.orch._recording.started -= seconds
    ui.orch.on_hotkey_up()


def _buttons(tag) -> list:
    return [b.text() for b in tag._buttons if not b.isHidden()]


def _press(tag, label) -> None:
    tag._changed -= 1  # as if it had been there for a while
    next(b for b in tag._buttons if b.text() == label).click()


def _add(ui, *texts, model="gemma") -> None:
    for text in texts:
        ui.history.add(Session("2026-01-02T09:14:00", "email", f"um {text}", text, 1, model, "paste",
                               app="Notepad"))


# --- the tag beside the window ------------------------------------------------
def test_a_dictation_from_start_to_finish(ui, wait_for):
    overlay = Overlay(ui.ctx, ui.desktop)
    tag, line = overlay.tag, overlay.line
    ui.llm.gate.clear()
    ui.orch.on_hotkey_down()
    assert tag.isVisible() and line.isVisible() and line._mode == "listening"
    assert (tag._text.text(), _buttons(tag)) == ("General style", ["Esc to cancel"])
    assert tag._clock.text() == "0:00"
    ui.orch._recording.started -= 65
    overlay._refresh()
    assert tag._clock.text() == "1:05"

    ui.orch.on_hotkey_up()
    wait_for(lambda: ui.orch.state == PipelineState.REWRITING)
    assert tag._text.text() == "Cleaning up" and line._mode == "working"
    assert _buttons(tag) == []  # no rush in the first second
    overlay._offer_exact_words()
    assert _buttons(tag) == ["Use my exact words"]

    ui.llm.gate.set()
    wait_for(lambda: tag._text.text() == "Pasted")
    assert ui.desktop.text == WROTE and line._mode == "done"
    assert _buttons(tag) == ["Use my exact words", "Undo"]
    _press(tag, "Use my exact words")
    wait_for(lambda: _buttons(tag) == ["Use the clean version", "Undo"])
    assert ui.desktop.text == SAID
    _press(tag, "Use the clean version")
    wait_for(lambda: _buttons(tag) == ["Use my exact words", "Undo"])
    assert ui.desktop.text == WROTE
    _press(tag, "Undo")
    wait_for(lambda: tag._text.text() == "Taken back")
    assert ui.desktop.text == ""


def test_exact_words_can_be_cleaned_up_afterwards(ui, wait_for):
    ui.config.output.raw_mode = True
    overlay = Overlay(ui.ctx, ui.desktop)
    ui.orch.on_hotkey_down()
    assert overlay.tag._text.text() == "My exact words"
    ui.orch._recording.started -= 2
    ui.orch.on_hotkey_up()
    wait_for(lambda: _buttons(overlay.tag) == ["Clean it up", "Undo"])
    assert ui.desktop.text == SAID and ui.llm.asked == 0
    _press(overlay.tag, "Clean it up")
    wait_for(lambda: ui.desktop.text == WROTE)
    assert ui.history.recent()[0].rewritten == WROTE


def test_ollama_off_offers_to_start_it(ui, wait_for):
    ui.config.llm.start_ollama = False
    ui.llm.error = LLMError("no answer", kind="offline", short="Ollama isn't running")
    overlay = Overlay(ui.ctx, ui.desktop)
    _dictate(ui)
    wait_for(lambda: overlay.line._mode == "problem")
    assert overlay.tag._text.text() == "Cleanup is off. Pasted your exact words."
    assert ui.desktop.text == SAID
    _press(overlay.tag, "Start Ollama and retry")
    wait_for(lambda: ui.desktop.text == WROTE)
    assert ui.llm.started == 1


def test_a_click_meant_for_the_app_below_does_nothing(ui, wait_for):
    overlay = Overlay(ui.ctx, ui.desktop)
    _dictate(ui)
    wait_for(lambda: _buttons(overlay.tag) == ["Use my exact words", "Undo"])
    overlay.tag._buttons[1].click()  # the button has only just appeared
    ui.orch._tasks.join()
    assert ui.desktop.text == WROTE


def test_typing_ends_the_offer_to_undo(ui, wait_for):
    overlay = Overlay(ui.ctx, ui.desktop)
    _dictate(ui)
    wait_for(lambda: overlay.tag._text.text() == "Pasted")
    ui.orch.on_typed()
    overlay.on_typed()
    assert not overlay.tag.isVisible()


def test_a_dead_microphone_is_not_silent(ui, qt_app):
    overlay = Overlay(ui.ctx, ui.desktop)
    ui.capture.error = MicrophoneError("No microphone found. Plug one in and try again.")
    ui.orch.on_hotkey_down()
    assert overlay.tag.isVisible() and overlay.line._mode == "problem"
    assert overlay.tag._text.text() == "No microphone found. Plug one in and try again."


def test_an_accidental_tap_leaves_nothing_on_the_screen(ui, qt_app):
    overlay = Overlay(ui.ctx, ui.desktop)
    ui.orch.on_hotkey_down()
    ui.orch.on_hotkey_interrupted()  # Ctrl+Alt+V, for example
    qt_app.processEvents()
    assert not overlay.tag.isVisible() and not overlay.line.isVisible()


def test_the_line_stays_with_the_app_it_belongs_to(ui, qt_app):
    screen = qt_app.primaryScreen().geometry()
    ui.desktop.frame = (100, 50, 700, 400)
    overlay = Overlay(ui.ctx, ui.desktop)
    ui.orch.on_hotkey_down()
    assert overlay.line.geometry() == QRect(100, 360, 600, 80)  # centred on the bottom edge
    ui.desktop.front = fakes.OUTLOOK
    overlay._refresh()
    assert not overlay.line.isVisible() and overlay.tag.isVisible()
    assert screen.contains(overlay.tag.geometry())
    ui.orch.cancel()


def test_window_positions_on_scaled_screens(monkeypatch):
    """Windows counts pixels; Qt counts in each screen's own units."""
    def screen(x, y, width, height, scale):
        return types.SimpleNamespace(geometry=lambda: QRect(x, y, width, height),
                                     devicePixelRatio=lambda: scale)

    # 3840 x 2160 at 200%, and to its right 1920 x 1080 at 125%.
    big, small = screen(0, 0, 1920, 1080, 2.0), screen(3840, 100, 1536, 864, 1.25)
    monkeypatch.setattr(theme, "QGuiApplication", types.SimpleNamespace(
        screens=lambda: [big, small], primaryScreen=lambda: big))
    desktop = fakes.FakeDesktop()
    for frame, where, expected in (
            ((200, 100, 1200, 900), big, QRect(100, 50, 500, 400)),
            ((3900, 300, 4900, 900), small, QRect(3888, 260, 800, 480)),
            (None, big, None)):  # unknown: the main screen
        desktop.frame = frame
        assert theme.locate(fakes.NOTEPAD, desktop) == (where, expected)


@pytest.mark.parametrize("window", [None, QRect(0, 0, 1920, 1032), QRect(0, 0, 1920, 1080),
                                    QRect(1500, 700, 800, 600), QRect(-300, -20, 500, 300)])
def test_the_tag_and_line_always_fit_on_the_screen(qt_app, window):
    from larkyn.ui.overlay import Tag, VoiceLine

    screen, work = QRect(0, 0, 1920, 1080), QRect(0, 0, 1920, 1032)
    line, tag = VoiceLine(lambda: 0), Tag()
    line.place(screen, work, window)
    tag.place(work, window)
    for buttons in ((), [("Use my exact words", None), ("Undo", None)]):
        tag.say("Cleanup is off. Pasted your exact words.", buttons)
        assert work.contains(tag.geometry())
        assert screen.contains(line.geometry())
        assert not tag.geometry().intersects(line.geometry())
    tag.hide()


# --- the panel ------------------------------------------------------------------
def test_the_panel_shows_and_reuses_dictations(ui, wait_for):
    _add(ui, "First note.", "Second note.")
    panel = Panel(ui.ctx, ui.desktop)
    panel.open()
    assert panel._text.toPlainText() == "Second note."
    assert panel._meta.text() == "Notepad, email style, Jan 2"
    panel._rows[1].click()
    assert panel._text.toPlainText() == "First note."
    panel._swap.click()
    assert panel._text.toPlainText() == "um First note." and panel._swap.text() == "Clean version"
    panel._copy.click()
    assert ui.desktop.clipboard == "um First note."
    panel._paste.click()
    wait_for(lambda: ui.desktop.text == "um First note.")
    assert not panel.isVisible()


def test_the_tag_says_which_cloud_service_is_used(ui, wait_for):
    overlay = Overlay(ui.ctx, ui.desktop)
    tag = overlay.tag
    ui.config.style_ai = {"general": "chatgpt"}
    ui.cloud.gate.clear()
    ui.orch.on_hotkey_down()
    assert tag._text.text() == "General style, ChatGPT"
    ui.orch._recording.started -= 2
    ui.orch.on_hotkey_up()
    wait_for(lambda: ui.cloud.asked)
    wait_for(lambda: tag._text.text() == "Cleaning up with ChatGPT")
    overlay._offer_exact_words()
    assert tag._text.text() == "Cleaning up with ChatGPT" and "Use my exact words" in _buttons(tag)
    ui.cloud.gate.set()
    wait_for(lambda: tag._text.text() == "Pasted")
    session, = ui.history.recent(1)
    assert "general style with ChatGPT" in ui.ctx.describe(session)


@pytest.mark.parametrize("kind", ["error", "slow"])
def test_no_internet_still_leaves_this_pc(ui, wait_for, kind):
    overlay = Overlay(ui.ctx, ui.desktop)
    ui.config.style_ai = {"general": "chatgpt"}
    ui.cloud.error = LLMError("x", kind=kind, short="Can't reach ChatGPT")
    _dictate(ui)
    wait_for(lambda: "Can't reach" in overlay.tag._text.text())
    assert _buttons(overlay.tag) == ["Try again", "Use this PC's AI"]
    _press(overlay.tag, "Use this PC's AI")
    wait_for(lambda: ui.desktop.text == WROTE)
    assert ui.cloud.asked == 1


@pytest.mark.parametrize("kind, first", [("limit", "Manage usage"), ("signin", "Open Cloud AI"),
                                         ("model", "Open Cloud AI")])
def test_cloud_trouble_comes_with_a_way_out(ui, wait_for, monkeypatch, kind, first):
    overlay, opened = Overlay(ui.ctx, ui.desktop), []
    tag = overlay.tag
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    overlay.cloudWanted.connect(lambda: opened.append("Cloud AI"))
    ui.config.style_ai = {"general": "chatgpt"}
    ui.cloud.error = LLMError("x", kind=kind, short="ChatGPT said no", link="https://example.com/u")
    _dictate(ui)
    wait_for(lambda: "said no" in tag._text.text())
    assert tag._text.text() == "ChatGPT said no. Pasted your exact words."
    assert _buttons(tag) == [first, "Use this PC's AI"]
    _press(tag, first)
    assert opened == ["https://example.com/u" if kind == "limit" else "Cloud AI"]

    _dictate(ui)
    wait_for(lambda: "said no" in tag._text.text() and tag.isVisible())
    ui.llm.error = LLMError("broken", short="Cleanup failed")
    _press(tag, "Use this PC's AI")
    wait_for(lambda: tag._text.text() == "Cleanup failed. Your exact words are still there.")
    # Whoever chose this PC's AI doesn't get the cloud again with the next button.
    ui.config.llm.start_ollama = False
    ui.llm.error = LLMError("off", kind="offline", short="Ollama isn't running")
    _press(tag, "Try again")
    wait_for(lambda: "off" in tag._text.text())
    _press(tag, "Start Ollama and retry")
    wait_for(lambda: ui.desktop.text.endswith(WROTE))
    assert ui.cloud.asked == 2  # once for each dictation


def test_the_panel_cleans_up_an_old_dictation(ui, wait_for, monkeypatch):
    _add(ui, "hello", model="")
    panel = Panel(ui.ctx, ui.desktop)
    overlay, popped_up = Overlay(ui.ctx, ui.desktop), []
    monkeypatch.setattr(overlay.tag, "say", lambda *args, **_: popped_up.append(args))
    panel.open()
    assert panel._swap.text() == "Clean it up"
    panel._swap.click()
    wait_for(lambda: panel._text.toPlainText() == WROTE)
    assert panel._swap.text() == "Exact words" and ui.desktop.text == ""
    assert popped_up == []  # the panel shows it, so nothing appears elsewhere
    panel.hide()


def test_a_failed_cleanup_gives_the_button_back(ui, wait_for):
    _add(ui, "hello", model="")
    ui.llm.error = LLMError("broken")
    panel = Panel(ui.ctx, ui.desktop)
    panel.open()
    panel._swap.click()
    wait_for(lambda: panel._swap.isEnabled() and ui.llm.asked == 1)
    assert panel._swap.text() == "Clean it up" and panel._text.toPlainText() == "hello"
    panel.hide()


def test_stopping_a_cleanup_gives_the_button_back(ui, wait_for):
    _add(ui, "hello", model="")
    panel, page = Panel(ui.ctx, ui.desktop), HistoryPage(ui.ctx)
    panel.open()
    ui.llm.gate.clear()
    panel._swap.click()
    wait_for(lambda: ui.llm.asked)
    for button in (panel._swap, page._cleanBtn):
        assert button.text() == "Cleaning up" and not button.isEnabled()
    ui.orch.cancel()
    wait_for(lambda: ui.orch.state == PipelineState.IDLE)
    for button in (panel._swap, page._cleanBtn):
        assert button.text() == "Clean it up" and button.isEnabled()
    panel.hide()


def test_a_finished_cleanup_does_not_turn_the_page(ui, wait_for):
    _add(ui, "the older one", "the newer one", model="")
    panel = Panel(ui.ctx, ui.desktop)
    panel.open()
    ui.llm.gate.clear()
    panel._swap.click()  # the newer one
    panel._pick(1)       # meanwhile, read the other
    assert panel._swap.text() == "Clean it up"
    ui.llm.gate.set()
    wait_for(lambda: panel._rows[0].text() == WROTE)
    assert panel._text.toPlainText() == "the older one" and panel._rows[1].isChecked()
    panel.hide()


def test_the_panel_makes_way_for_the_big_window(ui, wait_for):
    panel, big = Panel(ui.ctx, ui.desktop), QWidget()
    panel.open()
    wait_for(panel.isActiveWindow)
    assert panel.hasFocus()  # none of the buttons, so a stray space presses nothing
    big.show()
    big.activateWindow()
    wait_for(lambda: not panel.isVisible())
    big.close()


def test_a_long_dictation_stays_inside_the_card(ui, qt_app):
    _add(ui, "Short.")
    panel = Panel(ui.ctx, ui.desktop)

    def check():
        qt_app.processEvents()
        text, buttons = panel._text.geometry(), panel._copy.geometry()
        assert text.bottom() < panel._meta.geometry().top() < buttons.top()
        assert panel._card.rect().contains(buttons)
        return panel.height()

    panel.open()
    short = check()
    panel.hide()
    _add(ui, "word " * 400)  # dictated while the panel is closed
    panel.open()
    assert check() > short
    panel._pick(1)
    check()
    panel.hide()


def test_choices_in_the_panel(ui):
    panel = Panel(ui.ctx, ui.desktop)
    # Were its style destroyed first, Qt would crash when Larkyn quits.
    assert panel._style.findChildren(QStyle)
    panel.open()
    names = [panel._style.itemText(i) for i in range(panel._style.count())]
    assert names[0] == "Match the app" and names[-1] == "My exact words"
    panel._style.activated.emit(len(names) - 1)
    assert ui.config.output.raw_mode and ui.config.profile_default == "general"
    panel._style.activated.emit(0)
    assert not ui.config.output.raw_mode and ui.orch.profile_key == "auto"
    chosen = []
    ui.bus.microphoneChanged.connect(chosen.append)
    panel._mic.activated.emit(2)
    assert chosen == ["Webcam"] == [AppConfig.load().stt.microphone]
    panel._pause.click()
    assert ui.orch.paused and panel._status.text() == "Paused" and panel._pause.text() == "Resume"
    panel.hide()


def test_an_unplugged_microphone_stays_chosen(ui):
    ui.config.stt.microphone = "Studio mic"
    assert ui.ctx.microphones()[-1] == ("Studio mic", "Studio mic (not connected)")


# --- the tray icon ----------------------------------------------------------------
@pytest.fixture
def tray(ui, monkeypatch):
    from larkyn.ui.tray import TrayController

    monkeypatch.setattr(QSystemTrayIcon, "show", lambda _self: None)
    ui.panel = Panel(ui.ctx, ui.desktop)
    ui.quits = []
    yield TrayController(ui.ctx, ui.panel, lambda: None, lambda: ui.quits.append(1))
    ui.panel.hide()


def test_a_double_click_opens_the_panel_and_records_nothing(ui, tray):
    tray._on_activated(QSystemTrayIcon.Trigger)
    assert ui.panel.isVisible()
    ui.panel.hide()  # Windows takes the focus away with the second click
    tray._on_activated(QSystemTrayIcon.DoubleClick)
    assert ui.panel.isVisible() and ui.capture.started == 0


def test_a_click_closes_an_open_panel(ui, tray):
    tray._on_activated(QSystemTrayIcon.Trigger)
    ui.panel.hide()  # by losing the focus to that very click
    tray._on_activated(QSystemTrayIcon.Trigger)
    assert not ui.panel.isVisible()


def test_the_tray_menu_dictates_into_the_app(ui, tray, wait_for):
    tray._talk.trigger()
    assert ui.capture.started == 1 and tray._talk.text() == "Stop and use the words"
    ui.orch._recording.started -= 2
    tray._talk.trigger()
    wait_for(lambda: ui.desktop.text == WROTE)
    tray._pause.trigger()
    assert ui.orch.paused and not tray._talk.isEnabled()


# --- pages --------------------------------------------------------------------------
@pytest.fixture
def settings(ui, monkeypatch):
    from larkyn.ui.pages.settings import SettingsPage

    ui.config.save()
    ui.told = []
    for name in ("llmChanged", "sttChanged", "hotkeyChanged", "outputChanged", "themeChanged",
                 "microphoneChanged"):
        getattr(ui.bus, name).connect(lambda *_a, name=name: ui.told.append(name))

    def make():
        page = SettingsPage(ui.ctx)
        page.resize(900, 700)
        return page

    return make


def test_saving_settings_keeps_values_the_page_does_not_know(ui, settings):
    ui.config.stt.model, ui.config.theme = "distil-small.en", "sepia"
    ui.config.llm.timeout_s, ui.config.llm.temperature = 900, 0.123
    before = ui.config.model_dump()
    page = settings()
    page._temperature.setValue(0.12)  # what a box with two decimals shows
    page._save()
    after = ui.config.model_dump()
    assert before["llm"].pop("temperature") == 0.123 and after["llm"].pop("temperature") == 0.12
    assert after == before


def test_only_what_changed_is_applied(ui, settings):
    page = settings()
    page._save()
    assert ui.told == []
    page._hotkeyMode.setCurrentIndex(1)
    page._pasteDelay.setValue(200)
    page._mic.setCurrentIndex(1)
    page._save()
    assert ui.told == ["hotkeyChanged", "outputChanged", "microphoneChanged"]
    saved = AppConfig.load()
    assert (saved.hotkey.mode, saved.output.paste_delay_ms, saved.stt.microphone) == \
        ("toggle", 200, "Headset")


def test_settings_that_cannot_work_are_not_saved(ui, settings):
    page = settings()
    page._model.setText("  ")
    page._pasteDelay.setValue(999)
    page._save()
    assert ui.told == [] and ui.config.output.paste_delay_ms != 999


@pytest.mark.parametrize("error, message", [
    (None, "It works. A short cleanup took 0.0 seconds."),
    (LLMError("The AI model 'x' isn't installed in Ollama."),
     "The AI model 'x' isn't installed in Ollama."),
    (ValueError("bad address"), "That didn't work: bad address")])
def test_the_ai_test_shows_its_result(ui, settings, monkeypatch, wait_for, error, message):
    from larkyn.ui.pages import settings as module

    asked = []
    ui.llm.error = error
    monkeypatch.setattr(module, "build_llm", lambda llm: asked.append(llm.model) or ui.llm)
    page = settings()
    page._model.setText("unsaved-model")
    page._testBtn.click()
    assert not page._testBtn.isEnabled()
    wait_for(page._testBtn.isEnabled)
    assert page._testResult.text() == message
    assert asked == ["unsaved-model"] and ui.config.llm.model != "unsaved-model"


def test_scrolling_the_page_changes_no_number(ui, settings, qt_app):
    page = settings()
    page.show()
    for box in (page._timeout, page._temperature):
        before = box.value()
        qt_app.sendEvent(box, QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, 120), Qt.NoButton, Qt.NoModifier,
            Qt.NoScrollPhase, False))
        assert box.value() == before
    page.hide()


@pytest.fixture
def dictations(ui, monkeypatch):
    from larkyn import win
    monkeypatch.setattr(win, "set_clipboard", ui.desktop.set_clipboard)
    _add(ui, "one", "two", "three", "four")
    return HistoryPage(ui.ctx)


def test_reading_an_entry_is_not_interrupted_by_a_new_one(ui, dictations, wait_for):
    dictations.show()
    dictations._list.setCurrentRow(3)
    assert dictations._text.toPlainText() == "one"
    _dictate(ui)
    wait_for(lambda: len(dictations._sessions) == 5)
    assert dictations._text.toPlainText() == "one" and dictations._list.currentRow() == 4
    dictations._copy()
    assert ui.desktop.clipboard == "one"
    dictations.hide()


def test_deleting_goes_on_with_the_neighbour(ui, dictations):
    dictations._list.setCurrentRow(1)
    for left in ("two", "one", "four", ""):
        dictations._remove_current()
        assert dictations._current is None or dictations._current.rewritten == left
        assert (dictations._text.toPlainText() or "") == left
    assert ui.history.count() == 0 and not dictations._deleteBtn.isEnabled()


def test_searching(ui, dictations):
    dictations._search.setText("thr")
    assert dictations._text.toPlainText() == "three"
    dictations._search.setText("nothing like it")
    assert dictations._meta.text() == "Nothing found." and dictations._current is None
    dictations._search.setText("")
    assert len(dictations._sessions) == 4


@pytest.fixture
def styles(ui):
    from larkyn.ui.pages.profiles import ProfilesPage

    ui.config.custom_profiles = {"patients": "Use simple words.", "board": "Be brief."}
    return ProfilesPage(ui.ctx)


def test_a_style_cannot_take_a_name_that_means_something_else(ui, styles):
    row = styles._keys.index("patients")
    for name in ("Email", "Auto", "Exact", "Board"):
        styles._list.setCurrentRow(row)
        styles._nameEdit.setText(name)
        styles._save()
    assert ui.config.custom_profiles == {"patients": "Use simple words.", "board": "Be brief."}


def test_renaming_the_style_in_use(ui, styles):
    ui.ctx.set_style("patients")
    styles._list.setCurrentRow(styles._keys.index("patients"))
    styles._nameEdit.setText("Für Patienten")
    styles._save()
    assert list(ui.config.custom_profiles) == ["für_patienten", "board"]
    assert ui.orch.profile_key == ui.config.profile_default == "für_patienten"
    assert styles._inUse.currentText() == "Für Patienten"


def test_deleting_a_style_does_not_turn_the_ai_on(ui, styles):
    ui.ctx.set_style("patients")
    ui.ctx.set_style(EXACT)
    styles._list.setCurrentRow(styles._keys.index("patients"))
    styles._delete()
    assert ui.config.output.raw_mode and ui.config.profile_default == "general"
    assert styles._inUse.currentText() == "My exact words"


# --- wording ------------------------------------------------------------------------
def test_names_and_times():
    import datetime

    assert hotkey_name("<ctrl>+<alt>+<space>") == "Ctrl+Alt+Space"
    assert hotkey_name("<ctrl>+<cmd>") == "Ctrl+Win"
    now = datetime.datetime.now()
    yesterday = now - datetime.timedelta(days=1)
    assert when(yesterday.isoformat()) == "Yesterday"
    assert when(now.isoformat()) in when(yesterday.replace(year=now.year).isoformat(), clock=True)
    assert when("2019-03-04T10:00:00", clock=True).startswith("Mar 4, 2019, ")
    assert when("not a date") == ""
