"""Sign-ins and keys for the cloud AI services, in one encrypted file.

Windows encrypts it for this user on this PC, so a copy is of no use anywhere else.
Nothing in it ever goes into config.json or the log.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

from larkyn import win
from larkyn.config import app_data_dir

log = logging.getLogger("larkyn.accounts")


class Accounts:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or app_data_dir() / "accounts.dat"
        self._lock = threading.RLock()
        self._known: dict[str, dict] | None = None

    def get(self, service: str) -> dict:
        """What is known about a service, {} if nothing is."""
        with self._lock:
            return dict(self._load().get(service, {}))

    def set(self, service: str, values: dict) -> None:
        """Replace all that is known about a service. OSError if it can't be saved; until
        Larkyn quits, it is still remembered then."""
        with self._lock:
            known = self._load()
            if values:
                known[service] = dict(values)
            else:
                known.pop(service, None)
            tmp = self._path.with_name(self._path.name + ".tmp")
            tmp.write_bytes(win.protect(json.dumps(known).encode("utf-8")))
            os.replace(tmp, self._path)

    def _load(self) -> dict[str, dict]:
        if self._known is None:
            self._known = {}
            try:
                self._known = json.loads(win.unprotect(self._path.read_bytes()))
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as exc:  # damaged, or copied from another PC
                log.warning("The saved sign-ins can't be read (%s)", type(exc).__name__)
        return self._known
