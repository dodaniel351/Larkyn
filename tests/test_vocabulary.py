import pytest

from larkyn.prompt.vocabulary import (
    enforce_vocabulary,
    normalize_terms,
    vocabulary_clause,
)


def test_empty_returns_blank():
    assert vocabulary_clause([]) == ""
    assert vocabulary_clause(["", "   "]) == ""


def test_dedup_case_insensitive_preserves_first_spelling():
    assert normalize_terms(["LibreNMS", "librenms", " LibreNMS "]) == ["LibreNMS"]


def test_clause_lists_all_terms():
    clause = vocabulary_clause(["eClinicalWorks", "Phreesia"])
    assert "eClinicalWorks" in clause
    assert "Phreesia" in clause
    assert "exactly as written" in clause


def test_clause_instructs_correction_of_mishearings():
    clause = vocabulary_clause(["LibreNMS"])
    assert "replace it with the exact term" in clause


def test_enforce_fixes_single_char_mishearing():
    assert enforce_vocabulary("errors in Greylog again", ["Graylog"]) == "errors in Graylog again"


def test_enforce_fixes_split_and_char_mishearing():
    out = enforce_vocabulary("the Libra NMS server is down", ["LibreNMS"])
    assert "LibreNMS" in out
    assert "Libra NMS" not in out


def test_enforce_fixes_casing():
    assert enforce_vocabulary("check librenms now", ["LibreNMS"]) == "check LibreNMS now"


def test_enforce_leaves_unrelated_words_alone():
    assert enforce_vocabulary("we deployed the library today", ["LibreNMS"]) == \
        "we deployed the library today"


def test_enforce_handles_empty():
    assert enforce_vocabulary("hello", []) == "hello"
    assert enforce_vocabulary("", ["LibreNMS"]) == ""


@pytest.mark.parametrize("text", [
    "There is no Phreesia record.",
    "Is it on Phreesia or not?",
    "I do not have a LibreNMS login.",
    "The gray fog was thick.",
    "We are not open today.",
    "The library was free this year.",
])
def test_enforce_never_eats_neighbouring_words(text):
    terms = ["Phreesia", "LibreNMS", "Graylog", "OpenWebUI", "eClinicalWorks"]
    assert enforce_vocabulary(text, terms) == text


@pytest.mark.parametrize("heard, meant", [
    ("open the freesia portal", "open the Phreesia portal"),
    ("check Libra NMS, then gray log.", "check LibreNMS, then Graylog."),
    ("e clinical works is slow", "eClinicalWorks is slow"),
    ("two OpenWeb UIs", "two OpenWebUIs"),
    ("search the gray logs", "search the Graylogs"),
    ("restart Libre MMS", "restart LibreNMS"),
    ("Freesia's portal", "Phreesia's portal"),
])
def test_enforce_fixes_common_mishearings(heard, meant):
    terms = ["Phreesia", "LibreNMS", "Graylog", "OpenWebUI", "eClinicalWorks"]
    assert enforce_vocabulary(heard, terms) == meant


def test_enforce_handles_accents():
    assert enforce_vocabulary("ask jose and zoe", ["José", "Zoë"]) == "ask José and Zoë"
