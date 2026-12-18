# SPDX-License-Identifier: AGPL-3.0-only
"""Where ChatRecall keeps your data and where it reads chats from, for `chatrecall where` and `recall_info`.

Read-only: it looks at paths, sizes and counts. It never opens chat text.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from chatrecall import _core
from chatrecall.core import Archive
from chatrecall.core.database import Connection
from chatrecall.core.models import INCOGNITO_SQL
from chatrecall.importers import apps


@dataclass
class AppInfo:
    name: str
    label: str
    reads_from: Path | None  # where ChatRecall found this app's chats (None: not found)
    found_by: str | None
    chats: int = 0
    deleted_in_app: int = 0
    incognito: int = 0  # saved, but hidden from the recall tools
    messages: int = 0
    last_save: int | None = None  # ms; the last sync that saved something


@dataclass
class DataInfo:
    folder: Path
    archive: Path
    archive_bytes: int
    usage_log: Path
    usage_log_bytes: int | None  # None: no usage log yet (or turned off)
    apps: list[AppInfo] = field(default_factory=list)
    packages: int = 0  # saved memory packages
    packages_unchecked: int = 0  # of which written by a model and not approved yet
    copies_folder: Path | None = None  # readable copies (chatrecall copies on)
    copies_on: bool = False
    copies_files: int = 0
    exports_folder: Path | None = None  # files written by recall_export
    exports_files: int = 0

    @property
    def chats(self) -> int:
        return sum(a.chats for a in self.apps)


EXPORTS_FOLDER_NAME: str = _core.EXPORTS_FOLDER_NAME


def exports_folder(db_path: Path) -> Path:
    """Where recall_export writes files (and nowhere else)."""
    return _core.tool_exports_folder(db_path)


def _size(paths: list[Path]) -> int:
    return sum(p.stat().st_size for p in paths if p.is_file())


def describe(
    db_path: Path, conn: Connection | None, overrides: Mapping[str, str | Path | None] | None = None
) -> DataInfo:
    """Paths, sizes and counts. ``conn`` may be None when the archive doesn't exist yet."""
    usage_log = db_path.parent / "logs" / "mcp-usage.jsonl"
    info = DataInfo(
        folder=db_path.parent,
        archive=db_path,
        archive_bytes=_size([db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")]),
        usage_log=usage_log,
        usage_log_bytes=usage_log.stat().st_size if usage_log.is_file() else None,
    )
    from chatrecall import copies

    info.copies_folder = copies.folder_for(db_path)
    info.copies_on, info.copies_files = copies.describe_state(conn, info.copies_folder)
    info.exports_folder = exports_folder(db_path)
    if info.exports_folder.is_dir():
        info.exports_files = sum(1 for p in info.exports_folder.iterdir() if p.is_file())
    counts: dict[str, tuple[int, int, int, int]] = {}
    runs = {}
    if conn is not None:
        rows = conn.execute(
            "SELECT c.source, COUNT(*), SUM(c.source_deleted_at IS NOT NULL),"
            " SUM((SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id AND m.superseded_at IS NULL)),"
            " SUM(" + INCOGNITO_SQL.format(t="c.title") + ")"
            " FROM conversations c GROUP BY c.source"
        )
        counts = {r[0]: (r[1], r[2] or 0, r[3] or 0, r[4] or 0) for r in rows}
        runs = Archive(conn).last_sync_runs()
        info.packages, info.packages_unchecked = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(approved_at IS NULL), 0) FROM memory_items"
        ).fetchone()
    for found in apps.locate(overrides):
        chats, deleted, messages, incognito = counts.get(found.app.name, (0, 0, 0, 0))
        run = runs.get(found.app.name)
        info.apps.append(
            AppInfo(
                found.app.name,
                found.app.label,
                found.data_dir,
                found.found_by,
                chats,
                deleted,
                incognito,
                messages,
                run.finished_at if run else None,
            )
        )
    return info


def _mb(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 100_000 else f"{max(n, 0) / 1e3:.0f} KB"


def _when(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000).astimezone().strftime("%Y-%m-%d %H:%M") if ms else "never"


def as_text(info: DataInfo) -> str:
    """A plain description for people and for models alike."""
    lines = [
        f"Your chat archive is saved on this computer in: {info.folder}",
        f"  Archive file: {info.archive} ({_mb(info.archive_bytes)}, {info.chats} chats)",
    ]
    if info.usage_log_bytes is not None:
        lines.append(
            f"  Usage log: {info.usage_log} ({_mb(info.usage_log_bytes)}; tool names, times and counts only,"
            " never what was searched or found)"
        )
    else:
        lines.append("  Usage log: off (it's only kept when ChatRecall runs with --usage-log)")
    if info.packages:
        waiting = (
            f", {info.packages_unchecked} written by a model and not approved yet"
            if info.packages_unchecked
            else ""
        )
        lines.append(f"  Saved memory packages: {info.packages}{waiting} (in the archive file)")
    if info.copies_on:
        lines.append(
            f"  Readable copies: {info.copies_folder} ({info.copies_files} Markdown files, one per chat, kept up"
            " to date)"
        )
    elif info.copies_files:
        lines.append(
            f"  Readable copies: off; {info.copies_files} older files are still in {info.copies_folder}"
        )
    else:
        lines.append("  Readable copies: off (`chatrecall copies on` keeps a Markdown file of every chat)")
    if info.exports_files:
        lines.append(f"  Exported chats: {info.exports_folder} ({info.exports_files} files)")
    lines += ["", "ChatRecall reads (never changes) your chats from:"]
    for a in info.apps:
        if a.reads_from is None:
            lines.append(f"  {a.label}: not found on this computer")
            continue
        deleted = f", {a.deleted_in_app} deleted in {a.label} but kept here" if a.deleted_in_app else ""
        if a.incognito:
            deleted += f", {a.incognito} in local incognito mode (saved, but hidden from recall)"
        lines.append(f"  {a.label}: {a.reads_from}")
        lines.append(
            f"    {a.chats} chats saved ({a.messages} messages{deleted}); last new save: {_when(a.last_save)}"
        )
    lines += ["", "Nothing is sent anywhere: ChatRecall makes no network connections."]
    return "\n".join(lines)


def copy_to_clipboard(text: str) -> str:
    """Put ``text`` on the clipboard with the OS's own command. Returns the command used; raises OSError."""
    if sys.platform == "darwin":
        commands = [["pbcopy"]]
    elif sys.platform.startswith("win"):
        commands = [["clip"]]  # reads UTF-16 with a BOM, which keeps non-English text intact
    else:
        commands = [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for cmd in commands:
        data = ("\ufeff" + text).encode("utf-16-le") if cmd[0] == "clip" else text.encode("utf-8")
        try:
            subprocess.run(cmd, input=data, check=True, timeout=10)
        except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            continue
        return cmd[0]
    raise OSError("no clipboard command found (" + ", ".join(c[0] for c in commands) + ")")


def open_folder(folder: Path) -> None:
    """Show a folder in Finder / Explorer / the desktop's file manager."""
    if sys.platform == "darwin":
        subprocess.run(["open", str(folder)], check=True)
    elif sys.platform.startswith("win"):
        os.startfile(str(folder))  # type: ignore[attr-defined]  # noqa: S606 - opens a folder we chose
    else:
        subprocess.run(["xdg-open", str(folder)], check=True)
