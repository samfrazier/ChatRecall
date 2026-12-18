# SPDX-License-Identifier: AGPL-3.0-only
"""FROZEN REFERENCE (tests only): the Python code before the Rust port (R5), the specification the Rust core
is tested against. Don't change it; only its imports point at the other reference modules.

Exporting archived chats as JSON, JSONL or Markdown.

* **JSON**: one document with every chat and its messages, complete enough to re-import later.
* **JSONL**: one message per line, with its chat's ID and title on each line (handy for scripts).
* **Markdown**: readable, one section per message.

Times are written in UTC (ISO 8601) so exports read the same on any machine.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from chatrecall.core.archive import Archive
from chatrecall.core.models import StoredConversation, StoredMessage

FORMATS = ("md", "json", "jsonl")
EXTENSIONS = {"md": ".md", "json": ".json", "jsonl": ".jsonl"}
EXPORT_VERSION = 1
APP_NAMES = {"jan": "Jan", "lmstudio": "LM Studio"}
ROLE_NAMES = {"user": "You", "assistant": "Assistant", "system": "System", "tool": "Tool"}


def iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def app_name(source: str) -> str:
    return APP_NAMES.get(source, source)


def ordered_messages(archive: Archive, conv_id: int, *, include_revisions: bool) -> list[StoredMessage]:
    """Display order. With revisions, earlier versions sit just before the version that replaced them."""
    msgs = archive.messages(conv_id, include_superseded=include_revisions)
    if include_revisions:
        msgs.sort(key=lambda m: (m.position, m.key, m.revision))
    return msgs


def conversation_record(
    archive: Archive, conv: StoredConversation, *, include_revisions: bool = False
) -> dict:
    return {
        "id": conv.id,
        "source": conv.source,
        "source_id": conv.source_id,
        "title": conv.title,
        "model": conv.model,
        "system_prompt": conv.system_prompt,
        "created_at": iso(conv.created_at),
        "updated_at": iso(conv.updated_at),
        "first_seen_at": iso(conv.first_seen_at),
        "source_deleted_at": iso(conv.source_deleted_at),
        "metadata": conv.metadata,
        "messages": [
            {
                "key": m.key,
                "revision": m.revision,
                "position": m.position,
                "role": m.role,
                "content": m.content,
                "thinking": m.thinking,
                "model": m.model,
                "created_at": iso(m.created_at),
                "first_seen_at": iso(m.first_seen_at),
                "superseded_at": iso(m.superseded_at),
                "metadata": m.metadata,
            }
            for m in ordered_messages(archive, conv.id, include_revisions=include_revisions)
        ],
    }


def to_json(records: list[dict], *, exported_at: int) -> str:
    doc = {"chatrecall_export": EXPORT_VERSION, "exported_at": iso(exported_at), "conversations": records}
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def to_jsonl(records: list[dict]) -> str:
    lines = []
    for rec in records:
        for msg in rec["messages"]:
            line = {
                "conversation_id": rec["id"],
                "source": rec["source"],
                "source_id": rec["source_id"],
                "title": rec["title"],
                **msg,
            }
            lines.append(json.dumps(line, ensure_ascii=False))
    return "".join(f"{line}\n" for line in lines)


def to_markdown(records: list[dict]) -> str:
    return "\n---\n\n".join(_markdown_one(rec) for rec in records)


def _markdown_one(rec: dict) -> str:
    out = [f"# {rec['title'] or '(untitled)'}", ""]
    out.append(f"- App: {app_name(rec['source'])} (chat ID `{rec['source_id']}`)")
    out.append(f"- ChatRecall ID: {rec['id']}")
    if rec["model"]:
        out.append(f"- Model: {rec['model']}")
    if rec["created_at"]:
        out.append(f"- Created: {rec['created_at']}")
    if rec["source_deleted_at"]:
        out.append(
            f"- Deleted in {app_name(rec['source'])}: {rec['source_deleted_at']} (kept in the archive)"
        )
    out.append("")
    if rec["system_prompt"]:
        out += ["**System prompt:**", "", _quote(rec["system_prompt"]), ""]
    for msg in rec["messages"]:
        heading = f"## {ROLE_NAMES.get(msg['role'], msg['role'])}"
        if msg["created_at"]:
            heading += f" · {msg['created_at']}"
        if msg["superseded_at"]:
            heading += f" · earlier version (replaced {msg['superseded_at']})"
        out += [heading, ""]
        if msg["thinking"]:
            out += ["<details><summary>Thinking</summary>", "", msg["thinking"], "", "</details>", ""]
        out += [msg["content"], ""]
    return "\n".join(out)


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.splitlines())


def filename(rec: dict, fmt: str) -> str:
    slug = re.sub(r"[^\w]+", "-", (rec["title"] or "untitled").lower(), flags=re.UNICODE).strip("-")[:50]
    return f"{rec['id']}-{slug or 'untitled'}{EXTENSIONS[fmt]}"


def render(records: list[dict], fmt: str, *, exported_at: int) -> str:
    if fmt == "json":
        return to_json(records, exported_at=exported_at)
    if fmt == "jsonl":
        return to_jsonl(records)
    if fmt == "md":
        return to_markdown(records)
    raise ValueError(f"unknown export format {fmt!r}")
