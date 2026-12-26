"""Larkyn — privacy-first voice-to-writing assistant.

A system-wide dictation tool that turns spoken language into polished written
text using a local Whisper model for transcription and a local LLM
(default: gemma4:e2b-it-qat via Ollama) for rewriting. A cloud AI the user
already pays for can do the rewriting for chosen writing styles instead.

(The internal package name is `larkyn`.)
"""

__version__ = "0.4.0"
APP_NAME = "Larkyn"
