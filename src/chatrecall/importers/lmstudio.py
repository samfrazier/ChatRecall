# SPDX-License-Identifier: AGPL-3.0-only
"""Read-only importer for LM Studio (https://lmstudio.ai). See docs/formats.md for the file format.

LM Studio keeps each chat in ``<home>/conversations/<chat id>.conversation.json`` (``<home>`` is
``~/.lmstudio`` unless ``~/.lmstudio-home-pointer`` says otherwise) and **rewrites the whole file** on
every change. This module only ever opens those files for reading.

Rules from the Phase 0 and Phase 4 research:

* There are no message IDs, so messages are matched **by position**. When the text at a position
  changes (an edit or a regenerated reply), the archive keeps the old text as an earlier revision;
  when the chat gets shorter, the dropped messages are kept as superseded.
* Each message has ``versions``; the one at ``currentlySelected`` is imported. Others (never seen in
  practice) are kept as metadata. ``edited: true`` is metadata only: LM Studio doesn't keep the old text.
* An assistant reply is a list of ``steps``. Answer text comes from ``contentBlock`` steps; thinking
  blocks go to ``thinking``. Tool calls keep **only the tool's name** (``tools_used``); a tool's result
  is never imported, because it repeats other chats. Status, approval and debug steps are skipped.
* There are no per-message timestamps. Messages get the time ChatRecall first saw them; the chat's
  own ``createdAt`` and last-message times go on the conversation.
* A reply that's still being generated (last message, no stop reason, file modified in the last two
  minutes) is left out and the chat re-read next time, so half-finished replies aren't saved as revisions.
* LM Studio warns this format may change. Unknown fields are ignored; a file that doesn't look like a
  chat at all is skipped with a reason (and retried), never half-imported.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chatrecall.core.archive import Archive
from chatrecall.core.models import ROLES, ConversationIn, MessageIn
from chatrecall.importers.base import ChatData, ChatUnreadable, SyncReport, files_fingerprint, sync_source

SOURCE = "lmstudio"
# A last reply with no stop reason in a file modified this recently is probably still being written.
IN_PROGRESS_NS = 120_000_000_000
SUFFIX = ".conversation.json"
POINTER = ".lmstudio-home-pointer"


# ---------------------------------------------------------------------------------------------- locating
@dataclass(frozen=True)
class LMStudioLocation:
    data_dir: Path  # the conversations/ folder
    found_by: str  # "--lmstudio-dir", "LM Studio home pointer" or "default location"


def _pointer_home(home: Path) -> Path | None:
    try:
        text = (home / POINTER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return Path(text).expanduser() if text else None


def find_data_dir(
    override: str | Path | None = None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> LMStudioLocation | None:
    """Find LM Studio's conversations folder: ``override`` first, then the home pointer, then the default.

    ``override`` may be LM Studio's home folder (containing ``conversations/``) or the conversations
    folder itself.
    """
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    if override is not None:
        path = Path(override).expanduser()
        if (path / "conversations").is_dir():
            return LMStudioLocation(path / "conversations", "--lmstudio-dir")
        if path.is_dir() and (path.name == "conversations" or any(path.glob("*" + SUFFIX))):
            return LMStudioLocation(path, "--lmstudio-dir")
        return None
    pointed = _pointer_home(home)
    if pointed is not None and (pointed / "conversations").is_dir():
        return LMStudioLocation(pointed / "conversations", "LM Studio home pointer")
    default = home / ".lmstudio" / "conversations"  # also %USERPROFILE%\.lmstudio on Windows
    if default.is_dir():
        return LMStudioLocation(default, "default location")
    return None


# ---------------------------------------------------------------------------------------------- reading
def chat_id_of(path: Path) -> str:
    return path.name[: -len(SUFFIX)]


def _ms(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return int(value)


def _items(content: object) -> tuple[list[str], list[str], list[str]]:
    """Text, non-text item types, and called tool names from a ``content`` list (or a plain string)."""
    if isinstance(content, str):
        return [content], [], []
    texts: list[str] = []
    other: list[str] = []
    tools: list[str] = []
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            if isinstance(item.get("text"), str):
                texts.append(item["text"])
        else:
            other.append(str(kind))
            if kind == "toolCallRequest" and isinstance(item.get("name"), str):
                tools.append(item["name"])
            # toolCallResult (and anything else) is never imported as text
    return texts, other, tools


@dataclass
class _Version:
    role: str
    content: str
    thinking: str | None
    model: str | None
    meta: dict[str, Any]


def _read_version(v: object) -> _Version | None:
    """One message version, or None if it isn't something we recognize."""
    if not isinstance(v, dict) or v.get("role") not in ROLES:
        return None
    meta: dict[str, Any] = {}
    texts: list[str] = []
    thoughts: list[str] = []
    other: list[str] = []
    tools: list[str] = []
    model = None
    steps = v.get("steps")
    if isinstance(steps, list):  # "multiStep": assistant replies
        for step in steps:
            if not isinstance(step, dict):
                continue
            if step.get("type") == "contentBlock":
                t, o, k = _items(step.get("content"))
                style = step.get("style") if isinstance(step.get("style"), dict) else {}
                (thoughts if style.get("type") == "thinking" else texts).extend(t)
                other += o
                tools += k
                gen = step.get("genInfo") if isinstance(step.get("genInfo"), dict) else {}
                if isinstance(gen.get("identifier"), str):
                    model = gen["identifier"]
                stats = gen.get("stats") if isinstance(gen.get("stats"), dict) else {}
                kept = {
                    k: stats[k]
                    for k in ("stopReason", "promptTokensCount", "predictedTokensCount")
                    if k in stats
                }
                if kept:
                    meta["gen_stats"] = kept
            elif step.get("type") not in ("debugInfoBlock", "toolStatus", "requestConfirmToolCall"):
                other.append(f"step:{step.get('type')}")
    elif "content" in v:  # "singleStep": user (and system) messages
        texts, other, tools = _items(v.get("content"))
    else:
        return None
    sender = v.get("senderInfo") if isinstance(v.get("senderInfo"), dict) else {}
    if model is None and isinstance(sender.get("senderName"), str):
        model = sender["senderName"]
    if v.get("edited") is True:
        meta["edited"] = True  # LM Studio overwrote the earlier text; the archive may hold it as a revision
    if other:
        meta["non_text_parts"] = other
    if tools:
        meta["tools_used"] = tools
    joined = "\n\n".join(t for t in thoughts if t.strip())
    return _Version(v["role"], "\n\n".join(texts).strip(), joined or None, model, meta)


