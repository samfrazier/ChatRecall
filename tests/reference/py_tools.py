# SPDX-License-Identifier: AGPL-3.0-only
"""FROZEN REFERENCE (tests only): the Python code before the Rust port (R7), the specification the Rust core
is tested against. Don't change it.

The recall tools offered to chat models, written for small local models.

Results are plain readable text (small models handle it better than JSON), capped well below the
host app's limit (Jan cuts tool output at 40,000 characters). Lessons from testing with a 4B model in
Jan shaped the wording: name the trigger phrases, say "the Jan app" (not "Jan", which reads as the
month), don't wrap matches in brackets (models quote them), and don't trust an app filter blindly.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from chatrecall import packages
from chatrecall.context import DEFAULT_BUDGET, MAX_BUDGET, MIN_BUDGET, build_package, tokens
from chatrecall.core import Archive, SearchHit, StoredConversation, is_incognito
from chatrecall.core.database import Connection
from chatrecall.core.search import build_match_query
from chatrecall.export import app_name
from chatrecall.mcp.protocol import Tool, ToolError
from chatrecall.recall import (  # noqa: F401 (re-exported)
    LOOKUP_TOOLS,
    WORD,
    current_chat_ids,
    lookup_chat_ids,
    rank,
)

DEFAULT_MAX_CHARS = 20_000
# Speaker labels as the model should read them ("You" would be ambiguous to a model).
ROLE_LABELS = {"user": "User", "assistant": "Assistant", "system": "System prompt", "tool": "Tool output"}
APPS = ("jan", "lmstudio")
SEARCH_DEFAULT_LIMIT, SEARCH_MAX_LIMIT = 10, 50
LIST_DEFAULT_LIMIT, LIST_MAX_LIMIT = 20, 100
READ_DEFAULT_MESSAGES, READ_MAX_MESSAGES = 40, 200
# Messages this recent are skipped by search: they're the question being asked right now.
RECENT_MS = 120_000

# Offered unless --tools says otherwise. All of them only read.
ALL_TOOLS = ("recall_search", "recall_list", "recall_conversation", "recall_context", "recall_info")
# Tools that change something: only offered when named in --tools.
OPT_IN_TOOLS = ("recall_save", "recall_export")
KNOWN_TOOLS = ALL_TOOLS + OPT_IN_TOOLS
_WORD = WORD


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

    conn_factory: Callable[[], Connection]
    enabled: Sequence[str] = ALL_TOOLS
    now_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000
    max_chars: int = DEFAULT_MAX_CHARS
    db_path: Path | None = None  # for recall_info
    app_overrides: Mapping[str, Any] = field(default_factory=dict)  # --jan-dir / --lmstudio-dir
    session: dict[str, Any] = field(default_factory=dict)  # e.g. "client": the app that connected
    trust_saves: bool = False  # --trust-saves: allowing recall_save in the app's prompt is the approval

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
# answers (see chatrecall.recall).
LOOKUP_LABEL = "a lookup of earlier chats"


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
    if ctx.has("recall_context"):
        then += " To pick up a whole project or topic, recall_context gathers more background in one go."
    if ctx.has("recall_save"):
        then += (
            " But when the user gives you NEW information to keep ('remember that the party is on Saturday'), "
            "that's not a search: save it with recall_save."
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
    # Skip the question the user is asking right now (it's saved before the model searches).
    r = rank(conn, query, limit=limit, app=app, created_before=ctx.now_ms() - RECENT_MS)
    stats.match = r.match
    scope = f" in {app_name(r.app)} app chats" if r.app else ""
    if not r.hits:
        stats.results = 0
        return (
            f"No saved messages{scope} match {query!r}. Try different keywords, synonyms, or fewer words. "
            "(Only chats that ChatRecall has saved can be found.)"
        )
    hits, note, lookups, collapsed = r.hits, r.note, r.lookups, r.collapsed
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
    current = current_chat_ids(conn, ctx.now_ms() - RECENT_MS)  # the chat being asked in isn't a past chat
    summaries = [
        s
        for s in Archive(conn).summaries(source=app)
        if not is_incognito(s.conversation.title) and s.conversation.id not in current
    ]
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
    collapsed: list[int] = []
    if any(s.conversation.id not in lookups for s in summaries):
        # As in search: when original chats exist, lookups are only named, not listed (in testing a model
        # still opened listed lookups first, labels or not).
        collapsed = [s.conversation.id for s in summaries if s.conversation.id in lookups]
        summaries = [s for s in summaries if s.conversation.id not in lookups]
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
    footer = ""
    if collapsed:
        ids = ", ".join(map(str, collapsed[:8])) + (", …" if len(collapsed) > 8 else "")
        n = len(collapsed)
        footer = (
            f"\n\nAlso {n} earlier lookup{'s' if n != 1 else ''} (chat {ids}), which only repeat other chats;"
            " the chats above are the originals."
        )
    elif lookups:
        order += f"; all of them are {LOOKUP_LABEL}s"
    return f"{count}{more}, {order}:\n\n{text}{footer}"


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
    return f"{header}{shown}\n\n" + "\n\n".join(blocks) + footer + save_reminder(ctx, "\n\n")


# --------------------------------------------------------------------------------------- recall_context
def context_description(ctx: Context) -> str:
    return (
        "Gather background from the user's saved chats (the Jan app and LM Studio) on one topic: the most "
        "relevant parts of their earlier conversations, grouped by chat, within a size budget. Use it when "
        "the user wants to continue or pick up a past project ('let's keep working on…', 'where were we "
        "with…'), asks you to load, bring in or get up to speed on a topic from earlier chats, or when a few "
        "search results aren't enough background. Pass the topic as a few keywords (e.g. 'garden watering "
        "script'). Then work from it directly: don't ask the user to repeat what it contains."
    )


CONTEXT_SCHEMA = {
    "type": "object",
    "properties": {
        "topic": {
            "type": "string",
            "description": "The project or topic, as a few keywords, e.g. 'garden watering script'.",
        },
        "budget": {
            "type": "integer",
            "minimum": MIN_BUDGET,
            "maximum": MAX_BUDGET,
            "description": f"Maximum size in tokens (default {DEFAULT_BUDGET}). Larger gives more detail.",
        },
    },
    "required": ["topic"],
    "additionalProperties": False,
}


def recall_context(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    topic = args.get("topic")
    if not isinstance(topic, str) or not topic.strip():
        raise ToolError("`topic` is required: give a few keywords for the project or topic.")
    if build_match_query(topic) is None:
        raise ToolError("`topic` has no searchable words: use letters or numbers.")
    stats.query_chars = len(topic)
    budget = _int_arg(args, "budget", DEFAULT_BUDGET, MIN_BUDGET, MAX_BUDGET)
    # Skip the question being asked right now, as search does.
    pkg = build_package(
        ctx.conn_factory(), topic.strip(), budget=budget, created_before=ctx.now_ms() - RECENT_MS
    )
    stats.results = len(pkg.chats)
    if pkg.empty:
        return pkg.text
    if ctx.has("recall_conversation"):
        return (
            pkg.text
            + "\nTo read one of these chats in full, call recall_conversation with its chat ID.\n"
            + save_reminder(ctx)
        )
    return pkg.text + save_reminder(ctx)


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


# ------------------------------------------------------------------------------------------ recall_save
def save_reminder(ctx: Context, sep: str = "\n") -> str:
    """Appended to results that load background, when recall_save is on. In testing, a model asked to
    'load my plan, then save a summary' wrote the summary into its reply and stopped; this is the moment
    to remind it."""
    if not ctx.has("recall_save"):
        return ""
    return (
        f"{sep}If the user asked you to save or remember something, call recall_save now with your summary."
    )


def save_description(ctx: Context) -> str:
    return (
        "Save a short note or memory package you wrote, so it can be brought back in later chats: e.g. a "
        "summary of a project's decisions, open questions and next steps, or a single fact ('my sister's "
        "birthday is June 5'). Use it ONLY when the user asks you to keep something, in any words: 'save "
        "this', 'save that', 'remember this', 'remember that…', 'don't forget that…', 'keep a note of…', "
        "'make a note', 'store this for later'. 'Remember that …' followed by new information means: save it "
        "(don't search for it). Writing the summary in your reply does NOT save it: "
        "to save, you must call this tool with the text. Write the text yourself, from this conversation and "
        "what you looked up; include only what was actually said or decided, never guesses, and no tool-call "
        "or citation markup. Give it a short "
        "name for the topic (e.g. 'garden watering script'). "
        + (
            "The user approves the save in the app's approval prompt."
            if ctx.trust_saves
            else "The user is asked to approve the save, and until they also approve it with ChatRecall, it's "
            "marked as written by a model and not checked."
        )
    )


SAVE_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": "A short name for the topic, e.g. 'garden watering script'.",
        },
        "text": {
            "type": "string",
            "description": f"The package: plain text or Markdown, at most about {packages.MODEL_MAX_TOKENS} tokens.",
        },
        "sources": {
            "type": "array",
            "items": {"type": "integer"},
            "description": "Chat IDs it's based on, if you looked any up (e.g. [12, 15]).",
        },
    },
    "required": ["name", "text"],
    "additionalProperties": False,
}


def recall_save(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    name, text = args.get("name"), args.get("text")
    if not isinstance(text, str):
        raise ToolError("`text` is required: the package you wrote, as text.")
    raw = args.get("sources") or []
    sources = (
        [int(x) for x in raw if isinstance(x, int | float) and not isinstance(x, bool)]
        if isinstance(raw, list)
        else []
    )
    stats.query_chars = len(name) if isinstance(name, str) else 0
    try:
        saved, updated = packages.save_model(
            ctx.conn_factory(),
            name,
            text,
            saved_by=ctx.session.get("client"),
            sources=sources,
            approved_in_app=ctx.trust_saves,
        )
    except packages.PackageError as e:
        raise ToolError(str(e)) from None
    stats.results = 1
    verb = "Updated" if updated else "Saved"
    if saved.trusted:
        return (
            f'{verb} the package "{saved.name}" (about {tokens(saved.body)} tokens). It\'s marked as written by a '
            "model and was approved when the user allowed the save, so recall will use it for this topic. "
            "Tell the user it was saved."
        )
    return (
        f'{verb} the package "{saved.name}" (about {tokens(saved.body)} tokens). It\'s marked as written by a model '
        "and not checked: until the user approves it (they can review it with `chatrecall package show "
        f'"{saved.name}"` and approve it with `chatrecall package approve "{saved.name}"`), recall uses it only '
        "after their original chats. Tell the user it was saved and that they can approve it."
    )


# ---------------------------------------------------------------------------------------- recall_export
EXPORT_FORMATS = {"md": ".md", "markdown": ".md", "json": ".json"}


def export_description(ctx: Context) -> str:
    find = " Find the chat ID with recall_search or recall_list first." if ctx.has("recall_search") else ""
    return (
        "Save one of the user's saved chats as a file on their computer, when they ask for a file, copy, "
        "export or download of a chat ('give me the file for the trip chat', 'export that conversation', "
        "'save that chat as a document'). Needs the chat ID (the number shown as 'Chat 12')." + find + " "
        "Markdown (default) opens in any text editor; JSON is for programs. The file goes into ChatRecall's "
        "exports folder, never anywhere else, and never replaces an earlier file. Give the user the path "
        "exactly as returned. If no saved chat matches what the user asked for, say so; never export a "
        "different chat instead. Don't use it to read a chat yourself: use recall_conversation."
    )


EXPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "integer", "minimum": 1, "description": "The chat ID, e.g. 12 for 'Chat 12'."},
        "format": {
            "type": "string",
            "enum": ["md", "json"],
            "description": "md (Markdown, the default) or json.",
        },
    },
    "required": ["id"],
    "additionalProperties": False,
}


def _new_file(folder: Path, stem: str, ext: str) -> tuple[Path, Any]:
    """Create a file that didn't exist before: 'name.md', else 'name (2).md', … Never overwrites."""
    folder.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        path = folder / (f"{stem}{ext}" if n == 1 else f"{stem} ({n}){ext}")
        try:
            return path, path.open("x", encoding="utf-8")
        except FileExistsError:
            continue
    raise ToolError("Too many exports of this chat already; ask the user to tidy the exports folder.")


