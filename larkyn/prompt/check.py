"""Decides whether a rewrite can be trusted to stand in for what was said.

A small model sometimes changes a dose, answers a question, or drops half of a
long dictation. None of those may be pasted as if the speaker had said it, so
the pipeline falls back to the exact words when a check here fails. The checks
are plain rules: they read both texts and never call a model.
"""

from __future__ import annotations

import re

_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_ORDINALS = {w: i for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth "
    "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split(), 1)}
_ORDINALS.update({w: 10 * i for i, w in enumerate(
    "twentieth thirtieth fortieth fiftieth sixtieth seventieth eightieth ninetieth".split(), 2)})
_SCALES = {"hundred": 100, "thousand": 1000, "million": 10**6, "billion": 10**9}
_WORDS_AS_NUMBERS = {"once": "1", "twice": "2", "noon": "12", "midnight": "12"}

# 1,500  7.5  .1  2:15  10.0.4.12  12/14  3-5
_NUMBER = re.compile(r"(?<![\w.])\.\d+|\d+(?:[.,:/–-]\d+)*")
_TOKEN = re.compile(_NUMBER.pattern + r"|[a-z]+(?:'[a-z]+)?")
_LIST_MARK = re.compile(r"(?m)^\s*(?:[-*]\s*)?\d+[.)]\s")
_CLOCK_TALK = re.compile(r"\b(?:half|quarter|past|o'?clock)\b", re.IGNORECASE)


def _pieces(number: str) -> list[str]:
    """A written number as comparable parts: "7.5" stays one decimal, while
    "2:15", "3-5" and "10.0.4.12" become their separate whole numbers."""
    out: list[str] = []
    for part in re.split(r"[:/–-]", re.sub(r":00$", "", number)):  # 2:00 is "two"
        part = re.sub(r",(?=\d{3}(?!\d))", "", part)
        part = re.sub(r"\.00$", "", part)  # $5.00 is "five"
        if re.fullmatch(r"\d*\.\d+", part):
            out.append(_decimal(*part.split(".")))
        else:
            out += re.findall(r"\d+", part)
    return out


def _decimal(whole: str, fraction: str) -> str:
    return f"{int(whole or 0)}.{fraction.rstrip('0') or '0'}"


def _spoken_numbers(text: str) -> list[list[str]]:
    """Each number said, in order, with every way it may be written
    ("two thousand" -> 2000 or 2)."""
    text = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", text.lower())
    tokens = _TOKEN.findall(text)
    out: list[list[str]] = []
    i = 0
    while i < len(tokens):
        t, after = tokens[i], tokens[i + 1] if i + 1 < len(tokens) else ""
        if t[0].isdigit() or t[0] == ".":
            pieces = _pieces(t)
            out += [[piece] for piece in pieces]
            i += 1
            if after in _SCALES and len(pieces) == 1:
                out[-1].append(f"{float(pieces[0]) * _SCALES[after]:.0f}")
                i += 1
        elif t == "point" and after in _UNITS:
            fraction, i = _fraction(tokens, i + 1)
            out.append([_decimal("0", fraction)])
        elif t in _UNITS or t in _TENS or t in _ORDINALS or t == "hundred":
            value, first, i = _whole(tokens, i)
            if i + 1 < len(tokens) and tokens[i] == "point" and tokens[i + 1] in _UNITS:
                fraction, i = _fraction(tokens, i + 1)
                forms = [_decimal(str(value), fraction)]
                if i < len(tokens) and tokens[i] in _SCALES:
                    forms.append(f"{float(forms[0]) * _SCALES[tokens[i]]:.0f}")
                    i += 1
                out.append(forms)
            else:
                out.append([str(value)] if value == first else [str(value), str(first)])
        elif t in ("oh", "o") and out and after in _UNITS:
            out.append(["0"])  # "one oh five"
            i += 1
        elif t in _WORDS_AS_NUMBERS:
            out.append([_WORDS_AS_NUMBERS[t]])
            i += 1
        else:
            i += 1
    return out


def _fraction(tokens: list[str], i: int) -> tuple[str, int]:
    digits = ""
    while i < len(tokens) and tokens[i] in _UNITS:
        digits += str(_UNITS[tokens[i]])
        i += 1
    return digits, i


def _whole(tokens: list[str], i: int) -> tuple[int, int, int]:
    """Read one spelled-out number. Returns (value, its leading part, next index)."""
    total = current = first = 0
    last = ""
    while i < len(tokens):
        t = tokens[i]
        if t in _TENS and last in ("", "scale"):
            current += _TENS[t]
            last = "tens"
        elif t in _UNITS and (last in ("", "scale") or (last == "tens" and 0 < _UNITS[t] < 10)):
            current += _UNITS[t]
            last = "unit"
        elif t in _ORDINALS and last in ("", "scale", "tens"):
            current += _ORDINALS[t]
            i += 1
            break
        elif t in _SCALES and (last or t == "hundred"):
            first = first or current
            if t == "hundred":
                current = max(1, current) * 100
            else:
                total += max(1, current) * _SCALES[t]
                current = 0
            last = "scale"
        elif not (t == "and" and last == "scale" and i + 1 < len(tokens)
                  and (tokens[i + 1] in _UNITS or tokens[i + 1] in _TENS)):
            break
        i += 1
    value = total + current
    return value, first or value, i


def _new_number(raw: str, rewritten: str) -> bool:
    """True if the rewrite contains a number that was never said."""
    spoken = _spoken_numbers(raw)
    allowed: set[str] = set()
    for start in range(len(spoken)):
        joined = {""}
        for forms in spoken[start:start + 12]:  # "nineteen eighty four" -> 1984
            allowed.update(forms)
            joined = {j + f for j in joined for f in forms if "." not in f}
            allowed |= joined
    said_dot = re.search(r"\bdot\b", raw, re.IGNORECASE)
    for m in _NUMBER.finditer(_LIST_MARK.sub("", rewritten)):
        for piece in _pieces(m[0]):
            if piece in allowed or (":" in m[0] and (piece.lstrip("0") or "0") in allowed):
                continue
            # "one eighty nine ninety nine" -> $189.99, "ten dot five" -> 10.5
            if "." in piece and (said_dot or rewritten[: m.start()].endswith("$")) \
                    and set(m[0].replace(",", "").split(".")) <= allowed:
                continue
            if ":" in m[0] and _CLOCK_TALK.search(raw):
                continue  # "half past three" -> 3:30
            return True
    return False


_COMMON = set(
    "a an the and or but if so then than that this these those there here it its it's i i'm i'll "
    "i've i'd me my mine we we're we'll we've us our you you're your he she they them their his her "
    "is am are was were be been being do does did don't doesn't didn't have has had will would can "
    "could should may might must shall not no yes to of in on at by for from with without about into "
    "over under up down out off as also just please let let's what which who when where why how all "
    "any some more most very too only again after before while because since until per via".split())
_HEADINGS = set("discussion decision decisions action actions item items notes summary "
                "heading subject next steps updates update key points point".split())


def _content(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower().replace("’", "'"))
            if w not in _COMMON and len(w) > 2]


