# SPDX-License-Identifier: AGPL-3.0-only
"""FROZEN REFERENCE (tests only): the Python code before the Rust port (R4), the specification the Rust core
is tested against. Don't change it; only its imports point at the other reference modules.

How recall finds and orders past messages, shared by the MCP tools and memory packages.

The rules were tuned on real cross-app tests (see docs/design.md, "How recall_search orders results"):

1. Messages containing **all** the words, each chat's best match first.
2. If there are fewer than asked for: more messages from **those same chats** with some of the words.
3. Then other chats' messages with some of the words, in relevance order.

Lookup chats (where ChatRecall's own tools were used) repeat other chats, so original chats come first.
Chats in local incognito mode are never returned.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from chatrecall.core import SearchHit, search
from chatrecall.core.database import Connection
from chatrecall.export import app_name

# Tools whose use makes a chat a "lookup chat" (its answers repeat other chats). Not recall_info.
LOOKUP_TOOLS = ("recall_search", "recall_list", "recall_conversation", "recall_context")

# Dropped from a query only when no message contains all of its words.
_STOPWORD_TEXT = """a about after again all also am an and any are as at be been before being both but by can
    could did do does doing done for from had has have having he her here hers him his how i if in into is it
    its just me more most my no nor not now of off on once only or other our ours out over own same she
    should so some such than that the their theirs them then there these they this those through to too
    under until up very was we were what when where which while who whom why will with would you your
    yours chat chats conversation conversations talk talked discuss discussed said say remember recall
    earlier previous before last time"""
STOPWORDS = frozenset(_STOPWORD_TEXT.split())
# Letters and digits only: "Garden_Party" and "garden-party" are two words, as people read them.
WORD = re.compile(r"[^\W_]+", re.UNICODE)


def meaningful_words(text: str) -> list[str]:
    return [w for w in WORD.findall(text) if w.lower() not in STOPWORDS]


# How small models *imitate* a tool call in their reply text instead of making one (seen with a 4B model
# in Jan: "[[recall_search:query=...]]", followed by invented details presented as memory). A chat with
# such a reply is treated like a lookup chat, so its made-up "recall" never feeds later recalls.
_IMITATION_PATTERNS = ("[[{t}", "{t}(", "{t}:", '"name": "{t}"', "<{t}")


# Markup small models put into text: imitated tool calls and made-up citations, e.g.
# "[[recall_search:query=...]]" or "[[cite:https://...]]".
MARKUP = re.compile(r"\[\[[^\[\]\n]{0,300}\]\]")


def strip_markup(text: str) -> tuple[str, int]:
    """Remove [[...]] markup. Returns the cleaned text and how many pieces were removed."""
    cleaned, n = MARKUP.subn("", text)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip(), n


def _imitation_sql() -> tuple[str, list[str]]:
    likes, params = [], []
    for tool in LOOKUP_TOOLS:
        for pattern in _IMITATION_PATTERNS:
            likes.append("m.content LIKE ? ESCAPE '\\'")
            params.append("%" + pattern.format(t=tool).replace("_", "\\_") + "%")
    return "(" + " OR ".join(likes) + ")", params


# The first line of every memory package (context.py). A chat where a package was pasted repeats other chats.
PACKAGE_HEADER = "# Memory package: "


def lookup_chat_ids(conn: Connection, ids: set[int] | None = None) -> set[int]:
    """Which of these chats (or all, if ``ids`` is None) are lookup chats: a reply called one of
    ChatRecall's recall tools or imitated such a call in its text, or a memory package was pasted in.

    Importers record tool names (never inputs or outputs) in message metadata as ``tools_used``.
    """
    if ids is not None and not ids:
        return set()
    called = (
        "SELECT m.conversation_id FROM messages m, json_each(m.metadata, '$.tools_used') t"
        " WHERE m.superseded_at IS NULL AND t.value IN (" + ", ".join("?" * len(LOOKUP_TOOLS)) + ")"
    )
    imitation, imitation_params = _imitation_sql()
    imitated = (
        "SELECT m.conversation_id FROM messages m WHERE m.superseded_at IS NULL AND m.role = 'assistant'"
        " AND " + imitation
    )
    params: list[Any] = list(LOOKUP_TOOLS)
    in_ids = ""
    if ids is not None:
        in_ids = " AND m.conversation_id IN (" + ", ".join("?" * len(ids)) + ")"
    pasted = "SELECT m.conversation_id FROM messages m WHERE m.superseded_at IS NULL AND m.content LIKE ? ESCAPE '\\'"
    sql = called + in_ids + " UNION " + imitated + in_ids + " UNION " + pasted + in_ids
    params = (
        list(LOOKUP_TOOLS)
        + (sorted(ids) if ids else [])
        + imitation_params
        + (sorted(ids) if ids else [])
        + ["%" + PACKAGE_HEADER.replace("_", "\\_").replace("%", "\\%") + "%"]
        + (sorted(ids) if ids else [])
    )
    return {r[0] for r in conn.execute(sql, params)}


def current_chat_ids(conn: Connection, since: int) -> set[int]:
    """Chats that are probably being asked in right now. The apps save the question before the model calls
    a tool, and Jan titles a new chat after it, so "give me my garden chat" would otherwise find itself.

    * Messages with their own time (Jan): a user message from ``since`` (ms) or later. Jan also saves the
      model's reply while it's being written (between tool calls), so the question isn't always last.
    * Messages without one (LM Studio, which doesn't save unfinished replies): the last message is the
      user's, first saved by ChatRecall from ``since`` on, with no reply yet. (Not "first seen recently"
      alone: right after a first sync, every message was.)
    """
    rows = conn.execute(
        "SELECT m.conversation_id FROM messages m WHERE m.superseded_at IS NULL AND m.role = 'user' AND ("
        "  (m.created_at IS NOT NULL AND m.created_at >= ?)"
        "  OR (m.created_at IS NULL AND m.first_seen_at >= ? AND m.position = (SELECT MAX(p.position)"
        "      FROM messages p WHERE p.conversation_id = m.conversation_id AND p.superseded_at IS NULL)))",
        (since, since),
    )
    return {r[0] for r in rows}


def chat_word_counts(conn: Connection, words: list[str], chat_ids: set[int]) -> dict[int, int]:
    """How many of ``words`` each chat contains anywhere in its current messages (with the same word
    matching as search, so "clocks" counts for "clock")."""
    counts = dict.fromkeys(chat_ids, 0)
    if not chat_ids:
        return counts
    in_ids = ", ".join("?" * len(chat_ids))
    for word in dict.fromkeys(w.lower() for w in words):
        rows = conn.execute(
            "SELECT DISTINCT m.conversation_id FROM messages_fts f JOIN messages m ON m.id = f.rowid"
            f" WHERE messages_fts MATCH ? AND m.superseded_at IS NULL AND m.conversation_id IN ({in_ids})",
            ['{content} : "' + word.replace('"', "") + '"', *sorted(chat_ids)],
        )
        for (cid,) in rows:
            counts[cid] += 1
    return counts


def one_per_chat_first(hits: list[SearchHit]) -> list[SearchHit]:
    """Each chat's best match first (in rank order), then the rest. Keeps one chat that repeats the
    search words many times (e.g. several failed attempts at the same question) from filling every place."""
    firsts: list[SearchHit] = []
    rest: list[SearchHit] = []
    seen: set[int] = set()
    for h in hits:
        (rest if h.conversation_id in seen else firsts).append(h)
        seen.add(h.conversation_id)
    return firsts + rest


@dataclass
class Ranked:
    hits: list[SearchHit]  # best first, at most `limit`
    match: str | None = None  # "all", "any" or "all+any"
    note: str = ""  # how the results were found, for the model
    app: str | None = None  # the app filter that was actually applied (None: all apps)
    app_fell_back: bool = False  # an app filter found nothing, so all apps were searched
    lookups: set[int] = field(default_factory=set)  # lookup chats among the results
    collapsed: list[int] = field(default_factory=list)  # lookup chats left out because originals exist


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

    def run(text: str, any_words: bool, source: str | None) -> list[SearchHit]:
        return search(
            conn,
            text,
            source=source,
            any_words=any_words,
            snippet_words=snippet_words,
            marks=("", ""),
            created_before=created_before,
            exclude_incognito=True,
            limit=max(limit * 4, 40),  # a pool to group by chat and drop lookups from, then cut
        )

    def find(source: str | None) -> tuple[list[SearchHit], str, str]:
        hits = run(query, False, source)
        if hits:
            return hits, "", "all"
        # Models often pass whole sentences. Fall back to messages containing any of the
        # meaningful words; BM25 still ranks messages with more (and rarer) words first.
        words = meaningful_words(query)
        if words and len(WORD.findall(query)) > 1:  # one word: AND and OR are the same
            hits = run(" ".join(words), True, source)
            if hits:
                return hits, "No message contained all the words, so these contain some of them.\n", "any"
            return [], "", "any"
        return [], "", "all"

    out = Ranked(hits=[], app=app)
    hits, out.note, out.match = find(app)
    if not hits and app:
        # Small models set the app filter without being asked. Don't let it hide the answer.
        hits, out.note, out.match = find(None)
        if hits:
            out.note = (
                f"Nothing matched in {app_name(app)} app chats, so these are from all apps.\n{out.note}"
            )
            out.app, out.app_fell_back = None, True
    if not hits:
        return out

    lookups = lookup_chat_ids(conn, {h.conversation_id for h in hits})
    words = meaningful_words(query)
    full_originals = [h for h in hits if h.conversation_id not in lookups]
    partial: set[int] = set()  # message IDs that contain only some of the words
    if out.match == "all" and len(words) > 1 and len(full_originals) < limit:
        # Fill the remaining places with messages containing some of the words. Two cases seen in testing:
        # the detail is in a message that lacks one search word ("I'd name her Biscuit" vs "dog breed
        # name"), and lookup chats repeat an earlier question word for word while the original chat
        # said it differently. Order: all words, then some words; original chats before lookups.
        seen = {h.message_id for h in hits}
        extra = [h for h in run(" ".join(words), True, out.app) if h.message_id not in seen]
        lookups |= lookup_chat_ids(conn, {h.conversation_id for h in extra})
        extra_originals = [h for h in extra if h.conversation_id not in lookups]
        if extra_originals:
            out.match = "all+any"
            partial = {h.message_id for h in extra}
            full_lookups = [h for h in hits if h.conversation_id in lookups]
            extra_lookups = [h for h in extra if h.conversation_id in lookups]
            hits = full_originals + extra_originals + full_lookups + extra_lookups
            out.note += (
                "Only earlier lookups contained all the words, so original chats containing some of them "
                "come first.\n"
                if not full_originals
                else "Messages containing all the words come first, then messages containing some of them.\n"
            )
    originals = [h for h in hits if h.conversation_id not in lookups]
    if originals or originals_only:
        # Small models pick lookup chats by their tempting titles even when labeled, so when original
        # chats were found, lookups are only named, not returned.
        out.collapsed = list(dict.fromkeys(h.conversation_id for h in hits if h.conversation_id in lookups))
        hits = originals
    out.lookups = lookups & {h.conversation_id for h in hits}
    # Order: messages with all the words (each chat's best first), then more from those same chats
    # (where "I'd name her Biscuit" sits next to "a beagle is a lovely breed"), then other chats'
    # messages with some of the words. Spreading across chats only helps among full matches (where
    # repeated questions pile up); partial matches keep their relevance order, so a strong chat's next
    # message beats weak strangers.
    full = [h for h in hits if h.message_id not in partial]
    full_chats = {h.conversation_id for h in full}
    more_same = [h for h in hits if h.message_id in partial and h.conversation_id in full_chats]
    others = [h for h in hits if h.message_id in partial and h.conversation_id not in full_chats]
    out.hits = (one_per_chat_first(full) + more_same + others)[:limit]
    return out
