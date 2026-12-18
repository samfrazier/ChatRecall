# SPDX-License-Identifier: AGPL-3.0-only
"""The MCP server: protocol handling (both eras), recall_search, the usage log, and real stdio."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from chatrecall import cli
from chatrecall.core import Archive, MessageIn, open_database
from chatrecall.mcp import protocol, tools
from chatrecall.mcp.protocol import (
    LEGACY_VERSIONS,
    META_CLIENT_CAPS,
    META_SERVER_INFO,
    META_VERSION,
    MODERN_VERSIONS,
    Server,
    Tool,
    ToolError,
)
from chatrecall.mcp.server import Saver, UsageLog, build_server

from conftest import conv, msgs

SRC = Path(__file__).resolve().parent.parent / "src"

MODERN_META = {META_VERSION: MODERN_VERSIONS[0], META_CLIENT_CAPS: {}}


def req(method, params=None, id=1):
    m = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        m["params"] = params
    return m


def echo_server():
    def echo(args):
        if args.get("fail") == "tool":
            raise ToolError("bad argument")
        if args.get("fail") == "crash":
            raise RuntimeError("boom")
        return f"echo {args.get('text', '')}"

    tool = Tool("echo", "Echo text.", {"type": "object"}, echo)
    return Server("test", "1.0", [tool], instructions="Use echo.")


# ------------------------------------------------------------------------------------------- protocol
def test_legacy_initialize_echoes_supported_version():
    s = echo_server()
    r = s.handle(req("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}}))
    assert r["result"]["protocolVersion"] == "2025-06-18"
    assert r["result"]["serverInfo"] == {"name": "test", "version": "1.0"}
    assert r["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert r["result"]["instructions"] == "Use echo."
    assert "resultType" not in r["result"]


def test_legacy_initialize_offers_newest_legacy_version_for_unknown():
    r = echo_server().handle(req("initialize", {"protocolVersion": "2099-01-01"}))
    assert r["result"]["protocolVersion"] == LEGACY_VERSIONS[0]


def test_notifications_and_responses_get_no_reply():
    s = echo_server()
    assert s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert s.handle({"jsonrpc": "2.0", "id": 5, "result": {}}) is None


def test_legacy_tools_list_and_call():
    s = echo_server()
    tools_ = s.handle(req("tools/list"))["result"]["tools"]
    assert tools_ == [{"name": "echo", "description": "Echo text.", "inputSchema": {"type": "object"}}]
    r = s.handle(req("tools/call", {"name": "echo", "arguments": {"text": "hi"}}, id="a"))
    assert r == {
        "jsonrpc": "2.0",
        "id": "a",
        "result": {"content": [{"type": "text", "text": "echo hi"}], "isError": False},
    }


def test_tool_errors_are_results_and_crashes_are_hidden(caplog):
    s = echo_server()
    r = s.handle(req("tools/call", {"name": "echo", "arguments": {"fail": "tool"}}))["result"]
    assert r == {"content": [{"type": "text", "text": "bad argument"}], "isError": True}
    r = s.handle(req("tools/call", {"name": "echo", "arguments": {"fail": "crash"}}))["result"]
    assert r["isError"] and "boom" not in r["content"][0]["text"]


def test_protocol_errors():
    s = echo_server()
    assert s.handle(req("nope"))["error"]["code"] == protocol.METHOD_NOT_FOUND
    assert s.handle(req("tools/call", {"name": "missing"}))["error"]["code"] == protocol.INVALID_PARAMS
    r = s.handle(req("tools/call", {"name": "echo", "arguments": [1]}))
    assert r["error"]["code"] == protocol.INVALID_PARAMS
    assert s.handle([req("ping")])["error"]["code"] == protocol.INVALID_REQUEST
    assert s.handle({"jsonrpc": "2.0", "id": None, "method": "ping"})["error"]["code"] == (
        protocol.INVALID_REQUEST
    )
    assert s.handle({"id": 1, "method": "ping"})["error"]["code"] == protocol.INVALID_REQUEST


def test_modern_requests_carry_result_type_and_server_info():
    s = echo_server()
    r = s.handle(req("tools/call", {"name": "echo", "arguments": {"text": "x"}, "_meta": MODERN_META}))
    assert r["result"]["resultType"] == "complete"
    assert r["result"]["_meta"][META_SERVER_INFO] == {"name": "test", "version": "1.0"}
    assert r["result"]["content"][0]["text"] == "echo x"
    tl = s.handle(req("tools/list", {"_meta": MODERN_META}))["result"]
    assert (tl["ttlMs"], tl["cacheScope"]) == (0, "private")
    assert s.handle(req("ping"))["result"] == {}  # legacy only: removed in 2026-07-28
    assert s.handle(req("ping", {"_meta": MODERN_META}))["error"]["code"] == protocol.METHOD_NOT_FOUND


def test_modern_discover():
    r = echo_server().handle(req("server/discover", {"_meta": MODERN_META}))["result"]
    assert r["supportedVersions"][0] == MODERN_VERSIONS[0]
    assert set(LEGACY_VERSIONS) <= set(r["supportedVersions"])
    assert r["capabilities"] == {"tools": {"listChanged": False}}
    assert r["instructions"] == "Use echo."
    assert (r["ttlMs"], r["cacheScope"]) == (0, "private")


def test_modern_unsupported_version_and_missing_capabilities():
    s = echo_server()
    r = s.handle(req("tools/list", {"_meta": {META_VERSION: "1900-01-01", META_CLIENT_CAPS: {}}}))
    assert r["error"]["code"] == protocol.UNSUPPORTED_PROTOCOL_VERSION
    assert r["error"]["data"]["requested"] == "1900-01-01"
    assert MODERN_VERSIONS[0] in r["error"]["data"]["supported"]
    r = s.handle(req("tools/list", {"_meta": {META_VERSION: MODERN_VERSIONS[0]}}))
    assert r["error"]["code"] == protocol.INVALID_PARAMS
    # A legacy-era client probing with server/discover gets an error, as the spec expects.
    assert s.handle(req("server/discover"))["error"]["code"] == protocol.INVALID_PARAMS


def test_serve_reads_lines_and_writes_one_line_per_reply():
    s = echo_server()
    lines = [
        json.dumps(req("initialize", {"protocolVersion": "2025-11-25"}, id=1)),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        "",
        "not json",
        json.dumps(req("tools/call", {"name": "echo", "arguments": {"text": "multi\nline ✓"}}, id=2)),
    ]
    out = io.BytesIO()
    s.serve(io.BytesIO(("\n".join(lines) + "\n").encode()), out)
    replies = [json.loads(line) for line in out.getvalue().decode().splitlines()]
    assert [r.get("id") for r in replies] == [1, None, 2]
    assert replies[1]["error"]["code"] == protocol.PARSE_ERROR
    assert replies[2]["result"]["content"][0]["text"] == "echo multi\nline ✓"


def test_serve_redirects_stray_prints_away_from_stdout(capsys):
    def noisy(args):
        print("stray debug output")
        return "ok"

    s = Server("t", "1", [Tool("noisy", "d", {"type": "object"}, noisy)])
    out = io.BytesIO()
    s.serve(io.BytesIO((json.dumps(req("tools/call", {"name": "noisy"})) + "\n").encode()), out)
    assert json.loads(out.getvalue())["result"]["content"][0]["text"] == "ok"
    assert "stray debug output" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------- the tools
NOW = 1_800_000_000_000  # a fixed "now" (2027) for the tools' recent-message filter


@pytest.fixture
def filled(archive):
    archive.sync_conversation(
        conv("garden", source="jan", title="Garden script"),
        msgs(
            "Write a Python script that waters my garden",
            "Use the schedule library and GPIO pin 17",
            keys=["j1", "j2"],
            created_at=1_767_225_600_000,
        ),
    )
    archive.sync_conversation(
        conv("bread", source="lmstudio", title="Bread"),
        [
            MessageIn("0", 0, "user", "What hydration for sourdough bread?"),
            MessageIn("1", 1, "assistant", "Start around 65% hydration."),
        ],
    )
    return archive


def ctx(archive, **kw):
    return tools.Context(conn_factory=lambda: archive.conn, now_ms=lambda: NOW, **kw)


def call(archive, tool="recall_search", ctx_kw=None, **args):
    stats = tools.CallStats()
    fn = getattr(tools, tool)
    return fn(ctx(archive, **(ctx_kw or {})), args, stats), stats


def test_search_formats_hits_for_models(filled):
    text, stats = call(filled, query="garden")
    assert text.startswith("Found 1 matching message for 'garden', best first.")
    # "Jan app", not "Jan" (which models read as January); no [brackets] around matches.
    assert 'Chat 1: "Garden script" (Jan app, ' in text
    assert "User: Write a Python script that waters my garden" in text
    assert "[" not in text
    assert text.endswith("don't ask the user whether to open it.")
    assert (stats.results, stats.query_chars, stats.match) == (1, 6, "all")


def test_search_points_only_to_enabled_tools(filled):
    text, _ = call(filled, ctx_kw={"enabled": ("recall_search",)}, query="garden")
    assert "recall_conversation" not in text


def test_search_app_filter_falls_back_to_all_apps(filled):
    text, _ = call(filled, query="hydration", app="jan")
    assert text.startswith("Found 2 matching messages for 'hydration'")
    assert "Nothing matched in Jan app chats, so these are from all apps." in text
    text, _ = call(filled, query="hydration", app="lmstudio")
    assert "Found 2 matching messages in LM Studio app chats" in text
    text, _ = call(filled, query="zebra", app="jan")
    assert text.startswith("No saved messages in Jan app chats match 'zebra'.")


def test_search_falls_back_to_any_word_for_sentences(filled):
    text, stats = call(filled, query="what did we decide about the garden watering")
    assert stats.match == "any" and stats.results == 1
    assert "No message contained all the words" in text
    assert "Garden script" in text


def test_search_skips_the_question_being_asked(filled):
    """The user's prompt is saved into the archive before the model searches: don't find it."""
    filled.sync_conversation(
        conv("now", source="jan", title="Current chat"),
        [MessageIn("q", 0, "user", "search my chats for garden", created_at=NOW - 5_000)],
    )
    text, _ = call(filled, query="garden")
    assert "Current chat" not in text and "Garden script" in text


def test_search_skips_the_question_being_asked_in_lmstudio(archive):
    """LM Studio messages have no time. Only an unanswered question first seen just now is skipped."""
    old = conv("old", title="Old garden chat", created_at=1_767_225_600_000)
    archive.clock = lambda: NOW - 600_000  # first saved 10 minutes ago
    archive.sync_conversation(old, msgs("garden one", "garden two", "ok", "ok"))
    archive.clock = lambda: NOW - 5_000  # 5 seconds ago:
    # a whole history imported, a chat that just got its reply, and a new question with no reply yet
    archive.sync_conversation(
        conv("fresh", title="Imported just now"), msgs("garden a", "garden b", "x", "y")
    )
    archive.sync_conversation(conv("dog", title="Dog"), msgs("garden dog Biscuit", "garden beagle tips"))
    archive.sync_conversation(old, msgs("garden one", "garden two", "ok", "ok", "search garden"))
    text, _ = call(archive, query="garden")
    assert "search garden" not in text  # the question being asked
    assert "garden one" in text and "garden a" in text  # a history imported just now is still found
    assert "garden dog Biscuit" in text and "garden beagle tips" in text  # a just-answered chat too
    assert '"Old garden chat" (LM Studio app, 20' in text  # the chat's date stands in


def test_search_bad_arguments(filled):
    for args, word in [
        ({}, "`query` is required"),
        ({"query": "  "}, "`query` is required"),
        ({"query": "!!!"}, "no searchable words"),
        ({"query": "x", "app": "chatgpt"}, "`app` must be one of"),
        ({"query": "x", "limit": "lots"}, "`limit` must be"),
    ]:
        with pytest.raises(ToolError, match=word):
            call(filled, **args)
    text, _ = call(filled, query="hydration", limit="1", app="LM Studio")  # forgiving input
    assert "Found 1 matching message in LM Studio app chats" in text


def test_search_output_is_capped(archive):
    for i in range(30):
        archive.sync_conversation(conv(f"c{i}", source="jan", title=f"Chat {i}"), msgs("needle " * 200))
    text, _ = call(archive, ctx_kw={"max_chars": 2000}, query="needle", limit=30)
    assert len(text) <= 2000
    assert "Showing the first" in text


def test_list_chats(filled):
    filled.mark_source_deleted("lmstudio", "bread")
    text, stats = call(filled, "recall_list")
    assert text.startswith("2 saved chats, most recent first:")
    assert 'Chat 1: "Garden script" (Jan app, ' in text and "2 messages" in text
    assert "deleted in the LM Studio app but kept here" in text
    assert stats.results == 2
    text, _ = call(filled, "recall_list", title="garden")
    assert "1 saved chat with 'garden' in the title" in text and "Bread" not in text
    text, _ = call(filled, "recall_list", app="lmstudio", limit=1)
    assert text.startswith("1 saved chat from the LM Studio app")
    text, _ = call(filled, "recall_list", title="zebra")
    assert text.startswith("No saved chats with 'zebra' in the title.")


def test_list_is_capped(archive):
    for i in range(100):
        archive.sync_conversation(conv(f"c{i}", source="jan", title="x" * 300), msgs("hi"))
    text, stats = call(archive, "recall_list", ctx_kw={"max_chars": 3000}, limit=100)
    assert len(text) <= 3000 and stats.results < 100
    assert f"showing the first {stats.results}" in text


def test_read_conversation_in_parts(archive):
    archive.sync_conversation(
        conv("long", source="jan", title="Long chat"),
        msgs(*[f"message number {i}" for i in range(1, 8)], created_at=1_767_225_600_000),
    )
    text, stats = call(archive, "recall_conversation", id=1, max_messages=3)
    assert text.startswith('Chat 1: "Long chat" (Jan app, ')
    assert "7 messages." in text and "Showing messages 1–3." in text
    assert "[1] User (" in text and "message number 1" in text and "[3] User" in text
    assert "message number 4" not in text
    assert text.endswith("call recall_conversation with id=1 and start=4.)")
    assert stats.results == 3
    text, _ = call(archive, "recall_conversation", id="Chat 1", start=6)
    assert "Showing messages 6–7." in text and text.endswith("(End of chat.)")


def test_read_conversation_caps_long_messages(archive):
    archive.sync_conversation(conv("big", source="jan"), msgs("a" * 5000, "b" * 5000, "c" * 5000))
    text, _ = call(archive, "recall_conversation", ctx_kw={"max_chars": 7000}, id=1)
    assert len(text) <= 7000
    assert "start=2" in text  # only the first message fit
    text, _ = call(archive, "recall_conversation", ctx_kw={"max_chars": 2000}, id=1)
    assert len(text) <= 2000 and "(message cut here)" in text


def test_read_conversation_errors(filled):
    with pytest.raises(ToolError, match="no saved chat with ID 99"):
        call(filled, "recall_conversation", id=99)
    with pytest.raises(ToolError, match="`id` is required"):
        call(filled, "recall_conversation")


@pytest.fixture
def with_lookup(archive):
    """An original chat, then a newer chat in which the model looked the original up."""
    archive.sync_conversation(
        conv("trip", source="jan", title="Riverton trip", updated_at=1_000),
        msgs("Plan my Riverton weekend", "Sunday: hike Falls Trail", created_at=1_000),
    )
    lookup = msgs("What did we plan for Riverton?", "On Sunday you hike Falls Trail.", created_at=2_000)
    lookup[1] = MessageIn(
        "1", 1, "assistant", lookup[1].content, created_at=2_000, metadata={"tools_used": ["recall_search"]}
    )
    archive.sync_conversation(conv("ask", source="jan", title="Riverton Sunday", updated_at=2_000), lookup)
    archive.sync_conversation(  # other tools don't make a lookup chat
        conv("web", source="jan", title="Riverton weather", updated_at=3_000),
        [MessageIn("0", 0, "assistant", "Riverton is sunny", metadata={"tools_used": ["web_search"]})],
    )
    return archive


def test_lookup_chats_are_detected(with_lookup):
    assert tools.lookup_chat_ids(with_lookup.conn) == {2}
    assert tools.lookup_chat_ids(with_lookup.conn, {1, 3}) == set()
    assert tools.lookup_chat_ids(with_lookup.conn, set()) == set()


def test_search_names_lookups_in_one_line_when_originals_exist(with_lookup):
    text, stats = call(with_lookup, query="Falls Trail")
    results = [b for b in text.split("\n\n") if b[:2] == "1."]
    assert results[0].startswith('1. Chat 1: "Riverton trip" (Jan app, ')
    assert "Chat 2:" not in text and "Riverton Sunday" not in text  # the lookup's tempting title is gone
    assert "Also mentioned in 1 earlier lookup (chat 2), which only repeat other chats" in text
    assert stats.results == 1


def test_search_lists_lookups_when_there_is_nothing_else(with_lookup):
    text, _ = call(with_lookup, query="did")  # only in the lookup chat
    assert 'Chat 2: "Riverton Sunday" (Jan app, ' in text and "; a lookup of earlier chats)" in text
    assert "prefer the original chats" in text and "Also mentioned in" not in text


def test_search_shows_each_chats_best_match_first(archive):
    """Seen in the Phase 4 acceptance test: failed attempts repeating the question filled every place."""
    archive.sync_conversation(
        conv("noisy", title="Asked twice"), msgs("dog breed?", "dog breed!", "dog breed??", "x")
    )
    archive.sync_conversation(conv("real", title="The real one"), msgs("we chose a beagle dog breed", "nice"))
    text, _ = call(archive, query="dog breed", limit=2)
    assert "Asked twice" in text and "The real one" in text


def test_search_finds_originals_that_lack_some_words(archive):
    """Seen in the Phase 4 acceptance test: only lookup chats repeat the question word for word."""
    archive.sync_conversation(
        conv("trip", source="jan", title="Riverton trip", updated_at=1_000),
        msgs("Plan my Riverton weekend", "Day 2: hike Falls Trail", created_at=1_000),
    )
    q = "What did we plan for Sunday on my Riverton trip?"
    ask = msgs(q, "Looked it up.", created_at=2_000)
    ask[1] = MessageIn(
        "1", 1, "assistant", "Looked it up.", created_at=2_000, metadata={"tools_used": ["recall_search"]}
    )
    archive.sync_conversation(conv("ask", source="jan", title="Riverton Sunday"), ask)
    text, stats = call(archive, query="Riverton Sunday trip plan")
    assert stats.match == "all+any"
    assert "original chats containing some of them come first" in text
    first = text.split("\n\n")[1]
    assert first.startswith('1. Chat 1: "Riverton trip"')
    assert "Also mentioned in 1 earlier lookup (chat 2)" in text  # named, not listed


def test_search_adds_partial_matches_after_full_ones(archive):
    """Seen in the Phase 4 acceptance test: the name was only in a message lacking one search word."""
    archive.sync_conversation(
        conv("dog", title="Dog"),
        msgs("I'd like a dog and I'd name her Biscuit", "A beagle is a lovely breed of dog, good name too"),
    )
    text, stats = call(archive, query="dog breed name")
    assert stats.match == "all+any" and stats.results == 2
    assert "Messages containing all the words come first" in text
    first, second = text.split("\n\n")[1:3]
    assert "beagle" in first and "Biscuit" in second


def test_list_names_lookups_in_one_line_when_originals_exist(with_lookup):
    text, _ = call(with_lookup, "recall_list", title="Riverton")
    lines = text.splitlines()
    assert lines[0].startswith("2 saved chats with 'Riverton' in the title, most recent first:")
    assert lines[2].startswith('Chat 3: "Riverton weather"') and lines[3].startswith(
        'Chat 1: "Riverton trip"'
    )
    assert "Riverton Sunday" not in text
    assert text.endswith(
        "Also 1 earlier lookup (chat 2), which only repeat other chats; the chats above are the originals."
    )


def test_reading_a_lookup_chat_says_so(with_lookup):
    text, _ = call(with_lookup, "recall_conversation", id=2)
    assert "the original chats are the better source" in text
    text, _ = call(with_lookup, "recall_conversation", id=1)
    assert "better source" not in text


def test_recall_info_says_where_data_lives(filled, db_path):
    text, stats = call(filled, "recall_info", ctx_kw={"db_path": db_path})
    assert text.startswith(f"Your chat archive is saved on this computer in: {db_path.parent}")
    assert f"Archive file: {db_path} (" in text and "2 chats)" in text
    assert "Jan: not found on this computer" in text  # the test's fake home has no Jan
    assert "makes no network connections" in text
    assert stats.results == 2
    with pytest.raises(ToolError):
        call(filled, "recall_info")  # no data path known


def test_recall_info_does_not_make_a_lookup_chat(archive):
    archive.sync_conversation(
        conv("where", source="jan"),
        [MessageIn("0", 0, "assistant", "It's in your folder", metadata={"tools_used": ["recall_info"]})],
    )
    assert tools.lookup_chat_ids(archive.conn) == set()


# ------------------------------------------------------------------------------------ server + usage log
def test_server_logs_usage_without_content(filled, tmp_path):
    log_path = tmp_path / "logs" / "usage.jsonl"
    s = build_server(
        lambda: filled.conn,
        usage_log=UsageLog(log_path),
        clock=iter([10.0, 10.25]).__next__,
        now_ms=lambda: NOW,
    )
    r = s.handle(req("tools/call", {"name": "recall_search", "arguments": {"query": "sourdough secret"}}))
    assert not r["result"]["isError"]
    (record,) = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert record == {
        "time": 10.0,
        "tool": "recall_search",
        "ms": 250.0,
        "outcome": "ok",
        "results": 1,
        "query_chars": 16,
        "match": "any",
    }
    assert "sourdough" not in log_path.read_text()


def test_usage_log_records_protocol_methods_without_content(filled, tmp_path):
    log_path = tmp_path / "usage.jsonl"
    s = build_server(lambda: filled.conn, usage_log=UsageLog(log_path), clock=lambda: 1.0)
    s.handle(
        req("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "Jan", "version": "1"}})
    )
    s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    s.handle(req("tools/list"))
    s.handle(req("tools/call", {"name": "recall_search", "arguments": {"query": "bread"}}))
    records = [json.loads(line) for line in log_path.read_text().splitlines()]
    # Tool-list requests and notifications aren't logged: Jan sends dozens, and they say nothing useful.
    assert [r.get("method", r.get("tool")) for r in records] == ["initialize", "recall_search"]
    assert records[0]["client"] == "Jan 1" and records[0]["protocol"] == "2025-06-18"
    assert records[0]["capabilities"] == []  # this test client announces none
    assert "bread" not in log_path.read_text()


def test_usage_log_records_announced_features_by_name(tmp_path):
    log_path = tmp_path / "usage.jsonl"
    s = build_server(lambda: None, usage_log=UsageLog(log_path), clock=lambda: 1.0)
    caps = {"elicitation": {"form": {}, "url": {}}, "roots": {"listChanged": True}, "sampling": {}}
    s.handle(
        req(
            "initialize", {"protocolVersion": "2025-11-25", "capabilities": caps, "clientInfo": {"name": "X"}}
        )
    )
    (record,) = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert record["capabilities"] == ["elicitation:form,url", "roots:listChanged", "sampling"]


def test_usage_log_keeps_the_newest_lines_under_its_cap(tmp_path):
    log = UsageLog(tmp_path / "usage.jsonl", max_bytes=2_000)
    for i in range(200):
        log.write({"n": i, "pad": "x" * 20})
    text = (tmp_path / "usage.jsonl").read_text()
    assert len(text.encode()) <= 2_000
    rows = [json.loads(line) for line in text.splitlines()]  # whole lines only
    assert rows[-1]["n"] == 199 and rows[0]["n"] > 100
    assert [r["n"] for r in rows] == list(range(rows[0]["n"], 200))
    assert not (tmp_path / "usage.tmp").exists()


def test_usage_log_is_off_unless_asked_for(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr("chatrecall.mcp.server.run", lambda db, **kw: seen.update(kw) or 0)
    db = ["--db", str(tmp_path / "a.db")]
    assert cli.main([*db, "mcp"]) == 0 and seen["usage_log_path"] is None
    assert cli.main([*db, "mcp", "--no-usage-log"]) == 0 and seen["usage_log_path"] is None  # old flag
    assert cli.main([*db, "mcp", "--usage-log"]) == 0
    assert seen["usage_log_path"] == tmp_path / "logs" / "mcp-usage.jsonl"


# ------------------------------------------------------------------------------------- local incognito
@pytest.fixture
def with_incognito(archive):
    archive.sync_conversation(
        conv("open", source="jan", title="Lake trip"), msgs("canoe rental at the lake", "ok")
    )
    archive.sync_conversation(
        conv("hidden", source="jan", title="\U0001f576 Lake surprise"), msgs("canoe surprise party", "ok")
    )
    archive.sync_conversation(
        conv("tagged", source="lmstudio", title="Gift ideas [Incognito]"), msgs("canoe paddle gift", "ok")
    )
    return archive


def test_incognito_chats_are_hidden_from_recall(with_incognito):
    text, stats = call(with_incognito, query="canoe")
    assert "Lake trip" in text and "surprise" not in text and "gift" not in text.lower()
    assert stats.results == 1
    text, _ = call(with_incognito, "recall_list")
    assert text.startswith("1 saved chat,") and "Lake trip" in text and "surprise" not in text
    with pytest.raises(ToolError, match="Chat 2 is in local incognito mode"):
        call(with_incognito, "recall_conversation", id=2)
    with pytest.raises(ToolError, match="local incognito mode") as e:
        call(with_incognito, "recall_conversation", id=3)
    assert "gift" not in str(e.value).lower()


def test_incognito_is_switched_off_by_renaming(with_incognito):
    with_incognito.sync_conversation(
        conv("hidden", source="jan", title="Lake surprise"), msgs("canoe surprise party", "ok")
    )
    text, _ = call(with_incognito, query="canoe")
    assert "Lake surprise" in text


def test_incognito_chats_still_show_for_the_user(with_incognito, db_path, capsys):
    assert cli.main(["--db", str(db_path), "list"]) == 0
    out = capsys.readouterr().out
    assert out.count("[incognito: hidden from recall]") == 2 and "Lake trip" in out
    assert cli.main(["--db", str(db_path), "show", "2"]) == 0
    assert "Local incognito mode: saved here, but hidden from recall" in capsys.readouterr().out
    assert cli.main(["--db", str(db_path), "search", "canoe"]) == 0
    assert "surprise" in capsys.readouterr().out  # your own search still finds it
    text, _ = call(with_incognito, "recall_info", ctx_kw={"db_path": db_path})
    assert "3 chats)" in text  # counted in the archive total


def tool_names(server):
    return [t["name"] for t in server.handle(req("tools/list"))["result"]["tools"]]


def test_server_tool_selection(filled):
    assert tool_names(build_server(lambda: filled.conn)) == list(tools.ALL_TOOLS)
    assert tool_names(build_server(lambda: filled.conn, enabled=("recall_list",))) == ["recall_list"]
    assert tool_names(build_server(lambda: filled.conn, enabled=())) == []


def test_tool_definitions_are_written_for_small_models(filled):
    defs = {
        d["name"]: d for d in build_server(lambda: filled.conn).handle(req("tools/list"))["result"]["tools"]
    }
    search_def = defs["recall_search"]
    assert search_def["inputSchema"]["required"] == ["query"]
    assert "pick up where we left off" in search_def["description"]
    assert "Search first, before saying you don't know" in search_def["description"]
    assert "what was I thinking about getting?" in search_def["description"]
    assert "Leave this out" in search_def["inputSchema"]["properties"]["app"]["description"]
    assert defs["recall_conversation"]["inputSchema"]["required"] == ["id"]
    assert all(d["annotations"]["readOnlyHint"] is True for d in defs.values())
    only = build_server(lambda: filled.conn, enabled=("recall_search",))
    (d,) = only.handle(req("tools/list"))["result"]["tools"]
    assert "recall_conversation" not in d["description"]


# --------------------------------------------------------------------------------- automatic saving
JAN_FIXTURES = Path(__file__).parent / "fixtures" / "jan" / "data"


@pytest.fixture
def jan_data(tmp_path):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(JAN_FIXTURES, data)
    return data


def wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_saver_catches_up_then_picks_up_changes(db_path, jan_data):
    open_database(db_path).close()
    saver = Saver(db_path, jan_data, interval=0.05)
    saver.start()
    try:
        assert wait_for(lambda: saver.rounds >= 1)
        conn = open_database(db_path)
        archive = Archive(conn)
        first = archive.stats()["conversations"]
        assert first == len([p for p in (jan_data / "threads").iterdir() if p.is_dir()])
        # A new chat appears in Jan while the server runs. It's copied next to the threads folder and then
        # moved in with one rename, so the saver never sees it half-copied (that made a second, real save).
        src = next(p for p in (jan_data / "threads").iterdir() if p.is_dir())
        staged = shutil.copytree(src, jan_data / "new-thread-0001")
        staged.rename(jan_data / "threads" / "new-thread-0001")
        assert wait_for(lambda: archive.stats()["conversations"] == first + 1)
        runs = conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0]
        rounds = saver.rounds
        assert wait_for(lambda: saver.rounds >= rounds + 3)
        # Quiet rounds don't add sync_runs rows.
        assert conn.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == runs
        conn.close()
    finally:
        saver.stop()
    assert not saver.is_alive()


def test_saver_saves_both_apps(db_path, jan_data, tmp_path):
    lms = tmp_path / "lms" / "conversations"
    shutil.copytree(Path(__file__).parent / "fixtures" / "lmstudio" / "conversations", lms)
    open_database(db_path).close()
    saver = Saver(db_path, jan_data, lmstudio_dir=lms, interval=0.05)
    saver.start()
    try:
        assert wait_for(lambda: saver.rounds >= 1)
    finally:
        saver.stop()
    conn = open_database(db_path)
    by_app = {r[0]: r[1] for r in conn.execute("SELECT source, COUNT(*) FROM conversations GROUP BY source")}
    assert by_app == {"jan": 4, "lmstudio": 4}
    conn.close()


def test_two_savers_share_one_archive(db_path, jan_data):
    open_database(db_path).close()
    savers = [Saver(db_path, jan_data, interval=0.01) for _ in range(2)]
    for s in savers:
        s.start()
    try:
        assert wait_for(lambda: all(s.rounds >= 5 for s in savers))
    finally:
        for s in savers:
            s.stop()
    conn = open_database(db_path)
    expected = len([p for p in (jan_data / "threads").iterdir() if p.is_dir()])
    assert Archive(conn).stats()["conversations"] == expected
    dupes = conn.execute(
        "SELECT COUNT(*) FROM (SELECT conversation_id, key FROM messages WHERE superseded_at IS NULL"
        " GROUP BY conversation_id, key HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    assert dupes == 0
    conn.close()


def test_saver_waits_quietly_when_apps_are_missing(db_path, tmp_path, caplog):
    caplog.set_level("INFO", logger="chatrecall.mcp")
    open_database(db_path).close()
    saver = Saver(db_path, tmp_path / "no-jan-here", interval=0.01)
    saver.start()
    try:
        assert wait_for(lambda: saver.rounds >= 3)
    finally:
        saver.stop()
    assert sum("Jan's chats weren't found" in r.message for r in caplog.records) == 1
    assert sum("LM Studio's chats weren't found" in r.message for r in caplog.records) == 1


# ------------------------------------------------------------------------------------------------- CLI
def test_mcp_config_prints_entry_for_this_python(capsys, tmp_path):
    assert cli.main(["--db", str(tmp_path / "a.db"), "mcp-config", "jan", "--json"]) == 0
    entry = json.loads(capsys.readouterr().out)["mcpServers"]["chatrecall"]
    assert entry["command"] == sys.executable
    assert entry["args"] == ["-m", "chatrecall", "--db", str((tmp_path / "a.db").resolve()), "mcp"]
    assert entry["active"] is True
    assert cli.main(["mcp-config", "lmstudio", "--json"]) == 0
    entry = json.loads(capsys.readouterr().out)["mcpServers"]["chatrecall"]
    assert entry["args"] == ["-m", "chatrecall", "mcp"] and "active" not in entry
    assert cli.main(["mcp-config", "jan"]) == 0
    assert "Settings → MCP Servers" in capsys.readouterr().out


def test_where_and_open(filled, db_path, capsys, monkeypatch, tmp_path):
    assert cli.main(["--db", str(db_path), "where"]) == 0
    out = capsys.readouterr().out
    assert f"saved on this computer in: {db_path.parent}" in out and "LM Studio: not found" in out
    assert cli.main(["--db", str(db_path), "where", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["archive"] == str(db_path) and {a["app"] for a in data["apps"]} == {"jan", "lmstudio"}
    missing = tmp_path / "nowhere" / "x.db"
    assert cli.main(["--db", str(missing), "where"]) == 0
    assert "doesn't exist yet" in capsys.readouterr().out and not missing.exists()

    opened = []
    monkeypatch.setattr("chatrecall.where.open_folder", opened.append)
    assert cli.main(["--db", str(db_path), "open"]) == 0
    assert opened == [db_path.parent]
    assert cli.main(["--db", str(missing), "open"]) == 1
    assert "doesn't exist yet" in capsys.readouterr().err


def test_mcp_rejects_bad_options(capsys):
    assert cli.main(["mcp", "--tools", "recall_search,rm_rf"]) == 1
    assert "Unknown tool(s): rm_rf" in capsys.readouterr().err
    assert cli.main(["mcp", "--interval", "0.1"]) == 1
    assert "at least 1 second" in capsys.readouterr().err


def run_server(db_path, *extra, messages):
    stdin = "".join(json.dumps(m) + "\n" for m in messages).encode()
    return subprocess.run(
        [sys.executable, "-m", "chatrecall", "--db", str(db_path), "mcp", "--no-usage-log", *extra],
        input=stdin,
        capture_output=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": str(SRC)},  # CI runs the tests without installing the package
    )


def test_real_stdio_subprocess_keeps_stdout_pure(filled, db_path):
    """Start `python -m chatrecall mcp` the way a chat app would and talk to it over pipes."""
    proc = run_server(
        db_path,
        "--no-sync",
        messages=[
            req(
                "initialize",
                {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}},
            ),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            req("tools/list", id=2),
            req("tools/call", {"name": "recall_search", "arguments": {"query": "garden"}}, id=3),
        ],
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    replies = [json.loads(line) for line in proc.stdout.decode().splitlines()]  # every line is JSON
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert "Garden script" in replies[2]["result"]["content"][0]["text"]
    assert b"automatic saving off" in proc.stderr


def test_real_server_saves_jan_chats_in_the_background(db_path, jan_data):
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "chatrecall",
            "--db",
            str(db_path),
            "mcp",
            "--no-usage-log",
            "--jan-dir",
            str(jan_data),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": str(SRC)},
    )
    try:
        proc.stdin.write((json.dumps(req("initialize", {"protocolVersion": "2025-11-25"})) + "\n").encode())
        proc.stdin.flush()
        assert json.loads(proc.stdout.readline())["result"]["protocolVersion"] == "2025-11-25"

        def saved():
            conn = open_database(db_path)
            try:
                return Archive(conn).stats()["conversations"] > 0
            finally:
                conn.close()

        assert wait_for(saved, timeout=20)
    finally:
        proc.stdin.close()  # the chat app closing the server
        proc.wait(timeout=20)
    assert proc.returncode == 0
    assert b"saved Jan chats" in proc.stderr.read()
