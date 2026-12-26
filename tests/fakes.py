"""Stand-ins for the microphone, the models and the Windows desktop."""

import threading

import numpy as np

from larkyn.core.interfaces import (
    AudioCapture,
    HistoryStore,
    LLMProvider,
    Target,
    Transcriber,
    TranscriptResult,
)
from larkyn.llm.cloud import CloudService
from larkyn.llm.errors import RewriteCancelled

NOTEPAD = Target(window=1, process=100, exe="notepad.exe", app="Notepad")
OUTLOOK = Target(window=2, process=200, exe="outlook.exe", app="Microsoft Outlook")
TERMINAL = Target(window=3, process=300, exe="windowsterminal.exe", app="Terminal")


class FakeCapture(AudioCapture):
    def __init__(self):
        self.started = self.stopped = 0
        self.error = None
        self.audio = np.full(16000, 0.1, dtype=np.float32)

    def start(self):
        if self.error:
            raise self.error
        self.started += 1

    def stop(self):
        self.stopped += 1
        return self.audio

    @property
    def sample_rate(self):
        return 16000


class FakeTranscriber(Transcriber):
    def __init__(self, *texts):
        self.texts = list(texts) or ["hello world"]
        self.hints = None
        self.preloaded = self.nudged = 0
        self.error = None
        self.gate = threading.Event()  # cleared = "still transcribing"
        self.gate.set()

    def transcribe(self, audio, sample_rate, hints=()):
        self.gate.wait(5)
        self.hints = list(hints)
        if self.error:
            raise self.error
        return TranscriptResult(self.texts.pop(0) if len(self.texts) > 1 else self.texts[0])

    def preload(self):
        self.preloaded += 1

    def nudge(self):
        self.nudged += 1


class FakeLLM(LLMProvider):
    def __init__(self, reply="Hello world."):
        self.reply = reply
        self.error = None
        self.server_starts = True
        self.warmed = self.asked = self.started = self.released = 0
        self.messages = None
        self.gate = threading.Event()  # cleared = "still thinking"
        self.gate.set()
        self.loading = threading.Event()  # cleared = "still loading"
        self.loading.set()
        self.held = False  # in memory because we asked for it

    def rewrite(self, messages, params, cancel=None):
        self.asked += 1
        self.messages = messages
        while not self.gate.wait(0.005):
            if cancel is not None and cancel.is_set():
                raise RewriteCancelled
        if self.error:
            raise self.error
        self.held = True
        return self.reply

    def warm(self, messages, params):
        self.warmed += 1
        self.loading.wait(5)
        if self.error:
            raise self.error
        self.held = True

    def start_server(self):
        self.started += 1
        if self.server_starts:
            self.error = None
        return self.server_starts

    def release(self):
        self.held = False
        self.released += 1


class FakeService(FakeLLM, CloudService):
    """A cloud service that is connected as soon as somebody asks."""

    company, default_model = "Somebody", "small"
    usage_url = "https://example.com/usage"

    def __init__(self, key="chatgpt", name="ChatGPT", reply="Hello from the cloud.",
                 connected=True):
        super().__init__(reply)
        self.key, self.name = key, name
        self.is_connected, self.has_expired = connected, False
        self.params = None
        self.connect_error = None

    @property
    def connected(self):
        return self.is_connected

    @property
    def expired(self):
        return self.has_expired

    def connect(self, secret="", cancel=None):
        if self.connect_error:
            raise self.connect_error
        self.is_connected = True

    def disconnect(self):
        self.is_connected = False
        return ""

    def models(self):
        return [("small", "Small"), ("large", "Large")]

    def rewrite(self, messages, params, cancel=None):
        self.params = params
        return super().rewrite(messages, params, cancel)


class FakeDesktop:
    """One text box that understands Ctrl+V and Ctrl+Z, and a clipboard."""

    def __init__(self):
        self.front = NOTEPAD
        self.clipboard = None
        self.box = [""]  # every state of the text box; Ctrl+Z goes back one
        self.held = False
        self.busy = None
        self.frame = None  # where the windows are; None = unknown

    @property
    def text(self):
        return self.box[-1]

    def foreground_target(self):
        return self.front

    def last_app_target(self):
        return self.front

    def window_frame(self, _window):
        return self.frame

    def activate(self, target):
        self.front = target
        return True

    def modifiers_down(self):
        return self.held

    def set_clipboard(self, text):
        if self.busy:
            raise self.busy
        self.clipboard = text

    def send_ctrl(self, letter):
        assert not self.held, "keys sent while the user holds Ctrl or Alt"
        if letter == "v":
            self.box.append(self.text + self.clipboard)
        elif letter == "z":
            self.box.pop()


class FakeHistory(HistoryStore):
    def __init__(self):
        self.rows = []

    def add(self, session):
        self.rows.append(session)
        return len(self.rows)

    def update(self, session):
        self.updated = session

    def search(self, query, limit=50):
        return []

    def recent(self, limit=50):
        return list(self.rows)

    def count(self):
        return len(self.rows)

    def delete(self, session_id):
        pass
