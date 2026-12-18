# SPDX-License-Identifier: AGPL-3.0-only
"""Memory packages (`recall_context`, `chatrecall context`), with a made-up project spread over chats."""

from __future__ import annotations

import subprocess

import pytest

from chatrecall import cli, where
from chatrecall.context import MAX_BUDGET, MIN_BUDGET, build_package, tokens
from chatrecall.core import MessageIn
from chatrecall.mcp import tools
from chatrecall.mcp.protocol import ToolError

from conftest import conv, msgs

NOW = 1_800_000_000_000


@pytest.fixture
def project(archive):
    """A garden-watering project over three chats, plus a lookup chat, an incognito chat and noise."""
    archive.sync_conversation(
        conv("p1", source="jan", title="Watering script start", created_at=1_000),
        msgs(
            "I want a Python script that waters my garden beds.",
            "Let's use a Raspberry Pi with a relay on GPIO pin 17 and the schedule library.",
            "Water at 6am for 10 minutes.",
            "Done: schedule.every().day.at('06:00') runs water(minutes=10).",
        ),
    )
    archive.sync_conversation(
        conv("p2", source="lmstudio", title="Watering script rain check", created_at=2_000),
        msgs(
            "Can the garden script skip watering when it rains?",
            "Yes: check a weather API before watering and skip if rain is over 5 mm.",
        ),
    )
    archive.sync_conversation(
        conv("p3", source="jan", title="Watering script logging", created_at=3_000),
        msgs("Add logging to the watering script.", "Log each run to water.log with the duration."),
    )
    lookup = msgs("What did we decide for the garden watering script?", "We used GPIO pin 17.")
    lookup[1] = MessageIn("1", 1, "assistant", lookup[1].content, metadata={"tools_used": ["recall_search"]})
    archive.sync_conversation(conv("ask", source="jan", title="Garden watering recap"), lookup)
    archive.sync_conversation(
        conv("secret", source="jan", title="\U0001f576 Watering gift"),
        msgs("garden watering can gift for Sam", "ok"),
    )
    archive.sync_conversation(conv("cake", title="Cake"), msgs("A lemon cake recipe", "Use two lemons."))
    return archive


def test_package_gathers_the_project_from_original_chats(project):
    pkg = build_package(project.conn, "garden watering script")
    assert pkg.text.startswith('# Memory package: "garden watering script"')
    assert {1, 2, 3} <= set(pkg.chats)
    assert "GPIO pin 17" in pkg.text and "5 mm" in pkg.text
    assert '## Chat 2: "Watering script rain check" (LM Studio app, ' in pkg.text
    assert "Garden watering recap" not in pkg.text  # the lookup chat
    assert "gift" not in pkg.text  # the incognito chat
    assert "Left out 1 earlier lookup chat, which only repeat other chats." in pkg.text
    assert pkg.tokens == tokens(pkg.text) <= pkg.budget


def test_a_question_travels_with_its_answer(project):
    pkg = build_package(project.conn, "rains")  # matches only the user's question
    assert "skip watering when it rains" in pkg.text and "rain is over 5 mm" in pkg.text


def test_package_never_exceeds_its_budget(project):
    project.sync_conversation(
        conv("long", title="Watering essay"), msgs("garden watering tips", "water " * 4000)
    )
    for budget in (MIN_BUDGET, 500, 1000, 2000, MAX_BUDGET):
        pkg = build_package(project.conn, "garden watering", budget=budget)
        assert pkg.tokens <= budget, budget
        assert not pkg.empty
    assert build_package(project.conn, "garden", budget=10).budget == MIN_BUDGET  # clamped
    assert build_package(project.conn, "garden", budget=10**6).budget == MAX_BUDGET


def test_long_answer_is_cut_but_the_question_stays_whole(archive):
    archive.sync_conversation(
        conv("essay", title="Compost guide"),
        msgs("How do I start a compost heap?", "Layer browns and greens. " * 400),
    )
    pkg = build_package(archive.conn, "compost heap", budget=400)
    assert "User: How do I start a compost heap?" in pkg.text
    assert "Assistant: Layer browns and greens." in pkg.text and "…(cut to fit the budget)" in pkg.text
    assert pkg.tokens <= 400 and pkg.messages == 2


def test_chats_that_dont_fit_are_named(archive):
    for i in range(6):
        archive.sync_conversation(
            conv(f"c{i}", title=f"Compost {i}"), msgs(f"compost question {i}", "compost " * 300)
        )
    pkg = build_package(archive.conn, "compost", budget=MIN_BUDGET)
    assert pkg.left_out and pkg.tokens <= MIN_BUDGET
    ids = ", ".join(map(str, pkg.left_out))
    assert (
        f"Not included, to stay within {MIN_BUDGET} tokens: {len(pkg.left_out)} more matching chats (chat {ids})."
        in pkg.text
    )


def test_empty_package(project):
    pkg = build_package(project.conn, "submarine")
    assert pkg.empty and pkg.text.startswith('No saved chats match "submarine".')
    pkg = build_package(project.conn, "decide")  # only the lookup chat says "decide"
    assert pkg.empty and "Only earlier lookups matched, and packages leave those out." in pkg.text


