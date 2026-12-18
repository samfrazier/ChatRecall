# SPDX-License-Identifier: AGPL-3.0-only
"""The `chatrecall` command, run in-process against copies of the fixtures."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from chatrecall import cli
from chatrecall.core import SCHEMA_VERSION, Archive, ConversationIn, open_database
from chatrecall.importers import jan

FIXTURES = Path(__file__).parent / "fixtures" / "jan"
SOURDOUGH = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(FIXTURES / "data", data)
    db = tmp_path / "archive" / "chatrecall.db"

    def run(*args: str) -> int:
        return cli.main(["--db", str(db), *args])

    run.data = data
    run.db = db
    run.tmp = tmp_path
    return run


@pytest.fixture
def synced(env, capsys):
    assert env("sync", "--jan-dir", str(env.data)) == 0
    capsys.readouterr()
    return env


def test_help_and_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and "chatrecall" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        cli.main([])  # a command is required
    assert e.value.code == 2


def test_sync_reports_counts(env, capsys):
    assert env("sync", "--jan-dir", str(env.data)) == 0
    out = capsys.readouterr().out
    assert "found via --jan-dir" in out
    assert "4 chats checked: 4 new, 0 changed, 0 unchanged, 0 skipped" in out
    assert "Messages: 14 added" in out
    assert env("sync", "--jan-dir", str(env.data)) == 0
    assert "Messages: 0 added" in capsys.readouterr().out


def test_sync_reports_skipped_without_chat_text(env, capsys):
    path = env.data / "threads" / SOURDOUGH / "messages.jsonl"
    path.write_bytes(path.read_bytes()[:-30])
    env("sync", "--jan-dir", str(env.data))
    out = capsys.readouterr().out
    assert "Skipped 22222222: messages.jsonl line 2 is incomplete or invalid" in out
    assert "sourdough" not in out.lower() and "fridge" not in out


def test_sync_without_jan(env, capsys, monkeypatch):
    monkeypatch.setattr(jan, "find_data_dir", lambda override=None: None)
    assert env("sync") == 1
    assert "--jan-dir" in capsys.readouterr().err
    assert env("sync", "--jan-dir", str(env.tmp / "nowhere")) == 1


def test_sync_finds_jan_automatically(env, capsys, monkeypatch):
    monkeypatch.setattr(
        jan, "find_data_dir", lambda override=None: jan.JanLocation(env.data, "default location")
    )
    assert env("sync") == 0
    assert "found via default location" in capsys.readouterr().out


def test_list(synced, capsys):
    assert synced("list") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["ID", "APP", "MSGS", "UPDATED", "TITLE"]
    assert [line.split()[-1] for line in out[1:]] == ["(edited)", "link", "questions", "script"]
    assert synced("list", "--json") == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["source_id"]: r["messages"] for r in rows}[SOURDOUGH] == 2


def test_list_empty_and_deleted(env, synced, capsys):
    assert synced("list", "--deleted") == 0
    assert "No deleted chats." in capsys.readouterr().out
    shutil.rmtree(synced.data / "threads" / SOURDOUGH)
    synced("sync", "--jan-dir", str(synced.data))
    capsys.readouterr()
    synced("list", "--deleted")
    out = capsys.readouterr().out
    assert "Sourdough starter questions  [deleted in app]" in out and "garden" not in out


def test_list_before_any_sync(env, capsys):
    assert env("list") == 0
    assert "Run `chatrecall sync` first" in capsys.readouterr().out


def test_search(synced, capsys):
    assert synced("search", "sqlite") == 0
    out = capsys.readouterr().out
    assert "[1] Planning a garden irrigation script · Jan · You" in out
    assert "[SQLite]" in out and "1 match." in out
    assert synced("search", "nothing-like-this") == 0
    assert "No matches." in capsys.readouterr().out
    assert synced("search", "warm", "--json") == 0
    hits = json.loads(capsys.readouterr().out)
    assert len(hits) == 2 and all(h["source"] == "jan" for h in hits)
    assert synced("search", "warm", "--source", "lmstudio", "--json") == 0
    assert json.loads(capsys.readouterr().out) == []


def test_show_by_id_and_prefix(synced, capsys):
    assert synced("show", "4") == 0
    by_id = capsys.readouterr().out
    assert by_id.startswith("Weekend trip (edited)\n")
    assert by_id.count("── You") == 3 and by_id.count("── Assistant") == 3
    assert by_id.index("Somewhere warm.") < by_id.index("Somewhere warm and cheap")  # file order
    assert synced("show", "4444") == 0
    assert capsys.readouterr().out == by_id
    assert synced("show", "4", "--json") == 0
    assert len(json.loads(capsys.readouterr().out)["messages"]) == 6


def test_show_errors(synced, capsys):
    assert synced("show", "zzz") == 1
    assert "No chat matches 'zzz'" in capsys.readouterr().err
    conn = open_database(synced.db)
    archive = Archive(conn)
    archive.sync_conversation(ConversationIn(source="jan", source_id="abc-1"), [])
    archive.sync_conversation(ConversationIn(source="jan", source_id="abc-2"), [])
    conn.close()
    assert synced("show", "abc") == 1
    assert "matches 2 chats" in capsys.readouterr().err


def test_show_revisions(synced, capsys):
    recs = [
        json.loads(x)
        for x in (synced.data / "threads" / SOURDOUGH / "messages.jsonl").read_text().splitlines()
    ]
    recs[1]["content"][0]["text"]["value"] = "Twice a day in summer."
    (synced.data / "threads" / SOURDOUGH / "messages.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in recs)
    )
    synced("sync", "--jan-dir", str(synced.data), "--full")
    capsys.readouterr()
    synced("show", "2")
    plain = capsys.readouterr().out
    assert "Twice a day" in plain and "fridge" not in plain
    synced("show", "2", "--revisions")
    full = capsys.readouterr().out
    assert full.index("fridge") < full.index("Twice a day") and "earlier version, replaced" in full


def test_export_to_stdout(synced, capsys):
    assert synced("export", "1", "--format", "md") == 0
    out = capsys.readouterr().out
    assert out.startswith("# Planning a garden irrigation script\n")
    assert synced("export", "1", "2", "-f", "jsonl") == 0
    rows = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert len(rows) == 6 and {r["conversation_id"] for r in rows} == {1, 2}


def test_export_to_file_and_folder(synced, capsys):
    target = synced.tmp / "all.json"
    assert synced("export", "--all", "-f", "json", "-o", str(target)) == 0
    assert "Exported 4 chats" in capsys.readouterr().err
    doc = json.loads(target.read_text(encoding="utf-8"))
    assert doc["chatrecall_export"] == 1 and len(doc["conversations"]) == 4

    assert synced("export", "--all", "-f", "json", "-o", str(target)) == 1
    assert "already exists" in capsys.readouterr().err
    assert synced("export", "--all", "-f", "json", "-o", str(target), "--force") == 0

    folder = synced.tmp / "out"
    folder.mkdir()
    assert synced("export", "--all", "-o", str(folder)) == 0
    names = sorted(p.name for p in folder.iterdir())
    assert names == [
        "1-planning-a-garden-irrigation-script.md",
        "2-sourdough-starter-questions.md",
        "3-cross-chat-link.md",
        "4-weekend-trip-edited.md",
    ]
    assert synced("export", "--all", "-o", str(folder)) == 1  # won't overwrite silently


def test_export_argument_errors(synced, capsys):
    assert synced("export") == 1
    assert "--all" in capsys.readouterr().err
    assert synced("export", "1", "--all") == 1
    assert synced("export", "1", "-o", str(synced.tmp / "no" / "such" / "x.md")) == 1
    assert "doesn't exist" in capsys.readouterr().err


def test_status(env, capsys):
    assert env("status") == 0
    assert "not created yet" in capsys.readouterr().out
    env("sync", "--jan-dir", str(env.data))
    capsys.readouterr()
    assert env("status") == 0
    out = capsys.readouterr().out
    assert f"schema v{SCHEMA_VERSION}" in out
    assert "4 chats (0 deleted in their app), 14 messages, 0 earlier versions" in out
    assert "Last Jan sync:" in out and "(14 new messages)" in out


def test_newer_database_is_reported_cleanly(env, capsys):
    conn = open_database(env.db)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    assert env("list") == 1
    assert "newer than this ChatRecall" in capsys.readouterr().err
