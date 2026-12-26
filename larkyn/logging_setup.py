"""Logging configuration.

Writes to both the console (when present) and a rotating log file at
``%APPDATA%\\Larkyn\\larkyn.log``. The file handler is essential because
the app normally runs as a windowless tray process (pythonw), where there is no
console to print to.

The log holds timings and errors, never what was said. Versions up to 0.2.3 did
write every dictation into it; ``logs_with_dictations`` finds those files and
``remove_dictations_from_logs`` takes the words out when the user asks for it.
"""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from larkyn.config import app_data_dir

_CONFIGURED = False


def setup_logging(level: int = logging.INFO) -> Path:
    global _CONFIGURED
    log_path = app_data_dir() / "larkyn.log"
    if _CONFIGURED:
        return log_path

    root = logging.getLogger("larkyn")
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    file_handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(fmt)
    root.addHandler(stream_handler)

    _CONFIGURED = True
    return log_path


_DICTATED = re.compile(r"(larkyn\.pipeline: (?:Transcript|Delivered \([^)\n]*\)): )(?!\(removed\)).+")


def logs_with_dictations() -> list[Path]:
    found = []
    for path in sorted(app_data_dir().glob("larkyn.log*")):
        try:
            if _DICTATED.search(path.read_text(encoding="utf-8", errors="replace")):
                found.append(path)
        except OSError:
            pass
    return found


def remove_dictations_from_logs() -> None:
    """Replace the dictated text in old logs; everything else in them stays."""
    handlers = [h for h in logging.getLogger("larkyn").handlers
                if isinstance(h, RotatingFileHandler)]
    for handler in handlers:
        handler.acquire()
        handler.close()  # it opens the file again at the next message
    try:
        for path in logs_with_dictations():
            text = path.read_text(encoding="utf-8", errors="replace")
            path.write_text(_DICTATED.sub(r"\1(removed)", text), encoding="utf-8")
    finally:
        for handler in handlers:
            handler.release()
