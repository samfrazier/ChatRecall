# SPDX-License-Identifier: AGPL-3.0-only
"""Exporting archived chats as JSON, JSONL or Markdown.

The work is done by the Rust core (``crates/core/src/export.rs``).

* **JSON**: one document with every chat and its messages, complete enough to re-import later.
* **JSONL**: one message per line, with its chat's ID and title on each line (handy for scripts).
* **Markdown**: readable, one section per message.

Times are written in UTC (ISO 8601) so exports read the same on any machine.
"""

from __future__ import annotations

from chatrecall import _core
from chatrecall.core.archive import Archive
from chatrecall.core.models import StoredConversation

FORMATS: tuple[str, ...] = _core.FORMATS
EXTENSIONS: dict[str, str] = _core.EXTENSIONS
EXPORT_VERSION: int = _core.EXPORT_VERSION
APP_NAMES = {"jan": _core.app_name("jan"), "lmstudio": _core.app_name("lmstudio")}
ROLE_NAMES: dict[str, str] = _core.ROLE_NAMES


def iso(ms: int | None) -> str | None:
    return _core.export_iso(ms)


def app_name(source: str) -> str:
    return _core.app_name(source)


def conversation_record(
    archive: Archive, conv: StoredConversation, *, include_revisions: bool = False
) -> dict:
    return _core.export_conversation_record(archive.conn, conv, include_revisions=include_revisions)


def to_json(records: list[dict], *, exported_at: int) -> str:
    return render(records, "json", exported_at=exported_at)


def to_jsonl(records: list[dict]) -> str:
    return render(records, "jsonl", exported_at=0)


def to_markdown(records: list[dict]) -> str:
    return render(records, "md", exported_at=0)


def filename(rec: dict, fmt: str) -> str:
    return _core.export_filename(rec, fmt)


def render(records: list[dict], fmt: str, *, exported_at: int) -> str:
    return _core.export_render(records, fmt, exported_at=exported_at)
