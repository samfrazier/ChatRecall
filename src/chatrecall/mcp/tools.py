# SPDX-License-Identifier: AGPL-3.0-only
"""The recall tools offered to chat models, written for small local models.

Results are plain readable text (small models handle it better than JSON), capped well below the
host app's limit (Jan cuts tool output at 40,000 characters). Lessons from testing with a 4B model in
Jan shaped the wording: name the trigger phrases, say "the Jan app" (not "Jan", which reads as the
month), don't wrap matches in brackets (models quote them), and don't trust an app filter blindly.

The tools' names, descriptions, schemas and results live in the Rust core (``chatrecall._core``), so the
app will offer exactly the same tools. ``recall_info`` describes this computer and is answered here.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chatrecall import _core
from chatrecall.mcp.protocol import Tool, ToolError
from chatrecall.recall import (  # noqa: F401 (re-exported)
    LOOKUP_TOOLS,
    WORD,
    current_chat_ids,
    lookup_chat_ids,
    rank,
)

DEFAULT_MAX_CHARS: int = _core.TOOLS_DEFAULT_MAX_CHARS
# Messages this recent are skipped by search: they're the question being asked right now.
RECENT_MS: int = _core.TOOLS_RECENT_MS
# Offered unless --tools says otherwise. All of them only read.
ALL_TOOLS: tuple[str, ...] = _core.TOOLS_ALL
# Tools that change something: only offered when named in --tools.
OPT_IN_TOOLS: tuple[str, ...] = _core.TOOLS_OPT_IN
KNOWN_TOOLS: tuple[str, ...] = _core.TOOLS_KNOWN
# Chats in which the model called ChatRecall's own tools are "lookup chats" (see chatrecall.recall).
LOOKUP_LABEL: str = _core.TOOLS_LOOKUP_LABEL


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

    conn_factory: Callable[[], Any]
    enabled: Sequence[str] = ALL_TOOLS
    now_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000
    max_chars: int = DEFAULT_MAX_CHARS
    db_path: Path | None = None  # for recall_info and recall_export
    app_overrides: Mapping[str, Any] = field(default_factory=dict)  # --jan-dir / --lmstudio-dir
    session: dict[str, Any] = field(default_factory=dict)  # e.g. "client": the app that connected
    trust_saves: bool = False  # --trust-saves: allowing recall_save in the app's prompt is the approval

    def has(self, tool: str) -> bool:
        return tool in self.enabled


def _call(name: str, ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    client = ctx.session.get("client")
    return _core.tool_call(
        ctx.conn_factory,
        name,
        args,
        stats,
        enabled=list(ctx.enabled),
        now_ms=ctx.now_ms(),
        max_chars=ctx.max_chars,
        db_path=ctx.db_path,
        client=client if isinstance(client, str) else None,
        trust_saves=ctx.trust_saves,
    )


def _describe(name: str) -> Callable[[Context], str]:
    def describe(ctx: Context) -> str:
        return _core.tool_description(name, enabled=list(ctx.enabled), trust_saves=ctx.trust_saves)

    describe.__name__ = describe.__qualname__ = f"{name.removeprefix('recall_')}_description"
    return describe


search_description = _describe("recall_search")
list_description = _describe("recall_list")
conversation_description = _describe("recall_conversation")
context_description = _describe("recall_context")
info_description = _describe("recall_info")
save_description = _describe("recall_save")
export_description = _describe("recall_export")

SEARCH_SCHEMA: dict[str, Any] = _core.tool_schema("recall_search")
LIST_SCHEMA: dict[str, Any] = _core.tool_schema("recall_list")
CONVERSATION_SCHEMA: dict[str, Any] = _core.tool_schema("recall_conversation")
CONTEXT_SCHEMA: dict[str, Any] = _core.tool_schema("recall_context")
INFO_SCHEMA: dict[str, Any] = _core.tool_schema("recall_info")
SAVE_SCHEMA: dict[str, Any] = _core.tool_schema("recall_save")
EXPORT_SCHEMA: dict[str, Any] = _core.tool_schema("recall_export")


def recall_search(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    return _call("recall_search", ctx, args, stats)


def recall_list(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    return _call("recall_list", ctx, args, stats)


def recall_conversation(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    return _call("recall_conversation", ctx, args, stats)


def recall_context(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    return _call("recall_context", ctx, args, stats)


def recall_save(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    return _call("recall_save", ctx, args, stats)


def recall_export(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    return _call("recall_export", ctx, args, stats)


def recall_info(ctx: Context, args: dict[str, Any], stats: CallStats) -> str:
    from chatrecall import where

    if ctx.db_path is None:
        raise ToolError("ChatRecall can't tell where its data is from here.")
    info = where.describe(Path(ctx.db_path), ctx.conn_factory(), ctx.app_overrides)
    stats.results = info.chats
    return where.as_text(info)


HANDLERS: dict[str, Callable[[Context, dict[str, Any], CallStats], str]] = {
    "recall_search": recall_search,
    "recall_list": recall_list,
    "recall_conversation": recall_conversation,
    "recall_context": recall_context,
    "recall_info": recall_info,
    "recall_save": recall_save,
    "recall_export": recall_export,
}


# ---------------------------------------------------------------------------------------------- registry
def build_tools(
    ctx: Context, wrap: Callable[[str, ToolHandler], Callable[[dict[str, Any]], str]]
) -> list[Tool]:
    tools = []
    for name, title, description, schema, hints in _core.tool_definitions(
        list(ctx.enabled), trust_saves=ctx.trust_saves
    ):
        fn = HANDLERS[name]
        tools.append(
            Tool(
                name=name,
                title=title,
                description=description,
                input_schema=schema,
                handler=wrap(name, lambda args, stats, fn=fn: fn(ctx, args, stats)),
                annotations=hints,
            )
        )
    return tools