def read_conversation(path: Path, chat_id: str | None = None, *, now_ns: int | None = None) -> ChatData:
    """Parse one LM Studio chat file. Raises ``ChatUnreadable`` instead of returning a partial chat."""
    chat_id = chat_id or chat_id_of(path)
    before = files_fingerprint([path])
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise ChatUnreadable("file disappeared") from None
    if files_fingerprint([path]) != before:
        raise ChatUnreadable("file changed while reading")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ChatUnreadable("not valid JSON (LM Studio may be writing it)") from None
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise ChatUnreadable("unrecognized LM Studio chat format (no messages list)")

    last_model = data.get("lastUsedModel") if isinstance(data.get("lastUsedModel"), dict) else {}
    created = _ms(data.get("createdAt"))
    last = [t for t in (_ms(data.get("userLastMessagedAt")), _ms(data.get("assistantLastMessagedAt"))) if t]
    conv_meta: dict[str, Any] = {}
    for key in ("pinned", "tokenCount"):
        if key in data and isinstance(data[key], bool | int):
            conv_meta[key] = data[key]
    if path.parent.name != "conversations":
        conv_meta["folder"] = path.parent.name  # a chat inside one of LM Studio's sidebar folders

    messages: list[MessageIn] = []
    skipped = 0
    for index, entry in enumerate(data["messages"]):
        if not isinstance(entry, dict):
            skipped += 1
            continue
        versions = entry.get("versions")
        if isinstance(versions, list) and versions:
            selected = entry.get("currentlySelected", 0)
            if (
                isinstance(selected, bool)
                or not isinstance(selected, int)
                or not 0 <= selected < len(versions)
            ):
                selected = 0
            chosen = _read_version(versions[selected])
            alternates = [
                {"role": alt.role, "content": alt.content}
                for i, v in enumerate(versions)
                if i != selected and (alt := _read_version(v)) is not None
            ]
        else:  # an older or simpler layout: the message itself is the version
            chosen, alternates, selected = _read_version(entry), [], 0
        if chosen is None:
            skipped += 1
            continue
        meta = dict(chosen.meta)
        if alternates:
            meta["other_versions"] = alternates
            meta["selected_version"] = selected
        messages.append(
            MessageIn(
                key=str(index),  # LM Studio has no message IDs: position is the identity
                position=index,
                role=chosen.role,
                content=chosen.content,
                thinking=chosen.thinking,
                model=chosen.model,
                created_at=None,  # LM Studio doesn't record per-message times
                metadata=meta,
            )
        )
    if data["messages"] and not messages:
        raise ChatUnreadable("unrecognized LM Studio message format")

    fingerprint = before
    if (
        messages
        and messages[-1].role == "assistant"
        and "stopReason" not in messages[-1].metadata.get("gen_stats", {})
    ):
        now_ns = time.time_ns() if now_ns is None else now_ns
        try:
            fresh = now_ns - path.stat().st_mtime_ns < IN_PROGRESS_NS
        except FileNotFoundError:
            fresh = False
        if fresh:  # still being written: leave it out, and make sure the chat is read again next time
            messages.pop()
            skipped += 1
            fingerprint = ""

    system = data.get("systemPrompt")
    conversation = ConversationIn(
        source=SOURCE,
        source_id=chat_id,
        title=data.get("name") if isinstance(data.get("name"), str) and data["name"].strip() else None,
        model=last_model.get("identifier") if isinstance(last_model.get("identifier"), str) else None,
        system_prompt=system if isinstance(system, str) and system.strip() else None,
        created_at=created,
        updated_at=max(last + ([created] if created else [])) if (last or created) else None,
        metadata=conv_meta,
    )
    return ChatData(conversation, messages, fingerprint, skipped)


