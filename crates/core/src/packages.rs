// SPDX-License-Identifier: AGPL-3.0-only
//! Saved memory packages: named, reusable background on a topic, kept in the archive.
//!
//! Two kinds, by who wrote them (agreed 2026-11-20, option B):
//! * **The user's** (`chatrecall package save`): trusted, and put first for their topic.
//! * **A model's** (the opt-in `recall_save` tool): labeled as unchecked, and used only after the original chats
//!   until the user approves them. With `--trust-saves`, allowing the save in the chat app's own approval prompt
//!   counts as approving it. A model can't overwrite the user's packages or delete anything, and changing a model
//!   package's text needs approving again.

use std::collections::BTreeSet;

use rusqlite::{Connection, OptionalExtension, Row, params};

use crate::json::{self, Json};
use crate::recall::{letter_words, lower, meaningful_words, strip_markup};
use crate::text;

pub const MAX_NAME_CHARS: usize = 80;
/// A model's package text is capped at about this size.
pub const MODEL_MAX_TOKENS: i64 = 2_000;

/// About 4 characters per token for English text: `(len(text) + 3) // 4`.
pub fn tokens(s: &str) -> i64 {
    (text::len(s) as i64 + 3).div_euclid(4)
}

/// What went wrong. The Python bindings turn these into the messages people see (they quote names with
/// Python's `repr`); [`std::fmt::Display`] gives similar text for other front ends.
#[derive(Debug)]
pub enum Error {
    NoName,
    NameTooLong,
    NameNeedsLetters,
    Empty,
    ModelEmpty,
    EmptyAfterMarkup,
    TooLong(i64),
    Exists(String),
    UserOwns(String),
    NotFound,
    BadJson(String),
    Sqlite(rusqlite::Error),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Error::NoName => f.write_str("A package needs a name, e.g. 'garden script'."),
            Error::NameTooLong => write!(f, "Package names can be at most {MAX_NAME_CHARS} characters."),
            Error::NameNeedsLetters => f.write_str("A package name needs letters or numbers."),
            Error::Empty => f.write_str("The package is empty."),
            Error::ModelEmpty => f.write_str("The package text is empty."),
            Error::EmptyAfterMarkup => {
                f.write_str("The package text is empty once tool-call markup is removed. Write it as plain text.")
            }
            Error::TooLong(n) => write!(
                f,
                "The package text is too long (about {n} tokens; at most {MODEL_MAX_TOKENS}). Shorten it."
            ),
            Error::Exists(name) => write!(f, "A package named '{name}' already exists. Use --force to replace it."),
            Error::UserOwns(name) => write!(
                f,
                "The user already has a package named '{name}', and a model can't change it. Pick another name."
            ),
            Error::NotFound => f.write_str("No saved package matches. Run `chatrecall package list` to see them."),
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

#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct SavedPackage {
    pub id: i64,
    pub name: String,
    pub key: String,
    pub body: String,
    pub topic: Option<String>,
    /// "user" or "model".
    pub origin: String,
    pub created_at: i64,
    pub updated_at: i64,
    pub approved_at: Option<i64>,
    /// Chat IDs it was built from, if known (as stored: JSON values).
    pub sources: Vec<Json>,
    /// For model packages: the app that ran the model, e.g. "Jan 0.8.7" (as stored).
    pub saved_by: Json,
    /// Approved by allowing the save in the chat app (--trust-saves).
    pub approved_in_app: bool,
}

impl SavedPackage {
    pub fn trusted(&self) -> bool {
        self.approved_at.is_some()
    }

    /// Who saved it, for headings shown to people and models.
    pub fn label(&self) -> String {
        let when = date(Some(self.updated_at));
        if self.origin == "user" {
            return format!("saved by the user on {when}");
        }
        let via = match &self.saved_by {
            Json::Str(s) if !s.is_empty() => format!(" in {s}"),
            other if other.truthy() => format!(" in {}", json::dump(other)),
            _ => String::new(),
        };
        if self.trusted() && self.approved_in_app {
            return format!(
                "written by a model{via} on {when}, allowed by the user in the app when saved"
            );
        }
        if self.trusted() {
            return format!(
                "written by a model{via} on {when}, approved by the user on {}",
                date(self.approved_at)
            );
        }
        format!("written by a model{via} on {when}, not checked by the user")
    }
}

fn date(ms: Option<i64>) -> String {
    match ms {
        Some(ms) if ms != 0 => text::local_time(ms, "%Y-%m-%d"),
        _ => "?".into(),
    }
}

fn now_ms() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

/// The key a package is stored under: lowercase words, single spaces.
pub fn normalize(name: &str) -> String {
    letter_words(&lower(name)).join(" ")
}

fn check_name(name: &str) -> Result<(String, String)> {
    if text::strip(name).is_empty() {
        return Err(Error::NoName);
    }
    let name = text::split(name).join(" ");
    if text::len(&name) > MAX_NAME_CHARS {
        return Err(Error::NameTooLong);
    }
    let key = normalize(&name);
    if key.is_empty() {
        return Err(Error::NameNeedsLetters);
    }
    Ok((name, key))
}

