# SPDX-License-Identifier: AGPL-3.0-only
"""Phase 6 Step E: choosing and moving the data folder (`chatrecall move`, `config set data-folder`)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from chatrecall import _core, cli
from chatrecall.core import Archive, open_database
from chatrecall.core import settings as st
from chatrecall.core.database import DatabaseError

JAN_FIXTURES = Path(__file__).parent / "fixtures" / "jan" / "data"


@pytest.fixture
def home_archive(tmp_path, monkeypatch, capsys):
    """An archive in the default data folder, with readable copies and an export, found through the settings file."""
    monkeypatch.delenv("CHATRECALL_HOME", raising=False)
    jan = tmp_path / "Jan" / "data"
    shutil.copytree(JAN_FIXTURES, jan)
    assert cli.main(["sync", "--app", "jan", "--jan-dir", str(jan)]) == 0
    assert cli.main(["copies", "on"]) == 0
    folder = _core.data_folder_default()
    (folder / "exports").mkdir()
    (folder / "exports" / "one.md").write_text("# A made-up export\n", encoding="utf-8")
    capsys.readouterr()
    return folder


def snapshot(folder: Path):
    conn = open_database(folder / "chatrecall.db")
    a = Archive(conn)
    chats = [(c.id, c.title, [m.content for m in a.messages(c.id)]) for c in a.list_conversations()]
    conn.close()
    files = {
        str(p.relative_to(folder)): p.read_bytes()
        for f in _core.DATA_FOLDERS
        for p in sorted((folder / f).rglob("*"))
        if p.is_file()
    }
    return chats, files


def test_a_move_keeps_everything_and_switches_the_settings(home_archive, tmp_path, capsys):
    before = snapshot(home_archive)
    target = tmp_path / "elsewhere" / "My chats"
    assert cli.main(["move", str(target)]) == 0
    out = capsys.readouterr().out
    assert "Checking the copy against the original" in out and "The old copy is still in" in out
    assert snapshot(target) == before
    assert st.load().data_folder == target
    assert (
        cli.main(["list"]) == 0 and "Weekend trip" in capsys.readouterr().out
    )  # commands now use the new folder
    # The old folder is marked and refuses to be used, even by path.
    assert _core.data_folder_moved_to(home_archive) == (True, target)
    with pytest.raises(DatabaseError, match="moved from"):
        open_database(home_archive / "chatrecall.db")
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o700
        assert (target / "chatrecall.db").stat().st_mode & 0o777 == 0o600
    # Removing the old copy later keeps the marker and the settings file.
    assert cli.main(["move", "--remove-old-copy", str(home_archive)]) == 0
    left = {p.name for p in home_archive.iterdir()}
    assert "MOVED.json" in left and left <= {
        "MOVED.json",
        "settings.json",
    }  # the settings file lives here on macOS
    assert json.loads((home_archive / "MOVED.json").read_text())["moved_to"] == str(target)


def test_config_set_data_folder_is_the_same_move(home_archive, tmp_path):
    before = snapshot(home_archive)
    target = tmp_path / "via-config"
    assert cli.main(["config", "set", "data-folder", str(target)]) == 0
    assert snapshot(target) == before and st.load().data_folder == target


def test_moving_back_to_the_default_folder_clears_the_setting(home_archive, tmp_path):
    before = snapshot(home_archive)
    away = tmp_path / "away"
    assert cli.main(["move", str(away), "--remove-old"]) == 0
    assert not (home_archive / "chatrecall.db").exists()
    assert cli.main(["move", str(home_archive), "--remove-old"]) == 0
    assert snapshot(home_archive) == before
    assert st.load().data_folder is None and "data_folder" not in json.loads(st.settings_path().read_text())
    assert not (home_archive / "MOVED.json").exists()  # it lives here again
    assert (away / "MOVED.json").exists()


def test_nothing_moves_while_chatrecall_uses_the_archive(home_archive, tmp_path, capsys):
    conn = open_database(home_archive / "chatrecall.db")  # e.g. a chat app's MCP server
    try:
        assert cli.main(["move", str(tmp_path / "new")]) == 1
        assert "ChatRecall is in use" in capsys.readouterr().err
        assert not (tmp_path / "new").exists() and st.load().data_folder is None
    finally:
        conn.close()
    assert cli.main(["move", str(tmp_path / "new")]) == 0


@pytest.mark.parametrize(
    "where, words",
    [
        ("inside", "inside the current data folder"),
        ("same", "already in"),
        ("taken", "already holds a ChatRecall archive"),
        ("exports", 'already has a "exports" folder'),
        ("file", "is a file, not a folder"),
    ],
)
def test_refusals_change_nothing(home_archive, tmp_path, capsys, where, words):
    before = snapshot(home_archive)
    target = {
        "inside": home_archive / "sub",
        "same": home_archive,
        "taken": tmp_path / "taken",
        "exports": tmp_path / "has-exports",
        "file": tmp_path / "a-file",
    }[where]
    if where == "taken":
        open_database(target / "chatrecall.db").close()
    if where == "exports":
        (target / "exports").mkdir(parents=True)
    if where == "file":
        target.write_text("x")
    assert cli.main(["move", str(target)]) == 1
    err = capsys.readouterr().err
    assert words in err and "Nothing was moved" in err
    assert snapshot(home_archive) == before and st.load().data_folder is None
    assert not (home_archive / "MOVED.json").exists()


def test_a_cloud_folder_needs_confirmation(home_archive, tmp_path, capsys):
    synced = tmp_path / "Dropbox"
    (synced / "sub").mkdir(parents=True)
    target = synced / "sub" / "chats"
    assert cli.main(["move", str(target)]) == 1  # no terminal to ask in
    captured = capsys.readouterr()
    assert "Dropbox" in captured.out and "needs confirmation" in captured.err
    assert not target.exists()
    assert cli.main(["move", str(target), "--yes"]) == 0
    assert st.load().data_folder == target


def test_an_override_says_why_it_wont_move(home_archive, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CHATRECALL_HOME", str(home_archive))
    assert cli.main(["move", str(tmp_path / "new")]) == 1
    assert "CHATRECALL_HOME" in capsys.readouterr().err
    monkeypatch.delenv("CHATRECALL_HOME")
    assert cli.main(["--db", str(home_archive / "chatrecall.db"), "move", str(tmp_path / "new")]) == 1
    assert "--db" in capsys.readouterr().err
    assert not (tmp_path / "new").exists()


def test_unset_data_folder_points_to_move(home_archive, capsys):
    assert cli.main(["config", "unset", "data-folder"]) == 1
    assert "chatrecall move" in capsys.readouterr().err


def test_removing_needs_a_moved_folder(home_archive, capsys):
    assert cli.main(["move", "--remove-old-copy", str(home_archive)]) == 1
    assert "hasn't been moved" in capsys.readouterr().err
    assert (home_archive / "chatrecall.db").exists()


def test_a_damaged_settings_file_stops_the_move_first(home_archive, tmp_path, capsys):
    st.settings_path().parent.mkdir(parents=True, exist_ok=True)  # its own folder on Linux
    st.settings_path().write_text("{oops", encoding="utf-8")
    assert cli.main(["move", str(tmp_path / "new")]) == 1
    assert "isn't valid JSON" in capsys.readouterr().err
    assert not (tmp_path / "new").exists()
