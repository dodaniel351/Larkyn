import pytest

from larkyn.prompt.smart_commands import apply_smart_commands


def test_new_paragraph():
    out = apply_smart_commands("first point new paragraph second point")
    assert out == "First point\n\nSecond point"


def test_new_line():
    out = apply_smart_commands("item one new line item two")
    assert out == "Item one\nItem two"


def test_bullet_points():
    out = apply_smart_commands("todo list bullet point fix server bullet point email bob")
    assert out == "Todo list\n- Fix server\n- Email bob"


def test_undo_last_sentence():
    out = apply_smart_commands("The server is fine. The backup failed. scratch that The backup succeeded.")
    assert "failed" not in out
    assert "The backup succeeded." in out
    assert "The server is fine." in out


def test_plain_text_untouched():
    text = "Nothing special here."
    assert apply_smart_commands(text) == text


def test_empty():
    assert apply_smart_commands("") == ""


@pytest.mark.parametrize("text", [
    "We launched a new line of products in the spring.",
    "Please add a new line item for travel.",
    "Add new line items for travel and meals.",
    "The last bullet point is wrong.",
    "Their new paragraph was too long.",
    "I need to scratch that itch.",
])
def test_ordinary_sentences_are_left_alone(text):
    assert apply_smart_commands(text) == text


@pytest.mark.parametrize("said, wrote", [
    ("step one new line step two", "Step one\nStep two"),
    ("Hi team. New paragraph. The office is closed.", "Hi team.\n\nThe office is closed."),
    ("Is it ready? New line. Let me know.", "Is it ready?\nLet me know."),
    ("Apples. Next bullet point. Pears.", "Apples.\n- Pears."),
    ("Send it today, scratch that, send it tomorrow.", "send it tomorrow."),
])
def test_commands_with_pauses(said, wrote):
    assert apply_smart_commands(said) == wrote
