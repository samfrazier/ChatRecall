# SPDX-License-Identifier: AGPL-3.0-only
"""Opening the archive and keeping its schema up to date.

The work is done by the Rust core (``crates/core/src/database.rs``), with the SQLite bundled into it: every
connection to the archive goes through that one SQLite, because two SQLite copies in one process release
each other's file locks. Python's own ``sqlite3`` module never opens the archive; its exception classes are
still used, so ``except sqlite3.IntegrityError`` works as before.

The schema version lives in ``PRAGMA user_version``. Each entry in ``MIGRATIONS`` upgrades the archive by one
version inside a transaction, so a failed upgrade leaves it unchanged.
"""

from __future__ import annotations

from pathlib import Path

from chatrecall import _core
from chatrecall.core.paths import default_database_path

Connection = _core.Connection
Row = _core.Row
DatabaseError = _core.DatabaseError

# The built-in schema scripts. Tests may swap in a shorter list to make an older archive.
MIGRATIONS: list[str] = list(_core.MIGRATIONS)
SCHEMA_VERSION = len(MIGRATIONS)


def migrate(conn: Connection) -> int:
    """Bring the schema up to SCHEMA_VERSION. Returns the version before migrating."""
    return _core.migrate(conn, _migrations())


def open_database(path: str | Path | None = None) -> Connection:
    """Open (creating if needed) the ChatRecall database and apply any migrations.

    ``path`` defaults to the per-OS data folder; ``":memory:"`` works for tests.
    """
    if path is None:
        path = default_database_path()
    return _core.open_database(str(path), _migrations())


def connect(path: str | Path) -> Connection:
    """A bare connection: no settings and no upgrades. For tests, and for looking without changing anything."""
    return _core.connect(str(path))


def _migrations() -> list[str] | None:
    # None means the core's built-in list (the usual case); a changed list (tests) is passed along.
    if list(_core.MIGRATIONS) == MIGRATIONS and len(MIGRATIONS) == SCHEMA_VERSION:
        return None
    return MIGRATIONS[:SCHEMA_VERSION]
