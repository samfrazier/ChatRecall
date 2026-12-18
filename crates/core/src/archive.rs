// SPDX-License-Identifier: AGPL-3.0-only
//! The archive: saving chats into SQLite without ever losing what was saved before.
//!
//! [`sync_conversation`] is the one write path importers use. Given the *current* state of a chat in its
//! source app, it adds messages it hasn't seen, leaves unchanged ones alone (re-syncing is a no-op),
//! updates metadata in place when only that changed, saves a **new revision** when a message's text
//! changed (marking the old one superseded), and marks messages gone from the source as superseded
//! (never deleting them). Every write runs in one transaction, so a failure leaves the archive as it was.
//!
//! Times are passed in (`now`) rather than read here, so callers decide the clock (tests use a fake one).

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fmt;

use rusqlite::{
    Connection, OptionalExtension, Row, Transaction, TransactionBehavior, params, types::Value,
};

use crate::json::{self, Json};
use crate::models::{
    ConversationIn, ConversationSummary, ForgottenChat, MessageIn, StoredConversation,
    StoredMessage, SyncResult, SyncRun,
};

#[derive(Debug)]
pub enum Error {
    /// The user deleted this chat from the archive, so it isn't saved again (`chatrecall restore` undoes it).
    Forgotten,
    /// The same message key appeared twice in one sync (an importer bug).
    DuplicateKeys(Vec<String>),
    /// Stored JSON that can't be read.
    BadJson(String),
    Sqlite(rusqlite::Error),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Forgotten => {
                f.write_str("this chat was deleted from the archive and isn't saved again")
            }
            Error::DuplicateKeys(keys) => {
                let quoted: Vec<String> = keys.iter().map(|k| format!("'{k}'")).collect();
                write!(
                    f,
                    "duplicate message keys in one sync: [{}]",
                    quoted.join(", ")
                )
            }
            Error::BadJson(e) => write!(f, "stored JSON can't be read: {e}"),
            Error::Sqlite(e) => write!(f, "{e}"),
        }
    }
}

impl std::error::Error for Error {}

impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Self {
        Error::Sqlite(e)
    }
}

pub type Result<T> = std::result::Result<T, Error>;

fn begin(conn: &Connection) -> rusqlite::Result<Transaction<'_>> {
    Transaction::new_unchecked(conn, TransactionBehavior::Immediate)
}

fn text(s: &str) -> Value {
    Value::Text(s.to_owned())
}

fn parse_json(text: &str) -> Result<Json> {
    json::parse(text).map_err(|e| Error::BadJson(e.to_string()))
}

