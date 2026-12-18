# SPDX-License-Identifier: AGPL-3.0-only
"""The LM Studio importer, against synthetic fixtures shaped like LM Studio 0.4.26's files."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from chatrecall.core import search
from chatrecall.importers import lmstudio
from chatrecall.importers.base import ChatUnreadable
from chatrecall.mcp.tools import lookup_chat_ids

FIXTURES = Path(__file__).parent / "fixtures" / "lmstudio"
BIKE = "1767571200000"
BREAD = "1767484800000"
TOOL = "1767744000000"
OLD = 1_000_000_000_000_000_000  # a modified time far in the past (ns)


def age(folder: Path) -> None:
    """Make every file look old, so fingerprints are trusted and the in-progress guard doesn't apply."""
    for f in folder.rglob("*"):
        if f.is_file():
            os.utime(f, ns=(OLD, OLD))


@pytest.fixture
def lms_home(tmp_path):
    home = tmp_path / "lmstudio-home"
    shutil.copytree(FIXTURES / "conversations", home / "conversations")
    age(home)
    return home


@pytest.fixture
def convs(lms_home):
    return lms_home / "conversations"


def chat_file(convs: Path, chat_id: str) -> Path:
    return convs / f"{chat_id}{lmstudio.SUFFIX}"


def edit(path: Path, change) -> None:
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))
    os.utime(path, ns=(OLD + 10**9, OLD + 10**9))  # still old, but a different fingerprint


# ---------------------------------------------------------------------------------------------- locating
def test_find_default_location(tmp_path):
    (tmp_path / ".lmstudio" / "conversations").mkdir(parents=True)
    loc = lmstudio.find_data_dir(home=tmp_path)
    assert loc.data_dir == tmp_path / ".lmstudio" / "conversations" and loc.found_by == "default location"


def test_find_follows_home_pointer(tmp_path, lms_home):
    (tmp_path / ".lmstudio-home-pointer").write_text(str(lms_home) + "\n")
    (tmp_path / ".lmstudio" / "conversations").mkdir(parents=True)  # the pointer wins
    loc = lmstudio.find_data_dir(home=tmp_path)
    assert loc.data_dir == lms_home / "conversations" and loc.found_by == "LM Studio home pointer"


def test_find_override_accepts_home_or_conversations_folder(lms_home, convs, tmp_path):
    assert lmstudio.find_data_dir(lms_home).data_dir == convs
    assert lmstudio.find_data_dir(convs).data_dir == convs
    assert lmstudio.find_data_dir(tmp_path / "nothing") is None


def test_find_returns_none_without_lmstudio(tmp_path):
    assert lmstudio.find_data_dir(home=tmp_path) is None
    (tmp_path / ".lmstudio-home-pointer").write_text(str(tmp_path / "gone"))
    assert lmstudio.find_data_dir(home=tmp_path) is None


# ---------------------------------------------------------------------------------------------- reading
def test_read_fields(convs):
    chat = lmstudio.read_conversation(chat_file(convs, BREAD))
    c = chat.conversation
    assert (c.source, c.source_id, c.title) == ("lmstudio", BREAD, "Bread hydration")
    assert c.created_at == 1767484801234  # createdAt, not the file ID
    assert c.updated_at == 1767484801234 + 15_000  # the last message time
    assert c.model == "example/model-4b" and c.system_prompt is None
    user, reply = chat.messages
    assert (user.key, user.role, user.content) == (
        "0",
        "user",
        "What hydration should a beginner use for bread?",
    )
    assert (reply.key, reply.position, reply.role) == ("1", 1, "assistant")
    assert reply.content == "Start around 65% hydration."
    assert reply.thinking == "Beginner, so keep dough easy to handle."
    assert reply.model == "example/model-4b" and reply.created_at is None
    assert reply.metadata["gen_stats"]["stopReason"] == "eosFound"
    assert "non_text_parts" not in reply.metadata  # the debug block is skipped silently


def test_edited_flag_is_metadata(convs):
    msgs = lmstudio.read_conversation(chat_file(convs, BIKE)).messages
    assert msgs[2].metadata["edited"] is True and msgs[2].content == "I weigh about 75 kg with 28mm tyres."


def test_tool_calls_keep_only_the_name(convs):
    _, reply = lmstudio.read_conversation(chat_file(convs, TOOL)).messages
    assert reply.content == "Your packing chat says: bring 3L of water."
    assert reply.thinking == "Search their history."
    assert reply.metadata["tools_used"] == ["recall_search"]
    assert reply.metadata["non_text_parts"] == ["toolCallRequest", "toolCallResult"]
    assert "TOOL-RESULT-TEXT" not in json.dumps(reply.metadata) + reply.content + reply.thinking


