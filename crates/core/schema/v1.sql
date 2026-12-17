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
