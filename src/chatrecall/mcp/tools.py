"""The recall tools offered to chat models, written for small local models.

Results are plain readable text (small models handle it better than JSON), capped well below the
host app's limit (Jan cuts tool output at 40,000 characters). Lessons from testing with a 4B model in
Jan shaped the wording: name the trigger phrases, say "the Jan app" (not "Jan", which reads as the
month), don't wrap matches in brackets (models quote them), and don't trust an app filter blindly.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from chatrecall.core import Archive, SearchHit, StoredConversation, is_incognito, search
from chatrecall.core.search import build_match_query
from chatrecall.export import app_name
from chatrecall.mcp.protocol import Tool, ToolError

DEFAULT_MAX_CHARS = 20_000
# Speaker labels as the model should read them ("You" would be ambiguous to a model).
ROLE_LABELS = {"user": "User", "assistant": "Assistant", "system": "System prompt", "tool": "Tool output"}
APPS = ("jan", "lmstudio")
SEARCH_DEFAULT_LIMIT, SEARCH_MAX_LIMIT = 10, 50
LIST_DEFAULT_LIMIT, LIST_MAX_LIMIT = 20, 100
READ_DEFAULT_MESSAGES, READ_MAX_MESSAGES = 40, 200
# Messages this recent are skipped by search: they're the question being asked right now.
RECENT_MS = 120_000

ALL_TOOLS = ("recall_search", "recall_list", "recall_conversation", "recall_info")
# Tools whose use makes a chat a "lookup chat" (its answers repeat other chats). Not recall_info.
LOOKUP_TOOLS = ("recall_search", "recall_list", "recall_conversation")

# Dropped from a query only when no message contains all of its words (see recall_search).
_STOPWORD_TEXT = """a about after again all also am an and any are as at be been before being both but by can
    could did do does doing done for from had has have having he her here hers him his how i if in into is it
    its just me more most my no nor not now of off on once only or other our ours out over own same she
    should so some such than that the their theirs them then there these they this those through to too
    under until up very was we were what when where which while who whom why will with would you your
    yours chat chats conversation conversations talk talked discuss discussed said say remember recall
    earlier previous before last time"""
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())
_WORD = re.compile(r"\w+", re.UNICODE)


@dataclass
class CallStats:
    """What a tool call did, for the usage log. Never holds query text or results."""

    results: int = 0
    query_chars: int = 0
    match: str | None = None


ToolHandler = Callable[[dict[str, Any], CallStats], str]


@dataclass(frozen=True)
class Context:
    """What the tools need: the database, which tools are on (to point between them), and a clock."""

    conn_factory: Callable[[], sqlite3.Connection]
    enabled: Sequence[str] = ALL_TOOLS
    now_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000
    max_chars: int = DEFAULT_MAX_CHARS
    db_path: Path | None = None  # for recall_info
    app_overrides: Mapping[str, Any] = field(default_factory=dict)  # --jan-dir / --lmstudio-dir

    def has(self, tool: str) -> bool:
        return tool in self.enabled


# ---------------------------------------------------------------------------------------------- helpers
def _date(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d")


def _where(source: str, ms: int | None) -> str:
    when = _date(ms)
    return f"{app_name(source)} app, {when}" if when else f"{app_name(source)} app"


def _int_arg(args: dict[str, Any], name: str, default: int, lo: int, hi: int) -> int:
    value = args.get(name, default)
    if value is None or value == "":
        return default
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value)  # small models sometimes send numbers as strings
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"`{name}` must be a whole number between {lo} and {hi}.")
    return max(lo, min(value, hi))


def _app_arg(args: dict[str, Any]) -> str | None:
    app = args.get("app")
    if app in (None, "", "any", "all"):
        return None
    key = app.lower().replace(" ", "").replace("_", "") if isinstance(app, str) else None
    if key not in APPS:
        raise ToolError(f"`app` must be one of: {', '.join(APPS)} (or leave it out to search all apps).")
    return key


def _str_arg(args: dict[str, Any], name: str) -> str | None:
    value = args.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise ToolError(f"`{name}` must be text.")
    return value.strip()


def _cap(blocks: list[str], max_chars: int) -> tuple[str, int]:
    """Join whole blocks until the cap. Returns the text and how many blocks fit."""
    out, used = [], 0
    for block in blocks:
        if out and used + len(block) + 2 > max_chars:
            break
        out.append(block)
        used += len(block) + 2
    return "\n\n".join(out), len(out)


def _title(conv: StoredConversation) -> str:
    return conv.title or "(untitled)"


# Chats in which the model called ChatRecall's own tools are "lookup chats": their answers repeat other
# chats. They stay saved and searchable, but originals come first so recall doesn't build answers on
# answers. Importers record tool names (never inputs or outputs) in message metadata as `tools_used`.
LOOKUP_LABEL = "a lookup of earlier chats"


def lookup_chat_ids(conn: sqlite3.Connection, ids: set[int] | None = None) -> set[int]:
    """Which of these chats (or all, if ``ids`` is None) used ChatRecall's tools."""
    sql = (
        "SELECT DISTINCT m.conversation_id FROM messages m, json_each(m.metadata, '$.tools_used') t"
        " WHERE m.superseded_at IS NULL AND t.value IN (" + ", ".join("?" * len(LOOKUP_TOOLS)) + ")"
    )
    params: list[Any] = list(LOOKUP_TOOLS)
    if ids is not None:
        if not ids:
            return set()
        sql += " AND m.conversation_id IN (" + ", ".join("?" * len(ids)) + ")"
        params += sorted(ids)
    return {r[0] for r in conn.execute(sql, params)}


