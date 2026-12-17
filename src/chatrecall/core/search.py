"""Keyword search over archived messages (SQLite FTS5, ranked with BM25).

User text is never passed to FTS5 raw: it's split into words and "quoted phrases", each quoted,
so punctuation or FTS operators in a query can't cause syntax errors. By default all words must
match; ``any_words=True`` matches messages containing any of them (BM25 still ranks messages that
contain more of the words, and rarer words, higher).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from chatrecall.core.database import Connection
from chatrecall.core.models import INCOGNITO_SQL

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
    chat_time: int | None = None  # the chat's last activity (or start): a date for messages without one


def build_match_query(text: str, *, any_words: bool = False) -> str | None:
    """Turn free text into a safe FTS5 query, or None if it has no searchable words."""
    terms = []
    for phrase, word in _PHRASE_OR_WORD.findall(text):
        if phrase:
            words = _WORD.findall(phrase)
            if words:
                terms.append('"' + " ".join(words) + '"')
        else:
            terms.append(f'"{word}"')
    return (" OR " if any_words else " ").join(terms) if terms else None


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
    query = build_match_query(text, any_words=any_words)
    if query is None or limit <= 0:
        return []
    columns = "{content thinking}" if include_thinking else "{content}"
    sql = [
        "SELECT m.id, m.conversation_id, c.source, c.source_id, c.title, m.key, m.revision, m.position,",
        "       m.role, m.superseded_at, m.created_at, COALESCE(c.updated_at, c.created_at) AS chat_time,",
        "       snippet(messages_fts, -1, ?, ?, '…', ?) AS snip, bm25(messages_fts) AS rank",
        "FROM messages_fts",
        "JOIN messages m ON m.id = messages_fts.rowid",
        "JOIN conversations c ON c.id = m.conversation_id",
        "WHERE messages_fts MATCH ?",
    ]
    params: list = [marks[0], marks[1], max(1, min(snippet_words, 64)), f"{columns} : ({query})"]
    if not include_superseded:
        sql.append("AND m.superseded_at IS NULL")
    if exclude_incognito:
        sql.append("AND NOT " + INCOGNITO_SQL.format(t="c.title"))
    if source is not None:
        sql.append("AND c.source = ?")
        params.append(source)
    if created_before is not None:
        sql.append(
            "AND NOT (CASE WHEN m.created_at IS NOT NULL THEN m.created_at >= ?"
            " ELSE m.role = 'user' AND m.first_seen_at >= ? AND m.position = (SELECT MAX(p.position)"
            " FROM messages p WHERE p.conversation_id = m.conversation_id AND p.superseded_at IS NULL) END)"
        )
        params += [created_before, created_before]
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
            chat_time=r["chat_time"],
        )
        for r in conn.execute("\n".join(sql), params)
    ]
