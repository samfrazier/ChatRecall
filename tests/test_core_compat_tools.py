# SPDX-License-Identifier: AGPL-3.0-only
"""R7: the recall tools in the Rust core must match the Python code they replaced.

The Python tools are frozen in tests/reference/py_tools.py as the specification. Both answer the same calls on
the same randomized archives: the same text (or the same error), and the same usage stats. Saving a package and
exporting a chat change things, so those run on twin archives and compare what they left behind too.
"""

from __future__ import annotations

import itertools
import shutil
from pathlib import Path

import pytest

from chatrecall import _core
from chatrecall.core import Archive, ConversationIn, MessageIn, open_database
from chatrecall.mcp import protocol, tools
from reference import py_tools
from test_core_compat_memory import START, TOPICS, build

NOW = START + 400 * 3_600_000
ENABLED = [
    tools.ALL_TOOLS,
    tools.KNOWN_TOOLS,
    ("recall_search",),
    ("recall_conversation", "recall_save"),
    ("recall_export", "recall_list", "recall_context"),
]


def extend(path: Path) -> Path:
    """Chats the random archive lacks: parts that weren't text, a huge message, one deleted in its app."""
    conn = open_database(path)
    a = Archive(conn, clock=itertools.count(START + 10**8, 1000).__next__)
    parts = [["image"], ["image", "file"], "ab", {"x": 1}, [], [1, None, True]]
    msgs = [
        MessageIn(str(j), j, ("user", "assistant")[j % 2], f"canoe lantern part {j}",
                  created_at=START + j, metadata={"non_text_parts": p})
        for j, p in enumerate(parts)
    ]  # fmt: skip
    a.sync_conversation(ConversationIn("jan", "parts", title="Canoe lantern parts"), msgs)
    huge = "kayak " * 4000  # longer than any result may be; not a word the searches look for
    a.sync_conversation(
        ConversationIn("lmstudio", "huge", title='It\'s "huge"'), [MessageIn("0", 0, "assistant", huge)]
    )
    a.sync_conversation(ConversationIn("jan", "empty", title="Nothing here"), [])
    a.sync_conversation(
        ConversationIn("lmstudio", "gone", title="Old canoe trip"), [MessageIn("0", 0, "user", "canoe trail")]
    )
    a.mark_source_deleted("lmstudio", "gone")
    # The chat being asked in right now: its newest message is from just before NOW.
    a.sync_conversation(
        ConversationIn("jan", "now", title="Right now"),
        [MessageIn("0", 0, "user", "canoe lantern question", created_at=NOW - 1000)],
    )
    conn.close()
    return path


@pytest.fixture(scope="module")
def archives(tmp_path_factory):
    d = tmp_path_factory.mktemp("compat_tools")
    return [extend(build(d / f"a{seed}.db", seed)) for seed in (4, 5)]


def outcome(module, conn, name: str, args: dict, enabled, max_chars: int, db_path=None):
    ctx = module.Context(
        conn_factory=lambda: conn,
        enabled=enabled,
        now_ms=lambda: NOW,
        max_chars=max_chars,
        db_path=db_path,
        session={"client": "test-app"},
    )
    stats = module.CallStats()
    try:
        text = getattr(module, name)(ctx, dict(args), stats)
        result = ("ok", text)
    except protocol.ToolError as e:
        result = ("error", str(e))
    return result, (stats.results, stats.query_chars, stats.match)


ODD = [None, "", " ", True, False, 0, -3, 1.0, 2.5, "7", " 3 ", "x", [], {}, 10**30, -(10**30), 1e300]
HUGE = [10**30, -(10**30), 1e300, "9" * 30]
# Python crashed on a chat ID too big for the archive; the core says there is no such chat (tested below).
ODD_IDS = [v for v in ODD if v not in HUGE]
READ_CALLS = (
    [("recall_search", {"query": t}) for t in TOPICS]
    + [("recall_search", {"query": "canoe", "limit": v}) for v in ODD]
    + [("recall_search", {"query": "garden", "app": v}) for v in [*ODD, "jan", "LM Studio", "lm_studio", "Any", "all"]]
    + [("recall_search", {"query": v}) for v in ODD]
    + [("recall_list", {})]
    + [("recall_list", {"title": v}) for v in [*ODD, "canoe", "garden plan", "It's", "Ünï"]]
    + [("recall_list", {"limit": v, "app": a}) for v in [1, 3, "5", 2.0] for a in [None, "jan", "lmstudio"]]
    + [("recall_conversation", {"id": v}) for v in [*ODD_IDS, *range(1, 50), "Chat 3", " chat #4 ", "chat12x", 9e18]]
    + [("recall_conversation", {"id": 3, "start": s, "max_messages": m})
       for s in [None, 1, 2, 5, 999, "2", 0] for m in [None, 1, 2, 500, "3"]]
    + [("recall_context", {"topic": t, "budget": b}) for t in TOPICS for b in [None, 300, 8000, 99999, "500"]]
    + [("recall_context", {"topic": v}) for v in ODD]
)  # fmt: skip


