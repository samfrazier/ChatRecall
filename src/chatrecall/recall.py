# SPDX-License-Identifier: AGPL-3.0-only
"""How recall finds and orders past messages, shared by the MCP tools and memory packages.

The work is done by the Rust core (``crates/core/src/recall.rs``). The rules were tuned on real cross-app
tests (see docs/design.md, "How recall_search orders results"):

1. Messages containing **all** the words, each chat's best match first.
2. If there are fewer than asked for: more messages from **those same chats** with some of the words.
3. Then other chats' messages with some of the words, in relevance order.

Lookup chats (where ChatRecall's own tools were used) repeat other chats, so original chats come first.
Chats in local incognito mode are never returned.
"""

from __future__ import annotations

from collections.abc import Iterable

from chatrecall import _core
from chatrecall.core.database import Connection

# Tools whose use makes a chat a "lookup chat" (its answers repeat other chats). Not recall_info.
LOOKUP_TOOLS: tuple[str, ...] = _core.LOOKUP_TOOLS
# Dropped from a query only when no message contains all of its words.
STOPWORDS: frozenset[str] = _core.STOPWORDS
# The first line of every memory package (context.py). A chat where a package was pasted repeats other chats.
PACKAGE_HEADER: str = _core.PACKAGE_HEADER

Ranked = _core.Ranked


class _LetterWords:
    """Letters and digits only: "Garden_Party" and "garden-party" are two words, as people read them.

    Stands in for the regular expression this used to be (``WORD.findall(text)``)."""

    def findall(self, text: str) -> list[str]:
        return _core.letter_words(text)


WORD = _LetterWords()


def meaningful_words(text: str) -> list[str]:
    return _core.meaningful_words(text)


def strip_markup(text: str) -> tuple[str, int]:
    """Remove [[...]] markup. Returns the cleaned text and how many pieces were removed."""
    return _core.strip_markup(text)


def lookup_chat_ids(conn: Connection, ids: Iterable[int] | None = None) -> set[int]:
    """Which of these chats (or all, if ``ids`` is None) are lookup chats: a reply called one of
    ChatRecall's recall tools or imitated such a call in its text, or a memory package was pasted in."""
    return _core.lookup_chat_ids(conn, ids)


def current_chat_ids(conn: Connection, since: int) -> set[int]:
    """Chats that are probably being asked in right now (see the core for the rules)."""
    return _core.current_chat_ids(conn, since)


def chat_word_counts(conn: Connection, words: list[str], chat_ids: set[int]) -> dict[int, int]:
    """How many of ``words`` each chat contains anywhere in its current messages."""
    return _core.chat_word_counts(conn, list(words), chat_ids)


def rank(
    conn: Connection,
    query: str,
    *,
    limit: int,
    app: str | None = None,
    created_before: int | None = None,
    snippet_words: int = 32,
    originals_only: bool = False,
) -> Ranked:
    """Find and order messages for ``query``. ``originals_only`` drops lookup chats entirely (memory
    packages); otherwise they're only returned when nothing else matches (recall_search)."""
    return _core.rank(
        conn,
        query,
        limit=limit,
        app=app,
        created_before=created_before,
        snippet_words=snippet_words,
        originals_only=originals_only,
    )
