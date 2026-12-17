//! Opening the archive and keeping its schema up to date.
//!
//! The schema version lives in `PRAGMA user_version`. Each entry in [`MIGRATIONS`] upgrades the archive
//! by one version inside a transaction, so a failed upgrade leaves it unchanged.

use std::fmt;
use std::path::Path;

use rusqlite::Connection;

/// The schema, one script per version (v1 first).
pub const MIGRATIONS: [&str; 6] = [
    include_str!("../schema/v1.sql"),
    include_str!("../schema/v2.sql"),
    include_str!("../schema/v3.sql"),
    include_str!("../schema/v4.sql"),
    include_str!("../schema/v5.sql"),
    include_str!("../schema/v6.sql"),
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
        let mode: String = conn.query_row("PRAGMA journal_mode = WAL", [], |r| r.get(0))?;
        if !mode.eq_ignore_ascii_case("wal") {
            return Err(Error::NoWal(mode));
        }
        conn.pragma_update(None, "synchronous", "NORMAL")?;
    }
    check_fts5(conn)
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
pub fn migrate_with<S: AsRef<str>>(conn: &Connection, migrations: &[S]) -> Result<i64> {
    let current: i64 = conn.query_row("PRAGMA user_version", [], |r| r.get(0))?;
    let supported = migrations.len() as i64;
    if current > supported {
        return Err(Error::NewerSchema {
            found: current,
            supported,
        });
    }
    for version in current..supported {
        let script = migrations[version as usize].as_ref();
        let batch = format!(
            "BEGIN;\n{script}\nPRAGMA user_version = {};\nCOMMIT;",
            version + 1
        );
        if let Err(e) = conn.execute_batch(&batch) {
            if !conn.is_autocommit() {
                let _ = conn.execute_batch("ROLLBACK");
            }
            return Err(e.into());
        }
    }
    Ok(current)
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
