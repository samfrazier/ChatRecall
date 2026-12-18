# SPDX-License-Identifier: AGPL-3.0-only
"""Readable copies: a Markdown file for every saved chat, so your history is also plain files.

The work is done by the Rust core (``crates/core/src/copies.rs``). Off until the user runs ``chatrecall copies
on``. The switch is stored in the archive, so everything that saves chats (both chat apps' MCP servers and
``chatrecall sync``) keeps the copies up to date without a flag in each place. Agreed 2026-11-24:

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

from pathlib import Path

from chatrecall import _core
from chatrecall.core.database import Connection

FOLDER_NAME: str = _core.COPIES_FOLDER_NAME
SETTING: str = _core.COPIES_SETTING
# Bump to rewrite every copy when the file layout changes.
FORMAT_VERSION: str = _core.COPIES_FORMAT_VERSION
MAX_TITLE_CHARS: int = _core.COPIES_MAX_TITLE_CHARS

Refresh = _core.Refresh


def folder_for(db_path: Path) -> Path:
    return Path(_core.copies_folder_for(db_path))


def is_on(conn: Connection) -> bool:
    return _core.copies_is_on(conn)


def safe_name(title: str | None, *, limit: int = MAX_TITLE_CHARS) -> str:
    """A file-name-safe version of a chat title, on every OS."""
    return _core.copies_safe_name(title, limit=limit)


def file_name(conv_id: int, title: str | None, when_ms: int | None) -> str:
    return _core.copies_file_name(conv_id, title, when_ms)


def prune(conn: Connection, folder: Path) -> tuple[int, int]:
    """Remove the copies of chats that aren't in the archive anymore, whether copies are on or off. Returns
    how many were removed and how many couldn't be (they stay listed, so the next save tries again)."""
    return _core.copies_prune(conn, folder)


def refresh(conn: Connection, folder: Path) -> Refresh:
    """Bring the copies up to date with the archive. While copies are off, nothing is written, but copies of
    chats deleted from the archive still go."""
    return _core.copies_refresh(conn, folder)


def turn_on(conn: Connection, folder: Path) -> Refresh:
    return _core.copies_turn_on(conn, folder)


def turn_off(conn: Connection, folder: Path, *, remove: bool = False) -> int:
    """Stop updating the copies. With ``remove``, delete the files ChatRecall wrote (only those).
    Returns how many files were removed."""
    return _core.copies_turn_off(conn, folder, remove=remove)


def count_ours(conn: Connection, folder: Path) -> int:
    """Copies ChatRecall wrote that are still there (the user may keep other files in the folder)."""
    return _core.copies_count_ours(conn, folder)


def count_files(folder: Path) -> int:
    return _core.copies_count_files(folder)


def describe_state(conn: Connection | None, folder: Path) -> tuple[bool, int]:
    """(on?, files in the folder), for `where`."""
    return (bool(conn is not None and is_on(conn)), count_files(folder))