def test_selected_version_is_imported_and_others_kept():
    chat = lmstudio.read_conversation(FIXTURES / "provisional" / f"1767657600000{lmstudio.SUFFIX}")
    reply = chat.messages[1]
    assert reply.content == "A snake plant: it tolerates low light."
    assert reply.metadata["selected_version"] == 1
    assert reply.metadata["other_versions"] == [{"role": "assistant", "content": "A pothos."}]


def test_unreadable_files(convs):
    path = chat_file(convs, BIKE)
    path.write_text('{"name": "Bike", "messages": [')  # cut off mid-write
    with pytest.raises(ChatUnreadable, match="not valid JSON"):
        lmstudio.read_conversation(path)
    path.write_text('{"name": "Bike", "turns": []}')  # some future format
    with pytest.raises(ChatUnreadable, match="unrecognized LM Studio chat format"):
        lmstudio.read_conversation(path)
    path.write_text('{"messages": [{"weird": 1}]}')
    with pytest.raises(ChatUnreadable, match="unrecognized LM Studio message format"):
        lmstudio.read_conversation(path)


def test_unknown_fields_and_simple_layout_are_tolerated(convs):
    path = chat_file(convs, BREAD)
    data = json.loads(path.read_text())
    data["someNewField"] = {"x": 1}
    data["messages"].append({"role": "user", "content": "A message without versions"})
    data["messages"][1]["versions"][0]["steps"].append({"type": "futureStep"})
    data["messages"][0]["currentlySelected"] = 7  # out of range: fall back to the first version
    path.write_text(json.dumps(data))
    msgs = lmstudio.read_conversation(path).messages
    assert msgs[0].content.startswith("What hydration")
    assert msgs[1].metadata["non_text_parts"] == ["step:futureStep"]
    assert (msgs[2].key, msgs[2].content) == ("2", "A message without versions")


def test_reply_still_being_written_is_left_out(convs):
    path = chat_file(convs, BREAD)
    edit(path, lambda d: d["messages"][1]["versions"][0]["steps"][1].pop("genInfo"))
    st = path.stat().st_mtime_ns
    chat = lmstudio.read_conversation(path, now_ns=st + 5 * 10**9)  # 5 s after writing
    assert [m.role for m in chat.messages] == ["user"] and chat.fingerprint == ""
    chat = lmstudio.read_conversation(path, now_ns=st + 600 * 10**9)  # 10 min later: it's final
    assert [m.role for m in chat.messages] == ["user", "assistant"] and chat.fingerprint


# ---------------------------------------------------------------------------------------------- syncing
def test_first_sync_imports_everything_and_second_adds_nothing(archive, convs, monkeypatch):
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in convs.iterdir()}
    s = lmstudio.sync(archive, convs).summary()
    assert (s["checked"], s["new"], s["messages_added"]) == (4, 4, 10)
    assert {c.title for c in archive.list_conversations(source="lmstudio")} == {
        "Trip packing list",
        "Bread hydration",
        "Bike tyre pressure",
        "Packing recall",
    }
    monkeypatch.setattr(
        lmstudio, "read_conversation", lambda *a, **k: pytest.fail("re-read an unchanged chat")
    )
    s = lmstudio.sync(archive, convs).summary()
    assert (s["unchanged"], s["messages_added"]) == (4, 0)
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in convs.iterdir()} == before


def test_overwritten_message_becomes_a_revision(archive, convs):
    path = chat_file(convs, BIKE)
    shutil.copy(FIXTURES / "before_edit" / path.name, path)  # what ChatRecall saw first
    age(convs)
    lmstudio.sync(archive, convs)
    shutil.copy(FIXTURES / "conversations" / path.name, path)  # LM Studio overwrote it after an edit
    os.utime(path, ns=(OLD + 10**9, OLD + 10**9))
    s = lmstudio.sync(archive, convs).summary()
    assert (s["changed"], s["messages_revised"]) == (1, 2)
    conv = archive.get_conversation("lmstudio", BIKE)
    history = archive.history(conv.id, "2")
    assert [m.content for m in history] == ["I weigh about 75 kg.", "I weigh about 75 kg with 28mm tyres."]
    assert history[0].superseded_at is not None and history[1].is_current
    assert search(archive.conn, "75 kg")  # current text
    assert search(archive.conn, "good start", include_superseded=True)  # the overwritten reply survives


