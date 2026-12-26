import datetime
import sqlite3

from larkyn.core.interfaces import Session
from larkyn.history.store import SqliteHistoryStore


def _session(raw: str, rewritten: str, profile: str = "general") -> Session:
    return Session(
        timestamp=datetime.datetime.now().isoformat(timespec="seconds"),
        profile=profile,
        raw_transcript=raw,
        rewritten=rewritten,
        duration_ms=100,
        model="gemma4:e2b-it-qat",
        output_mode="paste",
    )


def test_add_and_recent(tmp_path):
    store = SqliteHistoryStore(tmp_path / "h.db")
    sid = store.add(_session("hello there", "Hello there."))
    assert sid >= 1
    recent = store.recent(10)
    assert len(recent) == 1
    assert recent[0].rewritten == "Hello there."
    assert recent[0].model == "gemma4:e2b-it-qat"


def test_fts_search(tmp_path):
    store = SqliteHistoryStore(tmp_path / "h.db")
    store.add(_session("the backup job failed", "The backup job failed again."))
    store.add(_session("lunch plans", "Let's grab lunch at noon."))

    hits = store.search("backup")
    assert len(hits) == 1
    assert "backup" in hits[0].rewritten.lower()

    # prefix match
    assert len(store.search("lun")) == 1
    # empty query falls back to recent (all rows)
    assert len(store.search("   ")) == 2


WORDS = (b"zanzibar", b"quokkas", b"marmalade")


def _left_in_file(path) -> list:
    data = path.read_bytes().lower()
    return [w for w in WORDS if w in data]


def _add_secret(store) -> int:
    for i in range(50):
        store.add(_session(f"filler {i}", f"Filler {i}."))
    row = store.add(_session("the zanzibar quokkas", "The Zanzibar quokkas like marmalade."))
    for i in range(5):
        store.add(_session(f"later {i}", f"Later {i}."))
    return row


def test_deleted_words_are_gone_from_the_file(tmp_path):
    path = tmp_path / "h.db"
    store = SqliteHistoryStore(path)
    row = _add_secret(store)
    assert _left_in_file(path)
    store.delete(row)
    assert _left_in_file(path) == []
    assert store.count() == 55 and len(store.search("filler")) == 50


_OLD_SCHEMA = """
CREATE TABLE sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, profile TEXT NOT NULL,
    raw_transcript TEXT NOT NULL, rewritten TEXT NOT NULL, duration_ms INTEGER NOT NULL,
    model TEXT NOT NULL, output_mode TEXT NOT NULL);
CREATE VIRTUAL TABLE sessions_fts
USING fts5(raw_transcript, rewritten, content='sessions', content_rowid='id');
CREATE TRIGGER sessions_ai AFTER INSERT ON sessions BEGIN
    INSERT INTO sessions_fts(rowid, raw_transcript, rewritten)
    VALUES (new.id, new.raw_transcript, new.rewritten); END;
CREATE TRIGGER sessions_ad AFTER DELETE ON sessions BEGIN
    INSERT INTO sessions_fts(sessions_fts, rowid, raw_transcript, rewritten)
    VALUES ('delete', old.id, old.raw_transcript, old.rewritten); END;
"""


def test_history_from_an_older_version(tmp_path):
    path = tmp_path / "h.db"
    old = sqlite3.connect(path)
    old.executescript(_OLD_SCHEMA)
    insert = ("INSERT INTO sessions (timestamp, profile, raw_transcript, rewritten, duration_ms, "
              "model, output_mode) VALUES ('2026-01-01T10:00:00', 'general', ?, ?, 1, 'm', 'paste')")
    old.execute(insert, ("keep this", "Keep this."))
    old.execute(insert, ("dictated in raw mode", "dictated in raw mode"))
    old.execute(insert, ("zanzibar quokkas", "Marmalade."))
    old.commit()
    old.execute("DELETE FROM sessions WHERE id = 3")
    old.commit()
    old.close()
    assert _left_in_file(path)  # the old version left the words behind

    store = SqliteHistoryStore(path)
    assert _left_in_file(path) == []
    assert [s.rewritten for s in store.search("keep")] == ["Keep this."]
    assert [s.rewritten for s in store.search("dictated")] == ["dictated in raw mode"]
    # It named the AI model for every entry, also when no AI was used.
    assert [(s.model, s.app) for s in store.recent()] == [("", ""), ("m", "")]
    store.add(_session("new", "New."))
    assert store.count() == 3


def test_update_keeps_the_transcript_and_the_search_in_step(tmp_path):
    store = SqliteHistoryStore(tmp_path / "h.db")
    session = _session("raw words", "raw words")
    session.model, session.app = "", "Notepad"
    store.add(session)
    session.rewritten, session.model = "Polished sentence.", "gemma"
    store.update(session)
    saved = store.search("polished")[0]
    assert (saved.raw_transcript, saved.rewritten, saved.model, saved.app) == \
        ("raw words", "Polished sentence.", "gemma", "Notepad")