const COLUMNS: &str = "id, title, key, body, topic, origin, created_at, updated_at, approved_at, source_message_ids, metadata";

fn from_row(r: &Row<'_>) -> rusqlite::Result<(SavedPackage, Option<String>, Option<String>)> {
    Ok((
        SavedPackage {
            id: r.get(0)?,
            name: r.get(1)?,
            key: r.get(2)?,
            body: r.get(3)?,
            topic: r.get(4)?,
            origin: r.get(5)?,
            created_at: r.get(6)?,
            updated_at: r.get(7)?,
            approved_at: r.get(8)?,
            sources: Vec::new(),
            saved_by: Json::Null,
            approved_in_app: false,
        },
        r.get(9)?,
        r.get(10)?,
    ))
}

fn finish(
    (mut p, sources, meta): (SavedPackage, Option<String>, Option<String>),
) -> Result<SavedPackage> {
    let parse = |s: Option<String>, empty: &str| {
        let s = s.filter(|s| !s.is_empty()).unwrap_or_else(|| empty.into());
        json::parse(&s).map_err(|e| Error::BadJson(e.to_string()))
    };
    p.sources = match parse(sources, "[]")? {
        Json::Array(items) => items,
        other => vec![other],
    };
    let meta = parse(meta, "{}")?;
    p.saved_by = meta.get("saved_by").cloned().unwrap_or(Json::Null);
    p.approved_in_app = meta.get("approved_in_app").is_some_and(Json::truthy);
    Ok(p)
}

fn query_one(
    conn: &Connection,
    sql: &str,
    param: rusqlite::types::Value,
) -> Result<Option<SavedPackage>> {
    let row = conn
        .prepare_cached(sql)?
        .query_row([param], from_row)
        .optional()?;
    row.map(finish).transpose()
}

/// By name (any capitalization or spacing) or by number.
pub fn get(conn: &Connection, reference: &str) -> Result<Option<SavedPackage>> {
    let reference = text::strip(reference);
    let by_key = format!("SELECT {COLUMNS} FROM memory_items WHERE key = ?");
    if let Some(p) = query_one(conn, &by_key, normalize(reference).into())? {
        return Ok(Some(p));
    }
    if !reference.is_empty()
        && reference.bytes().all(|b| b.is_ascii_digit())
        && let Ok(id) = reference.parse::<i64>()
    {
        return query_one(
            conn,
            &format!("SELECT {COLUMNS} FROM memory_items WHERE id = ?"),
            id.into(),
        );
    }
    Ok(None)
}

pub fn all_packages(conn: &Connection) -> Result<Vec<SavedPackage>> {
    let mut stmt = conn.prepare_cached(&format!(
        "SELECT {COLUMNS} FROM memory_items ORDER BY updated_at DESC, id DESC"
    ))?;
    let rows: Vec<_> = stmt
        .query_map([], from_row)?
        .collect::<rusqlite::Result<_>>()?;
    rows.into_iter().map(finish).collect()
}

fn sources_text(sources: Option<&Json>) -> String {
    match sources {
        Some(s) if s.truthy() => json::dump_plain(s),
        _ => "[]".into(),
    }
}

/// Save (or with `replace`, overwrite) one of the user's own packages. Trusted from the start.
pub fn save_user(
    conn: &Connection,
    name: &str,
    body: &str,
    topic: Option<&str>,
    sources: Option<&Json>,
    replace: bool,
    now: Option<i64>,
) -> Result<SavedPackage> {
    let (name, key) = check_name(name)?;
    if text::strip(body).is_empty() {
        return Err(Error::Empty);
    }
    let now = now.unwrap_or_else(now_ms);
    let existing = get(conn, &key)?;
    if let Some(e) = &existing
        && !replace
    {
        return Err(Error::Exists(e.name.clone()));
    }
    let meta = "{}";
    let sources = sources_text(sources);
    match existing {
        Some(e) => {
            conn.execute(
                "UPDATE memory_items SET title = ?, body = ?, topic = ?, origin = 'user', approved_at = ?, \
                 updated_at = ?, source_message_ids = ?, metadata = ? WHERE id = ?",
                params![name, body, topic, now, now, sources, meta, e.id],
            )?;
        }
        None => {
            conn.execute(
                "INSERT INTO memory_items (title, key, body, topic, origin, approved_at, created_at, updated_at, \
                 source_message_ids, metadata) VALUES (?, ?, ?, ?, 'user', ?, ?, ?, ?, ?)",
                params![name, key, body, topic, now, now, now, sources, meta],
            )?;
        }
    }
    get(conn, &key)?.ok_or(Error::NotFound)
}

