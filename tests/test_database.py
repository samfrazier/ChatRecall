# SPDX-License-Identifier: AGPL-3.0-only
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
    raw = database.connect(db_path)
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


# ---------------------------------------------------------------------------------------------- Rust core
def test_python_sqlite_is_refused_in_tests():
    """The guard in conftest is active, so the whole suite runs without Python's sqlite3 opening anything."""
    with pytest.raises(AssertionError, match="Python's sqlite3"):
        sqlite3.connect(":memory:")


def test_the_core_bundles_sqlite_with_fts5():
    from chatrecall import _core

    major, minor, _ = (int(x) for x in _core.sqlite_version().split("."))
    assert (major, minor) >= (3, 45)
    conn = open_database(":memory:")
    conn.execute("CREATE VIRTUAL TABLE temp.t USING fts5(x)")  # would fail without FTS5
    conn.close()


def test_a_write_lock_survives_another_connection_opening_and_closing(db_path):
    """R0 found that two SQLite copies in one process drop each other's locks. With one copy, they hold."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    conn = open_database(db_path)
    conn.execute("BEGIN IMMEDIATE")
    other = database.connect(db_path)  # opened and closed in the same process, while the write is open
    other.execute("SELECT COUNT(*) FROM conversations").fetchone()
    other.close()
    probe = (
        "import sys\n"
        "from chatrecall.core import database\n"
        "c = database.connect(sys.argv[1])\n"
        "c.execute('PRAGMA busy_timeout = 0')\n"
        "try:\n"
        "    c.execute('BEGIN IMMEDIATE')\n"
        "    print('GOT')\n"
        "except Exception as e:\n"
        "    print('BLOCKED', type(e).__name__)\n"
    )
    src = str(Path(__file__).resolve().parent.parent / "src")
    env = {**os.environ, "PYTHONPATH": src + os.pathsep + os.environ.get("PYTHONPATH", "")}
    out = subprocess.run([sys.executable, "-c", probe, str(db_path)], capture_output=True, text=True, env=env)
    assert out.stdout.strip() == "BLOCKED OperationalError", out.stdout + out.stderr
    conn.execute("ROLLBACK")
    conn.close()


def test_connection_behaves_like_sqlite3(db_path):
    conn = open_database(db_path)
    cur = conn.execute(
        "INSERT INTO conversations (source, source_id, title, first_seen_at, last_synced_at) VALUES (?, ?, ?, 0, 0)",
        ("jan", "a", "Hello"),
    )
    assert cur.rowcount == 1 and cur.lastrowid == 1
    row = conn.execute("SELECT id, source, title AS Title FROM conversations").fetchone()
    assert row[0] == 1 and row[-1] == "Hello" and row["title"] == "Hello" and row["SOURCE"] == "jan"
    assert row.keys() == ["id", "source", "Title"] and dict(row) == {
        "id": 1,
        "source": "jan",
        "Title": "Hello",
    }
    assert tuple(row) == (1, "jan", "Hello") and row[1:] == ("jan", "Hello") and len(row) == 3
    with pytest.raises(IndexError):
        row["missing"]
    assert conn.execute("SELECT 1 WHERE 0").fetchone() is None
    assert conn.execute("SELECT ?, ?, ?, ?", (None, 1.5, b"\x00", True)).fetchone()[:] == (
        None,
        1.5,
        b"\x00",
        1,
    )
    assert [r[0] for r in conn.execute("SELECT value FROM json_each('[1,2,3]')")] == [1, 2, 3]
    assert conn.execute("SELECT :a + :b", {"a": 2, "b": 3}).fetchone()[0] == 5
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO conversations (source, source_id, first_seen_at, last_synced_at) VALUES ('jan', 'a', 0, 0)"
        )
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("SELEKT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT ?", (1, 2))
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1; SELECT 2")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT ?", (object(),))
    assert not conn.in_transaction
    conn.execute("BEGIN")
    assert conn.in_transaction
    conn.execute("ROLLBACK")
    conn.close()
    conn.close()  # twice is fine
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")


def test_several_processes_opening_a_new_archive_at_once(tmp_path):
    """Two chat apps (or the service) starting ChatRecall together on a new archive: each waits its turn.

    Before, the version was read before taking the write lock, so two openers could both apply the same
    upgrade ("table ... already exists"). Seen in CI when the service and a test opened the archive together.
    """
    import os
    import subprocess
    import sys
    from pathlib import Path

    src = str(Path(__file__).resolve().parent.parent / "src")
    env = {**os.environ, "PYTHONPATH": src + os.pathsep + os.environ.get("PYTHONPATH", "")}
    code = (
        "import sys\n"
        "from chatrecall.core import database\n"
        "c = database.open_database(sys.argv[1])\n"
        "print(c.execute('PRAGMA user_version').fetchone()[0])\n"
    )
    for round_ in range(3):
        db = tmp_path / f"r{round_}" / "chatrecall.db"
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", code, str(db)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            for _ in range(6)
        ]
        results = [p.communicate(timeout=60) for p in procs]
        for (out, err), p in zip(results, procs, strict=True):
            assert p.returncode == 0, err
            assert out.strip() == str(SCHEMA_VERSION)
