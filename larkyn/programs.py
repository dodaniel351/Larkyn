"""Starting other programs: Ollama, and Grok Build if the user has it.

They must not inherit what only Larkyn needs: its CUDA folder on PATH, and the folder
its own DLLs come from, or they would load the wrong ones.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile

# Read when Larkyn starts, before it adds its CUDA folder.
_CLEAN_PATH = os.environ.get("PATH", "")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def clean_environment() -> dict[str, str]:
    return dict(os.environ, PATH=_CLEAN_PATH)


@contextlib.contextmanager
def _without_our_dlls():
    bundle = getattr(sys, "_MEIPASS", None)
    if not bundle or sys.platform != "win32":
        yield
        return
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.SetDllDirectoryW(None)  # child processes inherit this setting
    try:
        yield
    finally:
        kernel32.SetDllDirectoryW(ctypes.c_wchar_p(bundle))


def start(command: list[str], *, window: bool = False, **options) -> subprocess.Popen:
    """Start a program. ``window`` gives it a console of its own that the user can see."""
    options.setdefault("env", clean_environment())
    flags = subprocess.CREATE_NEW_CONSOLE if window else _NO_WINDOW
    with _without_our_dlls():
        return subprocess.Popen(command, creationflags=flags, **options)


def run_hidden(command: list[str], timeout: float, **options) -> str:
    """Run a program without a window until it ends, and return what it wrote."""
    options.setdefault("env", clean_environment())
    # Into a file and not a pipe: a program it leaves running, like the Ollama app,
    # could keep a pipe open, and reading it would never end.
    with tempfile.TemporaryFile() as output, _without_our_dlls():
        subprocess.run(command, timeout=timeout, stdin=subprocess.DEVNULL, stdout=output,
                       stderr=subprocess.STDOUT, creationflags=_NO_WINDOW, **options)
        output.seek(0)
        return output.read().decode("utf-8", errors="replace")