# ---------------------------------------------------------------------------------------------- syncing
@dataclass(frozen=True)
class LMStudioSource:
    location: Path  # the conversations/ folder
    name: str = SOURCE

    def list_chats(self) -> list[tuple[str, Path]]:
        """Every chat file, including ones in LM Studio's sidebar folders (subfolders)."""
        if not self.location.is_dir():
            return []
        found = {}
        for path in sorted(self.location.rglob("*" + SUFFIX)):
            rel = path.relative_to(self.location)
            if any(part.startswith(".") for part in rel.parts) or not path.is_file():
                continue
            found.setdefault(chat_id_of(path), path)  # a chat ID is unique; first copy wins
        return sorted(found.items())

    def fingerprint(self, path: Path) -> str:
        return files_fingerprint([path])

    def files(self, path: Path) -> list[Path]:
        return [path]

    def read(self, chat_id: str, path: Path) -> ChatData:
        return read_conversation(path, chat_id)


def sync(
    archive: Archive,
    data_dir: Path,
    *,
    full: bool = False,
    mirror_deletions: bool = False,
    record: str = "always",
) -> SyncReport:
    """Bring the archive up to date with LM Studio's chats. Never writes to LM Studio's files.

    See :func:`chatrecall.importers.base.sync_source` for the options.
    """
    return sync_source(
        archive, LMStudioSource(data_dir), full=full, mirror_deletions=mirror_deletions, record=record
    )
