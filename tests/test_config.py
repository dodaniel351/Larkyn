import json

import pytest

from larkyn.config import DEFAULT_ENDPOINT, DEFAULT_MODEL, AppConfig


def test_defaults_match_spec():
    cfg = AppConfig()
    assert cfg.llm.model == "gemma4:e2b-it-qat" == DEFAULT_MODEL
    assert cfg.llm.endpoint == DEFAULT_ENDPOINT
    assert cfg.llm.temperature == 0.2
    assert cfg.llm.top_p == 0.9
    assert cfg.llm.max_tokens == 4096
    assert cfg.output.mode == "paste"
    assert cfg.hotkey.toggle == "<ctrl>+<alt>+<space>"
    # spec vocabulary seeded
    assert "LibreNMS" in cfg.vocabulary


def test_round_trip(tmp_path):
    path = tmp_path / "config.json"
    cfg = AppConfig()
    cfg.output.mode = "clipboard"
    cfg.vocabulary.append("Custom Term")
    cfg.save(path)

    loaded = AppConfig.load(path)
    assert loaded.output.mode == "clipboard"
    assert "Custom Term" in loaded.vocabulary
    assert loaded.llm.model == "gemma4:e2b-it-qat"
    assert loaded.load_problem == ""
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["config.json"]


# --- a damaged file ---------------------------------------------------------
@pytest.mark.parametrize("text", ["{ not valid json", "[]", ""])
def test_damaged_config_is_kept_aside_and_reported(tmp_path, text):
    path = tmp_path / "config.json"
    path.write_text(text, encoding="utf-8")
    cfg = AppConfig.load(path)
    assert cfg.llm.model == "gemma4:e2b-it-qat"
    assert "default settings" in cfg.load_problem
    backup, = tmp_path.glob("config.damaged-*.json")
    assert backup.read_text(encoding="utf-8") == text and backup.name in cfg.load_problem
    # The next start is an ordinary one again.
    assert AppConfig.load(path).load_problem == ""
    assert len(list(tmp_path.glob("config.damaged-*.json"))) == 1


def test_a_file_that_cannot_be_read_right_now_is_left_alone(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    AppConfig(theme="light").save(path)

    def locked(*_args, **_options):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(type(path), "read_text", locked)
        assert AppConfig.load(path).load_problem
    assert AppConfig.load(path).theme == "light"


def test_one_bad_value_does_not_reset_the_others(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "version": 2, "theme": "light", "vocabulary": ["Phreesia", 42, "Graylog"],
        "output": {"raw_mode": True, "paste_delay_ms": "soon"},
        "llm": {"model": "my-model", "timeout_s": None},
    }), encoding="utf-8")
    cfg = AppConfig.load(path)
    assert cfg.theme == "light" and cfg.output.raw_mode and cfg.llm.model == "my-model"
    assert cfg.vocabulary == ["Phreesia", "Graylog"]
    assert cfg.llm.timeout_s == AppConfig().llm.timeout_s
    assert "reset" in cfg.load_problem


def test_file_saved_by_notepad_with_a_bom(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 2, "theme": "light"}), encoding="utf-8-sig")
    cfg = AppConfig.load(path)
    assert cfg.theme == "light" and not cfg.load_problem


# --- files from version 0.2.3 -----------------------------------------------
OLD = {"llm": {"provider": "ollama", "timeout_s": 120}, "output": {"paste_delay_ms": 120},
       "profile_default": "general"}


def test_old_defaults_move_to_the_new_ones(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(OLD), encoding="utf-8")
    cfg = AppConfig.load(path)
    assert cfg.llm.timeout_s == 30 and cfg.output.paste_delay_ms == 30
    assert cfg.profile_default == "general"  # an existing user keeps their style
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == AppConfig().version


def test_values_the_user_chose_stay(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"llm": {"timeout_s": 45}, "output": {"paste_delay_ms": 200}}),
                    encoding="utf-8")
    cfg = AppConfig.load(path)
    assert cfg.llm.timeout_s == 45 and cfg.output.paste_delay_ms == 200


def test_old_ollama_setup_moves_to_the_fast_connection(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"llm": {"provider": "openai"}}), encoding="utf-8")
    assert AppConfig.load(path).llm.provider == "openai"  # no local endpoint named
    path.write_text(json.dumps({"llm": {"provider": "openai", "endpoint": DEFAULT_ENDPOINT}}),
                    encoding="utf-8")
    assert AppConfig.load(path).llm.provider == "ollama"


# --- files from version 0.4.0, where every writing style had an AI of its own ------
@pytest.mark.parametrize("old, ai, exceptions", [
    ({}, "this_pc", {}),
    ({"chat": "exact"}, "this_pc", {"chat": "exact"}),
    (dict.fromkeys(["general", "email", "chat", "technical", "meeting_notes", "exec_summary",
                    "it_ops", "letters"], "chatgpt"), "chatgpt", {}),
    ({"email": "chatgpt", "chat": "exact", "clinical": "exact"}, "chatgpt",
     {"chat": "exact", "clinical": "exact"} | dict.fromkeys(
         ["general", "technical", "meeting_notes", "exec_summary", "it_ops", "letters"], "this_pc")),
])
def test_one_choice_instead_of_one_for_every_style(tmp_path, old, ai, exceptions):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 2, "custom_profiles": {"letters": "Formal."},
                                "style_ai": old}), encoding="utf-8")
    for cfg in (AppConfig.load(path), AppConfig.load(path)):  # and again at the next start
        assert cfg.ai == ai and not cfg.load_problem and cfg.version == 3
        assert {style: cfg.ai_for(style) for style in exceptions} == exceptions
        assert cfg.ai_for("clinical") in ("this_pc", "exact")
        others = {"general", "email", "chat", "letters"} - set(exceptions)
        assert {cfg.ai_for(style) for style in others} == {ai}