/// Save a package a model wrote. Returns it and whether an earlier model package was updated.
///
/// Never overwrites the user's packages. Every save (new or updated) waits for the user's approval, unless
/// `approved_in_app`: the user runs ChatRecall with `--trust-saves`, meaning that allowing the save in their
/// chat app's approval prompt is their approval.
pub fn save_model(
    conn: &Connection,
    name: &str,
    body: &str,
    saved_by: Option<&str>,
    sources: Option<&Json>,
    approved_in_app: bool,
    now: Option<i64>,
) -> Result<(SavedPackage, bool)> {
    let (name, key) = check_name(name)?;
    if text::strip(body).is_empty() {
        return Err(Error::ModelEmpty);
    }
    // Small models put imitated tool calls and made-up citations into their text; they mean nothing to a reader.
    let (body, _) = strip_markup(body);
    if body.is_empty() {
        return Err(Error::EmptyAfterMarkup);
    }
    if tokens(&body) > MODEL_MAX_TOKENS {
        return Err(Error::TooLong(tokens(&body)));
    }
    let now = now.unwrap_or_else(now_ms);
    let existing = get(conn, &key)?;
    if let Some(e) = &existing
        && e.origin == "user"
    {
        return Err(Error::UserOwns(e.name.clone()));
    }
    let mut meta = Vec::new();
    if let Some(by) = saved_by.filter(|s| !s.is_empty()) {
        meta.push(("saved_by".to_string(), Json::Str(by.into())));
    }
    if approved_in_app {
        meta.push(("approved_in_app".to_string(), Json::Bool(true)));
    }
    let meta = json::dump_plain(&Json::Object(meta));
    let approved = approved_in_app.then_some(now);
    let sources = sources_text(sources);
    let updated = existing.is_some();
    match existing {
        Some(e) => {
            conn.execute(
                "UPDATE memory_items SET title = ?, body = ?, approved_at = ?, updated_at = ?, \
                 source_message_ids = ?, metadata = ? WHERE id = ?",
                params![name, body, approved, now, sources, meta, e.id],
            )?;
        }
        None => {
            conn.execute(
                "INSERT INTO memory_items (title, key, body, topic, origin, approved_at, created_at, updated_at, \
                 source_message_ids, metadata) VALUES (?, ?, ?, ?, 'model', ?, ?, ?, ?, ?)",
                params![name, key, body, name, approved, now, now, sources, meta],
            )?;
        }
    }
    Ok((get(conn, &key)?.ok_or(Error::NotFound)?, updated))
}

pub fn approve(conn: &Connection, reference: &str, now: Option<i64>) -> Result<SavedPackage> {
    let pkg = get(conn, reference)?.ok_or(Error::NotFound)?;
    let stored: Option<String> = conn.query_row(
        "SELECT metadata FROM memory_items WHERE id = ?",
        [pkg.id],
        |r| r.get(0),
    )?;
    let stored = stored
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "{}".into());
    let meta = match json::parse(&stored).map_err(|e| Error::BadJson(e.to_string()))? {
        Json::Object(items) => Json::Object(
            items
                .into_iter()
                .filter(|(k, _)| k != "approved_in_app")
                .collect(),
        ),
        // Python called .items() on it, which fails for anything but an object.
        _ => return Err(Error::BadJson("package metadata isn't an object".into())),
    };
    conn.execute(
        "UPDATE memory_items SET approved_at = ?, metadata = ? WHERE id = ?",
        params![now.unwrap_or_else(now_ms), json::dump_plain(&meta), pkg.id],
    )?;
    get(conn, &pkg.key)?.ok_or(Error::NotFound)
}

pub fn delete(conn: &Connection, reference: &str) -> Result<SavedPackage> {
    let pkg = get(conn, reference)?.ok_or(Error::NotFound)?;
    conn.execute("DELETE FROM memory_items WHERE id = ?", [pkg.id])?;
    // With secure_delete, the text is gone from the files.
    conn.query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |_| Ok(()))?;
    Ok(pkg)
}

fn word_set(label: &str) -> BTreeSet<String> {
    let meaningful: BTreeSet<String> = meaningful_words(label).into_iter().map(lower).collect();
    if meaningful.is_empty() {
        letter_words(label).into_iter().map(lower).collect()
    } else {
        meaningful
    }
}

/// Saved packages about `topic`: every meaningful word of the package's name (or of its topic) is in the topic
/// asked about, or the other way round. Trusted ones first, then newest first.
pub fn for_topic(conn: &Connection, topic: &str) -> Result<Vec<SavedPackage>> {
    let asked = word_set(topic);
    let mut out = Vec::new();
    for pkg in all_packages(conn)? {
        let labels = [Some(pkg.name.as_str()), pkg.topic.as_deref()];
        let found = labels
            .into_iter()
            .flatten()
            .filter(|l| !l.is_empty())
            .any(|label| {
                let words = word_set(label);
                !words.is_empty()
                    && !asked.is_empty()
                    && (words.is_subset(&asked) || asked.is_subset(&words))
            });
        if found {
            out.push(pkg);
        }
    }
    out.sort_by_key(|p| (!p.trusted(), -p.updated_at));
    Ok(out)
}