def recall_export(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    from chatrecall import copies, where
    from chatrecall.export import conversation_record, render

    raw = args.get("id")
    if isinstance(raw, str) and _CHAT_ID.match(raw):
        raw = int(_CHAT_ID.match(raw).group(1))
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ToolError("`id` is required: the chat number, e.g. 12 for 'Chat 12' in search results.")
    fmt = args.get("format") or "md"
    ext = EXPORT_FORMATS.get(fmt.lower().strip(" .")) if isinstance(fmt, str) else None
    if ext is None:
        raise ToolError("`format` must be md or json.")
    if ctx.db_path is None:
        raise ToolError("ChatRecall can't tell where its data folder is from here.")
    archive = Archive(ctx.conn_factory())
    conv = archive.get_conversation_by_id(raw)
    if conv is None:
        hint = " Use recall_search or recall_list to find chat IDs." if ctx.has("recall_list") else ""
        raise ToolError(f"There is no saved chat with ID {raw}.{hint}")
    if conv.id in current_chat_ids(archive.conn, ctx.now_ms() - RECENT_MS):
        raise ToolError(
            f"Chat {raw} is the conversation happening right now, not an earlier chat, so it isn't exported. "
            "If the user asked for an earlier chat, find it with recall_search or recall_list; if none "
            "matches, tell them so instead of exporting something else."
        )
    if is_incognito(conv.title):
        raise ToolError(
            f"Chat {raw} is in local incognito mode, so it can't be exported from a chat. The user can export "
            f"it themselves with `chatrecall export {raw}`."
        )
    rec = conversation_record(archive, conv)
    text = render([rec], "json" if ext == ".json" else "md", exported_at=ctx.now_ms())
    # The name comes from the chat's own title and ID, never from the model.
    stem = copies.file_name(conv.id, conv.title, conv.created_at or conv.first_seen_at).removesuffix(".md")
    path, f = _new_file(where.exports_folder(Path(ctx.db_path)), stem, ext)
    with f:
        f.write(text)
    stats.results = 1
    kind = "JSON" if ext == ".json" else "Markdown"
    lookup = (
        " Tell the user that in this chat, earlier chats were looked up with ChatRecall, so it mostly repeats"
        " them; if they meant an original chat, offer to find it."
        if lookup_chat_ids(archive.conn, {conv.id})
        else ""
    )
    return (
        f'Saved chat {conv.id} "{_title(conv)}" ({len(rec["messages"])} messages) as a {kind} file:\n{path}\n'
        "Give the user this path exactly. They can open the folder in a terminal with `chatrecall open`."
        + lookup
    )


# ---------------------------------------------------------------------------------------------- registry
def build_tools(
    ctx: Context, wrap: Callable[[str, ToolHandler], Callable[[dict[str, Any]], str]]
) -> list[Tool]:
    specs = {
        "recall_search": ("Search past chats", search_description, SEARCH_SCHEMA, recall_search),
        "recall_list": ("List saved chats", list_description, LIST_SCHEMA, recall_list),
        "recall_context": (
            "Gather background on a topic",
            context_description,
            CONTEXT_SCHEMA,
            recall_context,
        ),
        "recall_info": ("Where your chats are saved", info_description, INFO_SCHEMA, recall_info),
        "recall_save": ("Save a memory package", save_description, SAVE_SCHEMA, recall_save),
        "recall_export": ("Save a chat as a file", export_description, EXPORT_SCHEMA, recall_export),
        "recall_conversation": (
            "Read a saved chat",
            conversation_description,
            CONVERSATION_SCHEMA,
            recall_conversation,
        ),
    }
    tools = []
    for name in KNOWN_TOOLS:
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
                # recall_save and recall_export write (a package, a new file); the others only read.
                annotations={
                    "readOnlyHint": name not in OPT_IN_TOOLS,
                    "destructiveHint": False,
                    "openWorldHint": False,
                },
            )
        )
    return tools
