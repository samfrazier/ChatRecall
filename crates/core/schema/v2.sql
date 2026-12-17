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
