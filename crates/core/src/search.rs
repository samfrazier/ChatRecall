// SPDX-License-Identifier: AGPL-3.0-only
//! Keyword search over archived messages (SQLite FTS5, ranked with BM25).
//!
//! User text is never passed to FTS5 raw: it's split into words and "quoted phrases", each quoted, so
//! punctuation or FTS operators in a query can't cause syntax errors. By default all words must match;
//! `any_words` matches messages containing any of them (BM25 still ranks messages that contain more of the
//! words, and rarer words, higher).

use std::sync::LazyLock;

use regex::Regex;
use rusqlite::{Connection, types::Value};

use crate::models::incognito_sql_template;
use crate::recall::lookup_reply_sql;

/// A "word" is what Python's `\w` matched: letters, numbers and `_` (R0: Rust's own `\w` also takes
/// combining marks and connector punctuation, and misses characters like `²` or `½`).
pub const WORD_CLASS: &str = r"[\p{L}\p{N}_]";

static PHRASE_OR_WORD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(&format!(r#""([^"]+)"|({WORD_CLASS}+)"#)).expect("valid regex"));
static WORD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(&format!("{WORD_CLASS}+")).expect("valid regex"));

/// The words in `text`, in order.
pub fn words(text: &str) -> Vec<&str> {
    WORD.find_iter(text).map(|m| m.as_str()).collect()
}

/// Turn free text into a safe FTS5 query, or `None` if it has no searchable words.
pub fn build_match_query(text: &str, any_words: bool) -> Option<String> {
    let mut terms = Vec::new();
    for c in PHRASE_OR_WORD.captures_iter(text) {
        if let Some(phrase) = c.get(1) {
            let ws = words(phrase.as_str());
            if !ws.is_empty() {
                terms.push(format!("\"{}\"", ws.join(" ")));
            }
        } else if let Some(word) = c.get(2) {
            terms.push(format!("\"{}\"", word.as_str()));
        }
    }
    if terms.is_empty() {
        None
    } else {
        Some(terms.join(if any_words { " OR " } else { " " }))
    }
}

#[derive(Debug, Clone)]
pub struct Options {
    pub source: Option<String>,
    pub conversation_id: Option<i64>,
    pub include_superseded: bool,
    pub include_thinking: bool,
    pub any_words: bool,
    pub snippet_words: i64,
    pub marks: (String, String),
    pub created_before: Option<i64>,
    /// Leave out this chat (its archive ID).
    pub except_chat: Option<i64>,
    pub exclude_incognito: bool,
    /// Leave out the replies in Frazy's own chats that looked something up: they repeat other chats.
    pub exclude_lookup_replies: bool,
    pub limit: i64,
}

impl Default for Options {
    fn default() -> Self {
        Options {
            source: None,
            conversation_id: None,
            include_superseded: false,
            include_thinking: false,
            any_words: false,
            snippet_words: 16,
            marks: ("[".into(), "]".into()),
            created_before: None,
            except_chat: None,
            exclude_incognito: false,
            exclude_lookup_replies: false,
            limit: 20,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct SearchHit {
    pub message_id: i64,
    pub conversation_id: i64,
    pub source: String,
    pub source_id: String,
    pub conversation_title: Option<String>,
    pub key: String,
    pub revision: i64,
    pub position: i64,
    pub role: String,
    pub snippet: String,
    /// Higher is more relevant (BM25, negated).
    pub score: f64,
    pub is_current: bool,
    pub created_at: Option<i64>,
    /// The chat's last activity (or start): a date for messages without one.
    pub chat_time: Option<i64>,
}

/// Find messages matching `text`, best first.
///
/// By default only current message text is searched; older revisions and the model's "thinking" text are
/// opt-in. `marks` surround matched words in snippets. `created_before` (ms) skips messages created at or
/// after that time: the question being asked right now. Messages with no time of their own (LM Studio) are
/// skipped only if they're a user message that ChatRecall first saw after that time *and* is still the last
/// message of its chat (a question with no reply yet). `except_chat` leaves out one chat.
/// `exclude_incognito` leaves out chats in local incognito mode (the recall tools do; the user's own CLI search
/// doesn't).
pub fn search(conn: &Connection, text: &str, o: &Options) -> rusqlite::Result<Vec<SearchHit>> {
    let Some(query) = build_match_query(text, o.any_words) else {
        return Ok(Vec::new());
    };
    if o.limit <= 0 {
        return Ok(Vec::new());
    }
    let columns = if o.include_thinking {
        "{content thinking}"
    } else {
        "{content}"
    };
    let mut sql = vec![
        "SELECT m.id, m.conversation_id, c.source, c.source_id, c.title, m.key, m.revision, m.position,".to_string(),
        "       m.role, m.superseded_at, m.created_at, COALESCE(c.updated_at, c.created_at) AS chat_time,".into(),
        "       snippet(messages_fts, -1, ?, ?, '…', ?) AS snip, bm25(messages_fts) AS rank".into(),
        "FROM messages_fts".into(),
        "JOIN messages m ON m.id = messages_fts.rowid".into(),
        "JOIN conversations c ON c.id = m.conversation_id".into(),
        "WHERE messages_fts MATCH ?".into(),
    ];
    let mut params: Vec<Value> = vec![
        Value::Text(o.marks.0.clone()),
        Value::Text(o.marks.1.clone()),
        Value::Integer(o.snippet_words.clamp(1, 64)),
        Value::Text(format!("{columns} : ({query})")),
    ];
    if !o.include_superseded {
        sql.push("AND m.superseded_at IS NULL".into());
    }
    if o.exclude_incognito {
        sql.push(format!(
            "AND NOT {}",
            incognito_sql_template().replace("{t}", "c.title")
        ));
    }
    if o.exclude_lookup_replies {
        let (looked_up, tools) = lookup_reply_sql("m", "c");
        sql.push(format!("AND NOT {looked_up}"));
        params.extend(tools);
    }
    if let Some(source) = &o.source {
        sql.push("AND c.source = ?".into());
        params.push(Value::Text(source.clone()));
    }
    if let Some(before) = o.created_before {
        sql.push(
            "AND NOT (CASE WHEN m.created_at IS NOT NULL THEN m.created_at >= ? \
             ELSE m.role = 'user' AND m.first_seen_at >= ? AND m.position = (SELECT MAX(p.position) \
             FROM messages p WHERE p.conversation_id = m.conversation_id AND p.superseded_at IS NULL) END)"
                .into(),
        );
        params.push(Value::Integer(before));
        params.push(Value::Integer(before));
    }
    if let Some(id) = o.except_chat {
        sql.push("AND m.conversation_id <> ?".into());
        params.push(Value::Integer(id));
    }
    if let Some(id) = o.conversation_id {
        sql.push("AND m.conversation_id = ?".into());
        params.push(Value::Integer(id));
    }
    sql.push("ORDER BY rank, m.id LIMIT ?".into());
    params.push(Value::Integer(o.limit));

    let mut stmt = conn.prepare_cached(&sql.join("\n"))?;
    let rows = stmt.query_map(rusqlite::params_from_iter(params.iter()), |r| {
        Ok(SearchHit {
            message_id: r.get(0)?,
            conversation_id: r.get(1)?,
            source: r.get(2)?,
            source_id: r.get(3)?,
            conversation_title: r.get(4)?,
            key: r.get(5)?,
            revision: r.get(6)?,
            position: r.get(7)?,
            role: r.get(8)?,
            is_current: r.get::<_, Option<i64>>(9)?.is_none(),
            created_at: r.get(10)?,
            chat_time: r.get(11)?,
            snippet: r.get(12)?,
            score: -r.get::<_, f64>(13)?,
        })
    })?;
    rows.collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn queries_are_quoted_and_safe() {
        assert_eq!(
            build_match_query("hello \"big world\" x", false).unwrap(),
            "\"hello\" \"big world\" \"x\""
        );
        assert_eq!(
            build_match_query("say \"AND\" OR", false).unwrap(),
            "\"say\" \"AND\" \"OR\""
        );
        assert_eq!(build_match_query("a b", true).unwrap(), "\"a\" OR \"b\"");
        assert_eq!(build_match_query("x² ½", false).unwrap(), "\"x²\" \"½\"");
        assert!(build_match_query("... !!! \"\"", false).is_none());
    }
}