def _one_per_chat_first(hits: list[SearchHit]) -> list[SearchHit]:
    """Each chat's best match first (in rank order), then the rest. Keeps one chat that repeats the
    search words many times (e.g. several failed attempts at the same question) from filling every place."""
    firsts: list[SearchHit] = []
    rest: list[SearchHit] = []
    seen: set[int] = set()
    for h in hits:
        (rest if h.conversation_id in seen else firsts).append(h)
        seen.add(h.conversation_id)
    return firsts + rest


def _originals_first(items: list, key: Callable[[Any], int], lookups: set[int]) -> list:
    """Stable: keeps the order within originals and within lookup chats."""
    return [x for x in items if key(x) not in lookups] + [x for x in items if key(x) in lookups]


# ---------------------------------------------------------------------------------------- recall_search
def search_description(ctx: Context) -> str:
    then = (
        " To read a whole chat, call recall_conversation with its chat ID."
        if ctx.has("recall_conversation")
        else ""
    )
    return (
        "Search the user's saved chat history: all their past conversations in the Jan app and LM Studio. "
        "Use it whenever the user refers to anything from before this conversation, for example "
        "'what did we decide about…', 'remember when…', 'what did we figure out about…', 'find the chat "
        "where…', 'like last time', 'continue / pick up where we left off on…'. Also use it when the user "
        "asks about their own plans, choices or ideas as if you should know them, e.g. 'what was I "
        "thinking about getting?', 'which one did I pick?', 'what name did I choose?', 'what was my plan "
        "for…?': they may have said it in another chat. Search first, before saying you don't know, "
        "that you can't access their thoughts, or asking them to repeat it. "
        "Pass a few distinctive keywords (names, topics, technical terms), not a whole sentence. "
        "Returns the best-matching messages with chat ID, chat title, app, date, who wrote it, and an "
        "excerpt. If nothing is found, try other keywords or synonyms before telling the user." + then
    )


SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Keywords to look for, e.g. 'sourdough starter' or 'password coach'.",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": SEARCH_MAX_LIMIT,
            "description": f"Maximum number of results (default {SEARCH_DEFAULT_LIMIT}).",
        },
        "app": {
            "type": "string",
            "enum": list(APPS),
            "description": "Leave this out. Only set it if the user explicitly asks for chats from one app.",
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}


