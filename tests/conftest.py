from __future__ import annotations

import itertools

import pytest

from chatrecall.core import Archive, ConversationIn, MessageIn, open_database


class FakeClock:
    """Deterministic millisecond clock: each call moves time forward by 1 s."""

    def __init__(self, start: int = 1_767_225_600_000) -> None:
        self._ticks = itertools.count(start, 1000)

    def __call__(self) -> int:
        return next(self._ticks)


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
