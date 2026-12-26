"""User-facing LLM error type.

The UI shows ``str(exception)`` or ``short`` directly, so provider failures must
carry an actionable, plain-English message — not an HTTP traceback. ``kind``
lets the UI offer the right fix (start Ollama, try again, ...), and ``link`` is the
page where the user can do something about it.
"""

from __future__ import annotations


class LLMError(RuntimeError):
    """A rewrite failure with a message written for the end user."""

    def __init__(self, message: str, kind: str = "error", short: str = "",
                 link: str = "") -> None:
        super().__init__(message)
        # On this PC: offline (Ollama isn't running) | missing (the model isn't installed)
        # In the cloud: signin (sign in again) | limit (the plan is used up) | model
        # Both: slow | error
        self.kind = kind
        self.short = short or "Cleanup failed"
        self.link = link


class RewriteCancelled(Exception):
    """The rewrite was abandoned because nobody is waiting for it any more."""