def _format_hit(n: int, h: SearchHit, lookup: bool) -> str:
    who = ROLE_LABELS.get(h.role, h.role)
    snippet = " ".join(h.snippet.split())
    where = _where(h.source, h.created_at or h.chat_time) + (f"; {LOOKUP_LABEL}" if lookup else "")
    title = h.conversation_title or "(untitled)"
    return f'{n}. Chat {h.conversation_id}: "{title}" ({where})\n   {who}: {snippet}'


def recall_search(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ToolError("`query` is required: give a few keywords to search for.")
    stats.query_chars = len(query)
    limit = _int_arg(args, "limit", SEARCH_DEFAULT_LIMIT, 1, SEARCH_MAX_LIMIT)
    app = _app_arg(args)
    if build_match_query(query) is None:
        raise ToolError("`query` has no searchable words: use letters or numbers.")
    conn = ctx.conn_factory()
    before = ctx.now_ms() - RECENT_MS  # skip the question the user is asking right now

    def run(text: str, any_words: bool, source: str | None) -> list[SearchHit]:
        return search(
            conn,
            text,
            source=source,
            any_words=any_words,
            snippet_words=32,
            marks=("", ""),
            created_before=before,
            exclude_incognito=True,
            limit=max(limit * 4, 40),  # a pool to group by chat and drop lookups from, then cut
        )

    def find(source: str | None) -> tuple[list[SearchHit], str]:
        hits = run(query, False, source)
        stats.match = "all"
        if hits:
            return hits, ""
        # Models often pass whole sentences. Fall back to messages containing any of the
        # meaningful words; BM25 still ranks messages with more (and rarer) words first.
        words = [w for w in _WORD.findall(query) if w.lower() not in _STOPWORDS]
        if words and len(_WORD.findall(query)) > 1:  # one word: AND and OR are the same
            stats.match = "any"
            hits = run(" ".join(words), True, source)
            if hits:
                return hits, "No message contained all the words, so these contain some of them.\n"
        return [], ""

    hits, note = find(app)
    scope = f" in {app_name(app)} app chats" if app else ""
    if not hits and app:
        # Small models set the app filter without being asked. Don't let it hide the answer.
        hits, note = find(None)
        if hits:
            note = f"Nothing matched in {app_name(app)} app chats, so these are from all apps.\n" + note
            scope = ""

    if not hits:
        stats.results = 0
        return (
            f"No saved messages{scope} match {query!r}. Try different keywords, synonyms, or fewer words. "
            "(Only chats that ChatRecall has saved can be found.)"
        )
    lookups = lookup_chat_ids(conn, {h.conversation_id for h in hits})
    words = [w for w in _WORD.findall(query) if w.lower() not in _STOPWORDS]
    full_originals = [h for h in hits if h.conversation_id not in lookups]
    partial: set[int] = set()  # message IDs that contain only some of the words
    if stats.match == "all" and len(words) > 1 and len(full_originals) < limit:
        # Fill the remaining places with messages containing some of the words. Two cases seen in testing:
        # the detail is in a message that lacks one search word ("I'd name her Biscuit" vs "dog breed
        # name"), and lookup chats repeat an earlier question word for word while the original chat
        # said it differently. Order: all words, then some words; original chats before lookups.
        seen = {h.message_id for h in hits}
        extra = [
            h for h in run(" ".join(words), True, None if scope == "" else app) if h.message_id not in seen
        ]
        lookups |= lookup_chat_ids(conn, {h.conversation_id for h in extra})
        extra_originals = [h for h in extra if h.conversation_id not in lookups]
        if extra_originals:
            stats.match = "all+any"
            partial = {h.message_id for h in extra}
            full_lookups = [h for h in hits if h.conversation_id in lookups]
            hits = (
                full_originals
                + extra_originals
                + full_lookups
                + [h for h in extra if h.conversation_id in lookups]
            )
            note += (
                "Only earlier lookups contained all the words, so original chats containing some of them "
                "come first.\n"
                if not full_originals
                else "Messages containing all the words come first, then messages containing some of them.\n"
            )
    originals = [h for h in hits if h.conversation_id not in lookups]
    collapsed: list[int] = []
    if originals:
        # Small models pick lookup chats by their tempting titles even when labeled, so when original
        # chats were found, lookups are only named in one line instead of listed as results.
        collapsed = list(dict.fromkeys(h.conversation_id for h in hits if h.conversation_id in lookups))
        hits = originals
    # Order: messages with all the words (each chat's best first), then more from those same chats
    # (where "I'd name her Biscuit" sits next to "a beagle is a lovely breed"), then other chats'
    # messages with some of the words.
    full = [h for h in hits if h.message_id not in partial]
    full_chats = {h.conversation_id for h in full}
    more_same = [h for h in hits if h.message_id in partial and h.conversation_id in full_chats]
    others = [h for h in hits if h.message_id in partial and h.conversation_id not in full_chats]
    # Spreading across chats only helps among full matches (where repeated questions pile up);
    # partial matches keep their relevance order, so a strong chat's next message beats weak strangers.
    hits = (_one_per_chat_first(full) + more_same + others)[:limit]
    blocks = [_format_hit(i, h, h.conversation_id in lookups) for i, h in enumerate(hits, 1)]
    text, shown = _cap(blocks, ctx.max_chars - 400)  # leave room for the header and footer
    stats.results = shown
    more = f" Showing the first {shown}; use narrower keywords for fewer." if shown < len(hits) else ""
    noun = "message" if len(hits) == 1 else "messages"
    header = f"Found {len(hits)} matching {noun}{scope} for {query!r}, best first.{more}\n{note}\n"
    footer = ""
    if collapsed:
        ids = ", ".join(map(str, collapsed[:8])) + (", …" if len(collapsed) > 8 else "")
        n = len(collapsed)
        footer += (
            f"\n\nAlso mentioned in {n} earlier lookup{'s' if n != 1 else ''} (chat {ids}), which only repeat "
            "other chats; the results above are the original chats."
        )
    if any(h.conversation_id in lookups for h in hits[:shown]):
        footer += (
            f'\n\nResults marked "{LOOKUP_LABEL}" come from chats where you already looked things up; '
            "prefer the original chats."
        )
    if ctx.has("recall_conversation"):
        footer += (
            "\n\nIf these excerpts don't fully answer the user's question, call recall_conversation with the "
            "best chat's ID now and answer from it; don't ask the user whether to open it."
        )
    return header + text + footer


# ------------------------------------------------------------------------------------------ recall_list
def list_description(ctx: Context) -> str:
    then = (
        " Then use recall_conversation with a chat ID to read one." if ctx.has("recall_conversation") else ""
    )
    return (
        "List the user's saved chats (from the Jan app and LM Studio), most recently active first, with "
        "chat ID, title, app, date and number of messages. Use it when the user asks what they chatted "
        "about recently, wants to browse their chats, or names a chat by its title. For finding a topic "
        "inside chats, recall_search is usually better." + then
    )


LIST_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "Only chats whose title contains these words, e.g. 'password coach'.",
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": LIST_MAX_LIMIT,
            "description": f"Maximum number of chats (default {LIST_DEFAULT_LIMIT}).",
        },
        "app": {
            "type": "string",
            "enum": list(APPS),
            "description": "Leave this out. Only set it if the user explicitly asks for chats from one app.",
        },
    },
    "additionalProperties": False,
}