// ---------------------------------------------------------------------------------------------- writes
/// Make the archive reflect the source's current view of one chat.
pub fn sync_conversation(
    conn: &Connection,
    conv: &ConversationIn,
    messages: &[MessageIn],
    now: i64,
) -> Result<SyncResult> {
    let mut seen = BTreeSet::new();
    let mut dupes = BTreeSet::new();
    for m in messages {
        if !seen.insert(m.key.as_str()) {
            dupes.insert(m.key.clone());
        }
    }
    if !dupes.is_empty() {
        return Err(Error::DuplicateKeys(dupes.into_iter().collect()));
    }

    let tx = begin(conn)?;
    // Checked inside the transaction: the chat may have been deleted while it was being read.
    if is_forgotten(&tx, &conv.source, &conv.source_id)? {
        return Err(Error::Forgotten);
    }
    let (conv_id, created, details_changed) = upsert_conversation(&tx, conv, now)?;
    let mut r = SyncResult {
        conversation_id: conv_id,
        created,
        details_changed,
        ..Default::default()
    };

    struct Current {
        id: i64,
        revision: i64,
        position: i64,
        model: Option<String>,
        created_at: Option<i64>,
        content_hash: String,
        metadata: String,
    }
    // Keyed by message key, in the order the query returns them (Python kept dict insertion order).
    let mut current: Vec<(String, Current)> = Vec::new();
    {
        let mut stmt = tx.prepare_cached(
            "SELECT key, id, revision, position, model, created_at, content_hash, metadata FROM messages \
             WHERE conversation_id = ? AND superseded_at IS NULL",
        )?;
        let mut rows = stmt.query([conv_id])?;
        while let Some(row) = rows.next()? {
            current.push((
                row.get(0)?,
                Current {
                    id: row.get(1)?,
                    revision: row.get(2)?,
                    position: row.get(3)?,
                    model: row.get(4)?,
                    created_at: row.get(5)?,
                    content_hash: row.get(6)?,
                    metadata: row.get(7)?,
                },
            ));
        }
    }
    let mut index: HashMap<String, usize> = current
        .iter()
        .enumerate()
        .map(|(i, (k, _))| (k.clone(), i))
        .collect();
    let mut taken = vec![false; current.len()];

    for msg in messages {
        let hash = msg.content_hash();
        let meta = json::dump(&msg.metadata);
        match index.remove(&msg.key) {
            None => match add_or_restore(&tx, conv_id, msg, &hash, &meta, now)? {
                AddOutcome::Added => r.added += 1,
                AddOutcome::Restored => r.restored += 1,
                AddOutcome::Revised => r.revised += 1,
            },
            Some(i) => {
                taken[i] = true;
                let row = &current[i].1;
                if row.content_hash != hash {
                    supersede(&tx, row.id, now)?;
                    insert(&tx, conv_id, msg, &hash, &meta, now, row.revision + 1)?;
                    r.revised += 1;
                } else if row.position != msg.position
                    || row.model != msg.model
                    || row.created_at != msg.created_at
                    || row.metadata != meta
                {
                    tx.prepare_cached(
                        "UPDATE messages SET position = ?, model = ?, created_at = ?, metadata = ? WHERE id = ?",
                    )?
                    .execute(params![msg.position, msg.model, msg.created_at, meta, row.id])?;
                    r.updated += 1;
                } else {
                    r.unchanged += 1;
                }
            }
        }
    }
    // Whatever is left was current before but is gone from the source now.
    for (i, (_, row)) in current.iter().enumerate() {
        if !taken[i] {
            supersede(&tx, row.id, now)?;
            r.superseded += 1;
        }
    }
    if r.changed() && !created {
        // last_synced_at is when the archived chat last changed, not when it was last read: an app rewrites
        // a chat's file many times while a reply streams in, and readable copies are only rewritten when
        // this moves.
        tx.prepare_cached("UPDATE conversations SET last_synced_at = ? WHERE id = ?")?
            .execute(params![now, conv_id])?;
    }
    tx.commit()?;
    Ok(r)
}

