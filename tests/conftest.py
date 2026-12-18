# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

import itertools
import sqlite3

import pytest

from chatrecall.core import Archive, ConversationIn, MessageIn, open_database


class FakeClock:
    """Deterministic millisecond clock: each call moves time forward by 1 s."""

    def __init__(self, start: int = 1_767_225_600_000) -> None:
        self._ticks = itertools.count(start, 1000)

    def __call__(self) -> int:
        return next(self._ticks)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    """Every test (and any server it starts) gets an empty fake home folder.

    Without this, code that looks for the chat apps' data in their default places would find the
    developer's real chats. Subprocesses inherit these variables.
    """
    home = tmp_path_factory.mktemp("home")
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    for var in ("APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(var, str(home / var.lower()))
    monkeypatch.setenv("CHATRECALL_HOME", str(home / "chatrecall"))
    return home


@pytest.fixture(autouse=True)
def no_python_sqlite(monkeypatch):
    """Python's own sqlite3 must never open a database: every connection goes through the Rust core's SQLite.

    Two SQLite copies in one process release each other's file locks (ROADMAP, R0 results), so a stray
    ``sqlite3.connect`` anywhere would be a real risk to the archive. Its exception classes are still fine.
    """

    def refuse(*args, **kwargs):
        raise AssertionError("Python's sqlite3 opened a database; use chatrecall.core.database instead")

    monkeypatch.setattr(sqlite3, "connect", refuse)
    monkeypatch.setattr(sqlite3.dbapi2, "connect", refuse)


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "data" / "chatrecall.db"


@pytest.fixture
def conn(db_path):
    c = open_database(db_path)
    yield c
    c.close()


@pytest.fixture
def archive(conn):
    return Archive(conn, clock=FakeClock())


def conv(source_id: str = "chat-1", source: str = "lmstudio", **kw) -> ConversationIn:
    return ConversationIn(source=source, source_id=source_id, **kw)


def msgs(*texts: str, roles=("user", "assistant"), keys=None, **kw) -> list[MessageIn]:
    """Alternating user/assistant messages keyed by position unless keys are given."""
    keys = keys or [str(i) for i in range(len(texts))]
    return [
        MessageIn(key=k, position=i, role=roles[i % len(roles)], content=t, **kw)
        for i, (k, t) in enumerate(zip(keys, texts, strict=True))
    ]
