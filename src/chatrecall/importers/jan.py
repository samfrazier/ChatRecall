# SPDX-License-Identifier: AGPL-3.0-only
"""Read-only importer for Jan (https://jan.ai). See docs/formats.md for the file format.

Jan keeps each chat in ``<data folder>/threads/<thread id>/``: ``thread.json`` (title, model, system
prompt) and ``messages.jsonl`` (one message per line). This module only ever opens those files for
reading.

Rules from the Phase 0 research:

* A chat is every ``ready`` line of ``messages.jsonl`` **in file order**, which is what Jan shows.
  ``parentId`` / ``activeChildId`` are kept as metadata only (they don't match what's on screen).
* Messages are matched across syncs by their stable ``id``.
* A message belongs to the chat whose file it's in, even if its links point to another chat.
* Jan sometimes rewrites ``messages.jsonl`` while you chat. If a line won't parse or the files change
  while being read, the chat is skipped this round rather than saved half-read.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from chatrecall.core.archive import Archive
from chatrecall.core.models import ROLES, ConversationIn, MessageIn
from chatrecall.importers.base import (
    ChatData,
    ChatOutcome,
    ChatUnreadable,
    SyncReport,
    files_fingerprint,
    recently_modified,
    sync_source,
)

SOURCE = "jan"
_FILES = ("thread.json", "messages.jsonl")

# Names from before the shared sync loop existed.
ThreadUnreadable = ChatUnreadable
ThreadOutcome = ChatOutcome
JanSyncReport = SyncReport


# ---------------------------------------------------------------------------------------------- locating
@dataclass(frozen=True)
class JanLocation:
    data_dir: Path  # the folder that contains threads/
    found_by: str  # "--jan-dir", "Jan settings.json" or "default location"


def app_dirs(
    *, platform: str | None = None, env: Mapping[str, str] | None = None, home: Path | None = None
) -> list[Path]:
    """Folders where Jan keeps ``settings.json`` (and, by default, ``data/``), most likely first."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    if platform == "darwin":
        return [home / "Library" / "Application Support" / "Jan"]
    if platform.startswith("win"):
        appdata = env.get("APPDATA")
        return [(Path(appdata) if appdata else home / "AppData" / "Roaming") / "Jan"]
    # Linux and other Unix: Jan's docs disagree, so check both.
    xdg_data = env.get("XDG_DATA_HOME")
    xdg_config = env.get("XDG_CONFIG_HOME")
    return [
        (Path(xdg_data) if xdg_data else home / ".local" / "share") / "Jan",
        (Path(xdg_config) if xdg_config else home / ".config") / "Jan",
    ]


def _data_folder_from_settings(settings_file: Path) -> Path | None:
    try:
        data = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    folder = data.get("data_folder") if isinstance(data, dict) else None
    if isinstance(folder, str) and folder.strip():
        return Path(folder).expanduser()
    return None


