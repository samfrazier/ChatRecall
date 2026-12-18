// SPDX-License-Identifier: AGPL-3.0-only
//! Only one ChatRecall process saves at a time.
//!
//! Each chat app starts its own MCP server, and the service may run too; all of them can answer tools, but
//! only the one holding the saver lock reads the apps' chats and writes the archive. The others try again
//! every round and take over when the holder stops.
//!
//! The lock is an OS file lock on `saver.lock` in the data folder (`flock` on macOS and Linux, `LockFileEx`
//! on Windows). The OS releases it when the process ends, even after a crash, so a stale lock file never
//! blocks saving. The file itself stays and holds nothing.
//!
//! The Python code locked one byte far past the end on Windows; this locks the whole file, which covers that
//! byte, so an older ChatRecall and this one still keep each other out.

use std::fs::{File, OpenOptions};
use std::io;
use std::path::{Path, PathBuf};

pub const LOCK_FILENAME: &str = "saver.lock";

pub fn lock_path(db_path: &Path) -> PathBuf {
    db_path
        .parent()
        .unwrap_or(Path::new(""))
        .join(LOCK_FILENAME)
}

/// A non-blocking lock, held until [`SaverLock::release`] or drop. Two `SaverLock`s on one file keep each
/// other out even inside one process.
#[derive(Debug)]
pub struct SaverLock {
    path: PathBuf,
    file: Option<File>,
}

impl SaverLock {
    pub fn new(path: impl Into<PathBuf>) -> Self {
        SaverLock {
            path: path.into(),
            file: None,
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn held(&self) -> bool {
        self.file.is_some()
    }

    /// Take the lock if nobody holds it. Never waits. Errors only if the file can't be made or opened.
    pub fn try_acquire(&mut self) -> io::Result<bool> {
        if self.file.is_some() {
            return Ok(true);
        }
        if let Some(parent) = self.path.parent().filter(|p| !p.as_os_str().is_empty()) {
            std::fs::create_dir_all(parent)?;
        }
        let mut options = OpenOptions::new();
        options.read(true).write(true).create(true).truncate(false);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
        let file = options.open(&self.path)?;
        if file.try_lock().is_err() {
            return Ok(false); // someone else holds it (or the OS refused: the same to us)
        }
        self.file = Some(file);
        Ok(true)
    }

    pub fn release(&mut self) {
        if let Some(file) = self.file.take() {
            let _ = file.unlock();
        }
    }
}

impl Drop for SaverLock {
    fn drop(&mut self) {
        self.release();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_one_holder() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("sub").join(LOCK_FILENAME);
        let (mut a, mut b) = (SaverLock::new(&path), SaverLock::new(&path));
        assert!(a.try_acquire().unwrap() && a.try_acquire().unwrap());
        assert!(!b.try_acquire().unwrap());
        a.release();
        assert!(!a.held());
        assert!(b.try_acquire().unwrap());
        drop(b);
        assert!(a.try_acquire().unwrap());
    }

    #[test]
    fn next_to_the_archive() {
        assert_eq!(
            lock_path(Path::new("/data/chatrecall.db")),
            PathBuf::from("/data/saver.lock")
        );
        assert_eq!(
            lock_path(Path::new("chatrecall.db")),
            PathBuf::from("saver.lock")
        );
    }
}
