-- Saved memory packages (Phase 5). `key` is the normalized name, unique. `origin` is who wrote it:
-- 'user' (chatrecall package save) or 'model' (recall_save). A model's package isn't trusted until
-- the user approves it (`approved_at`); the user's own are approved when saved.
ALTER TABLE memory_items ADD COLUMN key TEXT;
ALTER TABLE memory_items ADD COLUMN topic TEXT;
ALTER TABLE memory_items ADD COLUMN origin TEXT NOT NULL DEFAULT 'user' CHECK (origin IN ('user', 'model'));
ALTER TABLE memory_items ADD COLUMN approved_at INTEGER;
UPDATE memory_items SET key = lower(trim(title)) WHERE key IS NULL;
CREATE UNIQUE INDEX memory_items_by_key ON memory_items (key);