def _related(a: str, b: str) -> bool:
    """Same word in another form: docs / documentation, increase / increased."""
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n >= 3 and n >= 0.6 * min(len(a), len(b))


def _strayed(raw: str, rewritten: str, vocabulary: list[str]) -> bool:
    """True if most of the rewrite's words have no source in the dictation."""
    source = set(_content(raw)) | set(_content(" ".join(vocabulary)))
    written = _content(rewritten)
    new = [w for w in written if w not in _HEADINGS and w not in source
           and not any(_related(w, s) for s in source)]
    return len(new) >= 4 and len(new) > 0.5 * len(written)


def problem_with(raw: str, rewritten: str, vocabulary: list[str] = (),
                 custom_style: bool = False) -> str | None:
    """Why this rewrite shouldn't replace the exact words, or None if it may.

    A custom style may translate or restyle freely, so only its numbers are held
    to what was said.
    """
    if not rewritten.strip():
        return "Cleanup came back empty"
    if _new_number(raw, rewritten):
        return "Cleanup changed a number"
    if custom_style:
        return None
    said, wrote = len(raw.split()), len(rewritten.split())
    if wrote > 2 * said + 12 or _strayed(raw, rewritten, list(vocabulary)):
        return "Cleanup changed too much"
    if said >= 30 and wrote < 0.3 * said:
        return "Cleanup left too much out"
    return None
