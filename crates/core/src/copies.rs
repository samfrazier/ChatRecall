// SPDX-License-Identifier: AGPL-3.0-only
//! Readable copies: a Markdown file for every saved chat, so the history is also plain files.
//!
//! Off until the user runs `chatrecall copies on`; the switch is stored in the archive, so everything that saves
//! chats keeps the copies up to date. Agreed 2026-11-24:
//! * files live in `<data folder>/chats.noindex/<App>/`, named `<date> <title> (<id>).md`; the ChatRecall ID keeps
//!   two chats with the same title apart, and renaming a chat renames its file;
//! * only the current version of each message; incognito chats are included (they're the user's own files);
//! * a chat deleted from the archive loses its copy; one deleted only in its app keeps it (marked as such);
//! * the `.noindex` folder name keeps the copies out of Spotlight search on macOS;
//! * turning copies off keeps the files; `remove` deletes the ones ChatRecall wrote, and nothing else.
//!
//! Every file is written to a temporary name and then renamed, so nobody sees half a file.

use std::collections::{BTreeSet, HashMap};
use std::io;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use regex::Regex;
use rusqlite::{Connection, OptionalExtension, params};

use crate::archive;
use crate::export;
use crate::text;

pub const FOLDER_NAME: &str = "chats.noindex";
pub const SETTING: &str = "readable_copies";
/// Bump to rewrite every copy when the file layout changes.
pub const FORMAT_VERSION: &str = "1";
pub const MAX_TITLE_CHARS: usize = 80;

static UNSAFE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"[<>:"/\\|?*\x00-\x1f\x7f]"#).expect("valid regex"));

#[derive(Debug)]
pub enum Error {
    Io(io::Error),
    Archive(archive::Error),
    Sqlite(rusqlite::Error),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Error::Io(e) => write!(f, "{e}"),
            Error::Archive(e) => write!(f, "{e}"),
            Error::Sqlite(e) => write!(f, "{e}"),
        }
    }
}

impl std::error::Error for Error {}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Error::Io(e)
    }
}
impl From<archive::Error> for Error {
    fn from(e: archive::Error) -> Self {
        Error::Archive(e)
    }
}
impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Self {
        Error::Sqlite(e)
    }
}

pub type Result<T> = std::result::Result<T, Error>;

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Refresh {
    pub written: i64,
    pub removed: i64,
    /// Copies of deleted chats that couldn't be removed.
    pub failed: i64,
    /// Copies that exist after the refresh.
    pub total: i64,
}

pub fn folder_for(db_path: &Path) -> PathBuf {
    db_path.parent().unwrap_or(Path::new("")).join(FOLDER_NAME)
}

pub fn is_on(conn: &Connection) -> Result<bool> {
    let v: Option<String> = conn
        .prepare_cached("SELECT value FROM settings WHERE key = ?")?
        .query_row([SETTING], |r| r.get(0))
        .optional()?;
    Ok(v.as_deref() == Some("on"))
}

fn set(conn: &Connection, on: bool) -> Result<()> {
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        params![SETTING, if on { "on" } else { "off" }],
    )?;
    Ok(())
}

/// A file-name-safe version of a chat title, on every OS.
pub fn safe_name(title: Option<&str>, limit: usize) -> String {
    let replaced = UNSAFE.replace_all(title.unwrap_or(""), " ");
    let mut name = text::split(&replaced)
        .join(" ")
        .trim_matches([' ', '.'])
        .to_string();
    if text::len(&name) > limit {
        name = text::prefix(&name, limit)
            .trim_end_matches([' ', '.'])
            .to_string();
    }
    if name.is_empty() {
        "Untitled".into()
    } else {
        name
    }
}

pub fn file_name(conv_id: i64, title: Option<&str>, when_ms: Option<i64>) -> String {
    let date = match when_ms {
        Some(ms) if ms != 0 => text::local_time(ms, "%Y-%m-%d"),
        _ => "undated".into(),
    };
    format!(
        "{date} {} ({conv_id}).md",
        safe_name(title, MAX_TITLE_CHARS)
    )
}

struct ChatRow {
    id: i64,
    source: String,
    title: Option<String>,
    when_ms: Option<i64>,
    signature: String,
}

