# SPDX-License-Identifier: AGPL-3.0-only
"""Saved memory packages: yours come first; a model's wait for your approval (option B)."""

from __future__ import annotations

import io
import json

import pytest

from chatrecall import cli, packages
from chatrecall.context import build_package
from chatrecall.mcp import tools
from chatrecall.mcp.server import app_label, build_server

from conftest import conv, msgs

NOW = 1_800_000_000_000


@pytest.fixture
def garden(archive):
    archive.sync_conversation(
        conv("g1", source="jan", title="Watering script start"),
        msgs("Write a garden watering script.", "Use GPIO pin 17 and water at 6am."),
    )
    archive.sync_conversation(
        conv("g2", source="lmstudio", title="Watering script rain"),
        msgs("Skip garden watering when it rains?", "Check the weather API first."),
    )
    return archive


# --------------------------------------------------------------------------------------------- storage
def test_user_packages(garden):
    c = garden.conn
    p = packages.save_user(
        c, "  Garden   Script ", "Pin 17, 6am, skip if rain.", topic="garden watering script"
    )
    assert (p.name, p.key, p.origin, p.trusted) == ("Garden Script", "garden script", "user", True)
    assert packages.get(c, "garden-script!").id == p.id == packages.get(c, str(p.id)).id
    with pytest.raises(packages.PackageError, match="already exists"):
        packages.save_user(c, "garden script", "other")
    assert packages.save_user(c, "garden script", "v2", replace=True).body == "v2"
    for bad in ("", "  ", "!!!", "x" * 81):
        with pytest.raises(packages.PackageError):
            packages.save_user(c, bad, "body")


def test_model_packages_wait_for_approval(garden):
    c = garden.conn
    p, updated = packages.save_model(
        c, "garden script", "Decided: pin 17.", saved_by="Jan 0.8.7", sources=[1]
    )
    assert (p.origin, p.trusted, updated, p.sources, p.saved_by) == ("model", False, False, [1], "Jan 0.8.7")
    assert "written by a model in Jan 0.8.7 on" in p.label() and p.label().endswith("not checked by the user")
    p = packages.approve(c, "garden script")
    assert p.trusted and "approved by the user on" in p.label()
    p, updated = packages.save_model(c, "garden script", "Decided: pin 18.")  # a change needs approving again
    assert updated and not p.trusted
    with pytest.raises(packages.PackageError, match="too long"):
        packages.save_model(c, "long", "word " * 3000)


def test_a_model_cant_change_your_packages(garden):
    packages.save_user(garden.conn, "garden script", "Mine.")
    with pytest.raises(packages.PackageError, match="model can't change it"):
        packages.save_model(garden.conn, "Garden Script", "Theirs.")
    assert packages.get(garden.conn, "garden script").body == "Mine."


def test_for_topic_matching(garden):
    c = garden.conn
    packages.save_user(c, "garden script", "a")
    packages.save_user(c, "lemon cake", "b")
    assert [p.name for p in packages.for_topic(c, "the garden watering script")] == ["garden script"]
    assert [p.name for p in packages.for_topic(c, "garden")] == ["garden script"]  # topic inside the name
    assert packages.for_topic(c, "bread") == []


def test_delete(garden, db_path):
    packages.save_user(garden.conn, "secret plans", "zanzibarquokka")
    packages.delete(garden.conn, "secret plans")
    assert packages.get(garden.conn, "secret plans") is None
    with pytest.raises(packages.PackageError, match="No saved package"):
        packages.delete(garden.conn, "secret plans")
    garden.conn.close()
    data = b"".join(p.read_bytes() for p in db_path.parent.glob(db_path.name + "*") if p.is_file())
    assert b"zanzibarquokka" not in data


# ---------------------------------------------------------------------------------- memory packages
def test_your_package_comes_first_a_models_after_the_chats(garden):
    c = garden.conn
    packages.save_model(c, "garden watering", "MODEL-NOTES: maybe pin 18.", saved_by="Jan 0.8.7")
    packages.save_user(c, "garden script", "MY-NOTES: pin 17, 6am.")
    text = build_package(c, "garden watering script").text
    mine, model = text.index("MY-NOTES"), text.index("MODEL-NOTES")
    first_chat = text.index("## Chat ")
    assert mine < first_chat < model
    assert '## Saved package: "garden script" (saved by the user on' in text
    assert "not checked by the user)" in text
    packages.approve(c, "garden watering")  # approved: now it comes first too
    text = build_package(c, "garden watering script").text
    assert text.index("MODEL-NOTES") < text.index("## Chat ")
    assert "approved by the user on" in text
    assert "MODEL-NOTES" not in build_package(c, "garden watering script", include_saved=False).text


def test_saved_package_alone_is_not_empty(archive):
    packages.save_user(archive.conn, "lemon cake", "Two lemons.")
    pkg = build_package(archive.conn, "lemon cake")
    assert not pkg.empty and pkg.saved == ["lemon cake"] and "Two lemons." in pkg.text


