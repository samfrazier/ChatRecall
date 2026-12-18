# SPDX-License-Identifier: AGPL-3.0-only
"""A deleted chat is gone everywhere ChatRecall put it, stays gone, and its ID is never used again.

Found while planning Phase 6: deleting a chat could leave its text in readable copies or exports, skip
the erase step, come back on the next sync, or pass its ID on to another chat."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
from pathlib import Path

import pytest

from chatrecall import cli, copies, packages, where
from chatrecall.core import Archive, database, open_database
from chatrecall.mcp import tools

from conftest import conv, msgs

JAN_FIXTURES = Path(__file__).parent / "fixtures" / "jan" / "data"
SECRET = "zanzibarquokka"


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "data" / "chatrecall.db"
    conn = open_database(db)
    archive = Archive(conn)
    for key, text in (("a", "ordinary words"), ("b", f"my {SECRET} note")):
        archive.sync_conversation(conv(key, source="jan", title=f"Lantern {key}"), msgs(text, "ok"))

    def run(*args: str) -> int:
        return cli.main(["--db", str(db), *args])

    run.db, run.conn, run.archive, run.root = db, conn, archive, tmp_path / "data"
    run.copies, run.exports = copies.folder_for(db), where.exports_folder(db)
    run.export = lambda cid, fmt="md": tools.recall_export(
        tools.Context(conn_factory=lambda: conn, db_path=db), {"id": cid, "format": fmt}, tools.CallStats()
    )
    yield run
    conn.close()


def holding_secret(root: Path) -> list[str]:
    return sorted(p.name for p in root.rglob("*") if p.is_file() and SECRET.encode() in p.read_bytes())


# ------------------------------------------------------------------------------------------- copies
@pytest.mark.parametrize("on", [True, False])
def test_the_copy_goes_whether_copies_are_on_or_off(env, on):
    copies.turn_on(env.conn, env.copies)
    if not on:
        copies.turn_off(env.conn, env.copies)
    assert env("delete", "2", "--yes") == 0
    assert holding_secret(env.root) == []
    assert len(list(env.copies.glob("*/*.md"))) == 1  # the other chat's copy stays


def test_mirrored_deletions_remove_copies_while_copies_are_off(tmp_path):
    data, db = tmp_path / "Jan" / "data", tmp_path / "d" / "chatrecall.db"
    shutil.copytree(JAN_FIXTURES, data)
    run = lambda *a: cli.main(["--db", str(db), *a])  # noqa: E731
    run("sync", "--jan-dir", str(data))
    run("copies", "on")
    run("copies", "off")
    shutil.rmtree(sorted(p for p in (data / "threads").iterdir() if p.is_dir())[0])
    before = len(list(copies.folder_for(db).glob("*/*.md")))
    assert run("sync", "--jan-dir", str(data), "--mirror-deletions") == 0
    assert len(list(copies.folder_for(db).glob("*/*.md"))) == before - 1


@contextlib.contextmanager
def locked(path: Path):
    """Make ``path`` impossible to delete, as a program holding it open would: on Windows by keeping it open,
    elsewhere by making its folder read-only."""
    if os.name == "nt":
        with open(path, "rb"):
            yield
        return
    folder = path.parent
    mode = folder.stat().st_mode
    folder.chmod(0o500)
    try:
        yield
    finally:
        folder.chmod(mode)


def test_a_failing_copy_never_stops_the_erase(env, capsys):
    copies.turn_on(env.conn, env.copies)
    copy = next(env.copies.glob("*/*(2).md"))
    with locked(copy):
        assert env("delete", "2", "--yes") == 1  # says so instead of reporting success
        assert "copy" in capsys.readouterr().err
        assert env.archive.get_conversation_by_id(2) is None
        for f in env.db.parent.glob("chatrecall.db*"):
            assert SECRET.encode() not in f.read_bytes()
    copies.prune(env.conn, env.copies)  # retried on the next save
    assert holding_secret(env.root) == []


def test_delete_says_when_the_erase_was_blocked(env, capsys):
    other = database.connect(env.db)  # e.g. a chat app's server in mid-read
    other.execute("BEGIN")
    other.execute("SELECT COUNT(*) FROM messages").fetchone()
    assert env("delete", "2", "--yes") == 1
    assert "still be in the database files" in capsys.readouterr().err
    assert env("erase") == 1
    other.execute("ROLLBACK")
    other.close()
    assert env("erase") == 0
    for f in env.db.parent.glob("chatrecall.db*"):
        assert SECRET.encode() not in f.read_bytes()


def test_off_remove_counts_only_our_files(env, capsys, monkeypatch):
    copies.turn_on(env.conn, env.copies)
    (env.copies / "Jan" / "my own notes.md").write_text("mine", encoding="utf-8")
    monkeypatch.setattr("sys.stdin", io.StringIO("no\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    assert env("copies", "off", "--remove") == 1
    assert "Delete the 2 readable copies" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------ exports
def test_exports_are_listed_and_kept_unless_asked(env, capsys):
    env.export(2)
    env.export(2, "json")
    env.export(1)
    assert env("delete", "2", "--yes") == 0
    out = capsys.readouterr().out
    assert out.count("Lantern b (2)") == 2 and "Lantern a" not in out
    assert len(list(env.exports.iterdir())) == 3


def test_exports_go_when_asked(env):
    env.export(2)
    env.export(2, "json")
    env.export(1)
    assert env("delete", "2", "--yes", "--files") == 0
    assert holding_secret(env.root) == [] and len(list(env.exports.iterdir())) == 1


def test_delete_asks_about_files(env, monkeypatch):
    env.export(2)
    monkeypatch.setattr("sys.stdin", io.StringIO("yes\nyes\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    assert env("delete", "2") == 0
    assert holding_secret(env.root) == []


def test_a_renamed_copy_is_found_by_its_contents(env, capsys):
    copies.turn_on(env.conn, env.copies)
    path = next(env.copies.glob("*/*(2).md"))
    path.rename(path.with_name("renamed in Finder.md"))
    copies.refresh(env.conn, env.copies)
    assert env("delete", "2", "--yes") == 0
    assert "renamed in Finder.md" in capsys.readouterr().out  # the user's file now: listed, not deleted
    assert holding_secret(env.root) == ["renamed in Finder.md"]


def test_files_holding_other_chats_or_only_mentioning_this_one_are_never_deleted(env, capsys):
    env.exports.mkdir()
    both = env.exports / "both.json"
    chats = [{"source": "jan", "source_id": s, "messages": []} for s in ("a", "b")]
    both.write_text(json.dumps({"chatrecall_export": 1, "conversations": chats}), encoding="utf-8")
    quote = env.exports / "quote.md"
    quote.write_text(
        "# Notes\n\nI saw this:\n\n- App: Jan (chat ID `b`)\n- ChatRecall ID: 2\n", encoding="utf-8"
    )
    assert env("export", "1", "2", "-o", str(env.exports / "two.md")) == 0
    assert env("delete", "2", "--yes", "--files") == 0
    assert both.exists() and quote.exists() and (env.exports / "two.md").exists()
    out = capsys.readouterr().out
    assert "both.json" in out and "two.md" in out and "quote.md" not in out


def test_packages_built_from_the_chat_are_named(env, capsys):
    packages.save_user(env.conn, "lantern plan", "text", sources=[2])
    packages.save_user(env.conn, "other plan", "text", sources=[1])
    assert env("delete", "2", "--yes") == 0
    out = capsys.readouterr().out
    assert "lantern plan" in out and "other plan" not in out


# -------------------------------------------------------------------------------------- stays deleted
@pytest.fixture
def jan(tmp_path):
    data, db = tmp_path / "Jan" / "data", tmp_path / "d" / "chatrecall.db"
    shutil.copytree(JAN_FIXTURES, data)

    def run(*args):
        return cli.main(["--db", str(db), *args])

    run.sync = lambda *a: run("sync", "--jan-dir", str(data), *a)
    run.sync()
    run.conn = open_database(db)
    run.ids = lambda: {r[0] for r in run.conn.execute("SELECT source_id FROM conversations")}
    run.data = data
    yield run
    run.conn.close()


def test_a_deleted_chat_stays_deleted_until_restored(jan, capsys):
    before = jan.ids()
    sid = jan.conn.execute("SELECT source_id FROM conversations WHERE id = 1").fetchone()[0]
    jan("delete", "1", "--yes")
    for extra in ((), ("--full",)):
        jan.sync(*extra)
        assert jan.ids() == before - {sid}
    assert "you deleted" in capsys.readouterr().out
    assert jan("restore") == 0  # lists them
    assert "1" in capsys.readouterr().out
    assert jan("restore", "1") == 0
    jan.sync()
    assert jan.ids() == before
    assert jan("restore", "1") == 1


def test_only_ids_are_remembered_about_a_deleted_chat(env):
    env("delete", "2", "--yes")
    row = dict(env.conn.execute("SELECT * FROM forgotten_chats").fetchone())
    assert set(row) == {"source", "source_id", "conversation_id", "deleted_at"}


def test_a_save_already_under_way_cant_bring_it_back(env):
    """Another process read the chat before the delete and saves it after."""
    from chatrecall.core.archive import ForgottenChat

    other = Archive(open_database(env.db))
    env("delete", "2", "--yes")
    with pytest.raises(ForgottenChat):
        other.sync_conversation(conv("b", source="jan", title="Lantern b"), msgs(SECRET))
    other.conn.close()
    assert env.archive.get_conversation("jan", "b") is None


def test_a_mirrored_deletion_is_not_remembered(jan):
    """The app deleted it, not the user: if it returns (a restored backup), it's saved again."""
    thread = sorted(p for p in (jan.data / "threads").iterdir() if p.is_dir())[0]
    keep = jan.data.parent / "backup"
    shutil.copytree(thread, keep)
    shutil.rmtree(thread)
    jan.sync("--mirror-deletions")
    assert thread.name not in jan.ids()
    shutil.copytree(keep, thread)
    jan.sync()
    assert thread.name in jan.ids()