@pytest.mark.parametrize("enabled", ENABLED, ids=lambda e: "+".join(t.removeprefix("recall_") for t in e))
def test_reading_tools_match(archives, enabled):
    checked = 0
    for db in archives:
        conn = open_database(db)
        ids = [c.id for c in Archive(conn).list_conversations()]
        calls = READ_CALLS + [("recall_conversation", {"id": i}) for i in ids]
        if enabled not in (tools.ALL_TOOLS, tools.KNOWN_TOOLS):
            calls = calls[::6]  # other tool sets only change a few sentences: a sample is enough
        for (name, args), max_chars in itertools.product(calls, (20_000, 900)):
            got = outcome(tools, conn, name, args, enabled, max_chars)
            want = outcome(py_tools, conn, name, args, enabled, max_chars)
            assert got == want, (name, args, max_chars)
            checked += 1
        conn.close()
    assert checked > 200


def test_descriptions_schemas_and_definitions_match():
    for enabled, trust in itertools.product(
        [*ENABLED, (), ("recall_save",), ("recall_search", "recall_context")], (False, True)
    ):
        for name in tools.KNOWN_TOOLS:
            ctx_new = tools.Context(conn_factory=lambda: None, enabled=enabled, trust_saves=trust)
            ctx_old = py_tools.Context(conn_factory=lambda: None, enabled=enabled, trust_saves=trust)
            short = name.removeprefix("recall_")
            new = getattr(tools, f"{short}_description")(ctx_new)
            assert new == getattr(py_tools, f"{short}_description")(ctx_old), (name, enabled, trust)
            assert getattr(tools, f"{short.upper()}_SCHEMA") == getattr(py_tools, f"{short.upper()}_SCHEMA")

        def wrap(name, fn):
            return fn

        def defs(module, ctx):
            return [t.definition() for t in module.build_tools(ctx, wrap)]

        new = defs(tools, tools.Context(conn_factory=lambda: None, enabled=enabled, trust_saves=trust))
        old = defs(py_tools, py_tools.Context(conn_factory=lambda: None, enabled=enabled, trust_saves=trust))
        assert new == old
        # Same order of keys too: the MCP answer is the same bytes.
        assert [list(d) for d in new] == [list(d) for d in old]
        assert [list(d["inputSchema"]) for d in new] == [list(d["inputSchema"]) for d in old]
    for name in (
        "ALL_TOOLS",
        "OPT_IN_TOOLS",
        "KNOWN_TOOLS",
        "DEFAULT_MAX_CHARS",
        "RECENT_MS",
        "LOOKUP_LABEL",
    ):
        assert getattr(tools, name) == getattr(py_tools, name), name


SAVES = [
    {"name": "garden plan", "text": "Water at six.\nCheck the valve."},
    {"name": "garden plan", "text": "Water at seven."},  # updates the model's own package
    {"name": "  Canoe   trip ", "text": "Bring the lantern.", "sources": [3, 4.7, True, "x", 10**25]},
    {"name": "x" * 200, "text": "too long a name"},
    {"name": "", "text": "no name"},
    {"name": 5, "text": "a name that isn't text"},
    {"text": "no name at all"},
    {"name": "fine", "text": ""},
    {"name": "fine", "text": "   "},
    {"name": "fine", "text": 3},
    {"name": "fine"},
    {"name": "markup", "text": "[[recall_search:query=x]]"},
    {"name": "long", "text": "word " * 5000},
    {"name": "users own", "text": "a model's version"},
    {"name": "!!!", "text": "no letters in the name"},
    {"name": "fine", "text": "ok", "sources": "not a list"},
]


def package_rows(conn):
    rows = conn.execute(
        "SELECT id, title, key, body, topic, origin, approved_at IS NULL, source_message_ids, metadata "
        "FROM memory_items ORDER BY id"
    ).fetchall()
    return [tuple(r) for r in rows]


