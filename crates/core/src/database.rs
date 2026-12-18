// SPDX-License-Identifier: AGPL-3.0-only
//! Opening the archive and keeping its schema up to date.
//!
//! The schema version lives in `PRAGMA user_version`. Each entry in [`MIGRATIONS`] upgrades the archive
//! by one version inside a transaction, so a failed upgrade leaves it unchanged.

use std::fmt;
use std::path::Path;

use rusqlite::Connection;

/// The schema, one script per version (v1 first).
pub const MIGRATIONS: [&str; 7] = [
    include_str!("../schema/v1.sql"),
    include_str!("../schema/v2.sql"),
    include_str!("../schema/v3.sql"),
    include_str!("../schema/v4.sql"),
    include_str!("../schema/v5.sql"),
    include_str!("../schema/v6.sql"),
    include_str!("../schema/v7.sql"),
];
pub const SCHEMA_VERSION: i64 = MIGRATIONS.len() as i64;

/// Wait this long for another process's write to finish before giving up.
pub const BUSY_TIMEOUT_MS: i64 = 5000;

#[derive(Debug)]
pub enum Error {
    /// The archive was made by a newer ChatRecall.
    NewerSchema {
        found: i64,
        supported: i64,
    },
    /// The filesystem refused WAL mode (e.g. some network drives).
    NoWal(String),
    /// This SQLite lacks FTS5 (can't happen with the bundled one; kept as a guard).
    NoFts5,
    /// The archive was moved to another folder (`MOVED.json` is here); `None`: the marker can't be read.
    Moved(std::path::PathBuf, Option<std::path::PathBuf>),
    /// A move of this data folder is running right now.
    Moving(std::path::PathBuf),
    Sqlite(rusqlite::Error),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::NewerSchema { found, supported } => write!(
                f,
                "Database schema v{found} is newer than this ChatRecall (v{supported}). Upgrade ChatRecall to open it."
            ),
            Error::NoWal(mode) => write!(f, "Could not enable WAL mode (got '{mode}')."),
            Error::NoFts5 => write!(
                f,
                "This SQLite lacks FTS5 full-text search, which ChatRecall needs."
            ),
            Error::Moved(folder, to) => {
                f.write_str(&crate::datafolder::moved_message(folder, to.as_deref()))
            }
            Error::Moving(folder) => write!(
                f,
                "ChatRecall's data folder ({}) is being moved right now. Try again when the move is done.",
                folder.display()
            ),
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

pub const MEMORY: &str = ":memory:";

/// A bare connection: no settings, no upgrades. Use [`open`] for the archive; this is for tests and
/// for looking at an archive without changing it.
pub fn connect(path: &str) -> rusqlite::Result<Connection> {
    Connection::open(path)
}

/// The settings every archive connection uses.
pub fn configure(conn: &Connection, in_memory: bool) -> Result<()> {
    conn.pragma_update(None, "foreign_keys", "ON")?;
    conn.pragma_update(None, "busy_timeout", BUSY_TIMEOUT_MS)?;
    // Overwrite deleted content instead of leaving it in free pages.
    conn.pragma_update(None, "secure_delete", "ON")?;
    if !in_memory {
        let mode = enable_wal(conn)?;
        if !mode.eq_ignore_ascii_case("wal") {
            return Err(Error::NoWal(mode));
        }
        conn.pragma_update(None, "synchronous", "NORMAL")?;
    }
    check_fts5(conn)
}

/// Switch the archive to WAL mode, which is stored in the file, so usually it's already on. Switching a new
/// file while other connections open it at the same moment can fail at once with "database is locked"
/// (SQLite doesn't wait for this one), so that case is retried for up to the busy timeout.
fn enable_wal(conn: &Connection) -> Result<String> {
    let mode: String = conn.query_row("PRAGMA journal_mode", [], |r| r.get(0))?;
    if mode.eq_ignore_ascii_case("wal") {
        return Ok(mode);
    }
    let deadline =
        std::time::Instant::now() + std::time::Duration::from_millis(BUSY_TIMEOUT_MS as u64);
    loop {
        match conn.query_row("PRAGMA journal_mode = WAL", [], |r| r.get::<_, String>(0)) {
            Ok(mode) => return Ok(mode),
            Err(e)
                if e.sqlite_error_code() == Some(rusqlite::ErrorCode::DatabaseBusy)
                    && std::time::Instant::now() < deadline =>
            {
                std::thread::sleep(std::time::Duration::from_millis(10));
            }
            Err(e) => return Err(e.into()),
        }
    }
}

fn check_fts5(conn: &Connection) -> Result<()> {
    conn.execute_batch(
        "CREATE VIRTUAL TABLE temp._fts5_probe USING fts5(x); DROP TABLE temp._fts5_probe;",
    )
    .map_err(|_| Error::NoFts5)
}

/// Bring the schema up to date with the built-in migrations. Returns the version before migrating.
pub fn migrate(conn: &Connection) -> Result<i64> {
    migrate_with(conn, &MIGRATIONS)
}

/// [`migrate`] with a given list of scripts (tests use shorter lists to make older archives).
///
/// Each step takes the write lock (`BEGIN IMMEDIATE`) *before* reading the version, so several processes
/// opening a new or old archive at once can't both apply the same upgrade: the others wait (busy timeout),
/// then see the new version and do nothing.
pub fn migrate_with<S: AsRef<str>>(conn: &Connection, migrations: &[S]) -> Result<i64> {
    let supported = migrations.len() as i64;
    let mut before = None;
    loop {
        conn.execute_batch("BEGIN IMMEDIATE")?;
        let mut step = || -> Result<bool> {
            let current: i64 = conn.query_row("PRAGMA user_version", [], |r| r.get(0))?;
            before.get_or_insert(current);
            if current > supported {
                return Err(Error::NewerSchema {
                    found: current,
                    supported,
                });
            }
            if current == supported {
                return Ok(false);
            }
            let script = migrations[current as usize].as_ref();
            conn.execute_batch(&format!("{script}\nPRAGMA user_version = {};", current + 1))?;
            Ok(true)
        };
        match step() {
            Ok(more) => {
                conn.execute_batch("COMMIT")?;
                if !more {
                    return Ok(before.unwrap_or(supported));
                }
            }
            Err(e) => {
                if !conn.is_autocommit() {
                    let _ = conn.execute_batch("ROLLBACK");
                }
                return Err(e);
            }
        }
    }
}

/// Open (creating if needed) the archive, apply its settings and any upgrades.
/// `":memory:"` gives a temporary in-memory archive (for tests).
pub fn open(path: &str) -> Result<Connection> {
    open_with(path, &MIGRATIONS)
}

pub fn open_with<S: AsRef<str>>(path: &str, migrations: &[S]) -> Result<Connection> {
    let in_memory = path == MEMORY;
    if !in_memory
        && let Some(parent) = Path::new(path)
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
    {
        std::fs::create_dir_all(parent).map_err(|e| {
            Error::Sqlite(rusqlite::Error::SqliteFailure(
                rusqlite::ffi::Error::new(rusqlite::ffi::SQLITE_CANTOPEN),
                Some(format!("couldn't create {}: {e}", parent.display())),
            ))
        })?;
    }
    let conn = connect(path)?;
    configure(&conn, in_memory)?;
    migrate_with(&conn, migrations)?;
    Ok(conn)
}

/// Open the archive at `path` for use: refuses a folder the archive was moved away from, and holds the folder's
/// in-use lock (shared) for as long as the returned guard lives, so a move can't happen meanwhile.
pub fn open_archive(path: &str) -> Result<(Connection, Option<crate::datafolder::InUse>)> {
    open_archive_with(path, &MIGRATIONS)
}

pub fn open_archive_with<S: AsRef<str>>(
    path: &str,
    migrations: &[S],
) -> Result<(Connection, Option<crate::datafolder::InUse>)> {
    if path == MEMORY {
        return Ok((open_with(path, migrations)?, None));
    }
    let folder = match Path::new(path).parent() {
        Some(p) if !p.as_os_str().is_empty() => p.to_path_buf(),
        _ => std::path::PathBuf::from("."),
    };
    if let Some(to) = crate::datafolder::moved_to(&folder) {
        return Err(Error::Moved(folder, to));
    }
    let in_use = match crate::datafolder::InUse::shared(&folder) {
        Ok(Some(guard)) => Some(guard),
        Ok(None) => return Err(Error::Moving(folder)),
        Err(_) => None, // a folder ChatRecall can't make a lock file in: opening reports the real problem
    };
    let conn = open_with(path, migrations)?;
    Ok((conn, in_use))
}

/// An open archive for an app: the connection, the data folder's in-use lock and the path, kept together so the
/// lock can't be dropped while the connection is still in use. Opening refuses a folder the archive was moved
/// away from, and a folder being moved right now, as [`open_archive`] does. The connection is closed before the
/// lock is released. `Connection` isn't `Sync`: an app that shares one archive between threads wraps it in a
/// `Mutex`.
pub struct Archive {
    // Field order is drop order: the connection closes first, then the lock goes.
    conn: Connection,
    _in_use: Option<crate::datafolder::InUse>,
    path: std::path::PathBuf,
}

impl Archive {
    /// Open (creating if needed) the archive at `path`, upgrading it to the latest schema.
    /// `":memory:"` gives a temporary in-memory archive (for tests), with no lock.
    pub fn open(path: &str) -> Result<Archive> {
        let (conn, in_use) = open_archive(path)?;
        Ok(Archive {
            conn,
            _in_use: in_use,
            path: path.into(),
        })
    }