def recall_list(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    limit = _int_arg(args, "limit", LIST_DEFAULT_LIMIT, 1, LIST_MAX_LIMIT)
    app = _app_arg(args)
    title = _str_arg(args, "title")
    stats.query_chars = len(title) if title else 0
    conn = ctx.conn_factory()
    summaries = [s for s in Archive(conn).summaries(source=app) if not is_incognito(s.conversation.title)]
    if title:
        words = [w.lower() for w in _WORD.findall(title)]
        summaries = [s for s in summaries if all(w in (s.conversation.title or "").lower() for w in words)]
    scope = f" from the {app_name(app)} app" if app else ""
    named = f" with {title!r} in the title" if title else ""
    if not summaries:
        stats.results = 0
        hint = " Try fewer title words, or recall_search to search inside chats." if title else ""
        return f"No saved chats{scope}{named}.{hint}"
    lookups = lookup_chat_ids(conn, {s.conversation.id for s in summaries})
    summaries = _originals_first(summaries, lambda s: s.conversation.id, lookups)
    lines = []
    for s in summaries[:limit]:
        c = s.conversation
        when = c.updated_at or c.created_at or c.first_seen_at
        gone = f", deleted in the {app_name(c.source)} app but kept here" if c.source_deleted_at else ""
        gone += f"; {LOOKUP_LABEL}" if c.id in lookups else ""
        noun = "message" if s.message_count == 1 else "messages"
        lines.append(f'Chat {c.id}: "{_title(c)}" ({_where(c.source, when)}, {s.message_count} {noun}{gone})')
    text, shown = _cap(lines, ctx.max_chars - 300)
    text = text.replace("\n\n", "\n")
    stats.results = shown
    total = len(summaries)
    count = f"{total} saved chat{'s' if total != 1 else ''}{scope}{named}"
    more = f"; showing the first {shown}" if shown < total else ""
    order = "most recent first"
    if lookups & {s.conversation.id for s in summaries[:shown]}:
        order += f", with chats that were {LOOKUP_LABEL} listed last (prefer the originals)"
    return f"{count}{more}, {order}:\n\n{text}"


# ----------------------------------------------------------------------------------- recall_conversation
def conversation_description(ctx: Context) -> str:
    return (
        "Read one saved chat in full, by its chat ID (the number shown as 'Chat 12' by recall_search or "
        "recall_list). Use it when search excerpts aren't enough: to see the whole discussion, the final "
        "decision, or the code that was written, or to continue a past project where it left off. Open "
        "it yourself when you need it; there's no need to ask the user first. Long "
        "chats come in parts; the result says how to get the next part."
    )


CONVERSATION_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "integer", "minimum": 1, "description": "The chat ID, e.g. 12 for 'Chat 12'."},
        "start": {
            "type": "integer",
            "minimum": 1,
            "description": "Message number to start from (default 1). Use it to read the next part.",
        },
        "max_messages": {
            "type": "integer",
            "minimum": 1,
            "maximum": READ_MAX_MESSAGES,
            "description": f"Maximum number of messages to return (default {READ_DEFAULT_MESSAGES}).",
        },
    },
    "required": ["id"],
    "additionalProperties": False,
}

