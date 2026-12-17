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
