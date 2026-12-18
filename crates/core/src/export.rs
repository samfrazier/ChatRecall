// SPDX-License-Identifier: AGPL-3.0-only
//! Exporting archived chats as JSON, JSONL or Markdown.
//!
//! * **JSON**: one document with every chat and its messages, complete enough to re-import later.
//! * **JSONL**: one message per line, with its chat's ID and title on each line (handy for scripts).
//! * **Markdown**: readable, one section per message.
//!
//! A chat is first turned into a *record* (a JSON object with a fixed set of keys), and the formats are written
//! from records. Times are written in UTC (ISO 8601) so exports read the same on any machine.

use std::sync::LazyLock;

use chrono::{TimeZone, Utc};
use regex::Regex;
use rusqlite::Connection;

use crate::archive;
use crate::json::{self, Json};
use crate::models::{StoredConversation, StoredMessage};
use crate::text;

pub const FORMATS: [&str; 3] = ["md", "json", "jsonl"];
pub const EXPORT_VERSION: i64 = 1;
pub const ROLE_NAMES: [(&str, &str); 4] = [
    ("user", "You"),
    ("assistant", "Assistant"),
    ("system", "System"),
    ("tool", "Tool"),
];

pub fn extension(fmt: &str) -> Option<&'static str> {
    match fmt {
        "md" => Some(".md"),
        "json" => Some(".json"),
        "jsonl" => Some(".jsonl"),
        _ => None,
    }
}

pub fn role_name(role: &str) -> &str {
    ROLE_NAMES
        .iter()
        .find(|(r, _)| *r == role)
        .map(|(_, n)| *n)
        .unwrap_or(role)
}

/// `2026-01-01T00:00:00.123Z`.
pub fn iso(ms: Option<i64>) -> Option<String> {
    let ms = ms?;
    Utc.timestamp_millis_opt(ms)
        .single()
        .map(|t| t.format("%Y-%m-%dT%H:%M:%S%.3fZ").to_string())
}

fn iso_json(ms: Option<i64>) -> Json {
    iso(ms).map(Json::Str).unwrap_or(Json::Null)
}

fn opt(s: &Option<String>) -> Json {
    s.clone().map(Json::Str).unwrap_or(Json::Null)
}

fn obj(items: Vec<(&str, Json)>) -> Json {
    Json::Object(items.into_iter().map(|(k, v)| (k.to_string(), v)).collect())
}

/// Display order. With revisions, earlier versions sit just before the version that replaced them.
pub fn ordered_messages(
    conn: &Connection,
    conv_id: i64,
    include_revisions: bool,
) -> archive::Result<Vec<StoredMessage>> {
    let mut msgs = archive::messages(conn, conv_id, include_revisions)?;
    if include_revisions {
        msgs.sort_by(|a, b| {
            (a.position, a.key.as_str(), a.revision).cmp(&(b.position, b.key.as_str(), b.revision))
        });
    }
    Ok(msgs)
}

/// One chat as an export record.
pub fn conversation_record(
    conn: &Connection,
    conv: &StoredConversation,
    include_revisions: bool,
) -> archive::Result<Json> {
    let messages = ordered_messages(conn, conv.id, include_revisions)?
        .into_iter()
        .map(|m| {
            obj(vec![
                ("key", Json::Str(m.key)),
                ("revision", Json::Int(m.revision)),
                ("position", Json::Int(m.position)),
                ("role", Json::Str(m.role)),
                ("content", Json::Str(m.content)),
                ("thinking", opt(&m.thinking)),
                ("model", opt(&m.model)),
                ("created_at", iso_json(m.created_at)),
                ("first_seen_at", iso_json(Some(m.first_seen_at))),
                ("superseded_at", iso_json(m.superseded_at)),
                ("metadata", m.metadata),
            ])
        })
        .collect();
    Ok(obj(vec![
        ("id", Json::Int(conv.id)),
        ("source", Json::Str(conv.source.clone())),
        ("source_id", Json::Str(conv.source_id.clone())),
        ("title", opt(&conv.title)),
        ("model", opt(&conv.model)),
        ("system_prompt", opt(&conv.system_prompt)),
        ("created_at", iso_json(conv.created_at)),
        ("updated_at", iso_json(conv.updated_at)),
        ("first_seen_at", iso_json(Some(conv.first_seen_at))),
        ("source_deleted_at", iso_json(conv.source_deleted_at)),
        ("metadata", conv.metadata.clone()),
        ("messages", Json::Array(messages)),
    ]))
}

