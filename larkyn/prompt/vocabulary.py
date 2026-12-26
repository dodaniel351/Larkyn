"""Personal vocabulary preservation.

User-defined terms must always be preserved exactly — never corrected, never
rewritten (spec). We inject them into the system prompt as a hard constraint,
then repair any near-miss spelling deterministically.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_RUNS = re.compile(r"[^\W_]+|[\W_]+")   # words, and whatever sits between them
_WORD = re.compile(r"[^\W_]+")
# "eClinicalWorks" -> e, Clinical, Works; "OpenWebUI" -> Open, Web, UI
_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
# What may sit between the pieces of one spoken term: a space, a hyphen, or a
# mark with no space around it ("Node.js"). Never a sentence or clause break.
_JOINER = re.compile(r"[ \t]+|[-‐‑–]|[./_'’]")

_MIN_FUZZY = 7  # shorter terms sit one letter from real words (Slack / black)


def normalize_terms(terms: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for term in terms:
        t = (term or "").strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def vocabulary_clause(terms: list[str]) -> str:
    terms = normalize_terms(terms)
    if not terms:
        return ""
    listed = ", ".join(terms)
    return (
        "Custom vocabulary — these terms are spelled correctly and must appear in the "
        "output exactly as written, with identical spelling, capitalization, spacing, and "
        "punctuation. Speech-to-text often mishears them: if the text contains an obvious "
        "mis-transcription, phonetic variant, or spacing/hyphenation error of one of these "
        "terms (for example 'my sequel' for 'MySQL'), "
        "replace it with the exact term from this list. Never alter, translate, expand, or "
        f"split a term that already matches one of these. Terms: {listed}."
    )


# --- Deterministic enforcement ---------------------------------------------
# The prompt asks the model to honor vocabulary, but a small model can't
# guarantee it, and Raw Mode has no model at all. This pass maps obvious
# mis-hearings back to the canonical term. A wrong "fix" silently changes what
# the speaker said, so every rule here prefers to leave text alone.

@lru_cache(maxsize=8192)
def _norm(text: str) -> str:
    """Letters and digits only, lower case, accents removed."""
    plain = unicodedata.normalize("NFKD", text)
    return "".join(c for c in plain if c.isalnum() and not unicodedata.combining(c)).lower()


@lru_cache(maxsize=8192)
def _sound(key: str) -> str:
    """A rough spelling-independent key, so 'freesia' and 'phreesia' agree."""
    for a, b in (("ph", "f"), ("ck", "k"), ("qu", "kw"), ("x", "ks"),
                 ("c", "k"), ("z", "s"), ("y", "i")):
        key = key.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", key)


# Letters that are easily heard as one another.
_ALIKE = {c: group for group in ("aeiou", "kg", "td", "pb", "fv", "mn") for c in group}


def _nearly_same(a: str, b: str) -> bool:
    """True if at most one letter was added, dropped, or swapped for a like one.
    "gray fog" is not Graylog: nobody hears an f as an l."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    a, b = a[i:], b[i:]
    if len(a) == len(b):
        return not a or (a[1:] == b[1:] and b[0] in _ALIKE.get(a[0], ""))
    return a[1:] == b or a == b[1:]


def _parts(term: str) -> int:
    """How many pieces speech-to-text might split the term into."""
    return max(1, sum(max(1, len(_PARTS.findall(w))) for w in term.split()))


def _distance(candidate: str, term_key: str, parts: int) -> int | None:
    """0 for the same letters, 1 for a close mis-hearing, None for no match."""
    if candidate == term_key:
        return 0
    if len(term_key) < _MIN_FUZZY or abs(len(candidate) - len(term_key)) > 2:
        return None
    if parts == 1 and (candidate.startswith(term_key) or term_key.startswith(candidate)):
        return None  # an ending, not a mis-hearing: Premier / premiere
    a, b = _sound(candidate), _sound(term_key)
    if a[:1] != b[:1]:
        return None
    return 1 if _nearly_same(a, b) else None


def _match(candidate: str, term_key: str, parts: int) -> tuple[int, str] | None:
    """How close the candidate is, and the plural "s" to put back, if any."""
    best = None
    if candidate.endswith("s") and not term_key.endswith("s"):
        distance = _distance(candidate[:-1], term_key, parts)
        best = None if distance is None else (distance, "s")
    distance = _distance(candidate, term_key, parts)
    if distance is not None and (best is None or distance < best[0]):
        best = (distance, "")
    return best


def enforce_vocabulary(text: str, terms: list[str]) -> str:
    """Replace mis-transcribed spans with the exact canonical vocabulary term."""
    terms = normalize_terms(terms)
    if not text or not terms:
        return text
    # Longer (multi-word) terms first so they win over their components.
    for term in sorted(terms, key=lambda t: len(t.split()), reverse=True):
        text = _enforce_one(text, term)
    return text


def _enforce_one(text: str, term: str) -> str:
    term_key = _norm(term)
    if len(term_key) < 3:  # "IT" must not capitalize every "it"
        return text
    parts = _parts(term)
    # One extra for a piece heard as two words, but only for longer terms:
    # "no C drive" must not become "NOC drive".
    max_words = parts + 1 if len(term_key) >= _MIN_FUZZY else parts

    tokens = _RUNS.findall(text)
    words = [i for i, t in enumerate(tokens) if _WORD.fullmatch(t)]

    def score(first: int, count: int) -> tuple[int, str] | None:
        span = words[first:first + count]
        for a, b in zip(span, span[1:]):
            if not _JOINER.fullmatch("".join(tokens[a + 1:b])):
                return None  # separated by punctuation or a line break
        return _match(_norm("".join(tokens[p] for p in span)), term_key, parts)

    i = 0
    while i < len(words):
        best: tuple[int, int, str] | None = None  # (distance, word count, plural)
        for count in range(1, min(max_words, len(words) - i) + 1):
            found = score(i, count)
            if found is None or (best is not None and found[0] >= best[0]):
                continue
            # A neighbour that isn't part of the term must never be swallowed:
            # if the span matches just as well without its first or last word,
            # that word belongs to the sentence ("no Phreesia", "is Graylog").
            if count > 1:
                inner = [m[0] for m in (score(i + 1, count - 1), score(i, count - 1)) if m]
                if inner and min(inner) <= found[0]:
                    continue
            best = (found[0], count, found[1])
        if best is None:
            i += 1
            continue
        _d, count, plural = best
        start, end = words[i], words[i + count - 1]
        tokens[start:end + 1] = [term + plural] + [""] * (end - start)
        i += count
    return "".join(tokens)
