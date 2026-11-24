import sqlite3

import pytest

from chatrecall.core import database
from chatrecall.core.database import SCHEMA_VERSION, DatabaseError, open_database


def tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}


def test_creates_schema_and_folder(db_path):
    assert not db_path.parent.exists()
    conn = open_database(db_path)
    assert db_path.exists()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert {"conversations", "messages", "memory_items", "messages_fts"} <= tables(conn)
    conn.close()


def test_wal_and_foreign_keys(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_reopen_keeps_data_and_does_not_remigrate(db_path):
    conn = open_database(db_path)
    conn.execute(
        "INSERT INTO conversations (source, source_id, first_seen_at, last_synced_at) VALUES ('x', '1', 0, 0)"
    )
    conn.close()
    conn = open_database(db_path)
    assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
    assert database.migrate(conn) == SCHEMA_VERSION  # already current: nothing to do
    conn.close()


def test_refuses_newer_schema(db_path):
    conn = open_database(db_path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(DatabaseError, match="newer"):
        open_database(db_path)


def test_failed_migration_leaves_database_untouched(db_path, monkeypatch):
    bad = "CREATE TABLE half_done (x INTEGER); THIS IS NOT SQL;"
    monkeypatch.setattr(database, "MIGRATIONS", [bad])
    monkeypatch.setattr(database, "SCHEMA_VERSION", 1)
    with pytest.raises(sqlite3.Error):
        open_database(db_path)
    raw = sqlite3.connect(db_path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
    assert "half_done" not in tables(raw)
    raw.close()


def test_upgrades_v1_database_and_keeps_data(db_path, monkeypatch):
    with monkeypatch.context() as m:  # create a database as Phase 1 (schema v1) left it
        m.setattr(database, "MIGRATIONS", database.MIGRATIONS[:1])
        m.setattr(database, "SCHEMA_VERSION", 1)
        conn = open_database(db_path)
        conn.execute(
            "INSERT INTO conversations (source, source_id, first_seen_at, last_synced_at) VALUES ('x', '1', 0, 0)"
        )
        assert "sync_state" not in tables(conn)
        conn.close()
    conn = open_database(db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert {"sync_state", "sync_runs"} <= tables(conn)
    assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
    conn.close()


def test_fts_index_follows_updates_and_deletes(conn):
    conn.execute(
        "INSERT INTO conversations (id, source, source_id, first_seen_at, last_synced_at) VALUES (1, 'x', '1', 0, 0)"
    )
    conn.execute(
        "INSERT INTO messages (id, conversation_id, key, revision, position, role, content, first_seen_at,"
        " content_hash) VALUES (1, 1, '0', 1, 0, 'user', 'apples', 0, 'h')"
    )

    def hits(word):
        return conn.execute(
            "SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH ?", (word,)
        ).fetchone()[0]

    assert hits("apples") == 1
    conn.execute("UPDATE messages SET content = 'oranges' WHERE id = 1")
    assert (hits("apples"), hits("oranges")) == (0, 1)
    conn.execute("DELETE FROM messages WHERE id = 1")
    assert hits("oranges") == 0


def test_memory_database_works():
    conn = open_database(":memory:")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    conn.close()


def test_upgrades_v2_database_for_saved_packages(db_path, monkeypatch):
    with monkeypatch.context() as m:  # a database as Phases 2-4 (schema v2) left it
        m.setattr(database, "MIGRATIONS", database.MIGRATIONS[:2])
        m.setattr(database, "SCHEMA_VERSION", 2)
        conn = open_database(db_path)
        conn.execute(
            "INSERT INTO memory_items (title, body, created_at, updated_at) VALUES (' Garden Notes ', 'x', 0, 0)"
        )
        conn.close()
    conn = open_database(db_path)
    row = conn.execute("SELECT key, origin, approved_at FROM memory_items").fetchone()
    assert tuple(row) == ("garden notes", "user", None)
    with pytest.raises(sqlite3.IntegrityError):  # names are unique
        conn.execute(
            "INSERT INTO memory_items (title, body, created_at, updated_at, key) VALUES ('a', 'b', 0, 0, 'garden notes')"
        )
    conn.close()


def test_v4_splits_underscored_package_names(db_path, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(database, "MIGRATIONS", database.MIGRATIONS[:3])
        m.setattr(database, "SCHEMA_VERSION", 3)
        conn = open_database(db_path)
        conn.execute(
            "INSERT INTO memory_items (title, key, body, created_at, updated_at) VALUES ('A_B', 'a_b_c', 'x', 0, 0)"
        )
        conn.close()
    conn = open_database(db_path)
    assert conn.execute("SELECT key FROM memory_items").fetchone()[0] == "a b c"
    conn.close()
