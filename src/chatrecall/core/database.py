"""Opening the SQLite database and keeping its schema up to date.

The schema version lives in ``PRAGMA user_version``. Each entry in ``MIGRATIONS`` upgrades
the database by one version, inside a transaction, so a failed upgrade leaves it unchanged.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chatrecall.core.paths import default_database_path

_V1 = """
CREATE TABLE conversations (
    id                INTEGER PRIMARY KEY,
    source            TEXT    NOT NULL,
    source_id         TEXT    NOT NULL,
    title             TEXT,
    model             TEXT,
    system_prompt     TEXT,
    created_at        INTEGER,
    updated_at        INTEGER,
    first_seen_at     INTEGER NOT NULL,
    last_synced_at    INTEGER NOT NULL,
    source_deleted_at INTEGER,              -- source file is gone; the archive keeps the chat
    metadata          TEXT    NOT NULL DEFAULT '{}',
    UNIQUE (source, source_id)
);

CREATE TABLE messages (
    id              INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    key             TEXT    NOT NULL,       -- message slot in the source (Jan id / LM Studio position)
    revision        INTEGER NOT NULL,       -- 1, 2, ... each time the slot's text changed
    position        INTEGER NOT NULL,       -- display order in the source app
    role            TEXT    NOT NULL CHECK (role IN ('user', 'assistant', 'system', 'tool')),
    content         TEXT    NOT NULL,
    thinking        TEXT,
    model           TEXT,
    created_at      INTEGER,
    first_seen_at   INTEGER NOT NULL,
    content_hash    TEXT    NOT NULL,
    superseded_at   INTEGER,                -- NULL = current; set when replaced or removed at source
    metadata        TEXT    NOT NULL DEFAULT '{}',
    UNIQUE (conversation_id, key, revision)
);

-- At most one current revision per message slot.
CREATE UNIQUE INDEX messages_current_slot
    ON messages (conversation_id, key) WHERE superseded_at IS NULL;
CREATE INDEX messages_by_position ON messages (conversation_id, superseded_at, position);

-- Saved memory packages (used from Phase 5).
CREATE TABLE memory_items (
    id                 INTEGER PRIMARY KEY,
    title              TEXT    NOT NULL,
    body               TEXT    NOT NULL,
    created_at         INTEGER NOT NULL,
    updated_at         INTEGER NOT NULL,
    source_message_ids TEXT    NOT NULL DEFAULT '[]',
    metadata           TEXT    NOT NULL DEFAULT '{}'
);

-- Full-text index over message text, kept in sync by triggers.
CREATE VIRTUAL TABLE messages_fts USING fts5(
    content, thinking,
    content = 'messages', content_rowid = 'id',
    tokenize = 'porter unicode61 remove_diacritics 2'
);
CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts (rowid, content, thinking) VALUES (new.id, new.content, new.thinking);
END;
CREATE TRIGGER messages_fts_delete AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts (messages_fts, rowid, content, thinking)
    VALUES ('delete', old.id, old.content, old.thinking);
END;
CREATE TRIGGER messages_fts_update AFTER UPDATE OF content, thinking ON messages BEGIN
    INSERT INTO messages_fts (messages_fts, rowid, content, thinking)
    VALUES ('delete', old.id, old.content, old.thinking);
    INSERT INTO messages_fts (rowid, content, thinking) VALUES (new.id, new.content, new.thinking);
END;
"""

_V2 = """
-- Change detection for importers: a fingerprint (file sizes + modified times) per source chat.
-- If the fingerprint is unchanged, the importer can skip opening the chat's files.
CREATE TABLE sync_state (
    source      TEXT    NOT NULL,
    source_id   TEXT    NOT NULL,
    fingerprint TEXT    NOT NULL,
    checked_at  INTEGER NOT NULL,
    PRIMARY KEY (source, source_id)
);

