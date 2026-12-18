# SPDX-License-Identifier: AGPL-3.0-only
"""Readable copies (`chatrecall copies on`) and the opt-in recall_export tool."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

from chatrecall import cli, copies, where
from chatrecall.core import open_database
from chatrecall.mcp import tools
from chatrecall.mcp.protocol import ToolError
from chatrecall.mcp.server import Saver, build_server

from conftest import conv, msgs

DAY = 1_767_268_800_000  # 2026-01-01 12:00 UTC: the same date in nearly every time zone


@pytest.fixture
def folder(db_path):
    return copies.folder_for(db_path)


@pytest.fixture
def two_chats(archive):
    archive.sync_conversation(
        conv("j1", source="jan", title="Garden script", created_at=DAY),
        msgs("Write a garden watering script.", "Use pin 17 and water at 6am."),
    )
    archive.sync_conversation(
        conv("l1", source="lmstudio", title="Bread: rye/wheat?", created_at=DAY),
        msgs("Rye or wheat for sourdough?", "Start with wheat."),
    )
    return archive


def files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.glob("*/*.md"))


# ------------------------------------------------------------------------------------------- copies
def test_off_by_default(two_chats, folder):
    assert not copies.is_on(two_chats.conn)
    assert copies.refresh(two_chats.conn, folder).written == 0
    assert not folder.exists()


def test_on_writes_one_readable_file_per_chat(two_chats, folder):
    done = copies.turn_on(two_chats.conn, folder)
    assert (done.written, done.total) == (2, 2)
    assert files(folder) == [
        "Jan/2026-01-01 Garden script (1).md",
        "LM Studio/2026-01-01 Bread rye wheat (2).md",
    ]
    text = (folder / "Jan/2026-01-01 Garden script (1).md").read_text(encoding="utf-8")
    assert text.startswith("# Garden script") and "Use pin 17 and water at 6am." in text
    assert folder.name.endswith(".noindex")  # Spotlight skips it
    assert not list(folder.rglob("*.tmp"))


def test_unchanged_chats_are_not_rewritten(two_chats, folder):
    copies.turn_on(two_chats.conn, folder)
    path = folder / "Jan/2026-01-01 Garden script (1).md"
    before = path.stat().st_mtime_ns
    assert copies.refresh(two_chats.conn, folder).written == 0
    assert path.stat().st_mtime_ns == before


def test_a_chat_reread_while_a_reply_streams_is_not_rewritten(two_chats, folder):
    """Apps rewrite a chat's file many times while a reply streams in; each round re-reads it."""
    copies.turn_on(two_chats.conn, folder)
    path = folder / "Jan/2026-01-01 Garden script (1).md"
    before = path.stat().st_mtime_ns
    for _ in range(3):
        two_chats.sync_conversation(
            conv("j1", source="jan", title="Garden script", created_at=DAY),
            msgs("Write a garden watering script.", "Use pin 17 and water at 6am."),
        )
        assert copies.refresh(two_chats.conn, folder).written == 0
    assert path.stat().st_mtime_ns == before


def test_changes_renames_and_deletions_follow_the_archive(two_chats, folder):
    a, c = two_chats, two_chats.conn
    copies.turn_on(c, folder)
    # A new message.
    a.sync_conversation(
        conv("j1", source="jan", title="Garden script", created_at=DAY),
        msgs("Write a garden watering script.", "Use pin 17 and water at 6am.", "And skip rainy days?"),
    )
    assert copies.refresh(c, folder).written == 1
    assert "skip rainy days" in (folder / "Jan/2026-01-01 Garden script (1).md").read_text(encoding="utf-8")
    # A rename (here: into local incognito mode; copies keep incognito chats, they're the user's files).
    a.sync_conversation(
        conv("j1", source="jan", title="🕶 Garden script", created_at=DAY),
        msgs("Write a garden watering script.", "Use pin 17 and water at 6am.", "And skip rainy days?"),
    )
    copies.refresh(c, folder)
    assert "Jan/2026-01-01 🕶 Garden script (1).md" in files(folder)
    assert "Jan/2026-01-01 Garden script (1).md" not in files(folder)
    # Deleted in the app: kept, and marked.
    a.mark_source_deleted("lmstudio", "l1")
    copies.refresh(c, folder)
    assert "Deleted in LM Studio" in (folder / "LM Studio/2026-01-01 Bread rye wheat (2).md").read_text(
        encoding="utf-8"
    )
    # Deleted from the archive: the copy goes, and the empty app folder with it.
    a.delete_conversation(2)
    assert copies.refresh(c, folder).removed == 1
    assert files(folder) == ["Jan/2026-01-01 🕶 Garden script (1).md"]
    assert not (folder / "LM Studio").exists()