    /// The connection, for the core's functions (`archive::`, `search::`, `tools::` and the others).
    pub fn conn(&self) -> &Connection {
        &self.conn
    }

    /// The archive file this was opened from, as given.
    pub fn path(&self) -> &Path {
        &self.path
    }

    /// The archive's schema version (after the upgrades opening applied).
    pub fn schema_version(&self) -> Result<i64> {
        Ok(self
            .conn
            .query_row("PRAGMA user_version", [], |r| r.get(0))?)
    }
}

impl std::ops::Deref for Archive {
    type Target = Connection;

    fn deref(&self) -> &Connection {
        &self.conn
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn version(conn: &Connection) -> i64 {
        conn.query_row("PRAGMA user_version", [], |r| r.get(0))
            .unwrap()
    }

    #[test]
    fn creates_the_latest_schema_with_its_settings() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("nested").join("chatrecall.db");
        let conn = open(path.to_str().unwrap()).unwrap();
        assert_eq!(version(&conn), SCHEMA_VERSION);
        let mode: String = conn
            .query_row("PRAGMA journal_mode", [], |r| r.get(0))
            .unwrap();
        assert_eq!(mode, "wal");
        let secure: i64 = conn
            .query_row("PRAGMA secure_delete", [], |r| r.get(0))
            .unwrap();
        assert_eq!(secure, 1);
        let fk: i64 = conn
            .query_row("PRAGMA foreign_keys", [], |r| r.get(0))
            .unwrap();
        assert_eq!(fk, 1);
    }

