-- Sync-ready storage (Step 2). Nothing syncs yet, but from now on:
--   * the archive has a device ID (settings.device_id), made once; moving the data folder keeps it
--   * every chat, message and memory package has a `uid` that names it on every device (the numbered IDs
--     only mean something on one device) and records the `device` that made it
--   * `changes` logs what was added, edited or deleted, in order. IDs and times only, never text, so a
--     deletion still erases. A "deleted" row is kept for good, so a deletion can reach every device.
-- Triggers fill all of this in, so no write path can skip it. Times are milliseconds, like the rest.

INSERT INTO settings (key, value) VALUES ('device_id', lower(hex(randomblob(16))));

ALTER TABLE conversations ADD COLUMN uid TEXT;
ALTER TABLE conversations ADD COLUMN device TEXT;
ALTER TABLE messages ADD COLUMN uid TEXT;
ALTER TABLE messages ADD COLUMN device TEXT;
ALTER TABLE memory_items ADD COLUMN uid TEXT;
ALTER TABLE memory_items ADD COLUMN device TEXT;

-- What's already here was made on this device.
UPDATE conversations SET uid = lower(hex(randomblob(16))), device = (SELECT value FROM settings WHERE key = 'device_id');
UPDATE messages SET uid = lower(hex(randomblob(16))), device = (SELECT value FROM settings WHERE key = 'device_id');
UPDATE memory_items SET uid = lower(hex(randomblob(16))), device = (SELECT value FROM settings WHERE key = 'device_id');
CREATE UNIQUE INDEX conversations_by_uid ON conversations (uid);
CREATE UNIQUE INDEX messages_by_uid ON messages (uid);
CREATE UNIQUE INDEX memory_items_by_uid ON memory_items (uid);

-- The log starts here: what the archive held before isn't written into it (a new device copies everything
-- the first time anyway). `chat` is the chat's uid for a chat or a message, NULL for a package.
CREATE TABLE changes (
    id     INTEGER PRIMARY KEY,
    device TEXT    NOT NULL,
    at     INTEGER NOT NULL,
    kind   TEXT    NOT NULL CHECK (kind IN ('chat', 'message', 'package')),
    uid    TEXT    NOT NULL,
    chat   TEXT,
    action TEXT    NOT NULL CHECK (action IN ('added', 'edited', 'deleted'))
);
CREATE INDEX changes_by_uid ON changes (uid);

-- New rows: a uid (unless one was given, as a sync will) and this device, then an "added" row.
CREATE TRIGGER conversations_log_insert AFTER INSERT ON conversations BEGIN
    UPDATE conversations SET uid = COALESCE(new.uid, lower(hex(randomblob(16)))),
        device = COALESCE(new.device, (SELECT value FROM settings WHERE key = 'device_id'))
        WHERE id = new.id;
    INSERT INTO changes (device, at, kind, uid, chat, action)
    SELECT (SELECT value FROM settings WHERE key = 'device_id'),
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), 'chat', uid, uid, 'added'
    FROM conversations WHERE id = new.id;
END;
CREATE TRIGGER messages_log_insert AFTER INSERT ON messages BEGIN
    UPDATE messages SET uid = COALESCE(new.uid, lower(hex(randomblob(16)))),
        device = COALESCE(new.device, (SELECT value FROM settings WHERE key = 'device_id'))
        WHERE id = new.id;
    INSERT INTO changes (device, at, kind, uid, chat, action)
    SELECT (SELECT value FROM settings WHERE key = 'device_id'),
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), 'message', m.uid, c.uid, 'added'
    FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE m.id = new.id;
END;
CREATE TRIGGER memory_items_log_insert AFTER INSERT ON memory_items BEGIN
    UPDATE memory_items SET uid = COALESCE(new.uid, lower(hex(randomblob(16)))),
        device = COALESCE(new.device, (SELECT value FROM settings WHERE key = 'device_id'))
        WHERE id = new.id;
    INSERT INTO changes (device, at, kind, uid, chat, action)
    SELECT (SELECT value FROM settings WHERE key = 'device_id'),
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), 'package', uid, NULL, 'added'
    FROM memory_items WHERE id = new.id;
END;

-- Edits: only a real change to what a chat shows. Not when it was last read (last_synced_at) or whether its
-- file is still in the chat app (source_deleted_at): those are this device's own bookkeeping.
CREATE TRIGGER conversations_log_update AFTER UPDATE OF title, model, system_prompt, created_at, updated_at, metadata
ON conversations
WHEN old.title IS NOT new.title OR old.model IS NOT new.model OR old.system_prompt IS NOT new.system_prompt
    OR old.created_at IS NOT new.created_at OR old.updated_at IS NOT new.updated_at OR old.metadata IS NOT new.metadata
BEGIN
    INSERT INTO changes (device, at, kind, uid, chat, action)
    VALUES ((SELECT value FROM settings WHERE key = 'device_id'),
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), 'chat', new.uid, new.uid, 'edited');
END;
-- A message's text never changes in place (a new revision is added), but it can be replaced, come back,
-- move, or have its details change.
CREATE TRIGGER messages_log_update AFTER UPDATE OF content, thinking, role, position, model, created_at,
    superseded_at, metadata ON messages
WHEN old.content IS NOT new.content OR old.thinking IS NOT new.thinking OR old.role IS NOT new.role
    OR old.position IS NOT new.position OR old.model IS NOT new.model OR old.created_at IS NOT new.created_at
    OR old.superseded_at IS NOT new.superseded_at OR old.metadata IS NOT new.metadata
BEGIN
    INSERT INTO changes (device, at, kind, uid, chat, action)
    VALUES ((SELECT value FROM settings WHERE key = 'device_id'),
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), 'message', new.uid,
        (SELECT uid FROM conversations WHERE id = new.conversation_id), 'edited');
END;
CREATE TRIGGER memory_items_log_update AFTER UPDATE OF title, key, body, topic, origin, approved_at,
    source_message_ids, metadata ON memory_items
WHEN old.title IS NOT new.title OR old.key IS NOT new.key OR old.body IS NOT new.body OR old.topic IS NOT new.topic
    OR old.origin IS NOT new.origin OR old.approved_at IS NOT new.approved_at
    OR old.source_message_ids IS NOT new.source_message_ids OR old.metadata IS NOT new.metadata
BEGIN
    INSERT INTO changes (device, at, kind, uid, chat, action)
    VALUES ((SELECT value FROM settings WHERE key = 'device_id'),
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), 'package', new.uid, NULL, 'edited');
END;

-- Deletions. A deleted chat's messages go with it, so only the chat is logged (messages are never deleted
-- on their own: a replaced message is kept and marked superseded).
CREATE TRIGGER conversations_log_delete AFTER DELETE ON conversations BEGIN
    INSERT INTO changes (device, at, kind, uid, chat, action)
    VALUES ((SELECT value FROM settings WHERE key = 'device_id'),
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), 'chat', old.uid, old.uid, 'deleted');
END;
CREATE TRIGGER memory_items_log_delete AFTER DELETE ON memory_items BEGIN
    INSERT INTO changes (device, at, kind, uid, chat, action)
    VALUES ((SELECT value FROM settings WHERE key = 'device_id'),
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER), 'package', old.uid, NULL, 'deleted');
END;
