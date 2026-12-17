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
