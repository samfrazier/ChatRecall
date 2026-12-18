# SPDX-License-Identifier: AGPL-3.0-only
import json

from chatrecall import export

from conftest import conv, msgs


def test_iso_is_utc_with_milliseconds():
    assert export.iso(1767225600123) == "2026-01-01T00:00:00.123Z"
    assert export.iso(None) is None


def test_record_and_formats(archive):
    first = archive.sync_conversation(
        conv("c1", title="Bread & butter", model="m", system_prompt="Be brief.\nAlways."),
        msgs("question", "answer", thinking="hmm"),
    )
    archive.sync_conversation(conv("c1", title="Bread & butter"), msgs("question", "better answer"))
    stored = archive.get_conversation_by_id(first.conversation_id)

    rec = export.conversation_record(archive, stored)
    assert [m["content"] for m in rec["messages"]] == ["question", "better answer"]
    full = export.conversation_record(archive, stored, include_revisions=True)
    assert [(m["content"], m["superseded_at"] is None) for m in full["messages"]] == [
        ("question", False),  # the thinking text changed too, so the question was revised
        ("question", True),
        ("answer", False),
        ("better answer", True),
    ]

    doc = json.loads(export.render([rec], "json", exported_at=0))
    assert (
        doc["exported_at"] == "1970-01-01T00:00:00.000Z"
        and doc["conversations"][0]["title"] == "Bread & butter"
    )

    rows = [json.loads(x) for x in export.render([rec], "jsonl", exported_at=0).splitlines()]
    assert [(r["source_id"], r["role"]) for r in rows] == [("c1", "user"), ("c1", "assistant")]

    md = export.render([full], "md", exported_at=0)
    assert md.startswith("# Bread & butter\n")
    assert "- App: LM Studio (chat ID `c1`)" in md
    assert "> Be brief.\n> Always." in md
    assert "<details><summary>Thinking</summary>" in md
    assert "earlier version (replaced" in md


def test_markdown_separates_chats_and_filenames(archive):
    a = archive.sync_conversation(conv("a", source="jan", title="Ünïcode: trip!"), msgs("hi"))
    b = archive.sync_conversation(conv("b", source="jan"), msgs("yo"))
    recs = [
        export.conversation_record(archive, archive.get_conversation_by_id(r.conversation_id)) for r in (a, b)
    ]
    assert export.to_markdown(recs).count("\n---\n") == 1
    assert export.filename(recs[0], "md") == f"{recs[0]['id']}-ünïcode-trip.md"
    assert export.filename(recs[1], "jsonl") == f"{recs[1]['id']}-untitled.jsonl"