    #[test]
    fn archive_handle_keeps_the_lock_and_refuses_a_moved_or_moving_folder() {
        use crate::datafolder::{InUse, MOVED_FILENAME};
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("chatrecall.db");
        let archive = Archive::open(path.to_str().unwrap()).unwrap();
        assert_eq!(archive.path(), path.as_path());
        assert_eq!(archive.schema_version().unwrap(), SCHEMA_VERSION);
        assert_eq!(version(&archive), SCHEMA_VERSION); // derefs to the connection
        // While it's open, a move can't take the folder.
        assert!(InUse::exclusive(dir.path()).unwrap().is_none());
        drop(archive);
        let moving = InUse::exclusive(dir.path())
            .unwrap()
            .expect("free once closed");
        assert!(matches!(
            Archive::open(path.to_str().unwrap()),
            Err(Error::Moving(_))
        ));
        drop(moving);
        std::fs::write(
            dir.path().join(MOVED_FILENAME),
            r#"{"moved_to":"/elsewhere"}"#,
        )
        .unwrap();
        assert!(matches!(
            Archive::open(path.to_str().unwrap()),
            Err(Error::Moved(_, Some(_)))
        ));
        let in_memory = Archive::open(MEMORY).unwrap();
        assert_eq!(in_memory.schema_version().unwrap(), SCHEMA_VERSION);
    }

    #[test]
    fn upgrades_step_by_step_and_refuses_newer() {
        let conn = open_with(MEMORY, &MIGRATIONS[..2]).unwrap();
        assert_eq!(version(&conn), 2);
        assert_eq!(migrate(&conn).unwrap(), 2);
        assert_eq!(version(&conn), SCHEMA_VERSION);
        conn.pragma_update(None, "user_version", SCHEMA_VERSION + 1)
            .unwrap();
        let err = migrate(&conn).unwrap_err();
        assert!(
            err.to_string().contains("is newer than this ChatRecall"),
            "{err}"
        );
    }

    #[test]
    fn a_failed_upgrade_changes_nothing() {
        let conn = open_with(MEMORY, &MIGRATIONS[..1]).unwrap();
        let bad = [MIGRATIONS[0], "CREATE TABLE ok (x); THIS IS NOT SQL;"];
        assert!(migrate_with(&conn, &bad).is_err());
        assert_eq!(version(&conn), 1);
        assert!(conn.is_autocommit());
        let ok: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM sqlite_master WHERE name = 'ok'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(ok, 0);
    }
}

#[cfg(test)]
mod concurrent_tests {
    use super::*;

    /// Several processes (or threads) opening a brand-new archive at once: each must see a finished schema,
    /// and none may try to create tables another one already created.
    #[test]
    fn many_openers_of_a_new_archive_all_succeed() {
        for round in 0..20 {
            let dir = tempfile::tempdir().unwrap();
            let path = dir
                .path()
                .join("chatrecall.db")
                .to_str()
                .unwrap()
                .to_owned();
            let barrier = std::sync::Arc::new(std::sync::Barrier::new(8));
            let handles: Vec<_> = (0..8)
                .map(|_| {
                    let (path, barrier) = (path.clone(), barrier.clone());
                    std::thread::spawn(move || {
                        barrier.wait();
                        open(&path).map(|c| {
                            c.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
                                .unwrap()
                        })
                    })
                })
                .collect();
            for h in handles {
                match h.join().unwrap() {
                    Ok(v) => assert_eq!(v, SCHEMA_VERSION),
                    Err(e) => panic!("round {round}: {e}"),
                }
            }
        }
    }
}