def test_a_removed_copy_comes_back(two_chats, folder):
    copies.turn_on(two_chats.conn, folder)
    (folder / "Jan/2026-01-01 Garden script (1).md").unlink()
    assert copies.refresh(two_chats.conn, folder).written == 1
    assert len(files(folder)) == 2


def test_off_keeps_files_and_remove_deletes_only_ours(two_chats, folder):
    c = two_chats.conn
    copies.turn_on(c, folder)
    mine = folder / "Jan" / "my notes.md"
    mine.write_text("the user's own file", encoding="utf-8")
    assert copies.turn_off(c, folder) == 0
    assert len(files(folder)) == 3 and not copies.is_on(c)
    two_chats.sync_conversation(conv("j2", source="jan", title="New"), msgs("hi", "hello"))
    assert copies.refresh(c, folder).written == 0  # off: no longer updated
    assert copies.turn_off(c, folder, remove=True) == 2
    assert files(folder) == ["Jan/my notes.md"]  # the user's file is left alone


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("../../etc/passwd", "etc passwd"),
        ('a<b>c:"d"|e?f*g\\h', "a b c d e f g h"),
        ("  ...  ", "Untitled"),
        (None, "Untitled"),
        ("x" * 200, "x" * 80),
        ("Line\nbreak\ttab", "Line break tab"),
    ],
)
def test_file_names_are_safe(title, expected):
    assert copies.safe_name(title) == expected


def test_where_reports_copies(two_chats, db_path, folder):
    info = where.describe(db_path, two_chats.conn)
    assert not info.copies_on and "Readable copies: off" in where.as_text(info)
    copies.turn_on(two_chats.conn, folder)
    info = where.describe(db_path, two_chats.conn)
    assert (info.copies_on, info.copies_files) == (True, 2)
    assert f"Readable copies: {folder} (2 Markdown files" in where.as_text(info)


# ---------------------------------------------------------------------------------------------- CLI
FIXTURES = Path(__file__).parent / "fixtures" / "jan"


@pytest.fixture
def env(tmp_path):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(FIXTURES / "data", data)
    db = tmp_path / "archive" / "chatrecall.db"

    def run(*args: str) -> int:
        return cli.main(["--db", str(db), *args])

    run.data, run.db = data, db
    return run


def test_cli_copies_on_sync_delete_off(env, capsys):
    folder = copies.folder_for(env.db)
    assert env("sync", "--jan-dir", str(env.data)) == 0
    assert not folder.exists()
    assert env("copies", "on") == 0
    assert "Readable copies are on: 4 chats" in capsys.readouterr().out
    assert len(files(folder)) == 4
    assert env("delete", "1", "--yes") == 0
    assert len(files(folder)) == 3
    capsys.readouterr()
    assert env("copies") == 0
    assert "Readable copies: on; 3 files" in capsys.readouterr().out
    assert env("copies", "off", "--remove") == 1  # needs confirmation outside a terminal
    assert "--yes" in capsys.readouterr().err
    assert env("copies", "off", "--remove", "--yes") == 0
    assert files(folder) == [] and not folder.exists()


def test_cli_sync_writes_copies_when_on(env, capsys):
    env("copies", "on")  # before anything is saved
    capsys.readouterr()
    assert env("sync", "--jan-dir", str(env.data)) == 0
    assert "Readable copies: 4 written, 0 removed" in capsys.readouterr().out
    assert len(files(copies.folder_for(env.db))) == 4


def test_two_savers_keep_one_copy_per_chat(db_path, tmp_path):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(FIXTURES / "data", data)
    c = open_database(db_path)
    copies.turn_on(c, copies.folder_for(db_path))
    savers = [Saver(db_path, data, interval=0.01) for _ in range(2)]
    for s in savers:
        s.start()
    try:
        deadline = time.monotonic() + 10
        while not all(s.rounds >= 5 for s in savers) and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        for s in savers:
            s.stop()
    folder = copies.folder_for(db_path)
    assert len(files(folder)) == 4 and not list(folder.rglob("*.tmp"))
    c.close()


# ------------------------------------------------------------------------------------- recall_export
def export(archive, db_path, **args):
    ctx = tools.Context(
        conn_factory=lambda: archive.conn,
        enabled=tools.ALL_TOOLS + ("recall_export",),
        db_path=db_path,
        now_ms=lambda: DAY,
    )
    return tools.recall_export(ctx, args, tools.CallStats())


def test_export_is_opt_in_and_marked_as_writing(archive, db_path):
    names = [t.name for t in build_server(lambda: archive.conn).tools.values()]
    assert "recall_export" not in names
    server = build_server(lambda: archive.conn, enabled=("recall_search", "recall_export"), db_path=db_path)
    assert server.tools["recall_export"].annotations["readOnlyHint"] is False


