import logging

from larkyn import logging_setup
from larkyn.config import app_data_dir

OLD_LOG = (
    "2026-06-11 09:00:00,000 INFO    larkyn.pipeline: Hotkey down — recording while held\n"
    "2026-06-11 09:00:05,000 INFO    larkyn.pipeline: Transcript: \"it's a zanzibar thing\"\n"
    "2026-06-11 09:00:06,000 INFO    larkyn.pipeline: Delivered (paste, 900ms): 'Zanzibar.'\n"
    "2026-06-11 09:00:07,000 ERROR   larkyn.pipeline: Pipeline failed\n")


def test_old_logs_can_be_cleared_of_dictated_text(monkeypatch):
    monkeypatch.setattr(logging_setup, "_CONFIGURED", False)
    folder = app_data_dir()
    (folder / "larkyn.log").write_text(OLD_LOG, encoding="utf-8")
    (folder / "larkyn.log.1").write_text(OLD_LOG, encoding="utf-8")
    (folder / "larkyn.log.2").write_text("nothing private\n", encoding="utf-8")
    root = logging.getLogger("larkyn")
    before = list(root.handlers)
    path = logging_setup.setup_logging()
    try:
        assert [p.name for p in logging_setup.logs_with_dictations()] == ["larkyn.log", "larkyn.log.1"]
        logging_setup.remove_dictations_from_logs()
        assert logging_setup.logs_with_dictations() == []
        root.info("still logging")
        text = path.read_text(encoding="utf-8")
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()
    assert "anzibar" not in text and "Pipeline failed" in text and "still logging" in text
    assert text.count("(removed)") == 2
