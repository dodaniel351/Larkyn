"""Settings page, with live apply.

Changes are written to config.json and broadcast on the signal bus so the
running pipeline (LLM provider, Whisper engine, hotkey listener, theme) is
rebuilt immediately — no restart needed.
"""

from __future__ import annotations

import logging
import os
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    ComboBox,
    DoubleSpinBox,
    FluentIcon,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    SwitchButton,
    TitleLabel,
)

from larkyn import autostart
from larkyn.config import LLMConfig, app_data_dir
from larkyn.core.interfaces import ModelParams
from larkyn.hotkey import parse_hotkey
from larkyn.llm.factory import build_llm
from larkyn.logging_setup import logs_with_dictations, remove_dictations_from_logs
from larkyn.ui.context import UiContext, hotkey_name
from larkyn.ui.pages.common import Card, caption, drop_down, fill, say, scrolling, try_out

log = logging.getLogger("larkyn.ui")

_PROVIDERS = [("ollama", "Ollama (recommended)"), ("openai", "OpenAI-compatible server")]
_KEEP = [("always", "While Larkyn runs (fastest)"), ("30m", "For 30 minutes after use"),
         ("5m", "For 5 minutes after use")]
_WHISPER_MODELS = [
    ("large-v3-turbo", "large-v3-turbo (recommended)"), ("large-v3", "large-v3 (slower)"),
    ("distil-large-v3", "distil-large-v3 (English only)"), ("medium", "medium"),
    ("small", "small (fast without a graphics card)"), ("base", "base"), ("tiny", "tiny"),
]
_DEVICES = [("auto", "The graphics card if possible"), ("cuda", "The graphics card (NVIDIA)"),
            ("cpu", "The processor")]
_HOTKEY_MODES = [("hold", "Hold to talk, let go to paste"),
                 ("toggle", "Press to start, press again to stop")]
_OUTPUTS = [("paste", "Paste it where I'm typing"), ("clipboard", "Only copy it"),
            ("draft", "Only save it in Dictations")]
_THEMES = [("auto", "Same as Windows"), ("light", "Light"), ("dark", "Dark")]

_QT_MOD_MAP = [
    (Qt.ControlModifier, "<ctrl>"),
    (Qt.AltModifier, "<alt>"),
    (Qt.ShiftModifier, "<shift>"),
    (Qt.MetaModifier, "<cmd>"),
]
_QT_KEY_NAMES = {
    Qt.Key_Space: "<space>", Qt.Key_Return: "<enter>", Qt.Key_Enter: "<enter>",
    Qt.Key_Tab: "<tab>", Qt.Key_Escape: "<esc>",
}


_QT_MOD_KEYS = {
    Qt.Key_Control: "<ctrl>",
    Qt.Key_Alt: "<alt>",
    Qt.Key_Shift: "<shift>",
    Qt.Key_Meta: "<cmd>",  # Windows key
}


