"""User-facing LLM error type.

The UI shows ``str(exception)`` or ``short`` directly, so provider failures must
carry an actionable, plain-English message — not an HTTP traceback. ``kind``
lets the UI offer the right fix (start Ollama, try again, ...).
"""

from __future__ import annotations


class LLMError(RuntimeError):
    """A rewrite failure with a message written for the end user."""

    def __init__(self, message: str, kind: str = "error", short: str = "") -> None:
        super().__init__(message)
        # offline (Ollama on this PC isn't running) | missing (the model) | slow | error
        self.kind = kind
        self.short = short or "Cleanup failed"


class RewriteCancelled(Exception):
    """The rewrite was abandoned because nobody is waiting for it any more."""
