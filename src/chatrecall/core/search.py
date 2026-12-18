# SPDX-License-Identifier: AGPL-3.0-only
"""Keyword search over archived messages (SQLite FTS5, ranked with BM25).

The work is done by the Rust core (``crates/core/src/search.rs``).

User text is never passed to FTS5 raw: it's split into words and "quoted phrases", each quoted,
so punctuation or FTS operators in a query can't cause syntax errors. By default all words must
match; ``any_words=True`` matches messages containing any of them (BM25 still ranks messages that
contain more of the words, and rarer words, higher).
"""

from __future__ import annotations

from chatrecall import _core
from chatrecall.core.database import Connection

# One search result (defined in the Rust core).
SearchHit = _core.SearchHit


def build_match_query(text: str, *, any_words: bool = False) -> str | None:
    """Turn free text into a safe FTS5 query, or None if it has no searchable words."""
    return _core.build_match_query(text, any_words=any_words)


def search(
    conn: Connection,
    text: str,
    *,
    source: str | None = None,
    conversation_id: int | None = None,
    include_superseded: bool = False,
    include_thinking: bool = False,
    any_words: bool = False,
    snippet_words: int = 16,
    marks: tuple[str, str] = ("[", "]"),
    created_before: int | None = None,
    exclude_incognito: bool = False,
    limit: int = 20,
) -> list[SearchHit]:
    """Find messages matching ``text``, best first.

    By default only current message text is searched; older revisions and the model's
    "thinking" text are opt-in. ``marks`` surround matched words in snippets. ``created_before``
    (ms) skips messages created at or after that time: the question being asked right now. Messages
    with no time of their own (LM Studio) are skipped only if they're a user message that ChatRecall
    first saw after that time *and* is still the last message of its chat (a question with no reply
    yet). A recent chat that already has its reply stays findable. ``exclude_incognito`` leaves out
    chats in local incognito mode (the recall tools do; the user's own CLI search doesn't).
    """
    return _core.search(
        conn,
        text,
        source=source,
        conversation_id=conversation_id,
        include_superseded=include_superseded,
        include_thinking=include_thinking,
        any_words=any_words,
        snippet_words=snippet_words,
        marks=marks,
        created_before=created_before,
        exclude_incognito=exclude_incognito,
        limit=limit,
    )
