# SPDX-License-Identifier: AGPL-3.0-only
"""Real deletion: `chatrecall delete`, opt-in mirroring of Jan deletions, and erasure from the files."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest

from chatrecall import cli
from chatrecall.core import Archive, open_database, search
from chatrecall.importers import jan

from conftest import conv, msgs

JAN_FIXTURES = Path(__file__).parent / "fixtures" / "jan" / "data"
SECRET = "zanzibarquokka"  # a word that appears nowhere else


def file_bytes(db_path: Path) -> bytes:
    return b"".join(p.read_bytes() for p in db_path.parent.glob(db_path.name + "*") if p.is_file())


def test_tests_cannot_see_the_real_jan_folder():
    assert jan.find_data_dir() is None  # conftest gives every test an empty fake home


def test_delete_conversation_erases_text_from_the_database_files(db_path):
    conn = open_database(db_path)
    archive = Archive(conn)
    archive.sync_conversation(conv("a", source="jan", title="Keep"), msgs("ordinary words here"))
    archive.sync_conversation(conv("b", source="jan", title="Gone"), msgs(f"my {SECRET} note", "ok"))
    archive.set_sync_fingerprint("jan", "b", "fp")
    assert SECRET.encode() in file_bytes(db_path)
    gone = archive.get_conversation("jan", "b")

    assert archive.delete_conversation(gone.id) is True
    archive.erase_leftovers()
    assert archive.get_conversation("jan", "b") is None
    assert archive.sync_fingerprint("jan", "b") is None
    assert search(conn, SECRET) == []
    assert search(conn, "ordinary")  # the other chat is untouched
    assert archive.delete_conversation(gone.id) is False
    conn.close()
    assert SECRET.encode() not in file_bytes(db_path)


@pytest.fixture
def env(tmp_path):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(JAN_FIXTURES, data)
    db = tmp_path / "archive" / "chatrecall.db"

    def run(*args: str) -> int:
        return cli.main(["--db", str(db), *args])

    run.data, run.db = data, db
    assert run("sync", "--jan-dir", str(data)) == 0
    return run


def test_cli_delete_with_yes(env, capsys):
    capsys.readouterr()
    assert env("delete", "1", "--yes") == 0
    assert capsys.readouterr().out.startswith("Deleted chat 1 ")
    conn = open_database(env.db)
    assert Archive(conn).get_conversation_by_id(1) is None
    conn.close()
    assert env("delete", "1", "--yes") == 1
    assert "No chat matches '1'" in capsys.readouterr().err


def test_cli_delete_asks_first(env, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("no\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    capsys.readouterr()
    assert env("delete", "1") == 1
    out = capsys.readouterr().out
    assert "Permanently delete chat 1" in out and "won't save it again unless you restore it" in out
    assert "Nothing deleted." in out
    monkeypatch.setattr("sys.stdin", io.StringIO("yes\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    assert env("delete", "1") == 0


def test_cli_delete_refuses_without_a_terminal(env, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert env("delete", "1") == 1
    assert "add --yes" in capsys.readouterr().err


def test_mirror_deletions_is_opt_in(env, capsys):
    threads = sorted(p for p in (env.data / "threads").iterdir() if p.is_dir())
    shutil.rmtree(threads[0])
    capsys.readouterr()

    assert env("sync", "--jan-dir", str(env.data)) == 0  # default: keep, marked as deleted
    assert "deleted in Jan (kept in the archive)" in capsys.readouterr().out
    conn = open_database(env.db)
    kept = Archive(conn).get_conversation("jan", threads[0].name)
    assert kept is not None and kept.source_deleted_at is not None
    conn.close()

    assert env("sync", "--jan-dir", str(env.data), "--mirror-deletions") == 0
    conn = open_database(env.db)
    assert Archive(conn).get_conversation("jan", threads[0].name) is None
    assert Archive(conn).stats()["conversations"] == len(threads) - 1
    conn.close()


def test_mirror_deletions_respects_the_empty_folder_guard(env):
    for p in (env.data / "threads").iterdir():
        shutil.rmtree(p)
    assert env("sync", "--jan-dir", str(env.data), "--mirror-deletions") == 0
    conn = open_database(env.db)
    assert Archive(conn).stats()["conversations"] > 0  # an empty threads/ folder deletes nothing
    conn.close()