fn field<'a>(rec: &'a Json, key: &str) -> &'a Json {
    static NULL: Json = Json::Null;
    rec.get(key).unwrap_or(&NULL)
}

#[derive(Debug)]
pub enum Error {
    UnknownFormat(String),
    /// A record without a key the format needs (Python raised KeyError).
    MissingKey(String),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Error::UnknownFormat(fmt) => write!(f, "unknown export format '{fmt}'"),
            Error::MissingKey(k) => write!(f, "export record has no '{k}'"),
        }
    }
}

impl std::error::Error for Error {}

fn need<'a>(rec: &'a Json, key: &str) -> Result<&'a Json, Error> {
    rec.get(key).ok_or_else(|| Error::MissingKey(key.into()))
}

pub fn to_json(records: &[Json], exported_at: i64) -> String {
    let doc = obj(vec![
        ("chatrecall_export", Json::Int(EXPORT_VERSION)),
        ("exported_at", iso_json(Some(exported_at))),
        ("conversations", Json::Array(records.to_vec())),
    ]);
    json::dump_with(&doc, &json::PRETTY) + "\n"
}

pub fn to_jsonl(records: &[Json]) -> Result<String, Error> {
    let mut out = String::new();
    for rec in records {
        let messages = match need(rec, "messages")? {
            Json::Array(m) => m.clone(),
            _ => Vec::new(),
        };
        for msg in messages {
            let mut line: Vec<(String, Json)> = vec![
                ("conversation_id".into(), need(rec, "id")?.clone()),
                ("source".into(), need(rec, "source")?.clone()),
                ("source_id".into(), need(rec, "source_id")?.clone()),
                ("title".into(), need(rec, "title")?.clone()),
            ];
            // Like `{**a, **msg}` in Python: a message key that repeats one of these replaces it in place.
            if let Json::Object(items) = msg {
                for (k, v) in items {
                    match line.iter_mut().find(|(lk, _)| *lk == k) {
                        Some(slot) => slot.1 = v,
                        None => line.push((k, v)),
                    }
                }
            }
            out.push_str(&json::dump_with(&Json::Object(line), &json::UNICODE));
            out.push('\n');
        }
    }
    Ok(out)
}

