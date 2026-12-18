# SPDX-License-Identifier: AGPL-3.0-only
"""Phase 6 Step C: the settings file, the order values are decided in, `chatrecall config`, the saver lock."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from chatrecall import cli
from chatrecall.core import Archive, open_database
from chatrecall.core import settings as st
from chatrecall.core.lock import SaverLock, lock_path
from chatrecall.mcp.server import Saver

JAN_FIXTURES = Path(__file__).parent / "fixtures" / "jan" / "data"


def write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def sfile(tmp_path):
    return tmp_path / "cfg" / "settings.json"


@pytest.fixture
def jan_data(tmp_path):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(JAN_FIXTURES, data)
    return data


# ---------------------------------------------------------------------------------------------- file
def test_settings_path_per_os(tmp_path):
    home = tmp_path
    assert st.settings_path(platform="darwin", env={}, home=home) == (
        home / "Library" / "Application Support" / "ChatRecall" / "settings.json"
    )
    assert st.settings_path(platform="win32", env={"LOCALAPPDATA": "C:/L"}, home=home) == Path(
        "C:/L/ChatRecall/settings.json"
    )
    assert (
        st.settings_path(platform="linux", env={}, home=home)
        == home / ".config" / "chatrecall" / "settings.json"
    )
    assert st.settings_path(platform="linux", env={"XDG_CONFIG_HOME": "/x"}, home=home) == Path(
        "/x/chatrecall/settings.json"
    )


def test_missing_file_means_defaults(sfile):
    s = st.load(sfile)
    assert not s.exists and s.interval is None and s.data_folder is None
    r = st.resolve(s, env={})
    assert (r.interval, r.interval_from, r.mirror_deletions, r.db_from) == (5.0, "default", False, "default")


def test_values_are_read(sfile, tmp_path):
    write(sfile, {"version": 1, "data_folder": str(tmp_path / "d"), "interval": 30, "mirror_deletions": True})
    s = st.load(sfile)
    assert (s.data_folder, s.interval, s.mirror_deletions) == (tmp_path / "d", 30.0, True)


@pytest.mark.parametrize(
    "content, words",
    [
        ("{not json", "isn't valid JSON"),
        ("[1, 2]", "JSON object"),
        ({"interval": "fast"}, '"interval"'),
        ({"interval": 0.5}, '"interval"'),
        ({"interval": True}, '"interval"'),
        ({"mirror_deletions": "yes"}, '"mirror_deletions"'),
        ({"data_folder": "relative/path"}, "full path"),
        ({"jan_folder": 3}, '"jan_folder"'),
        ({"version": "one"}, '"version"'),
    ],
)
def test_a_damaged_file_stops_with_a_clear_message_and_is_left_alone(sfile, content, words):
    write(sfile, content)
    before = sfile.read_bytes()
    with pytest.raises(st.SettingsError) as e:
        st.load(sfile)
    assert words in str(e.value) and str(sfile) in str(e.value)
    assert sfile.read_bytes() == before


def test_unknown_keys_are_kept_when_rewritten(sfile):
    write(sfile, {"version": 1, "device_mode": "remote", "interval": 10})
    s = st.load(sfile)
    assert s.unknown_keys == ["device_mode"]
    s.interval = 20.0
    st.save(s)
    assert json.loads(sfile.read_text()) == {"version": 1, "interval": 20, "device_mode": "remote"}


def test_a_newer_file_is_read_but_never_rewritten(sfile):
    write(sfile, {"version": 99, "interval": 10})
    s = st.load(sfile)
    assert s.newer and s.interval == 10
    with pytest.raises(st.SettingsError, match="newer version"):
        st.save(s)
    assert json.loads(sfile.read_text())["version"] == 99


def test_save_is_atomic_and_private(sfile):
    s = st.load(sfile)
    s.mirror_deletions = True
    st.save(s)
    assert [p.name for p in sfile.parent.iterdir()] == ["settings.json"]  # no temporary file left
    if os.name != "nt":
        assert sfile.stat().st_mode & 0o777 == 0o600


# ---------------------------------------------------------------------------------------------- order
def test_order_db_then_env_then_settings_then_default(sfile, tmp_path):
    write(sfile, {"data_folder": str(tmp_path / "saved")})
    s = st.load(sfile)
    env = {"CHATRECALL_HOME": str(tmp_path / "env")}
    r = st.resolve(s, db=tmp_path / "flag.db", env=env)
    assert (r.db_path, r.db_from) == (tmp_path / "flag.db", "--db")
    r = st.resolve(s, env=env)
    assert (r.db_path, r.db_from) == (tmp_path / "env" / "chatrecall.db", "CHATRECALL_HOME")
    r = st.resolve(s, env={})
    assert (r.db_path, r.db_from) == (tmp_path / "saved" / "chatrecall.db", "settings file")
    r = st.resolve(st.load(tmp_path / "none.json"), env={})
    assert r.db_from == "default" and r.db_path.name == "chatrecall.db"


def test_options_beat_the_settings_file(sfile, tmp_path):
    write(sfile, {"interval": 30, "mirror_deletions": False, "jan_folder": str(tmp_path / "saved-jan")})
    s = st.load(sfile)
    r = st.resolve(s, env={})
    assert (r.interval, r.interval_from, r.jan_folder) == (30.0, "settings file", tmp_path / "saved-jan")
    r = st.resolve(s, interval=2, mirror_deletions=True, jan_dir=tmp_path / "flag-jan", env={})
    assert (r.interval, r.mirror_deletions, r.mirror_from) == (2, True, "option")
    assert r.overrides["jan"] == tmp_path / "flag-jan"


# ---------------------------------------------------------------------------------------------- CLI
@pytest.fixture
def no_env_home(monkeypatch):
    monkeypatch.delenv("CHATRECALL_HOME", raising=False)


def test_config_show_set_unset(capsys, no_env_home):
    assert cli.main(["config", "show"]) == 0
    out = capsys.readouterr().out
    assert "not created yet" in out and "interval          5 s  (default)" in out
    assert cli.main(["config", "set", "interval", "12"]) == 0
    assert cli.main(["config", "set", "mirror-deletions", "on"]) == 0
    capsys.readouterr()
    assert cli.main(["config", "show", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["exists"] and shown["values"]["interval"] == {"value": 12, "from": "settings file"}
    assert shown["values"]["mirror_deletions"] == {"value": True, "from": "settings file"}
    assert cli.main(["config", "unset", "interval"]) == 0
    assert json.loads(st.settings_path().read_text()) == {"version": 1, "mirror_deletions": True}
    assert cli.main(["config", "unset", "interval"]) == 0
    assert "nothing to change" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args, words",
    [
        (["set", "colour", "blue"], "Unknown setting"),
        (["set", "interval", "0"], "at least 1"),
        (["set", "mirror-deletions", "maybe"], "on or off"),
        (["unset", "data-folder"], "isn't changed by removing the setting"),
    ],
)
def test_config_refuses_bad_values_and_writes_nothing(capsys, no_env_home, args, words):
    assert cli.main(["config", *args]) == 1
    assert words in capsys.readouterr().err
    assert not st.settings_path().exists()


def test_config_set_app_folder_checks_it_holds_chats(capsys, no_env_home, jan_data, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli.main(["config", "set", "jan-folder", str(empty)]) == 1
    assert "No Jan chats found" in capsys.readouterr().err
    assert cli.main(["config", "set", "jan-folder", str(jan_data)]) == 0
    assert st.load().jan_folder == jan_data.resolve()


def test_sync_uses_the_settings_file(capsys, no_env_home, jan_data, tmp_path):
    data_folder = tmp_path / "my-archive"
    write(st.settings_path(), {"data_folder": str(data_folder), "jan_folder": str(jan_data)})
    assert cli.main(["sync", "--app", "jan"]) == 0
    assert (data_folder / "chatrecall.db").exists()
    assert str(jan_data) in capsys.readouterr().out
    assert cli.main(["where"]) == 0
    assert str(st.settings_path()) in capsys.readouterr().out


def test_a_damaged_settings_file_stops_commands(capsys, no_env_home):
    write(st.settings_path(), "{oops")
    assert cli.main(["list"]) == 1
    assert "isn't valid JSON" in capsys.readouterr().err
    assert st.settings_path().read_text() == "{oops"


def test_unknown_keys_are_noted_not_fatal(capsys, no_env_home):
    write(st.settings_path(), {"version": 1, "from_the_future": 1})
    assert cli.main(["config", "show"]) == 0
    assert "from_the_future" in capsys.readouterr().err


def test_interval_option_still_checked(capsys):
    assert cli.main(["service", "run", "--interval", "0.5"]) == 1
    assert "at least 1 second" in capsys.readouterr().err


# ---------------------------------------------------------------------------------------------- lock
def test_only_one_lock_holder(tmp_path):
    a, b = SaverLock(tmp_path / "saver.lock"), SaverLock(tmp_path / "saver.lock")
    assert a.try_acquire() and a.try_acquire()  # asking again while holding it is fine
    assert not b.try_acquire()
    a.release()
    assert b.try_acquire()
    b.release()


def wait_for(predicate, timeout=10.0):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_a_saver_waits_while_another_holds_the_lock_then_takes_over(db_path, jan_data, caplog):
    caplog.set_level("INFO", logger="chatrecall.mcp")
    open_database(db_path).close()
    other = SaverLock(lock_path(db_path))
    assert other.try_acquire()
    saver = Saver(db_path, jan_data, interval=0.02)
    saver.start()
    try:
        assert wait_for(lambda: saver.rounds >= 5)
        conn = open_database(db_path)
        assert Archive(conn).stats()["conversations"] == 0  # it saved nothing while waiting
        assert "another ChatRecall is already saving" in caplog.text
        other.release()
        assert wait_for(lambda: Archive(conn).stats()["conversations"] > 0)
        assert "this one saves now" in caplog.text
        conn.close()
    finally:
        saver.stop()
    assert not saver.lock.held  # released on stop, so the next one can save
    assert other.try_acquire()
    other.release()


def test_two_savers_one_saves(db_path, jan_data):
    open_database(db_path).close()
    savers = [Saver(db_path, jan_data, interval=0.02) for _ in range(2)]
    for s in savers:
        s.start()
    try:
        assert wait_for(lambda: all(s.rounds >= 3 for s in savers))
        assert sum(s.lock.held for s in savers) == 1
    finally:
        for s in savers:
            s.stop()