/// Returns (ID, created, the existing chat's fields changed).
fn upsert_conversation(
    conn: &Connection,
    conv: &ConversationIn,
    now: i64,
) -> Result<(i64, bool, bool)> {
    let meta = json::dump(&conv.metadata);
    match conversation_id(conn, &conv.source, &conv.source_id)? {
        None => {
            // IDs are never reused: one more than the highest ever used (settings.last_chat_id).
            conn.prepare_cached(
                "INSERT INTO conversations (id, source, source_id, title, model, system_prompt, created_at, \
                 updated_at, first_seen_at, last_synced_at, metadata) VALUES (1 + MAX( \
                 (SELECT COALESCE(MAX(id), 0) FROM conversations), \
                 (SELECT CAST(value AS INTEGER) FROM settings WHERE key = 'last_chat_id')), \
                 ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            )?
            .execute(params![
                conv.source,
                conv.source_id,
                conv.title,
                conv.model,
                conv.system_prompt,
                conv.created_at,
                conv.updated_at,
                now,
                now,
                meta
            ])?;
            Ok((conn.last_insert_rowid(), true, false))
        }
        Some(existing) => {
            // Keep earlier values when the importer doesn't know a field this time (None). Only a chat whose
            // fields differ is written, so an unchanged chat keeps its last_synced_at.
            let changed = conn
                .prepare_cached(
                    "UPDATE conversations SET title = COALESCE(?1, title), model = COALESCE(?2, model), \
                     system_prompt = COALESCE(?3, system_prompt), created_at = COALESCE(?4, created_at), \
                     updated_at = COALESCE(?5, updated_at), metadata = ?6, last_synced_at = ?7, source_deleted_at = NULL \
                     WHERE id = ?8 AND (title IS NOT COALESCE(?1, title) OR model IS NOT COALESCE(?2, model) \
                      OR system_prompt IS NOT COALESCE(?3, system_prompt) OR created_at IS NOT COALESCE(?4, created_at) \
                      OR updated_at IS NOT COALESCE(?5, updated_at) OR metadata IS NOT ?6 OR source_deleted_at IS NOT NULL)",
                )?
                .execute(params![
                    conv.title,
                    conv.model,
                    conv.system_prompt,
                    conv.created_at,
                    conv.updated_at,
                    meta,
                    now,
                    existing
                ])?;
            Ok((existing, false, changed > 0))
        }
    }
}

enum AddOutcome {
    Added,
    Restored,
    Revised,
}

fn add_or_restore(
    conn: &Connection,
    conv_id: i64,
    msg: &MessageIn,
    hash: &str,
    meta: &str,
    now: i64,
) -> Result<AddOutcome> {
    let latest: Option<(i64, i64, String)> = conn
        .prepare_cached(
            "SELECT id, revision, content_hash FROM messages WHERE conversation_id = ? AND key = ? \
             ORDER BY revision DESC LIMIT 1",
        )?
        .query_row(params![conv_id, msg.key], |r| {
            Ok((r.get(0)?, r.get(1)?, r.get(2)?))
        })
        .optional()?;
    match latest {
        None => {
            insert(conn, conv_id, msg, hash, meta, now, 1)?;
            Ok(AddOutcome::Added)
        }
        Some((id, _, latest_hash)) if latest_hash == hash => {
            // The slot came back with the same text: un-supersede instead of duplicating it.
            conn.prepare_cached(
                "UPDATE messages SET superseded_at = NULL, position = ?, model = ?, created_at = ?, metadata = ? WHERE id = ?",
            )?
            .execute(params![msg.position, msg.model, msg.created_at, meta, id])?;
            Ok(AddOutcome::Restored)
        }
        Some((_, revision, _)) => {
            insert(conn, conv_id, msg, hash, meta, now, revision + 1)?;
            Ok(AddOutcome::Revised)
        }
    }
}

fn insert(
    conn: &Connection,
    conv_id: i64,
    msg: &MessageIn,
    hash: &str,
    meta: &str,
    now: i64,
    revision: i64,
) -> Result<()> {
    conn.prepare_cached(
        "INSERT INTO messages (conversation_id, key, revision, position, role, content, thinking, model, \
         created_at, first_seen_at, content_hash, metadata) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )?
    .execute(params![
        conv_id,
        msg.key,
        revision,
        msg.position,
        msg.role,
        msg.content,
        msg.thinking,
        msg.model,
        msg.created_at,
        now,
        hash,
        meta
    ])?;
    Ok(())
}

fn supersede(conn: &Connection, message_id: i64, now: i64) -> Result<()> {
    conn.prepare_cached("UPDATE messages SET superseded_at = ? WHERE id = ?")?
        .execute(params![now, message_id])?;
    Ok(())
}

/// Record that a chat's source file is gone. The archived chat is kept. Returns false if the chat isn't in
/// the archive. Syncing it again clears the mark.
pub fn mark_source_deleted(
    conn: &Connection,
    source: &str,
    source_id: &str,
    now: i64,
) -> Result<bool> {
    let tx = begin(conn)?;
    let changed = tx
        .prepare_cached(
            "UPDATE conversations SET source_deleted_at = ? \
             WHERE source = ? AND source_id = ? AND source_deleted_at IS NULL",
        )?
        .execute(params![now, source, source_id])?;
    let exists = changed > 0 || conversation_id(&tx, source, source_id)?.is_some();
    tx.commit()?;
    Ok(exists)
}

/// Permanently delete one chat and all its messages. Returns false if there's no such chat.
///
/// `forget_at`: the user chose to delete it (at this time), so later syncs don't save it again. Call
/// [`erase_leftovers`] afterwards so the deleted text is also gone from the database files.
pub fn delete_conversation(
    conn: &Connection,
    conversation_id: i64,
    forget_at: Option<i64>,
) -> Result<bool> {
    let tx = begin(conn)?;
    let row: Option<(String, String)> = tx
        .prepare_cached("SELECT source, source_id FROM conversations WHERE id = ?")?
        .query_row([conversation_id], |r| Ok((r.get(0)?, r.get(1)?)))
        .optional()?;
    let Some((source, source_id)) = row else {
        return Ok(false);
    };
    tx.prepare_cached("DELETE FROM messages WHERE conversation_id = ?")?
        .execute([conversation_id])?;
    tx.prepare_cached("DELETE FROM conversations WHERE id = ?")?
        .execute([conversation_id])?;
    tx.prepare_cached("DELETE FROM sync_state WHERE source = ? AND source_id = ?")?
        .execute(params![source, source_id])?;
    if let Some(at) = forget_at {
        tx.prepare_cached("INSERT OR REPLACE INTO forgotten_chats VALUES (?, ?, ?, ?)")?
            .execute(params![source, source_id, conversation_id, at])?;
    }
    tx.commit()?;
    Ok(true)
}

pub fn is_forgotten(conn: &Connection, source: &str, source_id: &str) -> Result<bool> {
    Ok(conn
        .prepare_cached("SELECT 1 FROM forgotten_chats WHERE source = ? AND source_id = ?")?
        .exists(params![source, source_id])?)
}

pub fn forgotten(conn: &Connection) -> Result<Vec<ForgottenChat>> {
    let mut stmt = conn.prepare_cached(
        "SELECT source, source_id, conversation_id, deleted_at FROM forgotten_chats ORDER BY deleted_at DESC",
    )?;
    let rows = stmt.query_map([], |r| {
        Ok(ForgottenChat {
            source: r.get(0)?,
            source_id: r.get(1)?,
            conversation_id: r.get(2)?,
            deleted_at: r.get(3)?,
        })
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

/// Let a deleted chat be saved again by the next sync, if its app still has it.
pub fn restore(conn: &Connection, conversation_id: i64) -> Result<bool> {
    Ok(conn
        .prepare_cached("DELETE FROM forgotten_chats WHERE conversation_id = ?")?
        .execute([conversation_id])?
        > 0)
}

/// Make deleted text unrecoverable from the database files: `secure_delete` (set when the archive is opened)
/// zeroes freed pages, rebuilding the full-text index drops the deleted words it still held, and the
/// checkpoint clears old pages from the WAL file. Returns false if another program reading the archive kept
/// the checkpoint from finishing.
pub fn erase_leftovers(conn: &Connection) -> Result<bool> {
    conn.execute(
        "INSERT INTO messages_fts (messages_fts) VALUES ('optimize')",
        [],
    )?;
    let busy: i64 = conn.query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |r| r.get(0))?;
    Ok(busy == 0)
}

// ---------------------------------------------------------------------------------------------- reads
const CONV_COLUMNS: &str = "id, source, source_id, title, model, system_prompt, created_at, updated_at, \
                            first_seen_at, last_synced_at, source_deleted_at, metadata";
const MSG_COLUMNS: &str = "id, conversation_id, key, revision, position, role, content, thinking, model, \
                           created_at, first_seen_at, superseded_at, metadata";
const CONVERSATION_ORDER: &str =
    "ORDER BY COALESCE(updated_at, created_at, first_seen_at) DESC, id DESC";

fn conversation_from(
    row: &Row<'_>,
    offset: usize,
) -> rusqlite::Result<(StoredConversation, String)> {
    let g = |i: usize| offset + i;
    Ok((
        StoredConversation {
            id: row.get(g(0))?,
            source: row.get(g(1))?,
            source_id: row.get(g(2))?,
            title: row.get(g(3))?,
            model: row.get(g(4))?,
            system_prompt: row.get(g(5))?,
            created_at: row.get(g(6))?,
            updated_at: row.get(g(7))?,
            first_seen_at: row.get(g(8))?,
            last_synced_at: row.get(g(9))?,
            source_deleted_at: row.get(g(10))?,
            metadata: Json::Null,
        },
        row.get(g(11))?,
    ))
}

fn finish_conversation((mut c, meta): (StoredConversation, String)) -> Result<StoredConversation> {
    c.metadata = parse_json(&meta)?;
    Ok(c)
}

fn query_conversations(
    conn: &Connection,
    sql: &str,
    params: &[Value],
) -> Result<Vec<StoredConversation>> {
    let mut stmt = conn.prepare_cached(sql)?;
    let rows: Vec<_> = stmt
        .query_map(rusqlite::params_from_iter(params.iter()), |r| {
            conversation_from(r, 0)
        })?
        .collect::<rusqlite::Result<_>>()?;
    rows.into_iter().map(finish_conversation).collect()
}

fn query_messages(conn: &Connection, sql: &str, params: &[Value]) -> Result<Vec<StoredMessage>> {
    let mut stmt = conn.prepare_cached(sql)?;
    let rows: Vec<(StoredMessage, String)> = stmt
        .query_map(rusqlite::params_from_iter(params.iter()), |r| {
            Ok((
                StoredMessage {
                    id: r.get(0)?,
                    conversation_id: r.get(1)?,
                    key: r.get(2)?,
                    revision: r.get(3)?,
                    position: r.get(4)?,
                    role: r.get(5)?,
                    content: r.get(6)?,
                    thinking: r.get(7)?,
                    model: r.get(8)?,
                    created_at: r.get(9)?,
                    first_seen_at: r.get(10)?,
                    superseded_at: r.get(11)?,
                    metadata: Json::Null,
                },
                r.get(12)?,
            ))
        })?
        .collect::<rusqlite::Result<_>>()?;
    rows.into_iter()
        .map(|(mut m, meta)| {
            m.metadata = parse_json(&meta)?;
            Ok(m)
        })
        .collect()
}

pub fn get_conversation(
    conn: &Connection,
    source: &str,
    source_id: &str,
) -> Result<Option<StoredConversation>> {
    let sql =
        format!("SELECT {CONV_COLUMNS} FROM conversations WHERE source = ? AND source_id = ?");
    Ok(query_conversations(conn, &sql, &[text(source), text(source_id)])?.pop())
}

pub fn get_conversation_by_id(conn: &Connection, id: i64) -> Result<Option<StoredConversation>> {
    let sql = format!("SELECT {CONV_COLUMNS} FROM conversations WHERE id = ?");
    Ok(query_conversations(conn, &sql, &[id.into()])?.pop())
}

pub fn list_conversations(
    conn: &Connection,
    source: Option<&str>,
) -> Result<Vec<StoredConversation>> {
    match source {
        Some(s) => query_conversations(
            conn,
            &format!(
                "SELECT {CONV_COLUMNS} FROM conversations WHERE source = ? {CONVERSATION_ORDER}"
            ),
            &[text(s)],
        ),
        None => query_conversations(
            conn,
            &format!("SELECT {CONV_COLUMNS} FROM conversations {CONVERSATION_ORDER}"),
            &[],
        ),
    }
}

/// Messages in display order. Superseded revisions follow the current ones when included.
pub fn messages(
    conn: &Connection,
    conversation_id: i64,
    include_superseded: bool,
) -> Result<Vec<StoredMessage>> {
    let filter = if include_superseded {
        ""
    } else {
        " AND superseded_at IS NULL"
    };
    let sql = format!(
        "SELECT {MSG_COLUMNS} FROM messages WHERE conversation_id = ?{filter} \
         ORDER BY superseded_at IS NOT NULL, position, key, revision"
    );
    query_messages(conn, &sql, &[conversation_id.into()])
}

/// Every revision of one message slot, oldest first.
pub fn history(conn: &Connection, conversation_id: i64, key: &str) -> Result<Vec<StoredMessage>> {
    let sql = format!(
        "SELECT {MSG_COLUMNS} FROM messages WHERE conversation_id = ? AND key = ? ORDER BY revision"
    );
    query_messages(conn, &sql, &[conversation_id.into(), text(key)])
}

#[derive(Debug, Clone, PartialEq, Eq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct Stats {
    pub conversations: i64,
    pub messages: i64,
    pub superseded_messages: i64,
    pub source_deleted_conversations: i64,
}

pub fn stats(conn: &Connection) -> Result<Stats> {
    let count = |sql: &str| -> Result<i64> { Ok(conn.query_row(sql, [], |r| r.get(0))?) };
    Ok(Stats {
        conversations: count("SELECT COUNT(*) FROM conversations")?,
        messages: count("SELECT COUNT(*) FROM messages WHERE superseded_at IS NULL")?,
        superseded_messages: count(
            "SELECT COUNT(*) FROM messages WHERE superseded_at IS NOT NULL",
        )?,
        source_deleted_conversations: count(
            "SELECT COUNT(*) FROM conversations WHERE source_deleted_at IS NOT NULL",
        )?,
    })
}

/// Chats with their current message counts, most recently updated first.
pub fn summaries(
    conn: &Connection,
    source: Option<&str>,
    deleted_only: bool,
) -> Result<Vec<ConversationSummary>> {
    let cols: Vec<String> = CONV_COLUMNS
        .split(", ")
        .map(|c| format!("c.{}", c.trim()))
        .collect();
    let mut sql = vec![format!(
        "SELECT {}, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id \
         AND m.superseded_at IS NULL) AS message_count FROM conversations c WHERE 1 = 1",
        cols.join(", ")
    )];
    let mut params: Vec<Value> = Vec::new();
    if let Some(s) = source {
        sql.push("AND c.source = ?".into());
        params.push(text(s));
    }
    if deleted_only {
        sql.push("AND c.source_deleted_at IS NOT NULL".into());
    }
    sql.push(
        "ORDER BY COALESCE(c.updated_at, c.created_at, c.first_seen_at) DESC, c.id DESC".into(),
    );
    let mut stmt = conn.prepare_cached(&sql.join(" "))?;
    let rows: Vec<_> = stmt
        .query_map(rusqlite::params_from_iter(params.iter()), |r| {
            Ok((conversation_from(r, 0)?, r.get::<_, i64>(12)?))
        })?
        .collect::<rusqlite::Result<_>>()?;
    rows.into_iter()
        .map(|(c, count)| {
            Ok(ConversationSummary {
                conversation: finish_conversation(c)?,
                message_count: count,
            })
        })
        .collect()
}

/// Resolve what a user typed: a ChatRecall ID (`3`) or a prefix of the app's chat ID. Returns every match,
/// so callers can report "not found" or "ambiguous".
pub fn find_conversations(conn: &Connection, reference: &str) -> Result<Vec<StoredConversation>> {
    let reference = reference.trim_matches(crate::models::is_python_space);
    if reference.is_empty() {
        return Ok(Vec::new());
    }
    if reference.bytes().all(|b| b.is_ascii_digit())
        && let Ok(id) = reference.parse::<i64>()
        && let Some(c) = get_conversation_by_id(conn, id)?
    {
        return Ok(vec![c]);
    }
    let pattern = format!(
        "{}%",
        reference
            .replace('\\', "\\\\")
            .replace('%', "\\%")
            .replace('_', "\\_")
    );
    query_conversations(
        conn,
        &format!(
            "SELECT {CONV_COLUMNS} FROM conversations WHERE source_id LIKE ? ESCAPE '\\' ORDER BY id"
        ),
        &[pattern.into()],
    )
}

/// Chat IDs from `source` that aren't marked as deleted in the app (or all, if asked).
pub fn active_source_ids(
    conn: &Connection,
    source: &str,
    include_deleted: bool,
) -> Result<BTreeSet<String>> {
    let filter = if include_deleted {
        ""
    } else {
        " AND source_deleted_at IS NULL"
    };
    let mut stmt = conn.prepare_cached(&format!(
        "SELECT source_id FROM conversations WHERE source = ?{filter}"
    ))?;
    let ids = stmt
        .query_map([source], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    Ok(ids)
}

// ---------------------------------------------------------------------------------------------- sync bookkeeping
pub fn sync_fingerprint(
    conn: &Connection,
    source: &str,
    source_id: &str,
) -> Result<Option<String>> {
    Ok(conn
        .prepare_cached("SELECT fingerprint FROM sync_state WHERE source = ? AND source_id = ?")?
        .query_row(params![source, source_id], |r| r.get(0))
        .optional()?)
}

pub fn set_sync_fingerprint(
    conn: &Connection,
    source: &str,
    source_id: &str,
    fingerprint: &str,
    now: i64,
) -> Result<()> {
    conn.prepare_cached(
        "INSERT INTO sync_state (source, source_id, fingerprint, checked_at) VALUES (?, ?, ?, ?) \
         ON CONFLICT (source, source_id) DO UPDATE SET fingerprint = excluded.fingerprint, checked_at = excluded.checked_at",
    )?
    .execute(params![source, source_id, fingerprint, now])?;
    Ok(())
}

pub fn clear_sync_fingerprint(conn: &Connection, source: &str, source_id: &str) -> Result<()> {
    conn.prepare_cached("DELETE FROM sync_state WHERE source = ? AND source_id = ?")?
        .execute(params![source, source_id])?;
    Ok(())
}

pub fn record_sync_run(
    conn: &Connection,
    source: &str,
    started_at: i64,
    finished_at: i64,
    summary: &Json,
) -> Result<()> {
    conn.prepare_cached(
        "INSERT INTO sync_runs (source, started_at, finished_at, summary) VALUES (?, ?, ?, ?)",
    )?
    .execute(params![
        source,
        started_at,
        finished_at,
        json::dump(summary)
    ])?;
    Ok(())
}

/// The most recent sync of each source app, by app name.
pub fn last_sync_runs(conn: &Connection) -> Result<BTreeMap<String, SyncRun>> {
    let mut stmt = conn.prepare_cached(
        "SELECT r.source, r.started_at, r.finished_at, r.summary FROM sync_runs r \
         WHERE r.id = (SELECT MAX(id) FROM sync_runs WHERE source = r.source) ORDER BY r.source",
    )?;
    let rows: Vec<(String, i64, i64, String)> = stmt
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let mut out = BTreeMap::new();
    for (source, started_at, finished_at, summary) in rows {
        let summary = parse_json(&summary)?;
        out.insert(
            source.clone(),
            SyncRun {
                source,
                started_at,
                finished_at,
                summary,
            },
        );
    }
    Ok(out)
}

fn conversation_id(conn: &Connection, source: &str, source_id: &str) -> Result<Option<i64>> {
    Ok(conn
        .prepare_cached("SELECT id FROM conversations WHERE source = ? AND source_id = ?")?
        .query_row(params![source, source_id], |r| r.get(0))
        .optional()?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::database;

    fn msg(key: &str, text: &str) -> MessageIn {
        MessageIn {
            key: key.into(),
            position: key.parse().unwrap_or(0),
            role: "user".into(),
            content: text.into(),
            thinking: None,
            model: None,
            created_at: None,
            metadata: Json::empty_object(),
        }
    }

    fn conv(id: &str) -> ConversationIn {
        ConversationIn {
            source: "jan".into(),
            source_id: id.into(),
            title: Some("Lantern".into()),
            model: None,
            system_prompt: None,
            created_at: None,
            updated_at: None,
            metadata: Json::empty_object(),
        }
    }

    #[test]
    fn sync_adds_revises_supersedes_and_restores() {
        let c = database::open(database::MEMORY).unwrap();
        let r = sync_conversation(&c, &conv("a"), &[msg("0", "hi"), msg("1", "there")], 1).unwrap();
        assert!(r.created && r.added == 2);
        let r = sync_conversation(&c, &conv("a"), &[msg("0", "hi"), msg("1", "there")], 2).unwrap();
        assert!(!r.changed() && r.unchanged == 2);
        let r = sync_conversation(&c, &conv("a"), &[msg("0", "hello")], 3).unwrap();
        assert_eq!((r.revised, r.superseded), (1, 1));
        let r =
            sync_conversation(&c, &conv("a"), &[msg("0", "hello"), msg("1", "there")], 4).unwrap();
        assert_eq!(r.restored, 1);
        assert_eq!(history(&c, r.conversation_id, "0").unwrap().len(), 2);
        assert!(matches!(
            sync_conversation(&c, &conv("a"), &[msg("0", "x"), msg("0", "y")], 5),
            Err(Error::DuplicateKeys(k)) if k == ["0"]
        ));
    }

    #[test]
    fn a_failed_sync_leaves_nothing_behind() {
        let c = database::open(database::MEMORY).unwrap();
        sync_conversation(&c, &conv("a"), &[msg("0", "a")], 1).unwrap();
        c.execute_batch(
            "CREATE TEMP TRIGGER fail BEFORE INSERT ON messages WHEN new.content = 'c' \
             BEGIN SELECT RAISE(ABORT, 'disk full'); END;",
        )
        .unwrap();
        let err = sync_conversation(
            &c,
            &conv("a"),
            &[msg("0", "a"), msg("1", "b"), msg("2", "c")],
            2,
        );
        assert!(err.is_err());
        assert!(c.is_autocommit());
        let s = stats(&c).unwrap();
        assert_eq!((s.conversations, s.messages), (1, 1));
    }

    #[test]
    fn deleted_chats_stay_deleted_and_ids_are_not_reused() {
        let c = database::open(database::MEMORY).unwrap();
        let a = sync_conversation(&c, &conv("a"), &[msg("0", "hi")], 1)
            .unwrap()
            .conversation_id;
        let b = sync_conversation(&c, &conv("b"), &[msg("0", "hi")], 1)
            .unwrap()
            .conversation_id;
        assert!(delete_conversation(&c, b, Some(2)).unwrap());
        assert!(!delete_conversation(&c, b, Some(2)).unwrap());
        assert!(matches!(
            sync_conversation(&c, &conv("b"), &[msg("0", "hi")], 3),
            Err(Error::Forgotten)
        ));
        assert!(restore(&c, b).unwrap());
        let again = sync_conversation(&c, &conv("b"), &[msg("0", "hi")], 4)
            .unwrap()
            .conversation_id;
        assert!(again > b && again > a);
        assert!(erase_leftovers(&c).unwrap() || true); // in memory: no WAL
    }
}