class HotkeyEdit(LineEdit):
    """Click, then press the desired combination — it is captured directly.
    Larkyn ignores its hotkey while this has the keyboard.

    Supports modifier-only combos (e.g. Ctrl+Win): hold the modifiers and
    release — the combo is committed on release. Pressing a regular key while
    modifiers are held commits modifiers+key immediately.
    """

    def __init__(self, spec: str, parent=None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self._value = spec
        self._held: list[str] = []   # modifiers currently held, in press order
        self._committed = True       # current hold already produced a combo?
        self.takes_hotkeys = True
        self._show_value()

    @property
    def value(self) -> str:
        return self._value

    def _show_value(self) -> None:
        self.setText(hotkey_name(self._value))

    # --- capture -------------------------------------------------------------
    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.isAutoRepeat():
            return
        key = event.key()
        if key in _QT_MOD_KEYS:
            name = _QT_MOD_KEYS[key]
            if name not in self._held:
                self._held.append(name)
            self._committed = False
            self.setText(hotkey_name("+".join(self._held)) + "+…")  # live preview
            return
        if key == Qt.Key_unknown:
            return
        # A regular key commits modifiers+key.
        parts = [name for mod, name in _QT_MOD_MAP if event.modifiers() & mod]
        if key in _QT_KEY_NAMES:
            parts.append(_QT_KEY_NAMES[key])
        elif Qt.Key_F1 <= key <= Qt.Key_F24:
            parts.append(f"<f{key - Qt.Key_F1 + 1}>")
        else:
            text = QKeySequence(key).toString().lower()
            if not text or len(text) > 1:
                return
            parts.append(text)
        # Require a modifier unless it's a function key.
        if len(parts) >= 2 or parts[-1].startswith("<f"):
            self._commit("+".join(parts))

    def keyReleaseEvent(self, event) -> None:  # noqa: N802
        if event.isAutoRepeat():
            return
        key = event.key()
        if key in _QT_MOD_KEYS:
            # Releasing a modifier with ≥2 held and nothing committed yet
            # -> commit the modifier-only combo (e.g. <ctrl>+<cmd>).
            if not self._committed and len(self._held) >= 2:
                self._commit("+".join(self._held))
            name = _QT_MOD_KEYS[key]
            if name in self._held:
                self._held.remove(name)
            if not self._held and not self._committed:
                self._show_value()  # abandoned single-modifier press
                self._committed = True

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self._held = []
        if not self._committed:
            self._show_value()
            self._committed = True

    def _commit(self, spec: str) -> None:
        self._value = spec
        self._committed = True
        self._show_value()


class _Number(SpinBox):
    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()  # scrolling the page must not change a setting


class _Decimal(DoubleSpinBox):
    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()


def _number(kind, low, high, value, step=1, suffix=""):
    box = kind()
    box.setRange(min(low, value), max(high, value))  # keep a value set in the file
    box.setSingleStep(step)
    box.setSuffix(suffix)
    box.setValue(value)
    return box


def _switch(on: bool) -> SwitchButton:
    switch = SwitchButton()
    switch.setChecked(on)
    return switch


def _line(text: str) -> LineEdit:
    line = LineEdit()
    line.setText(text)
    return line


class SettingsPage(QWidget):
    _tested = Signal(str)

    def __init__(self, ctx: UiContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self._ctx = ctx
        cfg = ctx.config

        page = QVBoxLayout(self)
        page.setContentsMargins(0, 28, 0, 0)
        page.setSpacing(12)
        header = QHBoxLayout()
        header.setContentsMargins(36, 0, 36, 0)
        header.addWidget(TitleLabel("Settings"))
        header.addStretch(1)
        save = PrimaryPushButton(FluentIcon.SAVE, "Save and apply")
        save.clicked.connect(self._save)
        header.addWidget(save)
        page.addLayout(header)

        cards = scrolling(page)

        # --- AI cleanup ----------------------------------------------------
        card = Card(
            "AI cleanup on this PC",
            "The model that turns your words into clean text. It isn't used while the writing "
            "style is “My exact words”. ChatGPT, Claude, Gemini or Grok can do it instead, but "
            "that isn't private: see Cloud AI.")
        self._provider = card.add("Runs on", drop_down(_PROVIDERS, cfg.llm.provider))
        self._endpoint = card.add("Address", _line(cfg.llm.endpoint))
        self._model = card.add("Model", _line(cfg.llm.model))
        self._keep = card.add("Keep the model in memory", drop_down(_KEEP, cfg.llm.keep_loaded))
        self._startOllama = card.add("Start Ollama when it's needed", _switch(cfg.llm.start_ollama))
        self._timeout = card.add("Longest wait before your exact words are used",
                                 _number(_Number, 2, 300, cfg.llm.timeout_s, suffix=" seconds"))
        self._testBtn = card.add("", PushButton(FluentIcon.SYNC, "Test it"))
        self._testBtn.clicked.connect(self._test)
        self._testResult = card.add("", caption())
        self._testResult.hide()
        cards.addWidget(card)

        # --- Speech recognition ---------------------------------------------
        card = Card("Speech recognition")
        self._mic = card.add("Microphone", ComboBox())
        fill(self._mic, ctx.microphones(), cfg.stt.microphone)
        self._whisper = card.add("Model", drop_down(_WHISPER_MODELS, cfg.stt.model))
        self._device = card.add("Runs on", drop_down(_DEVICES, cfg.stt.device))
        self._deviceNow = card.add("", caption())
        cards.addWidget(card)

        # --- Hotkey -----------------------------------------------------------
        card = Card(
            "Hotkey",
            "Works in every app. Click the box, then press the keys you want. Two keys like "
            "Ctrl and Windows are enough. Esc cancels a dictation.")
        self._hotkey = card.add("Keys", HotkeyEdit(cfg.hotkey.toggle))
        self._hotkeyMode = card.add("How it works", drop_down(_HOTKEY_MODES, cfg.hotkey.mode))
        cards.addWidget(card)

        # --- Output -----------------------------------------------------------
        card = Card("When a dictation is ready")
        self._output = card.add("Do this", drop_down(_OUTPUTS, cfg.output.mode))
        self._pasteDelay = card.add(
            "Wait before pasting (raise it if an app pastes older text)",
            _number(_Number, 0, 2000, cfg.output.paste_delay_ms, step=10, suffix=" ms"))
        cards.addWidget(card)

        # --- Startup and look -------------------------------------------------
        card = Card("Startup and appearance")
        self._autostart = card.add("Start Larkyn when I sign in to Windows",
                                   _switch(autostart.is_enabled()))
        self._theme = card.add("Colors of this window", drop_down(_THEMES, cfg.theme))
        cards.addWidget(card)

        # --- Fine tuning --------------------------------------------------------
        card = Card("Fine tuning the AI", "The defaults suit dictation. Change them only if "
                     "you use a different model.")
        self._temperature = card.add("Temperature",
                                     _number(_Decimal, 0.0, 2.0, cfg.llm.temperature, step=0.1))
        self._topP = card.add("Top-P", _number(_Decimal, 0.0, 1.0, cfg.llm.top_p, step=0.05))
        self._maxTokens = card.add("Longest answer",
                                   _number(_Number, 64, 32768, cfg.llm.max_tokens, suffix=" tokens"))
        self._think = card.add("Let the model think first (much slower)", _switch(cfg.llm.think))
        cards.addWidget(card)

        # --- Data ---------------------------------------------------------------
        card = Card("Your data", "Dictations and settings are kept in one folder on this PC.")
        folder = card.add("", PushButton(FluentIcon.FOLDER, "Open the folder"))
        folder.clicked.connect(lambda: os.startfile(str(app_data_dir())))
        self._logNote = card.add("", caption(
            "Earlier versions also wrote every dictation into log files, where deleting it "
            "had no effect. If a dictation once got lost, those files may hold the only copy, "
            "so look there first."))
        self._logBtn = card.add("", PushButton(FluentIcon.DELETE, "Remove dictated text from old logs"))
        self._logBtn.clicked.connect(self._clean_logs)
        cards.addWidget(card)
        cards.addStretch(1)

        # What each control sets: (section of the config, name, how to read it).
        self._fields = [
            ("llm", "provider", self._provider.currentData),
            ("llm", "endpoint", lambda: self._endpoint.text().strip()),
            ("llm", "model", lambda: self._model.text().strip()),
            ("llm", "keep_loaded", self._keep.currentData),
            ("llm", "start_ollama", self._startOllama.isChecked),
            ("llm", "timeout_s", self._timeout.value),
            ("llm", "temperature", lambda: round(self._temperature.value(), 2)),
            ("llm", "top_p", lambda: round(self._topP.value(), 2)),
            ("llm", "max_tokens", self._maxTokens.value),
            ("llm", "think", self._think.isChecked),
            ("stt", "model", self._whisper.currentData),
            ("stt", "device", self._device.currentData),
            ("hotkey", "toggle", lambda: self._hotkey.value),
            ("hotkey", "mode", self._hotkeyMode.currentData),
            ("output", "mode", self._output.currentData),
            ("output", "paste_delay_ms", self._pasteDelay.value),
        ]
        self._tested.connect(self._show_test)
        ctx.bus.microphoneChanged.connect(
            lambda name: fill(self._mic, ctx.microphones(), name))
        self._provider.currentIndexChanged.connect(lambda _i: self._show_what_applies())
        self._show_what_applies()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        fill(self._mic, self._ctx.microphones(), self._mic.currentData())
        self._deviceNow.setText({
            "cuda": "It runs on the graphics card now.",
            "cpu": "It runs on the processor now. If that feels slow, choose the small model.",
        }.get(self._ctx.orchestrator.speech_device, "It isn't loaded yet."))
        for widget in (self._logNote, self._logBtn):
            widget.setVisible(bool(logs_with_dictations()))

    def _show_what_applies(self) -> None:
        ollama = self._provider.currentData() == "ollama"
        for control in (self._keep, self._startOllama, self._think):
            control.setEnabled(ollama)

    # --- trying the AI out --------------------------------------------------
    def _test(self) -> None:
        """Do a small cleanup with what the page shows now, saved or not."""
        chosen = {name: read() for section, name, read in self._fields if section == "llm"}
        self._testBtn.setEnabled(False)
        self._testResult.setText("Testing. If the model has to be loaded, this takes a few seconds.")
        self._testResult.show()
        threading.Thread(target=self._try_out, daemon=True,
                         args=(self._ctx.config.llm.model_copy(update=chosen),)).start()

    def _try_out(self, llm: LLMConfig) -> None:
        params = ModelParams(llm.model, llm.temperature, llm.top_p, llm.max_tokens)
        self._tested.emit(try_out(build_llm(llm), params, self._ctx.config.vocabulary))

    def _show_test(self, message: str) -> None:
        self._testResult.setText(message)
        self._testBtn.setEnabled(True)

    # --- saving -------------------------------------------------------------
    def _save(self) -> None:
        cfg, bus = self._ctx.config, self._ctx.bus
        values = [(section, name, read()) for section, name, read in self._fields]
        if not parse_hotkey(self._hotkey.value):
            say(self, "Those keys can't be used as a hotkey", problem=True)
            return
        if any(section == "llm" and value == "" for section, _name, value in values):
            say(self, "The AI needs an address and a model", problem=True)
            return

        changed = set()
        for section, name, value in values:
            part = getattr(cfg, section)
            if getattr(part, name) != value:
                setattr(part, name, value)
                changed.add(section)
        if cfg.theme != self._theme.currentData():
            cfg.theme = self._theme.currentData()
            changed.add("theme")
        cfg.save()

        for section, tell in (("llm", bus.llmChanged.emit), ("stt", bus.sttChanged.emit),
                              ("hotkey", lambda: bus.hotkeyChanged.emit(cfg.hotkey.toggle)),
                              ("output", bus.outputChanged.emit),
                              ("theme", lambda: bus.themeChanged.emit(cfg.theme))):
            if section in changed:
                tell()
        if cfg.stt.microphone != self._mic.currentData():
            self._ctx.set_microphone(self._mic.currentData())
        try:
            if self._autostart.isChecked() != autostart.is_enabled():
                autostart.set_enabled(self._autostart.isChecked())
        except OSError:
            log.exception("Could not change the sign-in entry")
            say(self, "Windows didn't allow changing the startup setting", problem=True)
            return
        say(self, "Saved")

    def _clean_logs(self) -> None:
        remove_dictations_from_logs()
        gone = not logs_with_dictations()
        self._logNote.setVisible(not gone)
        self._logBtn.setVisible(not gone)
        say(self, "Removed" if gone else "A log file couldn't be changed", problem=not gone)