-- One row per finished sync of one source app, for `chatrecall status`.
CREATE TABLE sync_runs (
    id          INTEGER PRIMARY KEY,
    source      TEXT    NOT NULL,
    started_at  INTEGER NOT NULL,
    finished_at INTEGER NOT NULL,
    summary     TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX sync_runs_by_source ON sync_runs (source, finished_at);
"""

_V3 = """
-- Saved memory packages (Phase 5). `key` is the normalized name, unique. `origin` is who wrote it:
-- 'user' (chatrecall package save) or 'model' (recall_save). A model's package isn't trusted until
-- the user approves it (`approved_at`); the user's own are approved when saved.
ALTER TABLE memory_items ADD COLUMN key TEXT;
ALTER TABLE memory_items ADD COLUMN topic TEXT;
ALTER TABLE memory_items ADD COLUMN origin TEXT NOT NULL DEFAULT 'user' CHECK (origin IN ('user', 'model'));
ALTER TABLE memory_items ADD COLUMN approved_at INTEGER;
UPDATE memory_items SET key = lower(trim(title)) WHERE key IS NULL;
CREATE UNIQUE INDEX memory_items_by_key ON memory_items (key);
"""

_V4 = """
-- Package names: underscores now separate words ("Garden_Party" is two words, like "Garden Party").
UPDATE memory_items SET key = trim(replace(replace(key, '_', ' '), '  ', ' '));
"""

_V5 = """
-- Settings the user switches with a command, shared by everything that opens the archive (both chat
-- apps' servers and `chatrecall sync`), e.g. readable_copies = 'on'.
CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Readable copies (Phase 5): which Markdown file holds which chat, and what the chat looked like when it
-- was written. No foreign key on purpose: a row whose chat is gone tells us which file to remove.
CREATE TABLE readable_copies (
    conversation_id INTEGER PRIMARY KEY,
    path            TEXT    NOT NULL,       -- relative to the copies folder
    signature       TEXT    NOT NULL
);
"""

_V6 = """
-- Chats the user deleted with `chatrecall delete`: never saved again, unless they run `restore`. IDs and the
-- time only, no title or text.
CREATE TABLE forgotten_chats (
    source          TEXT    NOT NULL,
    source_id       TEXT    NOT NULL,
    conversation_id INTEGER NOT NULL,       -- the ChatRecall ID it had
    deleted_at      INTEGER NOT NULL,
    PRIMARY KEY (source, source_id)
);

-- ChatRecall IDs are never reused. SQLite would give a new chat the newest deleted chat's ID, so the highest
-- ID ever used is kept, counting IDs only a readable copy or a saved package still mentions.
INSERT INTO settings (key, value) SELECT 'last_chat_id', MAX(
    (SELECT COALESCE(MAX(id), 0) FROM conversations),
    (SELECT COALESCE(MAX(conversation_id), 0) FROM readable_copies),
    (SELECT COALESCE(MAX(CAST(j.value AS INTEGER)), 0) FROM memory_items i, json_each(i.source_message_ids) j)
);
CREATE TRIGGER conversations_keep_last_id AFTER DELETE ON conversations BEGIN
    UPDATE settings SET value = MAX(CAST(value AS INTEGER), old.id) WHERE key = 'last_chat_id';
END;
"""

MIGRATIONS: list[str] = [_V1, _V2, _V3, _V4, _V5, _V6]
SCHEMA_VERSION = len(MIGRATIONS)


class DatabaseError(RuntimeError):
    pass


def _check_fts5(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("CREATE VIRTUAL TABLE temp._fts5_probe USING fts5(x)")
        conn.execute("DROP TABLE temp._fts5_probe")
    except sqlite3.OperationalError as e:  # pragma: no cover - depends on the Python build
        raise DatabaseError(
            "This Python's SQLite lacks FTS5 full-text search, which ChatRecall needs. "
            "Use an official python.org or Homebrew Python build."
        ) from e


def migrate(conn: sqlite3.Connection) -> int:
    """Bring the schema up to SCHEMA_VERSION. Returns the version before migrating."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if current > SCHEMA_VERSION:
        raise DatabaseError(
            f"Database schema v{current} is newer than this ChatRecall (v{SCHEMA_VERSION}). "
            "Upgrade ChatRecall to open it."
        )
    for version in range(current, SCHEMA_VERSION):
        script = MIGRATIONS[version]
        # executescript() commits first, so wrap the migration in an explicit transaction.
        try:
            conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {version + 1};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return current


def open_database(path: str | Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the ChatRecall database and apply any migrations.

    ``path`` defaults to the per-OS data folder; ``":memory:"`` works for tests.
    """
    if path is None:
        path = default_database_path()
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path), isolation_level=None)  # autocommit; we manage transactions
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA secure_delete = ON")  # overwrite deleted content instead of leaving it in free pages
    if str(path) != ":memory:":
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if mode.lower() != "wal":  # pragma: no cover - e.g. some network filesystems
            raise DatabaseError(f"Could not enable WAL mode (got {mode!r}).")
        conn.execute("PRAGMA synchronous = NORMAL")
    _check_fts5(conn)
    migrate(conn)
    return conn
