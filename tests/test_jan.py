# SPDX-License-Identifier: AGPL-3.0-only
"""Jan importer: finding Jan's data, reading threads, and syncing them into the archive."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

import pytest

from chatrecall.core import search
from chatrecall.importers import jan

FIXTURES = Path(__file__).parent / "fixtures" / "jan"
GARDEN = "11111111-1111-4111-8111-111111111111"
SOURDOUGH = "22222222-2222-4222-8222-222222222222"
CROSS = "33333333-3333-4333-8333-333333333333"
TRIP = "44444444-4444-4444-8444-444444444444"


def age(root: Path, seconds: int = 3600) -> None:
    """Make every file look modified a while ago, so fingerprints are trusted."""
    t = time.time() - seconds
    for p in root.rglob("*"):
        if p.is_file():
            os.utime(p, (t, t))


@pytest.fixture
def jan_root(tmp_path):
    """A writable copy of the Jan fixture folder (settings.json + data/)."""
    root = tmp_path / "Jan"
    shutil.copytree(FIXTURES, root)
    settings = root / "settings.json"
    settings.write_text(settings.read_text().replace("<FIXTURE_ROOT>/jan", root.as_posix()))
    age(root)
    return root


@pytest.fixture
def data_dir(jan_root):
    return jan_root / "data"


def lines(data_dir: Path, thread: str) -> list[dict]:
    return [
        json.loads(x) for x in (data_dir / "threads" / thread / "messages.jsonl").read_text().splitlines()
    ]


def write_lines(data_dir: Path, thread: str, records: list[dict]) -> None:
    path = data_dir / "threads" / thread / "messages.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


# ---------------------------------------------------------------------------------------------- locating
def test_app_dirs_per_platform():
    home = Path("/home/u")
    assert jan.app_dirs(platform="darwin", env={}, home=home) == [home / "Library/Application Support/Jan"]
    assert jan.app_dirs(platform="win32", env={"APPDATA": r"C:\R"}, home=home) == [Path(r"C:\R") / "Jan"]
    assert jan.app_dirs(platform="win32", env={}, home=home) == [home / "AppData/Roaming/Jan"]
    assert jan.app_dirs(platform="linux", env={}, home=home) == [
        home / ".local/share/Jan",
        home / ".config/Jan",
    ]
    assert jan.app_dirs(
        platform="linux", env={"XDG_DATA_HOME": "/d", "XDG_CONFIG_HOME": "/c"}, home=home
    ) == [
        Path("/d/Jan"),
        Path("/c/Jan"),
    ]


def test_find_uses_data_folder_from_settings(tmp_path, jan_root):
    # Put the real data somewhere unusual; settings.json points to it.
    moved = tmp_path / "elsewhere" / "jan-data"
    shutil.move(str(jan_root / "data"), moved)
    (jan_root / "settings.json").write_text(json.dumps({"data_folder": str(moved)}))
    home = tmp_path / "home"
    (home / "Library/Application Support").mkdir(parents=True)
    shutil.move(str(jan_root), home / "Library/Application Support/Jan")
    loc = jan.find_data_dir(platform="darwin", env={}, home=home)
    assert loc == jan.JanLocation(moved, "Jan settings.json")


def test_find_falls_back_to_default_data_folder(tmp_path):
    home = tmp_path / "home"
    (home / ".config/Jan/data/threads").mkdir(parents=True)  # second Linux candidate, no settings.json
    loc = jan.find_data_dir(platform="linux", env={}, home=home)
    assert loc == jan.JanLocation(home / ".config/Jan/data", "default location")


def test_find_ignores_settings_pointing_nowhere(tmp_path):
    app = tmp_path / "home/.local/share/Jan"
    (app / "data").mkdir(parents=True)
    (app / "settings.json").write_text(json.dumps({"data_folder": str(tmp_path / "missing")}))
    assert jan.find_data_dir(platform="linux", env={}, home=tmp_path / "home").data_dir == app / "data"


def test_find_override_accepts_data_folder_or_its_parent(jan_root, tmp_path):
    assert jan.find_data_dir(jan_root / "data").data_dir == jan_root / "data"
    assert jan.find_data_dir(jan_root).data_dir == jan_root / "data"
    assert jan.find_data_dir(tmp_path / "nope") is None


def test_find_returns_none_without_jan(tmp_path):
    assert jan.find_data_dir(platform="darwin", env={}, home=tmp_path) is None


# ---------------------------------------------------------------------------------------------- reading
def test_read_thread_fields(data_dir):
    t = jan.read_thread(data_dir / "threads" / GARDEN)
    c = t.conversation
    assert (c.source, c.source_id, c.title) == ("jan", GARDEN, "Planning a garden irrigation script")
    assert (c.model, c.system_prompt) == ("example-model-7b-q4", "You are a helpful assistant.")
    assert (c.created_at, c.updated_at) == (1767225600000, 1767225840000)  # seconds -> ms
    assert c.metadata == {"model_provider": "llamacpp", "assistant_name": "Jan"}
    assert [(m.key, m.position, m.role) for m in t.messages] == [
        ("11111111msg00000", 0, "user"),
        ("11111111msg00001", 1, "assistant"),
        ("11111111msg00002", 2, "user"),
        ("11111111msg00003", 3, "assistant"),
    ]
    first, reply = t.messages[0], t.messages[1]
    assert first.content == "I want a Python script that waters my garden on a schedule."
    assert first.created_at == 1767225600000
    assert first.metadata == {"parentId": None, "completed_at": 1767225601500}
    assert reply.metadata["finishReason"] == "stop" and reply.metadata["usage"]["totalTokens"] == 162


def test_edited_chat_keeps_every_message_in_file_order(data_dir):
    t = jan.read_thread(data_dir / "threads" / TRIP)
    assert [m.key for m in t.messages] == [f"44444444msg0000{i}" for i in range(6)]
    assert [m.position for m in t.messages] == list(range(6))
    assert t.conversation.metadata["jan"] == {"activeRootId": "44444444msg00000"}
    assert t.messages[1].metadata["activeChildId"] == "44444444msg00004"  # kept, but not used for order


def test_message_belongs_to_the_file_it_is_in(data_dir):
    t = jan.read_thread(data_dir / "threads" / CROSS)
    assert t.conversation.source_id == CROSS
    assert t.messages[1].metadata["parentId"] == "11111111msg00002"  # points into another chat


def test_skips_unfinished_and_unknown_lines(data_dir):
    recs = lines(data_dir, SOURDOUGH)
    recs.append({**recs[0], "id": "pending", "status": "pending"})
    recs.append({**recs[0], "id": "weird", "role": "narrator"})
    write_lines(data_dir, SOURDOUGH, recs)
    t = jan.read_thread(data_dir / "threads" / SOURDOUGH)
    assert len(t.messages) == 2 and t.skipped_lines == 2


def test_truncated_line_makes_thread_unreadable(data_dir):
    path = data_dir / "threads" / GARDEN / "messages.jsonl"
    path.write_bytes(path.read_bytes()[:-40])  # cut mid-line, as if read during a rewrite
    with pytest.raises(jan.ThreadUnreadable, match="line 4"):
        jan.read_thread(data_dir / "threads" / GARDEN)


def test_files_changing_while_reading_is_unreadable(data_dir, monkeypatch):
    calls = iter(["before", "after"])
    monkeypatch.setattr(jan, "fingerprint", lambda _p: next(calls))
    with pytest.raises(jan.ThreadUnreadable, match="changed while reading"):
        jan.read_thread(data_dir / "threads" / GARDEN)


def test_missing_files(data_dir):
    (data_dir / "threads" / GARDEN / "messages.jsonl").unlink()
    assert jan.read_thread(data_dir / "threads" / GARDEN).messages == []  # brand-new chat
    (data_dir / "threads" / GARDEN / "thread.json").unlink()
    with pytest.raises(jan.ThreadUnreadable, match="no thread.json"):
        jan.read_thread(data_dir / "threads" / GARDEN)


def test_non_text_parts_and_odd_values(data_dir):
    recs = lines(data_dir, SOURDOUGH)
    recs[0]["content"].append({"type": "image_url", "image_url": {"url": "x"}})
    recs[0]["content"].append({"type": "text", "text": {"value": "second part"}})
    recs[1]["content"] = "plain string content"
    recs[1]["created_at"] = "not a number"
    write_lines(data_dir, SOURDOUGH, recs)
    m0, m1 = jan.read_thread(data_dir / "threads" / SOURDOUGH).messages
    assert m0.content.endswith("\n\nsecond part") and m0.metadata["non_text_parts"] == ["image_url"]
    assert (m1.content, m1.created_at) == ("plain string content", None)


def test_tool_calls_keep_only_the_tool_name(data_dir):
    recs = lines(data_dir, SOURDOUGH)
    recs[1]["content"] = [
        {"type": "text", "text": {"value": "Let me look."}},
        {
            "type": "tool_call",
            "tool_call_id": "abc",
            "tool_name": "recall_search",
            "input": {"query": "secret input"},
            "output": [{"type": "text", "text": "secret output"}],
        },
        {"type": "text", "text": {"value": "Found it."}},
    ]
    write_lines(data_dir, SOURDOUGH, recs)
    m1 = jan.read_thread(data_dir / "threads" / SOURDOUGH).messages[1]
    assert m1.content == "Let me look.\n\nFound it."
    assert m1.metadata["tools_used"] == ["recall_search"]
    assert m1.metadata["non_text_parts"] == ["tool_call"]
    assert "secret" not in json.dumps(m1.metadata)


# ---------------------------------------------------------------------------------------------- syncing
def test_first_sync_imports_everything(archive, data_dir):
    report = jan.sync(archive, data_dir)
    s = report.summary()
    assert (s["checked"], s["new"], s["messages_added"]) == (4, 4, 14)
    assert archive.stats()["conversations"] == 4
    assert [h.source_id for h in search(archive.conn, "sourdough")] == [SOURDOUGH]


def test_second_sync_adds_nothing_and_opens_no_files(archive, data_dir, monkeypatch):
    jan.sync(archive, data_dir)

    def boom(_):
        raise AssertionError("unchanged threads must not be re-read")

    monkeypatch.setattr(jan, "read_thread", boom)
    s = jan.sync(archive, data_dir).summary()
    assert (s["unchanged"], s["messages_added"]) == (4, 0)


def test_recently_modified_files_are_rechecked(archive, data_dir):
    jan.sync(archive, data_dir)
    path = data_dir / "threads" / GARDEN / "messages.jsonl"
    path.write_bytes(path.read_bytes())  # touched just now, same content
    jan.sync(archive, data_dir)
    assert archive.sync_fingerprint("jan", GARDEN) == ""  # too recent to trust
    s = jan.sync(archive, data_dir).summary()  # re-read, still nothing new
    assert (s["unchanged"], s["messages_added"]) == (4, 0)


def test_full_sync_rereads_everything(archive, data_dir, monkeypatch):
    jan.sync(archive, data_dir)
    calls = []
    real = jan.read_thread
    monkeypatch.setattr(jan, "read_thread", lambda p: calls.append(p.name) or real(p))
    jan.sync(archive, data_dir, full=True)
    assert len(calls) == 4


def test_jan_edit_adds_messages_without_revisions(archive, data_dir):
    jan.sync(archive, data_dir)
    recs = lines(data_dir, GARDEN)
    edited = {**recs[2], "id": "11111111msg00004", "metadata": {"parentId": "11111111msg00001"}}
    edited["content"] = [{"type": "text", "text": {"value": "Use PostgreSQL instead.", "annotations": []}}]
    reply = {**recs[3], "id": "11111111msg00005", "metadata": {"parentId": "11111111msg00004"}}
    write_lines(data_dir, GARDEN, [*recs, edited, reply])
    report = jan.sync(archive, data_dir)
    s = report.summary()
    assert (s["changed"], s["messages_added"], s["messages_revised"], s["messages_superseded"]) == (
        1,
        2,
        0,
        0,
    )
    conv = archive.get_conversation("jan", GARDEN)
    assert len(archive.messages(conv.id)) == 6  # original question still shown, like in Jan


def test_metadata_only_rewrite_is_not_a_revision(archive, data_dir):
    jan.sync(archive, data_dir)
    recs = lines(data_dir, SOURDOUGH)
    recs[1]["metadata"]["activeChildId"] = "something"
    write_lines(data_dir, SOURDOUGH, recs)
    report = jan.sync(archive, data_dir)
    (outcome,) = [t for t in report.threads if t.source_id == SOURDOUGH]
    assert (outcome.status, outcome.result.updated, outcome.result.revised) == ("changed", 1, 0)


def test_changed_text_saves_a_revision(archive, data_dir):
    jan.sync(archive, data_dir)
    recs = lines(data_dir, SOURDOUGH)
    recs[1]["content"][0]["text"]["value"] = "Twice a day in summer."
    write_lines(data_dir, SOURDOUGH, recs)
    assert jan.sync(archive, data_dir).summary()["messages_revised"] == 1
    conv = archive.get_conversation("jan", SOURDOUGH)
    assert [m.content for m in archive.history(conv.id, "22222222msg00001")] == [
        "Once a day at room temperature, or weekly if kept in the fridge.",
        "Twice a day in summer.",
    ]


def test_unreadable_thread_is_skipped_then_retried(archive, data_dir):
    path = data_dir / "threads" / GARDEN / "messages.jsonl"
    good = path.read_bytes()
    path.write_bytes(good[:-40])
    report = jan.sync(archive, data_dir)
    (outcome,) = [t for t in report.threads if t.source_id == GARDEN]
    assert outcome.status == "skipped" and "line 4" in outcome.reason
    assert archive.get_conversation("jan", GARDEN) is None
    assert archive.sync_fingerprint("jan", GARDEN) is None

    path.write_bytes(good)
    s = jan.sync(archive, data_dir).summary()
    assert (s["new"], s["messages_added"]) == (1, 4)


def test_unreadable_known_thread_keeps_archived_messages(archive, data_dir):
    jan.sync(archive, data_dir)
    path = data_dir / "threads" / GARDEN / "messages.jsonl"
    path.write_bytes(path.read_bytes()[:-40])
    jan.sync(archive, data_dir)
    conv = archive.get_conversation("jan", GARDEN)
    assert len(archive.messages(conv.id)) == 4 and archive.stats()["superseded_messages"] == 0


def test_deleted_thread_is_kept_and_marked(archive, data_dir):
    jan.sync(archive, data_dir)
    saved = data_dir.parent / "saved-thread"
    shutil.move(str(data_dir / "threads" / SOURDOUGH), saved)
    report = jan.sync(archive, data_dir)
    assert report.summary()["deleted"] == 1
    conv = archive.get_conversation("jan", SOURDOUGH)
    assert conv.source_deleted_at is not None
    assert [h.source_id for h in search(archive.conn, "sourdough")] == [SOURDOUGH]  # still searchable
    assert jan.sync(archive, data_dir).summary()["deleted"] == 0  # reported once

    shutil.move(str(saved), data_dir / "threads" / SOURDOUGH)  # it comes back
    jan.sync(archive, data_dir)
    assert archive.get_conversation("jan", SOURDOUGH).source_deleted_at is None


@pytest.mark.parametrize("how", ["empty", "missing"])
def test_empty_or_missing_threads_folder_marks_nothing_deleted(archive, data_dir, how):
    jan.sync(archive, data_dir)
    shutil.rmtree(data_dir / "threads")
    if how == "empty":
        (data_dir / "threads").mkdir()
    report = jan.sync(archive, data_dir)
    assert report.deletion_guard is True
    assert archive.stats()["source_deleted_conversations"] == 0


def test_sync_never_modifies_jan_files(archive):
    """Run against the committed fixtures directly and check every byte and timestamp is unchanged."""

    def snapshot():
        return {
            p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(FIXTURES.rglob("*"))
            if p.is_file()
        }

    before = snapshot()
    jan.sync(archive, FIXTURES / "data")
    jan.sync(archive, FIXTURES / "data", full=True)
    assert snapshot() == before
    assert not any(p.name.endswith(("-wal", "-shm", ".db")) for p in FIXTURES.rglob("*"))


def test_sync_runs_are_recorded(archive, data_dir):
    jan.sync(archive, data_dir)
    run = archive.last_sync_runs()["jan"]
    assert run.summary["messages_added"] == 14 and run.finished_at >= run.started_at