def test_shorter_chat_keeps_dropped_messages_as_superseded(archive, convs):
    lmstudio.sync(archive, convs)
    edit(chat_file(convs, BIKE), lambda d: d.__setitem__("messages", d["messages"][:2]))
    s = lmstudio.sync(archive, convs).summary()
    assert s["messages_superseded"] == 2
    conv = archive.get_conversation("lmstudio", BIKE)
    assert len(archive.messages(conv.id)) == 2
    assert len(archive.messages(conv.id, include_superseded=True)) == 4


def test_chats_in_sidebar_folders_are_found(archive, convs):
    folder = convs / "Cooking"
    folder.mkdir()
    shutil.move(chat_file(convs, BREAD), folder / f"{BREAD}{lmstudio.SUFFIX}")
    (convs / ".trash").mkdir()
    shutil.copy(folder / f"{BREAD}{lmstudio.SUFFIX}", convs / ".trash" / f"999{lmstudio.SUFFIX}")
    age(convs)
    lmstudio.sync(archive, convs)
    conv = archive.get_conversation("lmstudio", BREAD)
    assert conv.metadata["folder"] == "Cooking"
    assert archive.get_conversation("lmstudio", "999") is None  # hidden folders are ignored


def test_unreadable_chat_is_skipped_then_retried(archive, convs):
    path = chat_file(convs, BIKE)
    good = path.read_text()
    path.write_text(good[:200])
    age(convs)
    report = lmstudio.sync(archive, convs)
    (skipped,) = [t for t in report.chats if t.status == "skipped"]
    assert skipped.source_id == BIKE and "not valid JSON" in skipped.reason
    path.write_text(good)
    age(convs)
    assert lmstudio.sync(archive, convs).summary()["new"] == 1


def test_deleted_chat_is_kept_and_empty_folder_marks_nothing(archive, convs):
    lmstudio.sync(archive, convs)
    chat_file(convs, BIKE).unlink()
    assert lmstudio.sync(archive, convs).summary()["deleted"] == 1
    assert archive.get_conversation("lmstudio", BIKE).source_deleted_at is not None
    for p in convs.iterdir():
        p.unlink()
    report = lmstudio.sync(archive, convs)
    assert report.deletion_guard and report.summary()["deleted"] == 0


def test_lmstudio_lookup_chats_are_recognized(archive, convs):
    lmstudio.sync(archive, convs)
    tool_chat = archive.get_conversation("lmstudio", TOOL)
    assert lookup_chat_ids(archive.conn) == {tool_chat.id}


# ---------------------------------------------------------------------------------------------- the CLI
def test_cli_syncs_both_apps(tmp_path, lms_home, capsys):
    from chatrecall import cli

    jan_data = tmp_path / "Jan" / "data"
    shutil.copytree(Path(__file__).parent / "fixtures" / "jan" / "data", jan_data)
    db = ["--db", str(tmp_path / "a.db")]
    dirs = ["--jan-dir", str(jan_data), "--lmstudio-dir", str(lms_home)]
    assert cli.main([*db, "sync", *dirs]) == 0
    out = capsys.readouterr().out
    assert "Jan (" in out and "LM Studio (" in out and "found via --lmstudio-dir" in out
    assert cli.main([*db, "sync", "--app", "lmstudio", "--lmstudio-dir", str(lms_home)]) == 0
    out = capsys.readouterr().out
    assert "LM Studio (" in out and "Jan" not in out
    assert cli.main([*db, "list", "--source", "lmstudio"]) == 0
    assert "Bike tyre pressure" in capsys.readouterr().out
    assert cli.main([*db, "search", "hydration"]) == 0
    assert "LM Studio" in capsys.readouterr().out


def test_cli_sync_reports_missing_apps(tmp_path, lms_home, capsys):
    from chatrecall import cli

    db = ["--db", str(tmp_path / "a.db")]
    assert cli.main([*db, "sync", "--lmstudio-dir", str(lms_home)]) == 0
    assert "Jan: not found on this computer (skipped)" in capsys.readouterr().out
    assert cli.main([*db, "sync"]) == 1  # neither app found (the tests' fake home is empty)
    assert "No Jan or LM Studio chats were found" in capsys.readouterr().err
    assert cli.main([*db, "sync", "--lmstudio-dir", str(tmp_path / "nope")]) == 1
    assert "No LM Studio chats found in" in capsys.readouterr().err