def test_big_saved_package_is_cut_to_the_budget(garden):
    packages.save_user(garden.conn, "garden script", "pin " * 5000)
    pkg = build_package(garden.conn, "garden script", budget=500)
    assert pkg.tokens <= 500 and "…(cut to fit the budget)" in pkg.text


# ------------------------------------------------------------------------------------------ recall_save
def req(method, params=None, id=1):
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}


def test_recall_save_is_opt_in(garden):
    names = lambda s: [t["name"] for t in s.handle(req("tools/list"))["result"]["tools"]]  # noqa: E731
    assert "recall_save" not in names(build_server(lambda: garden.conn))
    assert "recall_save" in names(
        build_server(lambda: garden.conn, enabled=(*tools.ALL_TOOLS, "recall_save"))
    )


def test_recall_save_tool(garden):
    s = build_server(lambda: garden.conn, enabled=("recall_save",))
    s.handle(
        req(
            "initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "Jan", "version": "0.8.7"}}
        )
    )
    r = s.handle(
        req(
            "tools/call",
            {
                "name": "recall_save",
                "arguments": {"name": "garden script", "text": "Pin 17.", "sources": [1, "x"]},
            },
        )
    )
    out = r["result"]["content"][0]["text"]
    assert not r["result"]["isError"] and out.startswith('Saved the package "garden script"')
    assert "chatrecall package approve" in out
    p = packages.get(garden.conn, "garden script")
    assert (p.origin, p.trusted, p.saved_by, p.sources) == ("model", False, "Jan 0.8.7", [1])
    packages.save_user(garden.conn, "lemon cake", "Mine.")
    r = s.handle(
        req("tools/call", {"name": "recall_save", "arguments": {"name": "Lemon Cake", "text": "Theirs."}})
    )
    assert r["result"]["isError"] and "model can't change it" in r["result"]["content"][0]["text"]
    d = {t["name"]: t for t in s.handle(req("tools/list"))["result"]["tools"]}["recall_save"]
    assert d["inputSchema"]["required"] == ["name", "text"] and "ONLY when the user asks" in d["description"]
    assert d["annotations"]["readOnlyHint"] is False  # it writes
    assert "does NOT save it" in d["description"]


def test_app_label():
    assert app_label({"name": "Jan", "version": "0.8.7"}) == "Jan 0.8.7"
    assert app_label({"name": "lmstudio-mcp-server-session", "version": "1.0.0"}) == "LM Studio"
    assert app_label({}) is None