/// `str.splitlines()`: lines end at \n, \r\n, \r, \v, \f, \x1c-\x1e, \x85, U+2028 and U+2029.
pub fn splitlines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut iter = s.char_indices().peekable();
    while let Some((i, c)) = iter.next() {
        let is_break = matches!(
            c,
            '\n' | '\r'
                | '\u{b}'
                | '\u{c}'
                | '\u{1c}'
                | '\u{1d}'
                | '\u{1e}'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if is_break {
            out.push(&s[start..i]);
            let mut next = i + c.len_utf8();
            if c == '\r'
                && let Some(&(j, '\n')) = iter.peek()
            {
                iter.next();
                next = j + 1;
            }
            start = next;
        }
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

fn quote(text: &str) -> String {
    splitlines(text)
        .into_iter()
        .map(|l| {
            if l.is_empty() {
                ">".to_string()
            } else {
                format!("> {l}")
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn markdown_one(rec: &Json) -> Result<String, Error> {
    let title = need(rec, "title")?;
    let source = need(rec, "source")?.py_str();
    let app = text::app_name(&source);
    let mut out = vec![
        format!(
            "# {}",
            if title.truthy() {
                title.py_str()
            } else {
                "(untitled)".into()
            }
        ),
        String::new(),
        format!(
            "- App: {app} (chat ID `{}`)",
            need(rec, "source_id")?.py_str()
        ),
        format!("- ChatRecall ID: {}", need(rec, "id")?.py_str()),
    ];
    if need(rec, "model")?.truthy() {
        out.push(format!("- Model: {}", field(rec, "model").py_str()));
    }
    if need(rec, "created_at")?.truthy() {
        out.push(format!("- Created: {}", field(rec, "created_at").py_str()));
    }
    if need(rec, "source_deleted_at")?.truthy() {
        out.push(format!(
            "- Deleted in {app}: {} (kept in the archive)",
            field(rec, "source_deleted_at").py_str()
        ));
    }
    out.push(String::new());
    let system = need(rec, "system_prompt")?;
    if system.truthy() {
        out.extend([
            "**System prompt:**".into(),
            String::new(),
            quote(&system.py_str()),
            String::new(),
        ]);
    }
    if let Json::Array(messages) = need(rec, "messages")? {
        for msg in messages {
            let role = need(msg, "role")?.py_str();
            let mut heading = format!("## {}", role_name(&role));
            if need(msg, "created_at")?.truthy() {
                heading.push_str(&format!(" · {}", field(msg, "created_at").py_str()));
            }
            if need(msg, "superseded_at")?.truthy() {
                heading.push_str(&format!(
                    " · earlier version (replaced {})",
                    field(msg, "superseded_at").py_str()
                ));
            }
            out.extend([heading, String::new()]);
            let thinking = need(msg, "thinking")?;
            if thinking.truthy() {
                out.extend([
                    "<details><summary>Thinking</summary>".into(),
                    String::new(),
                    thinking.py_str(),
                    String::new(),
                    "</details>".into(),
                    String::new(),
                ]);
            }
            out.extend([need(msg, "content")?.py_str(), String::new()]);
        }
    }
    Ok(out.join("\n"))
}

pub fn to_markdown(records: &[Json]) -> Result<String, Error> {
    Ok(records
        .iter()
        .map(markdown_one)
        .collect::<Result<Vec<_>, _>>()?
        .join("\n---\n\n"))
}

/// Not a letter, digit or `_` (Python's `[^\w]`).
static NOT_WORD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"[^\p{L}\p{N}_]+").expect("valid regex"));

/// `<id>-<title-slug><extension>`.
pub fn filename(rec: &Json, fmt: &str) -> Result<String, Error> {
    let title = need(rec, "title")?;
    let title = if title.truthy() {
        title.py_str()
    } else {
        "untitled".into()
    };
    let lowered = title.to_lowercase();
    let replaced = NOT_WORD.replace_all(&lowered, "-");
    let slug = text::prefix(replaced.trim_matches('-'), 50);
    let ext = extension(fmt).ok_or_else(|| Error::UnknownFormat(fmt.into()))?;
    Ok(format!(
        "{}-{}{ext}",
        need(rec, "id")?.py_str(),
        if slug.is_empty() { "untitled" } else { slug }
    ))
}

pub fn render(records: &[Json], fmt: &str, exported_at: i64) -> Result<String, Error> {
    match fmt {
        "json" => Ok(to_json(records, exported_at)),
        "jsonl" => to_jsonl(records),
        "md" => to_markdown(records),
        other => Err(Error::UnknownFormat(other.into())),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_and_times() {
        assert_eq!(
            splitlines("a\r\nb\rc\n\nd\u{2028}e\n"),
            ["a", "b", "c", "", "d", "e"]
        );
        assert_eq!(splitlines(""), Vec::<&str>::new());
        assert_eq!(
            iso(Some(1767225600123)).unwrap(),
            "2026-01-01T00:00:00.123Z"
        );
        assert_eq!(iso(None), None);
    }
}
