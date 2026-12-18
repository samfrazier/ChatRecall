# SPDX-License-Identifier: AGPL-3.0-only
"""Step 2, sync-ready storage: the device ID, uids, and the change log (schema v7)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from chatrecall import _core, cli, packages
from chatrecall.core import Archive, database, open_database
from chatrecall.mcp import tools

JAN_FIXTURES = Path(__file__).parent / "fixtures" / "jan" / "data"
GARDEN = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def env(tmp_path, capsys):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(JAN_FIXTURES, data)
    db = tmp_path / "archive" / "chatrecall.db"

    def run(*args: str) -> str:
        assert cli.main(["--db", str(db), *args]) == 0
        return capsys.readouterr().out

    def log(since: int = 0) -> list[dict]:
        return json.loads(run("changes", "--json", "--since", str(since)))

    run.data, run.db, run.log = data, db, log
    run("sync", "--jan-dir", str(data))
    return run


def actions(rows: list[dict]) -> list[tuple[str, str]]:
    return [(r["kind"], r["action"]) for r in rows]


def test_a_sync_is_logged_once_and_a_repeat_sync_logs_nothing(env):
    rows = env.log()
    assert {r["kind"] for r in rows} == {"chat", "message"}
    assert all(r["action"] == "added" for r in rows)
    assert sum(r["kind"] == "chat" for r in rows) == 4
    assert sum(r["kind"] == "message" for r in rows) == 14
    # Every message row names its chat, and every row this device.
    chats = {r["uid"] for r in rows if r["kind"] == "chat"}
    assert {r["chat"] for r in rows} == chats
    assert len({r["device"] for r in rows}) == 1

    newest = rows[-1]["id"]
    env("sync", "--jan-dir", str(env.data))
    env("sync", "--jan-dir", str(env.data), "--full")
    assert env.log(newest) == []


def test_an_edit_in_the_app_is_logged(env):
    newest = env.log()[-1]["id"]
    path = env.data / "threads" / GARDEN / "messages.jsonl"
    path.write_text(
        path.read_text(encoding="utf-8").replace("on a schedule", "every morning"), encoding="utf-8"
    )
    env("sync", "--jan-dir", str(env.data))
    # The old text is kept as an earlier version (edited: superseded) and the new one is added.
    assert actions(env.log(newest)) == [("message", "edited"), ("message", "added")]


def test_the_changes_command(env):
    out = env("changes")
    assert out.startswith("This device: ")
    assert "added chat 1 (" in out
    assert "added 4 messages in chat 1 (" in out  # a run of messages is one line
    newest = env.log()[-1]["id"]
    assert f"Newest change: {newest}." in out
    assert "No changes after" in env("changes", "--since", str(newest))
    row = env.log()[0]
    assert set(row) == {"id", "device", "at", "kind", "uid", "chat", "action", "local_id", "chat_id"}
    assert (row["local_id"], row["chat_id"]) == (1, 1)


def test_deleting_a_chat_leaves_one_record_and_none_of_its_text(env):
    conn = open_database(env.db)
    archive = Archive(conn)
    words = " ".join(m.content for m in archive.messages(1)) + " " + archive.get_conversation_by_id(1).title
    uid = _core.archive_changes(conn)[0]["uid"]
    conn.close()
    newest = env.log()[-1]["id"]

    env("delete", "1", "--yes")
    rows = env.log(newest)
    assert actions(rows) == [("chat", "deleted")]
    assert rows[0]["uid"] == uid and rows[0]["local_id"] is None

    # Nothing in the log is text from the chat.
    conn = open_database(env.db)
    logged = " ".join(str(v) for r in _core.archive_changes(conn) for v in dict(r).values())
    conn.close()
    for word in {w for w in words.split() if len(w) > 3}:
        assert word not in logged
    assert "deleted a chat" in env("changes", "--since", str(newest))


def test_a_restored_chat_comes_back_as_a_new_item(env):
    env("delete", "1", "--yes")
    old = env.log()[-1]["uid"]
    env("restore", "1")
    newest = env.log()[-1]["id"]
    env("sync", "--jan-dir", str(env.data))
    rows = env.log(newest)
    assert rows[0]["kind"] == "chat" and rows[0]["action"] == "added"
    assert rows[0]["uid"] != old


def test_a_chat_gone_from_its_app_is_only_logged_when_the_archive_deletes_it(env):
    newest = env.log()[-1]["id"]
    shutil.rmtree(env.data / "threads" / GARDEN)
    env("sync", "--jan-dir", str(env.data))
    assert env.log(newest) == []  # kept in the archive: that's this device's own bookkeeping
    env("sync", "--jan-dir", str(env.data), "--mirror-deletions")
    assert actions(env.log(newest)) == [("chat", "deleted")]


def test_packages_saved_by_the_user_or_a_model_are_logged(archive):
    packages.save_user(archive.conn, "Garden", "Water on Sundays")
    ctx = tools.Context(conn_factory=lambda: archive.conn)
    assert "Saved" in tools.recall_save(ctx, {"name": "Bikes", "text": "Oil the chain"}, tools.CallStats())
    packages.approve(archive.conn, "Bikes")
    packages.delete(archive.conn, "Garden")
    rows = archive.changes()
    assert [(r["kind"], r["action"]) for r in rows] == [
        ("package", "added"),
        ("package", "added"),
        ("package", "edited"),
        ("package", "deleted"),
    ]
    assert rows[0]["uid"] == rows[3]["uid"]
    assert archive.latest_change() == rows[-1]["id"]


def test_upgrading_a_v6_archive_keeps_everything_and_starts_the_log(db_path, monkeypatch, archive):
    with monkeypatch.context() as m:
        m.setattr(database, "MIGRATIONS", database.MIGRATIONS[:6])
        m.setattr(database, "SCHEMA_VERSION", 6)
        old = db_path.parent / "old.db"
        conn = open_database(old)
        conn.execute(
            "INSERT INTO conversations (source, source_id, title, first_seen_at, last_synced_at)"
            " VALUES ('jan', 't1', 'Weekend trip', 0, 0)"
        )
        conn.execute(
            "INSERT INTO messages (conversation_id, key, revision, position, role, content, first_seen_at,"
            " content_hash) VALUES (1, 'a', 1, 0, 'user', 'Pack the tent', 0, 'h')"
        )
        conn.close()
    conn = open_database(old)
    a = Archive(conn)
    assert a.get_conversation_by_id(1).title == "Weekend trip"
    assert [m.content for m in a.messages(1)] == ["Pack the tent"]
    device = a.device_id()
    row = conn.execute("SELECT uid, device FROM messages").fetchone()
    assert len(row[0]) == 32 and row[1] == device
    assert a.changes() == []
    conn.close()


def test_moving_the_data_folder_keeps_the_device_id(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CHATRECALL_HOME", raising=False)
    jan = tmp_path / "Jan" / "data"
    shutil.copytree(JAN_FIXTURES, jan)
    assert cli.main(["sync", "--app", "jan", "--jan-dir", str(jan)]) == 0
    folder = _core.data_folder_default()
    conn = open_database(folder / "chatrecall.db")
    before = Archive(conn).device_id(), Archive(conn).changes()
    conn.close()
    target = tmp_path / "elsewhere"
    assert cli.main(["move", str(target)]) == 0
    conn = open_database(target / "chatrecall.db")
    after = Archive(conn).device_id(), Archive(conn).changes()
    conn.close()
    assert [dict(r) for r in after[1]] == [dict(r) for r in before[1]]
    assert after[0] == before[0]
    capsys.readouterr()