# ------------------------------------------------------------------------------------------ the tool
def call(archive, **args):
    stats = tools.CallStats()
    ctx = tools.Context(conn_factory=lambda: archive.conn, now_ms=lambda: NOW)
    return tools.recall_context(ctx, args, stats), stats


def test_recall_context_tool(project):
    text, stats = call(project, topic="garden watering script", budget=1000)
    assert text.startswith('# Memory package: "garden watering script"')
    assert text.rstrip().endswith("call recall_conversation with its chat ID.")
    assert stats.results >= 3 and stats.query_chars == len("garden watering script")
    text, stats = call(project, topic="submarine")
    assert text.startswith("No saved chats match") and stats.results == 0
    for args, word in [({}, "`topic` is required"), ({"topic": "!!"}, "no searchable words")]:
        with pytest.raises(ToolError, match=word):
            call(project, **args)


def test_recall_context_is_listed_and_makes_lookup_chats(archive):
    server_tools = {
        t.name: t for t in tools.build_tools(tools.Context(conn_factory=lambda: archive.conn), lambda n, f: f)
    }
    assert "recall_context" in server_tools
    d = server_tools["recall_context"].definition()
    assert d["inputSchema"]["required"] == ["topic"] and d["annotations"]["readOnlyHint"] is True
    assert "pick up a past project" in d["description"]
    assert "recall_context" in tools.LOOKUP_TOOLS


# ------------------------------------------------------------------------------------------ the CLI
def test_cli_context_prints_and_copies(project, db_path, capsys, monkeypatch):
    db = ["--db", str(db_path)]
    assert cli.main([*db, "context", "garden", "watering", "script"]) == 0
    assert capsys.readouterr().out.startswith('# Memory package: "garden watering script"')
    copied = []
    monkeypatch.setattr(where, "copy_to_clipboard", lambda text: copied.append(text) or "pbcopy")
    assert cli.main([*db, "context", "garden watering", "--copy", "--budget", "500"]) == 0
    out = capsys.readouterr()
    assert out.out == "" and "Copied a memory package" in out.err and "Paste it into any chat" in out.err
    assert copied and tokens(copied[0]) <= 500
    assert cli.main([*db, "context", "submarine"]) == 1
    assert "No saved chats match" in capsys.readouterr().err


def test_cli_context_prints_when_the_clipboard_fails(project, db_path, capsys, monkeypatch):
    def fail(text):
        raise OSError("no clipboard command found (xclip)")

    monkeypatch.setattr(where, "copy_to_clipboard", fail)
    assert cli.main(["--db", str(db_path), "context", "garden", "--copy"]) == 1
    out = capsys.readouterr()
    assert out.out.startswith("# Memory package") and "printed above instead" in out.err


@pytest.mark.parametrize(
    ("platform", "first"),
    [("darwin", "pbcopy"), ("win32", "clip"), ("linux", "wl-copy")],
)
def test_copy_to_clipboard_uses_the_os_command(monkeypatch, platform, first):
    runs = []

    def run(cmd, input, check, timeout):
        runs.append((cmd[0], input))
        if cmd[0] == "wl-copy":
            raise FileNotFoundError  # e.g. not a Wayland desktop: falls through to xclip
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(where.sys, "platform", platform)
    monkeypatch.setattr(where.subprocess, "run", run)
    used = where.copy_to_clipboard("café ✓")
    assert runs[0][0] == first
    if first == "clip":
        assert runs[0][1].decode("utf-16-le") == "﻿café ✓"
    if first == "wl-copy":
        assert used == "xclip" and runs[1][1] == "café ✓".encode()


# ------------------------------------------------------------------------------------- imitated recalls
def test_imitated_tool_call_makes_a_lookup_chat(project):
    """Seen in Jan: a 4B model wrote a tool call as text, then invented details as if remembered."""
    project.sync_conversation(
        conv("fake", source="jan", title="Watering script next steps"),
        msgs(
            "Let's keep working on the garden watering script.",
            'I recall our plan [[recall_search:query="garden watering"]]. We agreed to add a moisture sensor.',
        ),
    )
    fake = project.get_conversation("jan", "fake").id
    assert fake in tools.lookup_chat_ids(project.conn)
    pkg = build_package(project.conn, "garden watering script")
    assert "moisture sensor" not in pkg.text  # the invented detail never reaches a package
    text = tools.recall_search(
        tools.Context(conn_factory=lambda: project.conn, now_ms=lambda: NOW),
        {"query": "moisture sensor"},
        tools.CallStats(),
    )
    assert "a lookup of earlier chats" in text  # only lookups match, so it's listed, labeled


@pytest.mark.parametrize(
    "reply",
    [
        "recall_search(query='garden')",
        '{"name": "recall_context", "arguments": {"topic": "garden"}}',
        "<recall_list></recall_list>",
    ],
)
def test_imitation_patterns(archive, reply):
    archive.sync_conversation(conv("x"), msgs("hi", reply))
    assert tools.lookup_chat_ids(archive.conn) == {1}


def test_mentions_are_not_imitations(archive):
    archive.sync_conversation(
        conv("a"), msgs("what is recall_search?", "recall_search is a tool that finds old chats.")
    )
    archive.sync_conversation(
        conv("b"), msgs("[[recall_search:query=x]] is what you'd type", "I see.")
    )  # user, not reply
    assert tools.lookup_chat_ids(archive.conn) == set()