def find_data_dir(
    override: str | Path | None = None,
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> JanLocation | None:
    """Find Jan's data folder: ``override`` first, then Jan's own ``settings.json``, then the defaults."""
    if override is not None:
        path = Path(override).expanduser()
        for candidate in (path, path / "data"):
            if (candidate / "threads").is_dir():
                return JanLocation(candidate, "--jan-dir")
        return None
    for app in app_dirs(platform=platform, env=env, home=home):
        folder = _data_folder_from_settings(app / "settings.json")
        if folder is not None and folder.is_dir():
            return JanLocation(folder, "Jan settings.json")
        if (app / "data").is_dir():
            return JanLocation(app / "data", "default location")
    return None


# ---------------------------------------------------------------------------------------------- reading
class JanThread(ChatData):
    @property
    def skipped_lines(self) -> int:  # lines not imported (not "ready", or an unknown role)
        return self.skipped


def fingerprint(thread_dir: Path) -> str:
    """Sizes and modified times of a thread's files. If it's unchanged, the files are unchanged."""
    return files_fingerprint([thread_dir / n for n in _FILES])


def _recently_modified(thread_dir: Path, now_ns: int) -> bool:
    return recently_modified([thread_dir / n for n in _FILES], now_ns)


def _to_ms(value: object) -> int | None:
    """Jan uses seconds in thread.json and milliseconds in messages; accept either."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(round(value * 1000)) if value < 100_000_000_000 else int(value)


def _text(content: object) -> tuple[str, list[str], list[str]]:
    """Join a message's text parts. Also returns the types of any non-text parts, and the names of
    tools the model called (tool inputs and outputs are not kept: outputs can repeat other chats)."""
    if isinstance(content, str):
        return content, [], []
    texts: list[str] = []
    other: list[str] = []
    tools: list[str] = []
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                value = part.get("text")
                if isinstance(value, dict):
                    value = value.get("value")
                if isinstance(value, str):
                    texts.append(value)
            else:
                other.append(str(part.get("type")))
                if part.get("type") == "tool_call" and isinstance(part.get("tool_name"), str):
                    tools.append(part["tool_name"])
    return "\n\n".join(texts), other, tools


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def read_thread(thread_dir: Path) -> JanThread:
    """Parse one Jan chat folder. Raises ``ThreadUnreadable`` instead of returning a partial chat."""
    thread_id = thread_dir.name
    before = fingerprint(thread_dir)
    raw_thread = _read_bytes(thread_dir / "thread.json")
    raw_messages = _read_bytes(thread_dir / "messages.jsonl")
    if fingerprint(thread_dir) != before:
        raise ThreadUnreadable("files changed while reading")
    if raw_thread is None:
        raise ThreadUnreadable("no thread.json")

    try:
        thread = json.loads(raw_thread.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ThreadUnreadable("thread.json isn't valid JSON") from None
    if not isinstance(thread, dict):
        raise ThreadUnreadable("thread.json isn't a JSON object")

    model = thread.get("model") if isinstance(thread.get("model"), dict) else {}
    assistants = [a for a in thread.get("assistants") or [] if isinstance(a, dict)]
    instructions = assistants[0].get("instructions") if assistants else None
    conv_meta: dict = {}
    if isinstance(model.get("provider"), str):
        conv_meta["model_provider"] = model["provider"]
    if assistants and isinstance(assistants[0].get("name"), str):
        conv_meta["assistant_name"] = assistants[0]["name"]
    if isinstance(thread.get("metadata"), dict) and thread["metadata"]:
        conv_meta["jan"] = thread["metadata"]
    if thread.get("id") not in (None, thread_id):
        conv_meta["thread_json_id"] = thread.get("id")

    conversation = ConversationIn(
        source=SOURCE,
        source_id=thread_id,
        title=thread.get("title") if isinstance(thread.get("title"), str) else None,
        model=model.get("id") if isinstance(model.get("id"), str) else None,
        system_prompt=instructions if isinstance(instructions, str) and instructions.strip() else None,
        created_at=_to_ms(thread.get("created")),
        updated_at=_to_ms(thread.get("updated")),
        metadata=conv_meta,
    )

    messages: list[MessageIn] = []
    skipped = 0
    seen_keys: dict[str, int] = {}
    if raw_messages is not None:
        try:
            text = raw_messages.decode("utf-8")
        except UnicodeDecodeError:
            raise ThreadUnreadable("messages.jsonl isn't valid UTF-8") from None
        for line_no, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                raise ThreadUnreadable(f"messages.jsonl line {line_no} is incomplete or invalid") from None
            if not isinstance(record, dict):
                raise ThreadUnreadable(f"messages.jsonl line {line_no} isn't a JSON object")
            role = record.get("role")
            if record.get("status", "ready") != "ready" or role not in ROLES:
                skipped += 1
                continue

            key = str(record.get("id") or f"line-{line_no}")
            if key in seen_keys:  # never seen in Jan; keep both rather than fail
                seen_keys[key] += 1
                key = f"{key}#{seen_keys[key]}"
            else:
                seen_keys[key] = 1

            content, other_parts, tools_used = _text(record.get("content"))
            meta = dict(record["metadata"]) if isinstance(record.get("metadata"), dict) else {}
            if (completed := _to_ms(record.get("completed_at"))) is not None:
                meta["completed_at"] = completed
            if record.get("thread_id") not in (None, thread_id):
                meta["thread_id"] = record["thread_id"]
            if other_parts:
                meta["non_text_parts"] = other_parts
            if tools_used:
                meta["tools_used"] = tools_used

            messages.append(
                MessageIn(
                    key=key,
                    position=len(messages),
                    role=role,
                    content=content,
                    created_at=_to_ms(record.get("created_at")),
                    metadata=meta,
                )
            )
    return JanThread(conversation, messages, before, skipped)


# ---------------------------------------------------------------------------------------------- syncing
@dataclass(frozen=True)
class JanSource:
    location: Path  # the data folder that contains threads/
    name: str = SOURCE

    def list_chats(self) -> list[tuple[str, Path]]:
        try:
            folders = sorted(
                p for p in (self.location / "threads").iterdir() if p.is_dir() and not p.name.startswith(".")
            )
        except (FileNotFoundError, NotADirectoryError):
            return []
        return [(f.name, f) for f in folders]

    def fingerprint(self, path: Path) -> str:
        return fingerprint(path)

    def files(self, path: Path) -> list[Path]:
        return [path / n for n in _FILES]

    def read(self, chat_id: str, path: Path) -> ChatData:
        return read_thread(path)


def sync(
    archive: Archive,
    data_dir: Path,
    *,
    full: bool = False,
    mirror_deletions: bool = False,
    record: str = "always",
) -> SyncReport:
    """Bring the archive up to date with Jan's chats. Never writes to Jan's files.

    See :func:`chatrecall.importers.base.sync_source` for the options.
    """
    return sync_source(
        archive, JanSource(data_dir), full=full, mirror_deletions=mirror_deletions, record=record
    )