def test_export_writes_a_new_file_in_the_exports_folder(two_chats, db_path):
    out = export(two_chats, db_path, id=1)
    folder = where.exports_folder(db_path)
    path = folder / "2026-01-01 Garden script (1).md"
    assert str(path) in out and "Give the user this path exactly" in out and "looked up" not in out
    assert "Use pin 17" in path.read_text(encoding="utf-8")
    # Never overwrites: a second export gets a new name.
    out = export(two_chats, db_path, id="Chat 1")
    assert str(folder / "2026-01-01 Garden script (1) (2).md") in out
    # JSON, named from the chat's own title, never from the model.
    out = export(two_chats, db_path, id=2, format="json")
    doc = json.loads((folder / "2026-01-01 Bread rye wheat (2).json").read_text(encoding="utf-8"))
    assert doc["conversations"][0]["title"] == "Bread: rye/wheat?"
    assert sorted(p.name for p in folder.iterdir()) == [
        "2026-01-01 Bread rye wheat (2).json",
        "2026-01-01 Garden script (1) (2).md",
        "2026-01-01 Garden script (1).md",
    ]


def test_export_errors(two_chats, db_path):
    two_chats.sync_conversation(conv("j9", source="jan", title="🕶 Private"), msgs("secret", "ok"))
    with pytest.raises(ToolError, match="incognito"):
        export(two_chats, db_path, id=3)
    with pytest.raises(ToolError, match="no saved chat with ID 99"):
        export(two_chats, db_path, id=99)
    with pytest.raises(ToolError, match="`id` is required"):
        export(two_chats, db_path)
    with pytest.raises(ToolError, match="md or json"):
        export(two_chats, db_path, id=1, format="../x")
    assert not where.exports_folder(db_path).exists()


def test_the_chat_being_asked_in_is_not_a_past_chat(two_chats, db_path):
    """Jan titles a new chat after its first question, so "give me the file for my bread chat" found the
    chat it was asked in, and the model exported that, even with a half-written reply saved after it."""
    from chatrecall.core import MessageIn

    two_chats.sync_conversation(
        conv("j3", source="jan", title="Export my bread chat", created_at=DAY),
        [
            MessageIn(
                key="0",
                position=0,
                role="user",
                content="Give me the file for my bread chat.",
                created_at=DAY - 5_000,
            ),
            # Jan saves the reply while it's being written, between tool calls (seen 2026-11-24).
            MessageIn(
                key="1", position=1, role="assistant", content="Let me search.", created_at=DAY - 1_000
            ),
        ],
    )
    ctx = tools.Context(
        conn_factory=lambda: two_chats.conn,
        enabled=tools.ALL_TOOLS + ("recall_export",),
        db_path=db_path,
        now_ms=lambda: DAY,
    )
    listed = tools.recall_list(ctx, {"title": "bread"}, tools.CallStats())
    assert "Chat 2:" in listed and "Chat 3:" not in listed
    assert "No saved chats" in tools.recall_list(ctx, {"title": "export"}, tools.CallStats())
    with pytest.raises(ToolError, match="happening right now"):
        export(two_chats, db_path, id=3)
    # Once answered (or older than two minutes), it's an ordinary saved chat.
    later = tools.Context(conn_factory=lambda: two_chats.conn, db_path=db_path, now_ms=lambda: DAY + 200_000)
    assert "Chat 3:" in tools.recall_list(later, {"title": "export"}, tools.CallStats())


def test_lmstudio_chats_saved_just_now_are_still_past_chats(archive, db_path):
    """LM Studio messages have no time of their own; right after a first sync every message was first seen
    just now, and answered chats must still be listed."""
    archive.sync_conversation(conv("l5", source="lmstudio", title="Bread notes"), msgs("rye?", "wheat."))
    seen = archive.conn.execute("SELECT MAX(first_seen_at) FROM messages").fetchone()[0]
    ctx = tools.Context(conn_factory=lambda: archive.conn, db_path=db_path, now_ms=lambda: seen + 1)
    assert "Bread notes" in tools.recall_list(ctx, {"title": "bread"}, tools.CallStats())
    archive.sync_conversation(conv("l6", source="lmstudio", title="Bread question"), msgs("spelt?"))
    seen = archive.conn.execute("SELECT MAX(first_seen_at) FROM messages").fetchone()[0]
    ctx = tools.Context(conn_factory=lambda: archive.conn, db_path=db_path, now_ms=lambda: seen + 1)
    listed = tools.recall_list(ctx, {"title": "bread"}, tools.CallStats())
    assert "Bread notes" in listed and "Bread question" not in listed  # unanswered: being asked now


def test_exporting_a_lookup_chat_says_so(two_chats, db_path):
    two_chats.sync_conversation(
        conv("j4", source="jan", title="Find my bread chat"),
        msgs("find my bread chat", "[[recall_list:title=bread]] Found it."),
    )
    assert "earlier chats were looked up" in export(two_chats, db_path, id=3)
