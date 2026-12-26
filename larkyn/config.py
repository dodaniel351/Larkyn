"""Application configuration.

Config is validated with pydantic and persisted as JSON in
``%APPDATA%\\Larkyn\\config.json``. Defaults are 100% local and match
the spec: the rewrite model is ``gemma4:e2b-it-qat`` served over an
OpenAI-compatible endpoint (Ollama) at ``http://localhost:11434/v1``.
Sign-ins and keys for cloud services are kept elsewhere: see accounts.py.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import shutil
from pathlib import Path

from pydantic import BaseModel, Field, PrivateAttr, ValidationError

log = logging.getLogger("larkyn.config")

APP_DIR_NAME = "Larkyn"

# --- Spec defaults (do not silently change the model) -----------------------
DEFAULT_MODEL = "gemma4:e2b-it-qat"
DEFAULT_ENDPOINT = "http://localhost:11434/v1"

DEFAULT_VOCABULARY = [
    "eClinicalWorks",
    "Phreesia",
    "Dermatology Solutions Group",
    "LibreNMS",
    "Graylog",
    "OpenWebUI",
]

# The profile key that picks a writing profile from the app being typed into.
AUTO_PROFILE = "auto"

# Who cleans up what was said: the AI on this PC, nobody, or a cloud service by its
# key ("chatgpt").
THIS_PC = "this_pc"
EXACT = "exact"
# These never go to a cloud service, whatever the file says. None of the services has
# an agreement that covers patient details under the plans they can be used with here.
ONLY_ON_THIS_PC = frozenset({"clinical"})

_OLD_TIMEOUT_S = 120  # default before a failed cleanup fell back to exact words


def app_data_dir() -> Path:
    """Per-user data directory (created if missing)."""
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home())
    path = Path(base) / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return app_data_dir() / "config.json"


def history_db_path() -> Path:
    return app_data_dir() / "history.db"


class LLMConfig(BaseModel):
    # "ollama" = native API (supports think:false — sub-second rewrites with
    # gemma4:e2b-it-qat). "openai" = any OpenAI-compatible endpoint.
    provider: str = "ollama"
    endpoint: str = DEFAULT_ENDPOINT
    model: str = DEFAULT_MODEL
    # Ollama ignores the key, but the OpenAI client requires a non-empty value.
    api_key: str = "ollama"
    temperature: float = 0.2
    top_p: float = 0.9
    max_tokens: int = 4096
    # Longest wait for a rewrite before the exact words are used instead.
    timeout_s: int = 30
    # Reasoning models only: enabling thinking adds seconds of latency per
    # rewrite for marginal quality gain on this task.
    think: bool = False
    # Ollama unloads an idle model after 5 minutes and needs about 4 seconds to
    # load it again. "always" holds it in memory while Larkyn runs.
    keep_loaded: str = "always"   # always | 30m | 5m
    # Start a locally installed Ollama when the AI is needed and it isn't up.
    start_ollama: bool = True


class STTConfig(BaseModel):
    engine: str = "faster-whisper"
    model: str = "large-v3-turbo"
    device: str = "auto"          # auto | cuda | cpu
    compute_type: str = "auto"    # auto | float16 | int8 | int8_float16
    language: str | None = None   # None = auto-detect
    beam_size: int = 1            # 1 = greedy (lowest latency)
    vad_filter: bool = True       # trim silence for speed/accuracy
    microphone: str = ""          # input device name; "" = Windows default


class HotkeyConfig(BaseModel):
    # Key combo, e.g. "<ctrl>+<alt>+<space>" or modifier-only "<ctrl>+<cmd>".
    toggle: str = "<ctrl>+<alt>+<space>"
    # "hold" = push-to-talk: record while the combo is held, process on release.
    # "toggle" = press once to start, press again to stop.
    mode: str = "hold"


class OutputConfig(BaseModel):
    mode: str = "paste"           # paste | clipboard | draft
    raw_mode: bool = False        # True = exact words, skip the AI rewrite
    paste_delay_ms: int = 30      # extra settle time before Ctrl+V


class AppConfig(BaseModel):
    llm: LLMConfig = Field(default_factory=LLMConfig)
    stt: STTConfig = Field(default_factory=STTConfig)
    hotkey: HotkeyConfig = Field(default_factory=HotkeyConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)
    profile_default: str = AUTO_PROFILE
    theme: str = "dark"           # dark | light | auto
    vocabulary: list[str] = Field(default_factory=lambda: list(DEFAULT_VOCABULARY))
    # key -> guidance text appended to the base system prompt
    custom_profiles: dict[str, str] = Field(default_factory=dict)
    # Who cleans up: THIS_PC or a cloud service. (output.raw_mode is for nobody.)
    ai: str = THIS_PC
    cloud_service: str = ""       # the one that was used last
    # writing style -> THIS_PC or EXACT, where that differs from the choice above
    style_ai: dict[str, str] = Field(default_factory=dict)
    # cloud service -> model; the service's usual one if it isn't listed
    cloud_models: dict[str, str] = Field(default_factory=dict)
    # Bumped when a default changes in a way older files should pick up.
    version: int = 3

    # Set by load() when the file on disk could not be used as it was.
    _load_problem: str = PrivateAttr(default="")

    @property
    def load_problem(self) -> str:
        return self._load_problem

    def ai_for(self, style: str) -> str:
        """Who cleans up a writing style: THIS_PC, EXACT or a cloud service."""
        chosen = self.style_ai.get(style)
        if chosen in (THIS_PC, EXACT):
            return chosen
        return THIS_PC if style in ONLY_ON_THIS_PC else self.ai

    # --- persistence --------------------------------------------------------
    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        path = path or config_path()
        if not path.exists():
            cfg = cls()
            cfg.save(path)  # write defaults on first launch
            return cfg
        try:
            # utf-8-sig: Notepad and PowerShell may save JSON with a BOM.
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("settings file is not a JSON object")
        except (OSError, ValueError) as exc:
            return cls._recovered(cls(), path, "Your settings file was damaged, so Larkyn "
                                  "started with default settings.", exc)

        migrated = _migrate(data)
        try:
            cfg = cls.model_validate(data)
        except ValidationError as exc:
            # Keep every setting that is still valid; reset only the bad ones.
            _drop_invalid(data, exc)
            try:
                cfg = cls.model_validate(data)
            except ValidationError:
                cfg = cls()
            return cls._recovered(cfg, path, "Some settings weren't valid and were reset.", exc)
        if migrated:
            cfg.save(path)
        return cfg

    @classmethod
    def _recovered(cls, cfg: "AppConfig", path: Path, message: str, exc: Exception) -> "AppConfig":
        """Keep a copy of the unusable file before anything can overwrite it."""
        log.warning("Settings file problem: %s", type(exc).__name__)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.stem}.damaged-{stamp}{path.suffix}")
        cfg._load_problem = message
        try:
            shutil.copy2(path, backup)
            cfg._load_problem += f" The old file is saved as {backup.name}."
            if not isinstance(exc, OSError):  # a file that couldn't be read may be fine
                cfg.save(path)  # or the same news would come at every start
        except OSError:
            log.exception("Could not back up the damaged settings file")
        return cfg

    def save(self, path: Path | None = None) -> None:
        path = path or config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write beside the real file, then swap it in, so a crash or power cut
        # can never leave a half-written config.
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, path)


def _migrate(data: dict) -> bool:
    """Update an older settings file in place. Returns True if it changed."""
    changed = False
    llm = data.get("llm")
    # Older configs default to the OpenAI-compat path even for a local Ollama,
    # which can't disable thinking (slow). Switch them to the native provider.
    if (isinstance(llm, dict) and llm.get("provider") == "openai"
            and "localhost:11434" in str(llm.get("endpoint", ""))):
        llm["provider"] = "ollama"
        changed = True
    if data.get("version") is None:
        # Version 1 wrote its defaults to disk, so an untouched value looks like
        # a choice. Only values equal to the old default are moved.
        if isinstance(llm, dict) and llm.get("timeout_s") == _OLD_TIMEOUT_S:
            llm["timeout_s"] = LLMConfig().timeout_s
        output = data.get("output")
        if isinstance(output, dict) and output.get("paste_delay_ms") == 120:
            output["paste_delay_ms"] = OutputConfig().paste_delay_ms
        # Someone who already had a profile keeps it; "auto" is for new installs.
        data.setdefault("profile_default", "general")
        data["version"] = 2
        changed = True
    if data["version"] == 2:
        _choose_one_ai(data)
        data["version"] = 3
        changed = True
    return changed


def _choose_one_ai(data: dict) -> None:
    """Version 2 had no choice for everything, but one for every writing style. The
    service that was used most becomes the choice, and the rest keeps what it had."""
    from larkyn.prompt.profiles import all_profiles  # that module needs this one

    chosen, custom = data.get("style_ai"), data.get("custom_profiles")
    services = [ai for ai in chosen.values() if ai != EXACT] if isinstance(chosen, dict) else []
    if services:
        service = data["ai"] = data["cloud_service"] = max(services, key=services.count)
        data["style_ai"] = {
            style: EXACT if chosen.get(style) == EXACT else THIS_PC
            for style in all_profiles(custom if isinstance(custom, dict) else None)
            if chosen.get(style) != service}


def _drop_invalid(data: dict, exc: ValidationError) -> None:
    """Remove only the values pydantic rejected, including single list items."""
    for error in reversed(exc.errors()):  # last first, so list indexes stay right
        node, loc = data, list(error["loc"])
        while len(loc) > 1:
            try:
                child = node[loc[0]]
            except (KeyError, IndexError, TypeError):
                break
            if not isinstance(child, (dict, list)):
                break
            node, loc = child, loc[1:]
        try:
            del node[loc[0]]
        except (KeyError, IndexError, TypeError):
            pass
