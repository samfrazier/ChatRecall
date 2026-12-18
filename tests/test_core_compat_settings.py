# SPDX-License-Identifier: AGPL-3.0-only
"""R6: the settings file, the saver lock and the data folder in the Rust core must match the Python code they
replaced.

The Python code is frozen in tests/reference/ as the specification. Settings files are compared by what each
reads (or the exact message each stops with), the bytes each writes back, and the values each resolves; the
lock by holding it with one and trying it with the other.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest

from chatrecall.core import lock, paths
from chatrecall.core import settings as st
from reference import py_lock, py_paths, py_settings

PLATFORMS = ["darwin", "win32", "linux", "freebsd14", "cygwin"]
ENV_KEYS = ["CHATRECALL_HOME", "LOCALAPPDATA", "APPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"]


def envs(rnd: random.Random, n: int):
    for _ in range(n):
        yield {
            k: rnd.choice(["", "/base/x", "/base//y/./", "~/z", "C:/L"])
            for k in ENV_KEYS
            if rnd.random() < 0.5
        }


# ---------------------------------------------------------------------------------------------- where
def test_settings_path_and_default_home_match(tmp_path):
    rnd = random.Random(6)
    for env in envs(rnd, 300):
        platform = rnd.choice(PLATFORMS)
        home = rnd.choice([tmp_path, Path("/home/u"), Path("/home//u/")])
        for new, old in (
            (st.settings_path, py_settings.settings_path),
            (paths.default_home, py_paths.default_home),
        ):
            assert new(platform=platform, env=env, home=home) == old(platform=platform, env=env, home=home)
    assert st.settings_path() == py_settings.settings_path()
    assert paths.default_home() == py_paths.default_home()
    assert paths.default_database_path() == py_paths.default_database_path()


# ---------------------------------------------------------------------------------------------- reading
def outcome(load, path: Path):
    try:
        s = load(path)
    except (st.SettingsError, py_settings.SettingsError) as e:
        return ("error", str(e))
    return (
        str(s.path),
        s.data_folder,
        s.jan_folder,
        s.lmstudio_folder,
        s.interval,
        s.mirror_deletions,
        s.version,
        json.dumps(s.extra),
        s.unknown_keys,
        s.newer,
        s.exists,
        json.dumps(s.as_json()),
    )


ODD_VALUES = [None, True, False, 0, 1, 2, -1, 0.5, 1.0, 1.5, 30, 1e300, "", " ", "x", [], {}, [1], {"a": 1}]
INTERVALS = [
    *ODD_VALUES,
    "30",
    " 2.5\n",
    "1_000",
    "1e1",
    "1_",
    "_1",
    "inf",
    "-inf",
    "nan",
    "0.5",
    "+5",
    "0x10",
]
FOLDERS = [*ODD_VALUES, "/abs", "/abs//x/./y/", "//two/slashes", "///three", "relative/x", "~", "~/sub",
           "~//sub/", " /lead", "/trail ", "/ünï/çødé", "C:/win", "C:\\win", "C:/a//b/./c/", "//server/share/x", "\\\\server\\share"]  # fmt: skip
if os.name == "nt":  # an ill-formed network path there: Python 3.11 refuses it and 3.13 takes it
    FOLDERS.remove("///three")
VERSIONS = [*ODD_VALUES, 3, 99, 10**15]


def random_file(rnd: random.Random) -> dict:
    data: dict = {}
    keys = ["version", "data_folder", "jan_folder", "lmstudio_folder", "interval", "mirror_deletions"]
    for key in rnd.sample(keys, rnd.randint(0, len(keys))):
        if key == "version":
            data[key] = rnd.choice(VERSIONS)
        elif key == "interval":
            data[key] = rnd.choice(INTERVALS)
        elif key == "mirror_deletions":
            data[key] = rnd.choice(ODD_VALUES)
        else:
            data[key] = rnd.choice(FOLDERS)
    for _ in range(rnd.randint(0, 3)):
        data[rnd.choice(["device_mode", "ünknown", "z", "a b"])] = rnd.choice(
            ODD_VALUES + [{"n": [1.5, None, "é"]}]
        )
    return data


def test_reading_matches_on_random_files(tmp_path):
    rnd = random.Random(60)
    path = tmp_path / "cfg" / "settings.json"
    path.parent.mkdir()
    errors = 0
    for _ in range(1500):
        path.write_text(json.dumps(random_file(rnd), indent=rnd.choice([None, 2])), encoding="utf-8")
        got, want = outcome(st.load, path), outcome(py_settings.load, path)
        assert got == want, path.read_text()
        errors += got[0] == "error"
    assert 200 < errors < 1400  # both kinds were tried


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{not json",
        b"[1, 2]",
        b"null",
        b'"text"',
        b"{}",
        b" \n{ }\n ",
        b"\xef\xbb\xbf{}",  # a byte-order mark
        b"\xff\xfe{}",  # not UTF-8
        b'{"interval": NaN}',
        b'{"interval": Infinity}',
        b'{"interval": 10, "interval": 20}',
        b'{"z": 1, "a": 2, "z": 3}',
        b'{"version": 1, "extra": NaN}',
        b'{"interval": 1' + b"0" * 30 + b"}",
        b'{"data_folder": "/a\\u0000b"}',
        b'{"interval": 5}\r\n',
    ],
)
def test_reading_matches_on_odd_files(tmp_path, raw):
    path = tmp_path / "settings.json"
    path.write_bytes(raw)
    assert outcome(st.load, path) == outcome(py_settings.load, path)


def test_a_lone_surrogate_is_refused(tmp_path):
    """Not valid Unicode, so the core can't hold it as text: it stops where Python went on (known difference)."""
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"jan_folder": "/\\ud800"}')
    assert outcome(st.load, path) == ("error", py_settings._problem(path, "isn't valid JSON").args[0])
    old = outcome(py_settings.load, path)
    assert old != outcome(st.load, path)
    if os.name != "nt":  # on Windows "/..." isn't a full path, so Python refuses it for that reason instead
        assert old[2] == Path("/\ud800")


