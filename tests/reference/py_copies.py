# SPDX-License-Identifier: AGPL-3.0-only
"""FROZEN REFERENCE (tests only): the Python code before the Rust port (R5), the specification the Rust core
is tested against. Don't change it; only its imports point at the other reference modules.

Readable copies: a Markdown file for every saved chat, so your history is also plain files.

Off until the user runs ``chatrecall copies on``. The switch is stored in the archive, so everything that
saves chats (both chat apps' MCP servers and ``chatrecall sync``) keeps the copies up to date without a
flag in each place. Agreed 2026-11-24:

* Files live in ``<data folder>/chats.noindex/<App>/`` and are named ``<date> <title> (<id>).md``; the ChatRecall ID
  keeps two chats with the same title apart, and renaming a chat renames its file.
* Only the current version of each message (the archive keeps earlier versions).
* Incognito chats are included: they're the user's own files; incognito only hides chats from the model.
* A chat deleted from the archive loses its copy; one deleted only in its app keeps it (marked as such).
* The folder's name ends in ``.noindex``, which keeps the copies out of Spotlight search on macOS. (Tested
  2026-11-24: the data folder is indexed, and a ``.metadata_never_index`` file doesn't work on a folder.)
* Turning copies off keeps the files; ``--remove`` deletes the ones ChatRecall wrote, and nothing else.

Every file is written to a temporary name and then renamed, so nobody sees half a file, and two servers
refreshing at once can't corrupt one.
"""

from __future__ import annotations

import contextlib
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from chatrecall.core import Archive
from chatrecall.core.database import Connection, Row
from reference.py_export import app_name, conversation_record, render

FOLDER_NAME = "chats.noindex"
SETTING = "readable_copies"
# Bump to rewrite every copy when the file layout changes.
FORMAT_VERSION = "1"
MAX_TITLE_CHARS = 80
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


@dataclass
class Refresh:
    written: int = 0
    removed: int = 0
    failed: int = 0  # copies of deleted chats that couldn't be removed
    total: int = 0  # copies that exist after the refresh


def folder_for(db_path: Path) -> Path:
    return Path(db_path).parent / FOLDER_NAME


def is_on(conn: Connection) -> bool:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (SETTING,)).fetchone()
    return bool(row) and row[0] == "on"


def _set(conn: Connection, on: bool) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (SETTING, "on" if on else "off"),
    )


def safe_name(title: str | None, *, limit: int = MAX_TITLE_CHARS) -> str:
    """A file-name-safe version of a chat title, on every OS."""
    name = " ".join(_UNSAFE.sub(" ", title or "").split()).strip(" .")
    if len(name) > limit:
        name = name[:limit].rstrip(" .")
    return name or "Untitled"


def file_name(conv_id: int, title: str | None, when_ms: int | None) -> str:
    date = datetime.fromtimestamp(when_ms / 1000).strftime("%Y-%m-%d") if when_ms else "undated"
    return f"{date} {safe_name(title)} ({conv_id}).md"


def _rows(conn: Connection) -> list[Row]:
    """Every chat with a signature that changes whenever its copy would."""
    return conn.execute(
        "SELECT c.id, c.source, c.title, COALESCE(c.created_at, c.first_seen_at) AS when_ms,"
        " ? || '|' || c.last_synced_at || '|' || COALESCE(c.source_deleted_at, '') || '|' || COALESCE(c.title, '')"
        "   || '|' || (SELECT COUNT(*) || ':' || COALESCE(MAX(m.id), 0) FROM messages m"
        "              WHERE m.conversation_id = c.id AND m.superseded_at IS NULL) AS signature"
        " FROM conversations c",
        (FORMAT_VERSION,),
    ).fetchall()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _unlink(folder: Path, rel: str) -> None:
    path = folder / rel
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    if path.parent != folder:  # remove an app folder that's now empty
        with contextlib.suppress(OSError):
            path.parent.rmdir()


def prune(conn: Connection, folder: Path) -> tuple[int, int]:
    """Remove the copies of chats that aren't in the archive anymore, whether copies are on or off. Returns
    how many were removed and how many couldn't be (they stay listed, so the next save tries again)."""
    removed = failed = 0
    gone = "conversation_id NOT IN (SELECT id FROM conversations)"
    for conv_id, rel in conn.execute(
        f"SELECT conversation_id, path FROM readable_copies WHERE {gone}"
    ).fetchall():
        try:
            _unlink(folder, rel)
        except OSError:
            failed += 1
            continue
        conn.execute(f"DELETE FROM readable_copies WHERE conversation_id = ? AND {gone}", (conv_id,))
        removed += 1
    if removed:  # the rows held the chats' titles (in file names): clear them from the WAL file too
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return removed, failed


def refresh(conn: Connection, folder: Path) -> Refresh:
    """Bring the copies up to date with the archive. While copies are off, nothing is written, but copies of
    chats deleted from the archive still go."""
    out = Refresh()
    out.removed, out.failed = prune(conn, folder)
    if not is_on(conn):
        return out
    folder.mkdir(parents=True, exist_ok=True)
    archive = Archive(conn)
    known = {
        r[0]: (r[1], r[2])
        for r in conn.execute("SELECT conversation_id, path, signature FROM readable_copies")
    }
    present = set()
    for r in _rows(conn):
        present.add(r["id"])
        rel = f"{app_name(r['source'])}/{file_name(r['id'], r['title'], r['when_ms'])}"
        old = known.get(r["id"])
        if old and old == (rel, r["signature"]) and (folder / rel).is_file():
            continue
        conv = archive.get_conversation_by_id(r["id"])
        if conv is None:  # deleted meanwhile
            continue
        _write(folder / rel, render([conversation_record(archive, conv)], "md", exported_at=0))
        if old and old[0] != rel:
            _unlink(folder, old[0])  # renamed chat: its old file goes
        conn.execute(
            "INSERT INTO readable_copies (conversation_id, path, signature) VALUES (?, ?, ?)"
            " ON CONFLICT (conversation_id) DO UPDATE SET path = excluded.path, signature = excluded.signature",
            (r["id"], rel, r["signature"]),
        )
        out.written += 1
    out.total = len(present)
    return out


def turn_on(conn: Connection, folder: Path) -> Refresh:
    _set(conn, True)
    return refresh(conn, folder)


def turn_off(conn: Connection, folder: Path, *, remove: bool = False) -> int:
    """Stop updating the copies. With ``remove``, delete the files ChatRecall wrote (only those).
    Returns how many files were removed."""
    _set(conn, False)
    removed = 0
    if remove:
        for (rel,) in conn.execute("SELECT path FROM readable_copies").fetchall():
            if (folder / rel).is_file():
                removed += 1
            _unlink(folder, rel)
        conn.execute("DELETE FROM readable_copies")
        with contextlib.suppress(OSError):
            folder.rmdir()  # only if nothing else is in it
    return removed


def count_ours(conn: Connection, folder: Path) -> int:
    """Copies ChatRecall wrote that are still there (the user may keep other files in the folder)."""
    return sum((folder / rel).is_file() for (rel,) in conn.execute("SELECT path FROM readable_copies"))


def count_files(folder: Path) -> int:
    return sum(1 for _ in folder.glob("*/*.md")) if folder.is_dir() else 0


def describe_state(conn: Connection | None, folder: Path) -> tuple[bool, int]:
    """(on?, files in the folder), for `where`."""
    return (bool(conn is not None and is_on(conn)), count_files(folder))
