"""Abstract interfaces + data types for the Larkyn pipeline.

Every stage of the pipeline is defined as an ABC so the concrete backend can be
swapped without touching the orchestrator (spec: "All components should be
replaceable"). Data passed between stages uses plain dataclasses.
"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Sequence

import numpy as np


class OutputMode(str, Enum):
    PASTE = "paste"          # copy to clipboard then auto-paste into active app
    CLIPBOARD = "clipboard"  # copy only
    DRAFT = "draft"          # store without pasting


class PipelineState(str, Enum):
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"
    STARTING_AI = "starting_ai"
    REWRITING = "rewriting"
    DELIVERING = "delivering"


class Delivery(str, Enum):
    """Where the finished text ended up."""
    PASTED = "pasted"  # typed into the app
    COPIED = "copied"  # on the clipboard, as the output setting asks
    MOVED = "moved"    # on the clipboard, because another app came to the front
    KEPT = "kept"      # only in history


@dataclass
class Msg:
    """A single chat message (OpenAI-style)."""
    role: str   # "system" | "user" | "assistant"
    content: str


@dataclass
class ModelParams:
    model: str
    temperature: float = 0.2
    top_p: float = 0.9
    max_tokens: int = 4096


@dataclass
class TranscriptResult:
    text: str
    language: str | None = None
    duration_s: float = 0.0  # detected audio duration


@dataclass(frozen=True)
class Target:
    """The window a dictation is typed into."""
    window: int      # OS window handle
    process: int
    exe: str         # "outlook.exe"
    app: str         # the name people know it by: "Microsoft Outlook"
    title: str = ""  # only used to pick a writing style; never stored or logged


@dataclass
class Session:
    """A completed dictation, persisted to history."""
    timestamp: str       # ISO 8601
    profile: str
    raw_transcript: str
    rewritten: str
    duration_ms: int     # end-to-end (record + process)
    model: str           # "" for exact words, "chatgpt/<model>" for a cloud service
    output_mode: str
    id: int | None = None
    app: str = ""        # where it was typed, e.g. "Microsoft Outlook"
    # --- about this run only, not stored ---
    delivery: str = Delivery.PASTED.value
    problem: str = ""       # why the exact words were used instead of a rewrite
    problem_kind: str = ""  # as in LLMError, or rejected | skipped | clipboard
    asked: str = ""         # who was asked for a cleanup last; "" is the AI on this PC
    problem_link: str = ""  # the page where the user can do something about it


# --- Pipeline stage contracts ----------------------------------------------

class AudioCapture(ABC):
    @abstractmethod
    def start(self) -> None:
        """Begin recording from the chosen input device."""

    @abstractmethod
    def stop(self) -> np.ndarray:
        """Stop recording and return mono float32 samples."""

    @property
    @abstractmethod
    def sample_rate(self) -> int:
        ...

    @property
    def level(self) -> float:
        """How loud the microphone is right now, 0 to 1."""
        return 0.0


class Transcriber(ABC):
    @abstractmethod
    def transcribe(self, audio: np.ndarray, sample_rate: int,
                   hints: Sequence[str] = ()) -> TranscriptResult:
        """Turn speech into text. ``hints`` are names likely to be said."""

    @property
    def ready(self) -> bool:
        """False while the model still has to be loaded (or downloaded)."""
        return True

    @property
    def device(self) -> str:
        """What the model runs on, "cuda" or "cpu". "" while that isn't known."""
        return ""

    def preload(self) -> None:
        """Load the model ahead of the first dictation."""

    def nudge(self) -> None:
        """Wake the hardware while the speaker is still talking."""


class LLMProvider(ABC):
    @abstractmethod
    def rewrite(self, messages: list[Msg], params: ModelParams,
                cancel: threading.Event | None = None) -> str:
        """Return the final rewritten text for the given chat messages."""

    def warm(self, messages: list[Msg], params: ModelParams) -> None:
        """Get the model loaded and reading ``messages``, which every rewrite
        starts with. Raises LLMError if the model can't be used."""

    def start_server(self) -> bool:
        """Start a local model server if that's possible. True if it answers."""
        return False

    def release(self) -> None:
        """Stop holding the model in memory (called when Larkyn quits)."""


class OutputSink(ABC):
    @abstractmethod
    def deliver(self, text: str, mode: OutputMode, target: Target | None = None) -> Delivery:
        ...

    @property
    def can_undo(self) -> bool:
        """Can the last paste still be taken back safely?"""
        return False

    def undo(self) -> bool:
        """Take back the last paste. False if that isn't safe any more."""
        return False

    def replace(self, text: str) -> Delivery:
        """Swap the last paste for ``text``, or only copy it if that isn't safe."""
        return Delivery.MOVED

    def keep(self) -> None:
        """The user typed after the paste, so undoing would hit their own words."""


class HistoryStore(ABC):
    @abstractmethod
    def add(self, session: Session) -> int:
        """Persist a session; return its new row id."""

    @abstractmethod
    def search(self, query: str, limit: int = 50) -> list[Session]:
        ...

    @abstractmethod
    def recent(self, limit: int = 50) -> list[Session]:
        ...

    @abstractmethod
    def count(self) -> int:
        ...

    @abstractmethod
    def update(self, session: Session) -> None:
        """Store a new rewrite for a session that is already in history."""

    @abstractmethod
    def delete(self, session_id: int) -> None:
        ...
