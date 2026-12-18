# SPDX-License-Identifier: AGPL-3.0-only
"""Drive our server with the official MCP client (`pip install mcp`), as a real stdio subprocess.

The SDK is a test-only dependency: ChatRecall itself never imports it. Skipped when it isn't installed.
"""

from __future__ import annotations

import asyncio
import os
import sys
import warnings
from pathlib import Path

import pytest

from conftest import conv, msgs

mcp = pytest.importorskip("mcp", reason="the official MCP SDK is only needed for this conformance test")

SRC = Path(__file__).resolve().parent.parent / "src"


@pytest.fixture
def db(archive, db_path):
    archive.sync_conversation(
        conv("garden", source="jan", title="Garden script"),
        msgs("Write a Python script that waters my garden", "Use GPIO pin 17"),
    )
    return db_path


async def _session(db, mode):
    params = mcp.StdioServerParameters(
        command=sys.executable,
        args=["-m", "chatrecall", "--db", str(db), "mcp", "--no-usage-log", "--no-sync"],
        env={**os.environ, "PYTHONPATH": str(SRC)},
    )
    async with mcp.Client(params, mode=mode, read_timeout_seconds=30) as client:
        tools = await client.list_tools()
        hit = await client.call_tool("recall_search", {"query": "garden"})
        miss = await client.call_tool("recall_search", {"query": "zebra"})
        bad = await client.call_tool("recall_search", {})
        if mode == "legacy":
            with warnings.catch_warnings():  # the SDK warns that ping was removed in 2026-07-28
                warnings.simplefilter("ignore")
                await client.send_ping()
        return client.protocol_version, client.server_info, tools, hit, miss, bad


@pytest.mark.parametrize("mode", ["legacy", "auto", "2026-07-28"])
def test_official_client(db, mode):
    version, info, tools, hit, miss, bad = asyncio.run(_session(db, mode))
    assert version == ("2025-11-25" if mode == "legacy" else "2026-07-28")
    if info is not None:
        assert info.name == "chatrecall"
    assert [t.name for t in tools.tools] == [
        "recall_search",
        "recall_list",
        "recall_conversation",
        "recall_context",
        "recall_info",
    ]
    assert tools.tools[0].input_schema["required"] == ["query"]
    assert not hit.is_error and "Garden script" in hit.content[0].text
    assert not miss.is_error and miss.content[0].text.startswith("No saved messages")
    assert bad.is_error and "`query` is required" in bad.content[0].text
