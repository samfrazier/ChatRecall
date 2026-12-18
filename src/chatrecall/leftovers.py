# SPDX-License-Identifier: AGPL-3.0-only
"""Files that still hold a chat after it's deleted from the archive: exports, and copies the user renamed.

A file is matched by what's inside it, not by its name: the app's own chat ID, in the place our exports
write it. File names can be changed, and before schema v6 a ChatRecall ID could be reused. Only looks in
ChatRecall's own folders; a file exported elsewhere can't be found.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from chatrecall.export import app_name

_SUFFIXES = (".md", ".json", ".jsonl")
# Our Markdown header, at the start of the file or after the line that separates chats in one export.
_HEADER = re.compile(
    r"(?:\A|\n---\n\n)# [^\n]*\n\n- App: ([^\n]*) \(chat ID `([^`\n]*)`\)\n- ChatRecall ID: \d+"
)


@dataclass
class Leftovers:
    files: list[Path] = field(default_factory=list)  # hold this chat and nothing else
    shared: list[Path] = field(default_factory=list)  # hold other chats too: never deleted for the user
    unreadable: list[Path] = field(default_factory=list)


def _chats_in(path: Path) -> list[tuple[str, str]]:
    """(app, app's chat ID) of every chat in one of our export files."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".md":
        return [(app, sid) for app, sid in _HEADER.findall(text)]
    if path.suffix == ".json":
        doc = json.loads(text)
        chats = doc.get("conversations", []) if isinstance(doc, dict) else []
    else:
        chats = [json.loads(line) for line in text.splitlines() if line.strip()]
    return [(app_name(str(c.get("source"))), str(c.get("source_id"))) for c in chats if isinstance(c, dict)]


def find(folders: list[Path], source: str, source_id: str) -> Leftovers:
    out = Leftovers()
    wanted = (app_name(source), source_id)
    for folder in folders:
        for path in sorted(folder.rglob("*")) if folder.is_dir() else []:
            if path.suffix not in _SUFFIXES or path.is_symlink() or not path.is_file():
                continue
            try:
                chats = set(_chats_in(path))
            except (OSError, ValueError, TypeError):  # not UTF-8, not JSON, or JSON that isn't ours
                out.unreadable.append(path)
                continue
            if wanted in chats:
                (out.files if len(chats) == 1 else out.shared).append(path)
    return out