# ---------------------------------------------------------------------------------------- permanent IDs
def test_ids_are_never_reused(env):
    env("delete", "2", "--yes")
    r = env.archive.sync_conversation(conv("c", source="jan", title="Lantern c"), msgs("x"))
    assert r.conversation_id == 3
    env("delete", "3", "--yes")
    env("delete", "1", "--yes")
    assert env.archive.sync_conversation(conv("d", source="jan"), msgs("x")).conversation_id == 4


def test_upgrade_keeps_ids_that_only_copies_or_packages_still_mention(tmp_path, monkeypatch):
    db = tmp_path / "chatrecall.db"
    with monkeypatch.context() as m:
        m.setattr(database, "MIGRATIONS", database.MIGRATIONS[:5])
        m.setattr(database, "SCHEMA_VERSION", 5)
        c = open_database(db)
        c.execute(
            "INSERT INTO conversations (id, source, source_id, first_seen_at, last_synced_at) VALUES (4,'jan','a',0,0)"
        )
        c.execute("INSERT INTO readable_copies VALUES (7, 'Jan/x (7).md', 's')")
        c.execute(
            "INSERT INTO memory_items (title, key, body, created_at, updated_at, source_message_ids)"
            " VALUES ('p', 'p', 'b', 0, 0, '[9]')"
        )
        c.close()
    c = open_database(db)
    assert Archive(c).sync_conversation(conv("new", source="jan"), msgs("x")).conversation_id == 10
    c.close()


def test_odd_files_in_the_folders_dont_break_a_delete(env, capsys):
    env.exports.mkdir()
    (env.exports / "null.json").write_text('{"conversations": null}', encoding="utf-8")
    (env.exports / "binary.md").write_bytes(b"\xff\xfe\x00")
    assert env("delete", "2", "--yes") == 0
    assert "Couldn't check" in capsys.readouterr().out


def test_end_of_input_at_the_files_question_keeps_them(env, monkeypatch):
    env.export(2)
    monkeypatch.setattr("sys.stdin", io.StringIO("yes\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    assert env("delete", "2") == 0
    assert len(list(env.exports.iterdir())) == 1