def test_reading_matches_when_the_file_cant_be_read(tmp_path):
    folder = tmp_path / "settings.json"
    folder.mkdir()  # a folder where the file should be
    assert outcome(st.load, folder) == outcome(py_settings.load, folder)
    assert outcome(st.load, tmp_path / "missing.json") == outcome(py_settings.load, tmp_path / "missing.json")
    file = tmp_path / "file"
    file.write_text("x")
    assert outcome(st.load, file / "settings.json") == outcome(py_settings.load, file / "settings.json")


# ---------------------------------------------------------------------------------------------- writing
def test_writing_matches_byte_for_byte(tmp_path):
    rnd = random.Random(61)
    a, b = tmp_path / "a" / "settings.json", tmp_path / "b" / "settings.json"
    written = 0
    for _ in range(600):
        data = random_file(rnd)
        for p in (a, b):
            p.parent.mkdir(exist_ok=True)
            p.write_text(json.dumps(data), encoding="utf-8")
        try:
            new, old = st.load(a), py_settings.load(b)
        except (st.SettingsError, py_settings.SettingsError):
            continue
        change = rnd.choice(["interval", "mirror_deletions", "jan_folder", "nothing"])
        value = {
            "interval": rnd.choice([None, 1.0, 2.5, 20.0, 1e20, 12]),
            "mirror_deletions": rnd.choice([None, True, False]),
            "jan_folder": rnd.choice([None, Path("/jan/data"), Path("/ünï/jan")]),
            "nothing": None,
        }[change]
        if change != "nothing":
            setattr(new, change, value)
            setattr(old, change, value)
        results = []
        for save, s in ((st.save, new), (py_settings.save, old)):
            try:
                save(s)
                results.append("saved")
            except (st.SettingsError, py_settings.SettingsError) as e:
                results.append(str(e).replace(str(b), str(a)))
        assert results[0] == results[1]
        assert a.read_bytes() == b.read_bytes(), a.read_text()
        assert new.exists == old.exists
        written += results[0] == "saved"
    assert written > 50  # fewer on Windows, where "/abs" isn't a full path


def test_a_new_file_and_its_folder_are_made_alike(tmp_path):
    new, old = (
        st.Settings(path=tmp_path / "a" / "deep" / "s.json"),
        py_settings.Settings(path=tmp_path / "b" / "deep" / "s.json"),
    )
    for s in (new, old):
        s.interval, s.extra = 7.5, {"keep": ["é", 1.0, None]}
    st.save(new)
    py_settings.save(old)
    assert new.path.read_bytes() == old.path.read_bytes()
    assert sorted(p.name for p in new.path.parent.iterdir()) == ["s.json"]
    if os.name != "nt":
        assert new.path.stat().st_mode & 0o777 == old.path.stat().st_mode & 0o777 == 0o600