_CHAT_ID = re.compile(r"^\s*(?:chat\s*#?\s*)?(\d+)\s*$", re.IGNORECASE)


def recall_conversation(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    raw = args.get("id")
    if isinstance(raw, str) and _CHAT_ID.match(raw):
        raw = int(_CHAT_ID.match(raw).group(1))  # models sometimes send "Chat 12"
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ToolError("`id` is required: the chat number, e.g. 12 for 'Chat 12' in search results.")
    archive = Archive(ctx.conn_factory())
    conv = archive.get_conversation_by_id(raw)
    if conv is None:
        hint = " Use recall_search or recall_list to find chat IDs." if ctx.has("recall_list") else ""
        raise ToolError(f"There is no saved chat with ID {raw}.{hint}")
    if is_incognito(conv.title):
        raise ToolError(
            f"Chat {raw} is in local incognito mode: the user chose to keep it saved but out of recall, so its "
            "content isn't available. Don't guess what it says."
        )
    messages = archive.messages(conv.id)
    total = len(messages)
    start = _int_arg(args, "start", 1, 1, max(total, 1))
    count = _int_arg(args, "max_messages", READ_DEFAULT_MESSAGES, 1, READ_MAX_MESSAGES)

    when = conv.created_at or conv.first_seen_at
    gone = (
        f" It was deleted in the {app_name(conv.source)} app; ChatRecall kept this copy."
        if conv.source_deleted_at
        else ""
    )
    if lookup_chat_ids(archive.conn, {conv.id}):
        gone += (
            " In this chat, earlier chats were looked up, so its answers repeat them; the original chats"
            " are the better source."
        )
    header = f'Chat {conv.id}: "{_title(conv)}" ({_where(conv.source, when)}), {total} messages.{gone}\n'
    if total == 0:
        stats.results = 0
        return header + "\nThis chat has no saved messages."

    budget = ctx.max_chars - len(header) - 300
    blocks: list[str] = []
    used = 0
    end = start - 1  # last message number included
    cut_inside = False
    for number, m in enumerate(messages[start - 1 : start - 1 + count], start):
        label = f"[{number}] {ROLE_LABELS.get(m.role, m.role)}"
        if m.created_at:
            label += f" ({datetime.fromtimestamp(m.created_at / 1000).strftime('%Y-%m-%d %H:%M')})"
        extra = m.metadata.get("non_text_parts") if isinstance(m.metadata, dict) else None
        if extra:
            label += f" [also had: {', '.join(map(str, extra))}]"
        block = f"{label}:\n{m.content.strip() or '(no text)'}"
        if used + len(block) + 2 > budget:
            if not blocks:  # a single huge message: show its start rather than nothing
                block = block[: max(budget - 60, 200)].rstrip() + "\n…(message cut here)"
                blocks.append(block)
                end, cut_inside = number, True
            break
        blocks.append(block)
        used += len(block) + 2
        end = number
    stats.results = len(blocks)

    shown = f"Showing messages {start}–{end}." if end > start else f"Showing message {start}."
    if end < total:
        footer = (
            f"\n\n(Messages {end + 1}–{total} not shown. To read on, call recall_conversation with "
            f"id={conv.id} and start={end + 1}.)"
        )
    elif cut_inside:
        footer = "\n\n(The end of that message was too long to show.)"
    else:
        footer = "\n\n(End of chat.)"
    return f"{header}{shown}\n\n" + "\n\n".join(blocks) + footer


# ------------------------------------------------------------------------------------------ recall_info
def info_description(ctx: Context) -> str:
    return (
        "Tell the user where ChatRecall saves their chat history on this computer: the folder and file, "
        "its size, how many chats are saved from each app (the Jan app, LM Studio), where those chats are "
        "read from, and when something was last saved. Use it when the user asks where their chats, "
        "history or memories are stored, how much is saved, or whether their data leaves their computer. "
        "Give them the paths exactly as written."
    )


INFO_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def recall_info(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    from chatrecall import where

    if ctx.db_path is None:
        raise ToolError("ChatRecall can't tell where its data is from here.")
    info = where.describe(Path(ctx.db_path), ctx.conn_factory(), ctx.app_overrides)
    stats.results = info.chats
    return where.as_text(info)


# ---------------------------------------------------------------------------------------------- registry
def build_tools(
    ctx: Context, wrap: Callable[[str, ToolHandler], Callable[[dict[str, Any]], str]]
) -> list[Tool]:
    specs = {
        "recall_search": ("Search past chats", search_description, SEARCH_SCHEMA, recall_search),
        "recall_list": ("List saved chats", list_description, LIST_SCHEMA, recall_list),
        "recall_info": ("Where your chats are saved", info_description, INFO_SCHEMA, recall_info),
        "recall_conversation": (
            "Read a saved chat",
            conversation_description,
            CONVERSATION_SCHEMA,
            recall_conversation,
        ),
    }
    tools = []
    for name in ALL_TOOLS:
        if not ctx.has(name):
            continue
        title, describe, schema, fn = specs[name]
        tools.append(
            Tool(
                name=name,
                title=title,
                description=describe(ctx),
                input_schema=schema,
                handler=wrap(name, lambda args, stats, fn=fn: fn(ctx, args, stats)),
                annotations={"readOnlyHint": True, "openWorldHint": False},
            )
        )
    return tools
