"""Shared UI context: configuration + pipeline handles + a signal bus.

The bus decouples pages, the tray, and the bootstrap layer: any of them can
change a setting and everyone else reacts (live-apply, menu refresh, etc.).
Settings that more than one place can change have one method here.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from PySide6.QtCore import QLocale, QObject, QTime, Signal

from larkyn.audio.capture import microphones
from larkyn.config import AUTO_PROFILE, AppConfig
from larkyn.core.interfaces import Session
from larkyn.core.orchestrator import Orchestrator
from larkyn.history.store import SqliteHistoryStore
from larkyn.prompt.profiles import all_profiles, get_profile

EXACT = "exact"  # the choice "My exact words", stored as raw mode


class SignalBus(QObject):
    profileChanged = Signal(str)    # profile key
    profilesEdited = Signal()       # custom profile set changed
    vocabularyEdited = Signal()
    outputChanged = Signal()        # where dictations go, or how they are pasted
    rawModeChanged = Signal(bool)
    hotkeyChanged = Signal(str)     # new hotkey spec
    llmChanged = Signal()           # provider/endpoint/model/params changed
    sttChanged = Signal()           # whisper engine settings changed
    themeChanged = Signal(str)      # "dark" | "light" | "auto"
    microphoneChanged = Signal(str)  # device name, "" = Windows default
    historyEdited = Signal()        # an entry was deleted


@dataclass
class UiContext:
    config: AppConfig
    orchestrator: Orchestrator
    history: SqliteHistoryStore
    bus: SignalBus

    def set_style(self, key: str) -> None:
        """Choose a writing style, or EXACT for no AI at all."""
        raw = key == EXACT
        if not raw:
            self.orchestrator.set_profile(key)
            self.config.profile_default = key
        if raw != self.config.output.raw_mode:
            self.orchestrator.set_raw_mode(raw)
            self.bus.rawModeChanged.emit(raw)
        self.config.save()
        if not raw:
            self.bus.profileChanged.emit(key)

    @property
    def style(self) -> str:
        if self.config.output.raw_mode:
            return EXACT
        key = self.orchestrator.profile_key
        known = key == AUTO_PROFILE or key in all_profiles(self.config.custom_profiles)
        return key if known else "general"

    def styles(self) -> list[tuple[str, str]]:
        """(key, name) of everything the user can choose from."""
        profiles = all_profiles(self.config.custom_profiles)
        return [(AUTO_PROFILE, "Match the app"),
                *((key, profile.name) for key, profile in profiles.items()),
                (EXACT, "My exact words")]

    def microphones(self) -> list[tuple[str, str]]:
        """(device, name) of everything the user can choose from."""
        chosen, names = self.config.stt.microphone, microphones()
        choices = [("", "Windows default"), *((name, name) for name in names)]
        if chosen and chosen not in names:
            choices.append((chosen, f"{chosen} (not connected)"))
        return choices

    def set_microphone(self, name: str) -> None:
        self.config.stt.microphone = name
        self.config.save()
        self.bus.microphoneChanged.emit(name)

    def describe(self, session: Session, exact: bool = False, clock: bool = False) -> str:
        """"Notepad, meeting notes style, 1:45 PM"."""
        if exact or not session.model:
            style = "exact words"
        else:
            style = get_profile(session.profile, self.config.custom_profiles).label + " style"
            if not style[:2].isupper():  # "IT style" stays as it is
                style = style[:1].lower() + style[1:]
        return ", ".join(filter(None, (session.app, style, when(session.timestamp, clock))))


def hotkey_name(spec: str) -> str:
    """"<ctrl>+<alt>+<space>" as people write it: "Ctrl+Alt+Space"."""
    names = {"cmd": "Win"}
    keys = [part.strip().strip("<>").lower() for part in spec.split("+")]
    return "+".join(names.get(k, k.capitalize()) for k in keys if k)


def when(timestamp: str, clock: bool = False) -> str:
    """"1:45 PM" for today, otherwise "Yesterday" or "Dec 24". With ``clock`` the
    time is always there, and the year if it isn't this one."""
    try:
        moment = datetime.datetime.fromisoformat(timestamp)
    except ValueError:
        return ""
    today = datetime.date.today()
    at = QLocale().toString(QTime(moment.hour, moment.minute), QLocale.ShortFormat)
    if moment.date() >= today:
        return at
    yesterday = moment.date() == today - datetime.timedelta(days=1)
    day = "Yesterday" if yesterday else f"{moment:%b} {moment.day}"
    if not clock:
        return day
    if moment.year != today.year:
        day += f", {moment.year}"
    return f"{day}, {at}"
