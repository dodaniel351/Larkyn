"""Spoken editing commands.

Two layers (spec: "Recognize spoken editing commands ... Convert into
formatting instructions"):

1. ``SMART_COMMANDS_GUIDANCE`` — appended to the rewrite system prompt so the
   LLM applies spoken commands as real formatting.
2. ``apply_smart_commands`` — a deterministic processor used when the exact
   words are delivered (no LLM pass) so commands still work there.
"""

from __future__ import annotations

import re

SMART_COMMANDS_GUIDANCE = """Spoken editing commands:
The speaker may dictate formatting commands. When one of these phrases appears
as a command (not as part of a sentence's meaning), apply it as formatting and
remove the phrase itself from the text:
- "new paragraph" -> start a new paragraph (blank line)
- "new line" -> start a new line
- "bullet point" -> start a bulleted list item ("- ")
- "numbered list" -> start a numbered list (1. 2. 3. ...)
- "heading <words>" / "heading: <words>" -> render <words> as a heading line
- "undo last sentence" / "scratch that" -> delete the sentence dictated just before the command"""

_COMMANDS = {"new paragraph": "\n\n", "new line": "\n", "bullet point": "\n- "}
_COMMAND_RE = re.compile(
    r"(?P<before>[\s,.;:!?]*)\b(?:next )?(?P<name>new paragraph|new line|bullet point)\b"
    r"(?P<after>[\s,.;:!?]*)", re.IGNORECASE)

# The same words are ordinary English in "a new line of products" or "the last
# bullet point is wrong". Two signs of that: a word that introduces a noun just
# before, or a word that continues the sentence just after. "one" is missing from
# the first list because people dictate lists as "item one new line item two".
_NOUN_BEFORE = re.compile(
    r"\b(?:a|an|the|this|that|these|those|another|each|every|any|some|no|"
    r"our|your|my|his|her|its|their|whose|which|first|second|third|last|"
    r"previous|final|single|whole|entire|brand)\s*$", re.IGNORECASE)
# Lower case only: a capital letter means a new sentence started, so it was a
# command. Words that often open a sentence ("in", "for", "with") are left out.
_NOUN_AFTER = re.compile(
    r"^(?:of|that|which|is|was|are|were|has|had|should|would|could|will|needs|"
    r"items?(?!\s+(?:\d|one|two|three|four|five|six|seven|eight|nine|ten)\b)|"
    r"breaks?|characters?|extensions?|manager|cook)\b")
_PAUSE = re.compile(r"[,.;:!?\n]")

_UNDO_RE = re.compile(
    r"\b(?P<name>undo last sentence|scratch that)\b(?P<after>[\s,.;:!?]*)", re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _is_undo(text: str, m: re.Match) -> bool:
    """Tell the command from ordinary use ("scratch that itch")."""
    if m["name"].lower() != "scratch that":
        return True
    before, rest = text[: m.start()].rstrip(), text[m.end():]
    set_off = not before or _PAUSE.search(before[-1]) or _PAUSE.search(m["after"])
    return bool(set_off or not rest or rest[0].isupper())


def _apply_undo(text: str) -> str:
    """Remove the sentence immediately preceding each undo command."""
    pos = 0
    while True:
        m = _UNDO_RE.search(text, pos)
        if not m:
            return text
        if not _is_undo(text, m):
            pos = m.end()
            continue
        before = text[: m.start()]
        after = text[m.end():]
        sentences = _SENTENCE_SPLIT.split(before.strip())
        if sentences:
            sentences = sentences[:-1]
        prefix = " ".join(s for s in sentences if s).strip()
        if prefix and after.strip():
            text = prefix + " " + after.lstrip()
        else:
            text = (prefix + after).strip()
        pos = 0


def _format(m: re.Match) -> str:
    before, after = m.string[: m.start()] + m["before"], m.string[m.end():]
    if not _PAUSE.search(m["before"]) and _NOUN_BEFORE.search(before):
        return m[0]
    if not _PAUSE.search(m["after"]) and _NOUN_AFTER.match(after):
        return m[0]
    # Keep the punctuation that ended the sentence before the command.
    ending = re.match(r"\s*([.!?])", m["before"])
    return (ending[1] if ending else "") + _COMMANDS[m["name"].lower()]


def apply_smart_commands(text: str) -> str:
    """Deterministically apply spoken formatting commands (exact-words path)."""
    if not text:
        return text
    text = _apply_undo(text)
    formatted = _COMMAND_RE.sub(_format, text)
    if formatted == text:
        return text  # no commands: hand back exactly what was said
    # Tidy: strip trailing spaces per line, collapse 3+ newlines.
    out = "\n".join(ln.rstrip() for ln in formatted.split("\n"))
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    # Capitalize line starts after paragraph/line breaks.
    return re.sub(r"(^|\n+|\n- )([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