def test_mcp_accepts_recall_save_in_tools(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr("chatrecall.mcp.server.run", lambda db, **kw: seen.update(kw) or 0)
    assert cli.main(["--db", str(tmp_path / "a.db"), "mcp", "--tools", "recall_search,recall_save"]) == 0
    assert seen["enabled"] == ("recall_search", "recall_save")


# ------------------------------------------------------------------------------------------------ CLI
def test_cli_package_commands(garden, db_path, tmp_path, capsys, monkeypatch):
    db = ["--db", str(db_path)]
    assert cli.main([*db, "package", "save", "garden", "script", "--topic", "garden watering"]) == 0
    assert "Saved garden script  (yours;" in capsys.readouterr().out
    notes = tmp_path / "notes.md"
    notes.write_text("Lemon notes: two lemons.")
    assert cli.main([*db, "package", "save", "lemon", "cake", "--from-file", str(notes)]) == 0
    packages.save_model(garden.conn, "rain check", "Check the API.", saved_by="LM Studio")
    capsys.readouterr()

    assert cli.main([*db, "package", "list"]) == 0
    out = capsys.readouterr().out
    assert "rain check  (model, NOT CHECKED;" in out and "1 written by a model and not checked yet" in out
    assert cli.main([*db, "package", "list", "--json"]) == 0
    assert {p["name"]: p["approved"] for p in json.loads(capsys.readouterr().out)}["rain check"] is False
    assert cli.main([*db, "package", "show", "rain", "check"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("rain check: written by a model in LM Studio") and "Check the API." in out
    assert cli.main([*db, "package", "approve", "rain", "check"]) == 0
    assert "Approved rain check  (model, approved;" in capsys.readouterr().out

    assert cli.main([*db, "package", "export", "lemon", "cake", "-o", str(tmp_path)]) == 0
    assert (tmp_path / "lemon-cake.md").read_text().startswith("# lemon cake\n\n_saved by the user on")
    assert cli.main([*db, "package", "export", "lemon", "cake", "-o", str(tmp_path)]) == 1  # exists
    capsys.readouterr()

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main([*db, "package", "delete", "lemon", "cake"]) == 1  # no terminal, no --yes
    assert cli.main([*db, "package", "delete", "lemon", "cake", "--yes"]) == 0
    assert cli.main([*db, "package", "show", "lemon", "cake"]) == 1
    assert "No saved package matches 'lemon cake'" in capsys.readouterr().err
    assert cli.main([*db, "package", "save", "submarine"]) == 1  # nothing in the chats about it
    assert "No saved chats match" in capsys.readouterr().err


def test_where_counts_packages(garden, db_path, capsys):
    packages.save_user(garden.conn, "garden script", "x")
    packages.save_model(garden.conn, "rain check", "y")
    assert cli.main(["--db", str(db_path), "where"]) == 0
    assert "Saved memory packages: 2, 1 written by a model and not approved yet" in capsys.readouterr().out


def test_save_reminder_only_when_recall_save_is_on(garden):
    def ctx(enabled):
        return tools.Context(conn_factory=lambda: garden.conn, enabled=enabled, now_ms=lambda: NOW)

    on = (*tools.ALL_TOOLS, "recall_save")
    reminder = "If the user asked you to save or remember something, call recall_save now"
    for tool, args in (("recall_context", {"topic": "garden watering"}), ("recall_conversation", {"id": 1})):
        fn = getattr(tools, tool)
        assert reminder in fn(ctx(on), args, tools.CallStats())
        assert reminder not in fn(ctx(tools.ALL_TOOLS), args, tools.CallStats())
    assert reminder in tools.recall_context(
        ctx(("recall_context", "recall_save")), {"topic": "garden"}, tools.CallStats()
    )


def test_save_description_covers_everyday_words(garden):
    d = tools.save_description(tools.Context(conn_factory=lambda: garden.conn))
    for phrase in ("save that", "remember this", "don't forget that", "make a note", "a single fact"):
        assert phrase in d


# ------------------------------------------------------------------------------------------ --trust-saves
def test_trust_saves_counts_the_apps_allow_as_approval(garden):
    s = build_server(lambda: garden.conn, enabled=("recall_save",), trust_saves=True)
    s.handle(
        req(
            "initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "Jan", "version": "0.8.7"}}
        )
    )
    d = s.handle(req("tools/list"))["result"]["tools"][0]
    assert "approves the save in the app's approval prompt" in d["description"]
    r = s.handle(
        req(
            "tools/call",
            {"name": "recall_save", "arguments": {"name": "rain check", "text": "Check the API."}},
        )
    )
    assert "was approved when the user allowed the save" in r["result"]["content"][0]["text"]
    p = packages.get(garden.conn, "rain check")
    assert p.trusted and p.approved_in_app
    assert p.label().endswith("allowed by the user in the app when saved")
    text = build_package(garden.conn, "rain check").text
    assert text.index("Check the API.") < text.index("## Chat ")  # comes first, like the user's own


def test_without_trust_saves_a_model_package_still_waits(garden):
    s = build_server(lambda: garden.conn, enabled=("recall_save",))
    d = s.handle(req("tools/list"))["result"]["tools"][0]
    assert "until they also approve it with ChatRecall" in d["description"]
    s.handle(req("tools/call", {"name": "recall_save", "arguments": {"name": "rain check", "text": "x"}}))
    assert not packages.get(garden.conn, "rain check").trusted


def test_approving_later_replaces_the_in_app_label(garden):
    packages.save_model(garden.conn, "rain check", "x", approved_in_app=True)
    p = packages.approve(garden.conn, "rain check")
    assert not p.approved_in_app and "approved by the user on" in p.label()


def test_mcp_passes_trust_saves(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr("chatrecall.mcp.server.run", lambda db, **kw: seen.update(kw) or 0)
    assert (
        cli.main(["--db", str(tmp_path / "a.db"), "mcp", "--trust-saves"]) == 0
        and seen["trust_saves"] is True
    )
    assert cli.main(["--db", str(tmp_path / "a.db"), "mcp"]) == 0 and seen["trust_saves"] is False


# --------------------------------------------------------------------- lessons from the --trust-saves test
def test_underscored_names_match_their_topic(garden):
    """A model named its package like "Garden_Party_2026"; underscores used to glue it into one word."""
    p, _ = packages.save_model(garden.conn, "Garden_Watering_Plan", "Water at 6am.")
    assert p.key == "garden watering plan"
    assert [x.name for x in packages.for_topic(garden.conn, "garden watering plan")] == [
        "Garden_Watering_Plan"
    ]
    assert packages.get(garden.conn, "garden-watering-plan").id == p.id


def test_tool_call_markup_is_removed_from_saves(garden):
    text = "Water at 6am [[recall_search:garden_plan]] daily [[cite:https://example.com/x]]."
    p, _ = packages.save_model(garden.conn, "garden plan", text)
    assert p.body == "Water at 6am daily ."
    with pytest.raises(packages.PackageError, match="empty once tool-call markup is removed"):
        packages.save_model(garden.conn, "other", "[[recall_save:x]]")


def test_remember_that_means_save(garden):
    on = tools.Context(conn_factory=lambda: garden.conn, enabled=(*tools.ALL_TOOLS, "recall_save"))
    off = tools.Context(conn_factory=lambda: garden.conn)
    assert "save it with recall_save" in tools.search_description(on)
    assert "recall_save" not in tools.search_description(off)
    assert "'Remember that …' followed by new information means: save it" in tools.save_description(on)