/// Every chat with a signature that changes whenever its copy would.
fn rows(conn: &Connection) -> Result<Vec<ChatRow>> {
    let mut stmt = conn.prepare_cached(
        "SELECT c.id, c.source, c.title, COALESCE(c.created_at, c.first_seen_at) AS when_ms, \
         ? || '|' || c.last_synced_at || '|' || COALESCE(c.source_deleted_at, '') || '|' || COALESCE(c.title, '') \
           || '|' || (SELECT COUNT(*) || ':' || COALESCE(MAX(m.id), 0) FROM messages m \
                      WHERE m.conversation_id = c.id AND m.superseded_at IS NULL) AS signature \
         FROM conversations c",
    )?;
    let rows = stmt.query_map([FORMAT_VERSION], |r| {
        Ok(ChatRow {
            id: r.get(0)?,
            source: r.get(1)?,
            title: r.get(2)?,
            when_ms: r.get(3)?,
            signature: r.get(4)?,
        })
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

/// Write through a temporary file, then rename. Python wrote these in text mode, which on Windows ends lines
/// with CRLF; kept so, so copies made before and after the port look the same.
fn write(path: &Path, text: &str) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let name = path
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let tmp = path.with_file_name(format!(".{name}.{}.tmp", std::process::id()));
    let body = if cfg!(windows) {
        text.replace('\n', "\r\n")
    } else {
        text.to_string()
    };
    std::fs::write(&tmp, body)?;
    std::fs::rename(&tmp, path)
}

/// Delete one copy (a missing file is fine), then its app folder if that's now empty.
fn unlink(folder: &Path, rel: &str) -> io::Result<()> {
    let path = folder.join(rel);
    match std::fs::remove_file(&path) {
        Ok(()) => {}
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(e),
    }
    if let Some(parent) = path.parent()
        && parent != folder
    {
        let _ = std::fs::remove_dir(parent);
    }
    Ok(())
}

/// Remove the copies of chats that aren't in the archive anymore, whether copies are on or off. Returns how many
/// were removed and how many couldn't be (they stay listed, so the next save tries again).
pub fn prune(conn: &Connection, folder: &Path) -> Result<(i64, i64)> {
    let gone = "conversation_id NOT IN (SELECT id FROM conversations)";
    let stale: Vec<(i64, String)> = conn
        .prepare(&format!(
            "SELECT conversation_id, path FROM readable_copies WHERE {gone}"
        ))?
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?
        .collect::<rusqlite::Result<_>>()?;
    let (mut removed, mut failed) = (0, 0);
    for (conv_id, rel) in stale {
        if unlink(folder, &rel).is_err() {
            failed += 1;
            continue;
        }
        conn.execute(
            &format!("DELETE FROM readable_copies WHERE conversation_id = ? AND {gone}"),
            [conv_id],
        )?;
        removed += 1;
    }
    if removed > 0 {
        // The rows held the chats' titles (in file names): clear them from the WAL file too.
        conn.query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |_| Ok(()))?;
    }
    Ok((removed, failed))
}

/// Bring the copies up to date with the archive. While copies are off, nothing is written, but copies of chats
/// deleted from the archive still go.
pub fn refresh(conn: &Connection, folder: &Path) -> Result<Refresh> {
    let mut out = Refresh::default();
    (out.removed, out.failed) = prune(conn, folder)?;
    if !is_on(conn)? {
        return Ok(out);
    }
    std::fs::create_dir_all(folder)?;
    let known: HashMap<i64, (String, String)> = conn
        .prepare_cached("SELECT conversation_id, path, signature FROM readable_copies")?
        .query_map([], |r| Ok((r.get(0)?, (r.get(1)?, r.get(2)?))))?
        .collect::<rusqlite::Result<_>>()?;
    let mut present = BTreeSet::new();
    for r in rows(conn)? {
        present.insert(r.id);
        let rel = format!(
            "{}/{}",
            text::app_name(&r.source),
            file_name(r.id, r.title.as_deref(), r.when_ms)
        );
        let old = known.get(&r.id);
        if let Some((old_rel, old_sig)) = old
            && *old_rel == rel
            && *old_sig == r.signature
            && folder.join(&rel).is_file()
        {
            continue;
        }
        let Some(conv) = archive::get_conversation_by_id(conn, r.id)? else {
            continue; // deleted meanwhile
        };
        let record = export::conversation_record(conn, &conv, false)?;
        let text = export::to_markdown(std::slice::from_ref(&record))
            .expect("records made here have every key");
        write(&folder.join(&rel), &text)?;
        if let Some((old_rel, _)) = old
            && *old_rel != rel
        {
            unlink(folder, old_rel)?; // renamed chat: its old file goes
        }
        conn.execute(
            "INSERT INTO readable_copies (conversation_id, path, signature) VALUES (?, ?, ?) \
             ON CONFLICT (conversation_id) DO UPDATE SET path = excluded.path, signature = excluded.signature",
            params![r.id, rel, r.signature],
        )?;
        out.written += 1;
    }
    out.total = present.len() as i64;
    Ok(out)
}

pub fn turn_on(conn: &Connection, folder: &Path) -> Result<Refresh> {
    set(conn, true)?;
    refresh(conn, folder)
}

/// Stop updating the copies. With `remove`, delete the files ChatRecall wrote (only those). Returns how many files
/// were removed.
pub fn turn_off(conn: &Connection, folder: &Path, remove: bool) -> Result<i64> {
    set(conn, false)?;
    let mut removed = 0;
    if remove {
        let paths: Vec<String> = conn
            .prepare("SELECT path FROM readable_copies")?
            .query_map([], |r| r.get(0))?
            .collect::<rusqlite::Result<_>>()?;
        for rel in paths {
            if folder.join(&rel).is_file() {
                removed += 1;
            }
            unlink(folder, &rel)?;
        }
        conn.execute("DELETE FROM readable_copies", [])?;
        let _ = std::fs::remove_dir(folder); // only if nothing else is in it
    }
    Ok(removed)
}

/// Copies ChatRecall wrote that are still there (the user may keep other files in the folder).
pub fn count_ours(conn: &Connection, folder: &Path) -> Result<i64> {
    let paths: Vec<String> = conn
        .prepare("SELECT path FROM readable_copies")?
        .query_map([], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    Ok(paths
        .iter()
        .filter(|rel| folder.join(rel).is_file())
        .count() as i64)
}

/// Entries named `*.md` one folder down (Python's `folder.glob("*/*.md")`).
pub fn count_files(folder: &Path) -> i64 {
    let Ok(apps) = std::fs::read_dir(folder) else {
        return 0;
    };
    let mut n = 0;
    for app in apps.flatten() {
        if !app.path().is_dir() {
            continue;
        }
        if let Ok(entries) = std::fs::read_dir(app.path()) {
            n += entries
                .flatten()
                .filter(|e| e.file_name().to_string_lossy().ends_with(".md"))
                .count() as i64;
        }
    }
    n
}