@pytest.mark.parametrize("trust", [False, True])
def test_saving_matches(archives, tmp_path, trust):
    from chatrecall import packages

    a, b = tmp_path / "a.db", tmp_path / "b.db"
    shutil.copy(archives[0], a)
    shutil.copy(archives[0], b)
    conns = open_database(a), open_database(b)
    for conn in conns:
        packages.save_user(conn, "users own", "The user's own note.")
    for args in SAVES:
        results = []
        for module, conn in zip((tools, py_tools), conns, strict=True):
            ctx = module.Context(
                conn_factory=lambda conn=conn: conn,
                enabled=tools.KNOWN_TOOLS,
                now_ms=lambda: NOW,
                session={"client": "test-app"},
                trust_saves=trust,
            )
            stats = module.CallStats()
            try:
                results.append(("ok", module.recall_save(ctx, dict(args), stats), vars(stats)))
            except protocol.ToolError as e:
                results.append(("error", str(e), vars(stats)))
        assert results[0] == results[1], args
        assert package_rows(conns[0]) == package_rows(conns[1]), args
    for conn in conns:
        conn.close()


def test_exporting_matches(archives, tmp_path):
    a, b = tmp_path / "a" / "chatrecall.db", tmp_path / "b" / "chatrecall.db"
    for p in (a, b):
        p.parent.mkdir()
        shutil.copy(archives[1], p)
    conns = open_database(a), open_database(b)
    ids = [c.id for c in Archive(conns[0]).list_conversations()]
    calls = [{"id": i, "format": f} for i in ids for f in (None, "md", "JSON", ".markdown ", "pdf", 3)]
    calls += [{"id": ids[0]}] * 3 + [{"id": v} for v in ODD_IDS] + [{"id": "Chat 2"}, {"id": 99999}]
    for args in calls:
        results = []
        for module, conn, db in zip((tools, py_tools), conns, (a, b), strict=True):
            ctx = module.Context(
                conn_factory=lambda conn=conn: conn, enabled=tools.KNOWN_TOOLS, now_ms=lambda: NOW, db_path=db
            )
            stats = module.CallStats()
            try:
                text = module.recall_export(ctx, dict(args), stats)
                results.append(("ok", text.replace(str(db.parent), "<data>"), vars(stats)))
            except protocol.ToolError as e:
                results.append(("error", str(e), vars(stats)))
        assert results[0] == results[1], args
    files_a = sorted(p.name for p in (a.parent / "exports").iterdir())
    files_b = sorted(p.name for p in (b.parent / "exports").iterdir())
    assert files_a == files_b and len(files_a) > 20
    for name in files_a:
        assert (a.parent / "exports" / name).read_bytes() == (b.parent / "exports" / name).read_bytes(), name
    # Without a data folder, both refuse before opening anything.
    for module in (tools, py_tools):
        ctx = module.Context(conn_factory=lambda: 1 / 0, enabled=tools.KNOWN_TOOLS)
        with pytest.raises(protocol.ToolError, match="data folder"):
            module.recall_export(ctx, {"id": 1}, module.CallStats())
    for conn in conns:
        conn.close()


def test_bad_arguments_never_open_the_archive():
    """As before, a call the model got wrong is answered without touching the archive."""
    ctx = tools.Context(conn_factory=lambda: 1 / 0, enabled=tools.KNOWN_TOOLS, now_ms=lambda: NOW)
    for name, args in [
        ("recall_search", {}),
        ("recall_search", {"query": "x", "limit": "many"}),
        ("recall_list", {"app": "elsewhere"}),
        ("recall_conversation", {"id": "twelve"}),
        ("recall_context", {"topic": "!!!"}),
        ("recall_save", {"name": "x"}),
        ("recall_export", {"id": 1, "format": "pdf"}),
    ]:
        stats = tools.CallStats()
        with pytest.raises(protocol.ToolError):
            getattr(tools, name)(ctx, args, stats)
    assert protocol.ToolError is _core.ToolError


def test_a_chat_id_too_big_is_no_chat(archives):
    conn = open_database(archives[0])
    ctx = tools.Context(conn_factory=lambda: conn, enabled=tools.ALL_TOOLS, now_ms=lambda: NOW)
    for v in HUGE:
        with pytest.raises(protocol.ToolError, match="There is no saved chat with ID"):
            tools.recall_conversation(ctx, {"id": v}, tools.CallStats())
        with pytest.raises(Exception, match="too large|too big|overflow|Overflow"):
            py_tools.recall_conversation(
                py_tools.Context(conn_factory=lambda: conn, now_ms=lambda: NOW),
                {"id": v},
                py_tools.CallStats(),
            )
    conn.close()
