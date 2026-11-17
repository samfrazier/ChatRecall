"""Keyword search over archived messages (SQLite FTS5, ranked with BM25).

User text is never passed to FTS5 raw: it's split into words and "quoted phrases", each quoted,
so punctuation or FTS operators in a query can't cause syntax errors. All words must match.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

_PHRASE_OR_WORD = re.compile(r'"([^"]+)"|(\w+)', re.UNICODE)
_WORD = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class SearchHit:
    message_id: int
    conversation_id: int
    source: str
    source_id: str
    conversation_title: str | None
    key: str
    revision: int
    position: int
    role: str
    snippet: str
    score: float  # higher is more relevant
    is_current: bool
    created_at: int | None


def build_match_query(text: str) -> str | None:
    """Turn free text into a safe FTS5 query, or None if it has no searchable words."""
    terms = []
    for phrase, word in _PHRASE_OR_WORD.findall(text):
        if phrase:
            words = _WORD.findall(phrase)
            if words:
                terms.append('"' + " ".join(words) + '"')
        else:
            terms.append(f'"{word}"')
    return " ".join(terms) if terms else None


def search(
    conn: sqlite3.Connection,
    text: str,
    *,
    source: str | None = None,
    conversation_id: int | None = None,
    include_superseded: bool = False,
    include_thinking: bool = False,
    limit: int = 20,
) -> list[SearchHit]:
    """Find messages matching ``text``, best first.

    By default only current message text is searched; older revisions and the model's
    "thinking" text are opt-in.
    """
    query = build_match_query(text)
    if query is None or limit <= 0:
        return []
    columns = "{content thinking}" if include_thinking else "{content}"
    sql = [
        "SELECT m.id, m.conversation_id, c.source, c.source_id, c.title, m.key, m.revision, m.position,",
        "       m.role, m.superseded_at, m.created_at,",
        "       snippet(messages_fts, -1, '[', ']', '…', 16) AS snip, bm25(messages_fts) AS rank",
        "FROM messages_fts",
        "JOIN messages m ON m.id = messages_fts.rowid",
        "JOIN conversations c ON c.id = m.conversation_id",
        "WHERE messages_fts MATCH ?",
    ]
    params: list = [f"{columns} : ({query})"]
    if not include_superseded:
        sql.append("AND m.superseded_at IS NULL")
    if source is not None:
        sql.append("AND c.source = ?")
        params.append(source)
    if conversation_id is not None:
        sql.append("AND m.conversation_id = ?")
        params.append(conversation_id)
    sql.append("ORDER BY rank, m.id LIMIT ?")
    params.append(limit)

    return [
        SearchHit(
            message_id=r["id"],
            conversation_id=r["conversation_id"],
            source=r["source"],
            source_id=r["source_id"],
            conversation_title=r["title"],
            key=r["key"],
            revision=r["revision"],
            position=r["position"],
            role=r["role"],
            snippet=r["snip"],
            score=-r["rank"],
            is_current=r["superseded_at"] is None,
            created_at=r["created_at"],
        )
        for r in conn.execute("\n".join(sql), params)
    ]