# ---------------------------------------------------------------------------------------------- the class
def test_settings_behaves_like_the_dataclass(tmp_path):
    kwargs = dict(path=tmp_path / "s.json", jan_folder=tmp_path / "j", interval=3.0, extra={"x": 1})
    new, old = st.Settings(**kwargs), py_settings.Settings(**kwargs)
    assert repr(new).replace("chatrecall._core.", "") == repr(old).replace("py_settings.", "")
    assert new == st.Settings(**kwargs) and new != st.Settings(path=tmp_path / "s.json")
    assert (new.unknown_keys, new.newer, new.get("interval"), new.as_json()) == (
        old.unknown_keys,
        old.newer,
        old.get("interval"),
        old.as_json(),
    )
    with pytest.raises(TypeError):
        hash(new)
    new.extra["y"] = 2  # the dict is the object's own, as in a dataclass
    assert new.unknown_keys == ["x", "y"]


# ---------------------------------------------------------------------------------------------- interval
@pytest.mark.parametrize(
    "value",
    [*INTERVALS, "  7  ", "1__0", "1_.5", "١٢", 10**400, None, object(), b"5"],
)
def test_parse_interval_matches(value):
    def run(parse):
        try:
            return parse(value)
        except (TypeError, ValueError) as e:
            return type(e).__name__ if not isinstance(e, ValueError) else "ValueError"
        except OverflowError:
            return "OverflowError"

    got, want = run(st.parse_interval), run(py_settings.parse_interval)
    if value == "١٢":  # non-ASCII digits: Python reads them, the core doesn't (known difference)
        assert (got, want) == ("ValueError", 12.0)
    else:
        assert got == want


# ---------------------------------------------------------------------------------------------- resolving
def resolved(r):
    return (r.db_path, r.db_from, r.jan_folder, r.lmstudio_folder, r.interval, r.interval_from,
            r.mirror_deletions, r.mirror_from, r.overrides)  # fmt: skip


def test_resolving_matches(tmp_path):
    rnd = random.Random(62)
    path = tmp_path / "settings.json"
    for env in envs(rnd, 800):
        data = {
            k: v
            for k, v in {
                "data_folder": rnd.choice([None, str(tmp_path / "saved"), "~/saved"]),
                "jan_folder": rnd.choice([None, str(tmp_path / "saved-jan")]),
                "interval": rnd.choice([None, 30, 2.5]),
                "mirror_deletions": rnd.choice([None, True, False]),
            }.items()
            if v is not None
        }
        path.write_text(json.dumps(data), encoding="utf-8")
        opts = dict(
            db=rnd.choice([None, "", "/flag.db", "~/flag.db", Path("rel/flag.db"), Path("")]),
            jan_dir=rnd.choice([None, "", "/flag-jan", "~/jan", Path("/p//jan/")]),
            lmstudio_dir=rnd.choice([None, "", "/flag-lms"]),
            interval=rnd.choice([None, 2.0, 7]),
            mirror_deletions=rnd.choice([False, True, 0, 1]),
            env=env,
        )
        new = st.resolve(st.load(path), **opts)
        old = py_settings.resolve(py_settings.load(path), **opts)
        assert resolved(new) == resolved(old), (data, opts)


def test_resolved_keeps_the_same_settings_object(tmp_path):
    s = st.load(tmp_path / "none.json")
    r = st.resolve(s, env={})
    assert r.settings is s
    s.interval = 9.0
    assert r.settings.interval == 9.0
    with pytest.raises(AttributeError):
        r.interval = 1.0  # frozen, as before


# ---------------------------------------------------------------------------------------------- lock
def test_lock_path_matches():
    for db in ["/data/chatrecall.db", "chatrecall.db", "/data//x/chatrecall.db", Path("rel/a.db")]:
        assert lock.lock_path(db) == py_lock.lock_path(db)


def test_the_old_and_new_locks_keep_each_other_out(tmp_path):
    """While both versions may run (an old MCP server and a new service), only one may save."""
    path = tmp_path / "data" / "saver.lock"
    new, old = lock.SaverLock(path), py_lock.SaverLock(path)
    assert new.try_acquire() and new.held
    assert not old.try_acquire()
    new.release()
    assert not new.held
    assert old.try_acquire()
    assert not new.try_acquire()
    old.release()
    assert new.try_acquire()
    new.release()
    assert new.path == old.path == path
