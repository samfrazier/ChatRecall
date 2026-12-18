// SPDX-License-Identifier: AGPL-3.0-only
//! Choosing and moving the data folder (Phase 6 Step E).
//!
//! A move copies the archive and ChatRecall's own folders (readable copies, exports, logs) into the new folder,
//! checks the copy table by table and file by file, and only then switches the settings file over. The old folder is
//! marked as moved, so nothing quietly starts a new, empty archive there; removing the old copy is a separate step
//! the user chooses.
//!
//! Every ChatRecall process that has the archive open holds the folder's **in-use lock** (shared); a move needs it to
//! itself, so it can't run while anything else uses the archive. The settings file is never moved.
//!
//! [`check_target`] says what's wrong with a folder before anything happens: refusals (a network drive, a folder that
//! already holds an archive, …) and warnings the user confirms (a folder that a cloud service syncs, a removable drive).

use std::fs::{self, File, OpenOptions};
use std::io;
use std::path::{Component, Path, PathBuf};

use sha2::{Digest, Sha256};

use crate::json::{self, Json};
use crate::lock::{SaverLock, lock_path};
use crate::paths::{self, DATABASE_FILENAME, normalize};
use crate::settings::{self, Settings};

pub const IN_USE_FILENAME: &str = "in-use.lock";
pub const MOVED_FILENAME: &str = "MOVED.json";
/// ChatRecall's own folders inside the data folder, which move with the archive.
pub const FOLDERS: [&str; 3] = [crate::copies::FOLDER_NAME, "exports", "logs"];
const TEMP_PREFIX: &str = ".chatrecall-move-";

// ---------------------------------------------------------------------------------------------- in-use lock
/// Held by every process that has the archive open (shared), or by a move (alone).
#[derive(Debug)]
pub struct InUse {
    file: File,
}

fn lock_file(folder: &Path) -> io::Result<File> {
    fs::create_dir_all(folder)?;
    let mut options = OpenOptions::new();
    options.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    options.open(folder.join(IN_USE_FILENAME))
}

impl InUse {
    /// For opening the archive. `Ok(None)`: a move of this folder is running right now.
    pub fn shared(folder: &Path) -> io::Result<Option<InUse>> {
        let file = lock_file(folder)?;
        Ok(file.try_lock_shared().is_ok().then_some(InUse { file }))
    }

    /// For a move or removing a moved archive. `Ok(None)`: something has the archive open.
    pub fn exclusive(folder: &Path) -> io::Result<Option<InUse>> {
        let file = lock_file(folder)?;
        Ok(file.try_lock().is_ok().then_some(InUse { file }))
    }
}

impl Drop for InUse {
    fn drop(&mut self) {
        let _ = self.file.unlock();
    }
}

// ---------------------------------------------------------------------------------------------- moved marker
/// Where the archive in `folder` was moved to, if it was. `Some(None)`: moved, but the marker can't be read.
pub fn moved_to(folder: &Path) -> Option<Option<PathBuf>> {
    let text = fs::read_to_string(folder.join(MOVED_FILENAME));
    match text {
        Err(e) if e.kind() == io::ErrorKind::NotFound => None,
        Err(_) => Some(None),
        Ok(text) => Some(
            json::parse(&text)
                .ok()
                .and_then(|j| j.get("moved_to").and_then(Json::as_str).map(PathBuf::from)),
        ),
    }
}

/// The message for opening a moved archive.
pub fn moved_message(folder: &Path, to: Option<&Path>) -> String {
    match to {
        Some(to) => format!(
            "ChatRecall's archive moved from {} to {}. Use the new folder; if a chat app's MCP settings still name \
             the old one, update them (`chatrecall mcp-config` prints the new entry).",
            folder.display(),
            to.display()
        ),
        None => format!(
            "ChatRecall's archive was moved away from {} (see {MOVED_FILENAME} there).",
            folder.display()
        ),
    }
}

fn write_marker(folder: &Path, to: &Path, now: i64) -> io::Result<()> {
    let doc = Json::Object(vec![
        (
            "about".into(),
            Json::Str(
                "ChatRecall's archive was moved from this folder. ChatRecall won't start a new archive here.".into(),
            ),
        ),
        ("moved_to".into(), Json::Str(to.to_string_lossy().into_owned())),
        ("moved_at".into(), Json::Int(now)),
    ]);
    fs::write(
        folder.join(MOVED_FILENAME),
        json::dump_with(&doc, &json::PRETTY) + "\n",
    )
}

// ---------------------------------------------------------------------------------------------- paths
/// The nearest folder of `path` that exists (itself if it does).
fn existing_ancestor(path: &Path) -> PathBuf {
    let mut p = path.to_path_buf();
    while !p.exists() {
        match p.parent() {
            Some(parent) if parent != p => p = parent.to_path_buf(),
            _ => break,
        }
    }
    p
}

/// `path` with symbolic links resolved as far as it exists (so /tmp and /private/tmp compare equal).
fn real(path: &Path) -> PathBuf {
    let base = existing_ancestor(path);
    let rest = path.strip_prefix(&base).unwrap_or(Path::new(""));
    let base = fs::canonicalize(&base).unwrap_or(base);
    normalize(&base.join(rest))
}

fn is_inside(inner: &Path, outer: &Path) -> bool {
    inner != outer && inner.starts_with(outer)
}

fn mb(bytes: u64) -> String {
    format!("{:.1} MB", bytes as f64 / 1_048_576.0)
}

fn tree_size(path: &Path) -> u64 {
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_dir() => fs::read_dir(path)
            .map(|entries| entries.flatten().map(|e| tree_size(&e.path())).sum())
            .unwrap_or(0),
        Ok(m) if m.is_file() => m.len(),
        _ => 0,
    }
}

/// How much a move copies: the archive (with its WAL) and ChatRecall's folders.
pub fn size_to_move(from: &Path) -> u64 {
    let db = from.join(DATABASE_FILENAME);
    let mut total = tree_size(&db) + tree_size(&PathBuf::from(format!("{}-wal", db.display())));
    for f in FOLDERS {
        total += tree_size(&from.join(f));
    }
    total
}

// ---------------------------------------------------------------------------------------------- the disk
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DiskKind {
    Local,
    Network,
    Removable,
}

/// What kind of disk `path` (an existing folder) is on.
pub fn disk_kind(path: &Path) -> DiskKind {
    #[cfg(target_os = "macos")]
    {
        if let Some((name, local)) = statfs_macos(path) {
            let network = ["smbfs", "nfs", "afpfs", "webdav", "cifs", "ftp"];
            if network.contains(&name.as_str()) || !local {
                return DiskKind::Network;
            }
        }
        let real = real(path);
        if real.starts_with("/Volumes") {
            use std::os::unix::fs::MetadataExt;
            let root = fs::metadata("/").map(|m| m.dev()).ok();
            if fs::metadata(&real).map(|m| m.dev()).ok() != root {
                return DiskKind::Removable;
            }
        }
        DiskKind::Local
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        #[cfg(any(target_os = "linux", target_os = "android"))]
        if let Some(kind) = statfs_linux(path) {
            const NETWORK: [i64; 7] = [
                0x6969,                // NFS
                0x517B,                // SMB
                0xFF53_4D42u32 as i64, // CIFS
                0xFE53_4D42u32 as i64, // SMB2
                0x5346_414F,           // AFS
                0x7375_7245,           // Coda
                0x564C,                // NCP
            ];
            if NETWORK.contains(&kind) {
                return DiskKind::Network;
            }
        }
        let real = real(path);
        if ["/media", "/run/media", "/mnt"]
            .iter()
            .any(|p| real.starts_with(p))
        {
            return DiskKind::Removable;
        }
        DiskKind::Local
    }
    #[cfg(windows)]
    {
        windows_disk_kind(path)
    }
}

#[cfg(target_os = "macos")]
fn statfs_macos(path: &Path) -> Option<(String, bool)> {
    use std::ffi::{CStr, CString};
    let c = CString::new(path.as_os_str().as_encoded_bytes()).ok()?;
    let mut s: libc::statfs = unsafe { std::mem::zeroed() };
    if unsafe { libc::statfs(c.as_ptr(), &mut s) } != 0 {
        return None;
    }
    let name = unsafe { CStr::from_ptr(s.f_fstypename.as_ptr()) }
        .to_string_lossy()
        .into_owned();
    Some((name, s.f_flags & (libc::MNT_LOCAL as u32) != 0))
}

#[cfg(any(target_os = "linux", target_os = "android"))]
fn statfs_linux(path: &Path) -> Option<i64> {
    use std::ffi::CString;
    let c = CString::new(path.as_os_str().as_encoded_bytes()).ok()?;
    let mut s: libc::statfs = unsafe { std::mem::zeroed() };
    if unsafe { libc::statfs(c.as_ptr(), &mut s) } != 0 {
        return None;
    }
    #[allow(clippy::unnecessary_cast)]
    Some(s.f_type as i64)
}

#[cfg(windows)]
fn wide(path: &Path) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    path.as_os_str().encode_wide().chain(Some(0)).collect()
}

#[cfg(windows)]
fn windows_disk_kind(path: &Path) -> DiskKind {
    use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;
    let text = path.to_string_lossy();
    if text.starts_with(r"\\") && !text.starts_with(r"\\?\") {
        return DiskKind::Network; // \\server\share
    }
    let root = match path.components().next() {
        Some(Component::Prefix(p)) => {
            PathBuf::from(format!("{}\\", p.as_os_str().to_string_lossy()))
        }
        _ => return DiskKind::Local,
    };
    match unsafe { GetDriveTypeW(wide(&root).as_ptr()) } {
        4 => DiskKind::Network,   // DRIVE_REMOTE
        2 => DiskKind::Removable, // DRIVE_REMOVABLE
        _ => DiskKind::Local,
    }
}

/// Free space for this user on the disk holding `path` (an existing folder).
pub fn free_space(path: &Path) -> Option<u64> {
    #[cfg(unix)]
    {
        use std::ffi::CString;
        let c = CString::new(path.as_os_str().as_encoded_bytes()).ok()?;
        let mut s: libc::statvfs = unsafe { std::mem::zeroed() };
        if unsafe { libc::statvfs(c.as_ptr(), &mut s) } != 0 {
            return None;
        }
        #[allow(clippy::unnecessary_cast)]
        Some(s.f_bavail as u64 * s.f_frsize as u64)
    }
    #[cfg(windows)]
    {
        use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
        let mut free: u64 = 0;
        let ok = unsafe {
            GetDiskFreeSpaceExW(
                wide(path).as_ptr(),
                &mut free,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
            )
        };
        (ok != 0).then_some(free)
    }
}

// ---------------------------------------------------------------------------------------------- cloud folders
/// The cloud service that syncs `path`, if it's inside one's folder. `home` is the user's home (resolved).
pub fn cloud_service(path: &Path, home: &Path) -> Option<&'static str> {
    if cfg!(target_os = "macos") {
        if path.starts_with(home.join("Library").join("Mobile Documents")) {
            return Some("iCloud Drive");
        }
        if let Ok(rest) = path.strip_prefix(home.join("Library").join("CloudStorage"))
            && let Some(Component::Normal(name)) = rest.components().next()
        {
            let name = name.to_string_lossy().to_lowercase();
            return Some(match name {
                n if n.starts_with("dropbox") => "Dropbox",
                n if n.starts_with("onedrive") => "OneDrive",
                n if n.starts_with("googledrive") => "Google Drive",
                n if n.starts_with("box") => "Box",
                n if n.starts_with("icloud") => "iCloud Drive",
                _ => "a cloud storage service",
            });
        }
    }
    if cfg!(windows) {
        for var in ["OneDrive", "OneDriveConsumer", "OneDriveCommercial"] {
            if let Some(base) = std::env::var_os(var).filter(|v| !v.is_empty())
                && path.starts_with(real(Path::new(&base)))
            {
                return Some("OneDrive");
            }
        }
    }
    // Any folder on the way named like a sync service's folder, or Dropbox's own marker inside it.
    let mut p = Some(path);
    while let Some(dir) = p {
        if let Some(name) = dir.file_name().map(|n| n.to_string_lossy().to_lowercase()) {
            let found = match name.as_str() {
                "dropbox" => Some("Dropbox"),
                n if n == "onedrive" || n.starts_with("onedrive - ") => Some("OneDrive"),
                "google drive" | "googledrive" | "my drive" => Some("Google Drive"),
                "icloud drive" | "iclouddrive" => Some("iCloud Drive"),
                "box" | "box sync" if dir.parent() == Some(home) => Some("Box"),
                "nextcloud" | "owncloud" => Some("Nextcloud"),
                _ => None,
            };
            if found.is_some() {
                return found;
            }
        }
        if dir.join(".dropbox").exists() || dir.join(".dropbox.cache").exists() {
            return Some("Dropbox");
        }
        p = dir.parent();
    }
    None
}

/// macOS: Desktop and Documents are synced by iCloud when "Desktop & Documents Folders" is on.
fn maybe_icloud(path: &Path, home: &Path) -> Option<&'static str> {
    if !cfg!(target_os = "macos") {
        return None;
    }
    ["Desktop", "Documents"]
        .into_iter()
        .find(|name| path.starts_with(home.join(name)))
}

// ---------------------------------------------------------------------------------------------- checks
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Level {
    /// The user can go ahead after confirming.
    Warning,
    /// The move won't happen.
    Refusal,
}

/// One thing to know about a target folder.
#[derive(Debug, Clone, PartialEq)]
pub struct Finding {
    pub level: Level,
    /// A short stable name for programs (e.g. "cloud", "network").
    pub code: &'static str,
    pub message: String,
}

fn refuse(code: &'static str, message: String) -> Finding {
    Finding {
        level: Level::Refusal,
        code,
        message,
    }
}

fn warn(code: &'static str, message: String) -> Finding {
    Finding {
        level: Level::Warning,
        code,
        message,
    }
}

/// What's wrong with moving the data folder `from` to `to`, before anything happens.
pub fn check_target(from: &Path, to: &Path) -> Vec<Finding> {
    let shown = to.display();
    if !to.is_absolute() {
        return vec![refuse("relative", format!("{shown} isn't a full path."))];
    }
    let (from_real, to_real) = (real(from), real(to));
    if from_real == to_real {
        return vec![refuse("same", format!("Your data is already in {shown}."))];
    }
    if is_inside(&to_real, &from_real) {
        return vec![refuse(
            "nested",
            format!(
                "{shown} is inside the current data folder ({}).",
                from.display()
            ),
        )];
    }
    if is_inside(&from_real, &to_real) {
        return vec![refuse(
            "nested",
            format!(
                "The current data folder ({}) is inside {shown}.",
                from.display()
            ),
        )];
    }
    let mut out = Vec::new();
    if to.exists() && !to.is_dir() {
        return vec![refuse(
            "not_folder",
            format!("{shown} is a file, not a folder."),
        )];
    }
    if to.is_dir() {
        let db = to.join(DATABASE_FILENAME);
        if db.exists() || PathBuf::from(format!("{}-wal", db.display())).exists() {
            out.push(refuse(
                "has_archive",
                format!(
                    "{shown} already holds a ChatRecall archive. ChatRecall never mixes or overwrites archives: pick \
                     another folder, or move that archive away first."
                ),
            ));
        }
        for f in FOLDERS {
            if to.join(f).exists() {
                out.push(refuse(
                    "has_items",
                    format!(
                        "{shown} already has a \"{f}\" folder. Pick an empty folder or a new one."
                    ),
                ));
            }
        }
    }
    let base = existing_ancestor(to);
    match disk_kind(&base) {
        DiskKind::Network => out.push(refuse(
            "network",
            format!(
                "{shown} is on a network drive. The archive needs a drive in this computer: SQLite can't lock files \
                 safely over a network."
            ),
        )),
        DiskKind::Removable => out.push(warn(
            "removable",
            format!("{shown} is on a removable drive. While it's unplugged, ChatRecall can't find your chats."),
        )),
        DiskKind::Local => {}
    }
    let probe = base.join(format!(".chatrecall-write-test-{}", std::process::id()));
    match File::create(&probe) {
        Ok(_) => {
            let _ = fs::remove_file(&probe);
        }
        Err(_) => out.push(refuse(
            "not_writable",
            format!("ChatRecall can't write in {}.", base.display()),
        )),
    }
    let needed = size_to_move(from);
    if let Some(free) = free_space(&base) {
        let want = needed + needed / 10 + 16 * 1_048_576;
        if free < want {
            out.push(refuse(
                "no_space",
                format!(
                    "{} doesn't have enough free space: the move needs about {}, and {} is free.",
                    base.display(),
                    mb(want),
                    mb(free)
                ),
            ));
        }
    }
    let home = real(&paths::home_dir());
    if let Some(service) = cloud_service(&to_real, &home) {
        out.push(warn(
            "cloud",
            format!(
                "{shown} is in {service}, which syncs files to the internet. Syncing can damage the archive while \
                 ChatRecall uses it, and it would upload your chats."
            ),
        ));
    } else if let Some(name) = maybe_icloud(&to_real, &home) {
        out.push(warn(
            "maybe_cloud",
            format!(
                "{shown} is in your {name} folder, which iCloud syncs when \"Desktop & Documents Folders\" is on. \
                 Syncing can damage the archive while ChatRecall uses it, and it would upload your chats."
            ),
        ));
    }
    out
}

// ---------------------------------------------------------------------------------------------- moving
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Stage {
    CopyingArchive,
    CopyingFiles,
    Checking,
    Switching,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Report {
    pub from: PathBuf,
    pub to: PathBuf,
    pub chats: i64,
    pub files: i64,
    pub bytes: u64,
    /// What the settings file now says (None: the default folder).
    pub data_folder: Option<PathBuf>,
}

#[derive(Debug)]
pub enum Error {
    NoArchive(PathBuf),
    AlreadyMoved(PathBuf, Option<PathBuf>),
    Refused(Vec<Finding>),
    NeedsConfirmation(Vec<Finding>),
    /// Something has the archive open.
    InUse(PathBuf),
    /// The copy didn't match; nothing was changed.
    Mismatch(String),
    Settings(settings::Error),
    Sqlite(rusqlite::Error),
    Io(io::Error),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let list = |items: &[Finding]| {
            items
                .iter()
                .map(|i| i.message.clone())
                .collect::<Vec<_>>()
                .join("\n")
        };
        match self {
            Error::NoArchive(p) => write!(
                f,
                "There's no ChatRecall archive in {} to move.",
                p.display()
            ),
            Error::AlreadyMoved(p, to) => f.write_str(&moved_message(p, to.as_deref())),
            Error::Refused(items) => write!(f, "{}", list(items)),
            Error::NeedsConfirmation(items) => write!(f, "{}", list(items)),
            Error::InUse(p) => write!(
                f,
                "ChatRecall is in use: something has the archive in {} open. Close Jan and LM Studio (or turn \
                 ChatRecall off in them), stop the service, and try again.",
                p.display()
            ),
            Error::Mismatch(what) => write!(
                f,
                "The copy didn't match the original ({what}), so nothing was changed. Your data is still in the old \
                 folder."
            ),
            Error::Settings(e) => e.fmt(f),
            Error::Sqlite(e) => e.fmt(f),
            Error::Io(e) => e.fmt(f),
        }
    }
}

impl std::error::Error for Error {}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Error::Io(e)
    }
}

impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Self {
        Error::Sqlite(e)
    }
}

impl From<settings::Error> for Error {
    fn from(e: settings::Error) -> Self {
        Error::Settings(e)
    }
}

fn copy_tree(from: &Path, to: &Path, files: &mut i64) -> io::Result<()> {
    let meta = fs::symlink_metadata(from)?;
    if meta.is_dir() {
        fs::create_dir_all(to)?;
        for entry in fs::read_dir(from)? {
            let entry = entry?;
            copy_tree(&entry.path(), &to.join(entry.file_name()), files)?;
        }
    } else if meta.is_file() {
        fs::copy(from, to)?;
        if let Ok(modified) = meta.modified() {
            let _ = File::options()
                .write(true)
                .open(to)
                .and_then(|f| f.set_modified(modified));
        }
        *files += 1;
    } // links and other kinds are left where they are
    Ok(())
}

/// Every file under `root`, relative, sorted.
fn file_list(root: &Path) -> io::Result<Vec<PathBuf>> {
    fn walk(root: &Path, dir: &Path, out: &mut Vec<PathBuf>) -> io::Result<()> {
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let path = entry.path();
            let meta = fs::symlink_metadata(&path)?;
            if meta.is_dir() {
                walk(root, &path, out)?;
            } else if meta.is_file() {
                out.push(path.strip_prefix(root).unwrap_or(&path).to_path_buf());
            }
        }
        Ok(())
    }
    let mut out = Vec::new();
    if root.is_dir() {
        walk(root, root, &mut out)?;
    }
    out.sort();
    Ok(out)
}

fn same_files(a: &Path, b: &Path) -> Result<(), Error> {
    let (la, lb) = (file_list(a)?, file_list(b)?);
    if la != lb {
        return Err(Error::Mismatch(format!(
            "the files in {} differ",
            a.file_name().unwrap_or_default().to_string_lossy()
        )));
    }
    for rel in la {
        if fs::read(a.join(&rel))? != fs::read(b.join(&rel))? {
            return Err(Error::Mismatch(format!("{} differs", rel.display())));
        }
    }
    Ok(())
}

/// A fingerprint of every table: its schema, and its rows in any order (a move may renumber hidden row IDs).
fn fingerprint(conn: &rusqlite::Connection) -> Result<Vec<(String, String)>, Error> {
    let mut out = Vec::new();
    let version: i64 = conn.query_row("PRAGMA user_version", [], |r| r.get(0))?;
    out.push(("user_version".to_string(), version.to_string()));
    let mut stmt = conn.prepare(
        "SELECT type, name, COALESCE(sql, '') FROM sqlite_schema WHERE name NOT LIKE 'sqlite_stat%' ORDER BY type, name",
    )?;
    let items: Vec<(String, String, String)> = stmt
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
        .collect::<rusqlite::Result<_>>()?;
    for (kind, name, sql) in items {
        out.push((format!("{kind} {name}"), sql.clone()));
        let virtual_table = sql.to_ascii_uppercase().starts_with("CREATE VIRTUAL");
        if kind != "table" || virtual_table {
            continue; // a virtual table's data is in its shadow tables, which are compared
        }
        let mut rows = conn.prepare(&format!("SELECT * FROM \"{}\"", name.replace('"', "\"\"")))?;
        let width = rows.column_count();
        let mut hashes: Vec<[u8; 32]> = rows
            .query_map([], |r| {
                let mut h = Sha256::new();
                for i in 0..width {
                    use rusqlite::types::ValueRef as V;
                    match r.get_ref(i)? {
                        V::Null => h.update(b"n"),
                        V::Integer(n) => {
                            h.update(b"i");
                            h.update(n.to_le_bytes());
                        }
                        V::Real(f) => {
                            h.update(b"r");
                            h.update(f.to_bits().to_le_bytes());
                        }
                        V::Text(t) => {
                            h.update(b"t");
                            h.update((t.len() as u64).to_le_bytes());
                            h.update(t);
                        }
                        V::Blob(b) => {
                            h.update(b"b");
                            h.update((b.len() as u64).to_le_bytes());
                            h.update(b);
                        }
                    }
                }
                Ok(h.finalize().into())
            })?
            .collect::<rusqlite::Result<_>>()?;
        hashes.sort();
        let mut table = Sha256::new();
        for h in &hashes {
            table.update(h);
        }
        out.push((
            format!("rows {name}"),
            format!(
                "{} {}",
                hashes.len(),
                table
                    .finalize()
                    .iter()
                    .map(|b| format!("{b:02x}"))
                    .collect::<String>()
            ),
        ));
    }
    Ok(out)
}

fn verify(old: &rusqlite::Connection, copy: &Path) -> Result<(), Error> {
    let new =
        rusqlite::Connection::open_with_flags(copy, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let check: String = new.query_row("PRAGMA integrity_check", [], |r| r.get(0))?;
    if check != "ok" {
        return Err(Error::Mismatch(format!(
            "the copy's integrity check said: {check}"
        )));
    }
    let (a, b) = (fingerprint(old)?, fingerprint(&new)?);
    if a.len() != b.len() {
        return Err(Error::Mismatch("the tables differ".into()));
    }
    for (x, y) in a.iter().zip(&b) {
        if x != y {
            return Err(Error::Mismatch(format!("{} differs", x.0)));
        }
    }
    Ok(())
}

fn now_ms() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

#[cfg(unix)]
fn private(path: &Path, mode: u32) {
    use std::os::unix::fs::PermissionsExt;
    let _ = fs::set_permissions(path, fs::Permissions::from_mode(mode));
}

#[cfg(not(unix))]
fn private(_path: &Path, _mode: u32) {}

/// The default data folder on this computer (ignoring CHATRECALL_HOME).
pub fn default_folder() -> PathBuf {
    let without = |k: &str| {
        if k == "CHATRECALL_HOME" {
            None
        } else {
            paths::process_env(k)
        }
    };
    paths::default_home(paths::current_platform(), &without, &paths::home_dir())
}

/// Move the data folder `from` to `to` and point the settings file at `settings_path` to it.
///
/// Warnings stop the move unless `accept_warnings`; refusals always do. Nothing changes unless the copy matched.
pub fn move_archive(
    from: &Path,
    to: &Path,
    settings_path: &Path,
    accept_warnings: bool,
    progress: &mut dyn FnMut(Stage),
) -> Result<Report, Error> {
    let db = from.join(DATABASE_FILENAME);
    if let Some(dest) = moved_to(from) {
        return Err(Error::AlreadyMoved(from.to_path_buf(), dest));
    }
    if !db.is_file() {
        return Err(Error::NoArchive(from.to_path_buf()));
    }
    let mut cfg: Settings = settings::load(settings_path)?;
    if cfg.newer() {
        return Err(settings::Error::Newer {
            path: cfg.path.clone(),
            version: cfg.version,
        }
        .into());
    }
    let findings = check_target(from, to);
    if findings.iter().any(|f| f.level == Level::Refusal) {
        return Err(Error::Refused(
            findings
                .into_iter()
                .filter(|f| f.level == Level::Refusal)
                .collect(),
        ));
    }
    if !findings.is_empty() && !accept_warnings {
        return Err(Error::NeedsConfirmation(findings));
    }

    // Nothing else may use the archive while it moves: new versions hold the in-use lock, older savers the saver lock.
    let Some(_alone) = InUse::exclusive(from)? else {
        return Err(Error::InUse(from.to_path_buf()));
    };
    let mut saver = SaverLock::new(lock_path(&db));
    if !saver.try_acquire()? {
        return Err(Error::InUse(from.to_path_buf()));
    }

    let created = !to.exists();
    fs::create_dir_all(to)?;
    for entry in fs::read_dir(to)?.flatten() {
        if entry.file_name().to_string_lossy().starts_with(TEMP_PREFIX) {
            let _ = fs::remove_dir_all(entry.path()); // left by an interrupted move
        }
    }
    let temp = to.join(format!("{TEMP_PREFIX}{}", std::process::id()));
    let result = (|| -> Result<(i64, i64), Error> {
        fs::create_dir_all(&temp)?;
        progress(Stage::CopyingArchive);
        let old = rusqlite::Connection::open(&db)?;
        old.busy_timeout(std::time::Duration::from_secs(5))?;
        let target = temp.join(DATABASE_FILENAME);
        old.execute(
            &format!(
                "VACUUM INTO '{}'",
                target.to_string_lossy().replace('\'', "''")
            ),
            [],
        )?;
        progress(Stage::CopyingFiles);
        let mut files = 0;
        for f in FOLDERS {
            if from.join(f).exists() {
                copy_tree(&from.join(f), &temp.join(f), &mut files)?;
            }
        }
        progress(Stage::Checking);
        verify(&old, &target)?;
        for f in FOLDERS {
            same_files(&from.join(f), &temp.join(f))?;
        }
        let chats: i64 = old.query_row("SELECT COUNT(*) FROM conversations", [], |r| r.get(0))?;
        Ok((chats, files))
    })();
    let (chats, files) = match result {
        Ok(ok) => ok,
        Err(e) => {
            let _ = fs::remove_dir_all(&temp);
            if created {
                let _ = fs::remove_dir(to);
            }
            return Err(e);
        }
    };

    // Switch: put the checked copy in place, then point the settings file at it.
    progress(Stage::Switching);
    let mut placed: Vec<&str> = Vec::new();
    let items: Vec<&str> = std::iter::once(DATABASE_FILENAME)
        .chain(FOLDERS.iter().copied().filter(|f| temp.join(f).exists()))
        .collect();
    let undo = |placed: &[&str]| {
        for item in placed {
            let p = to.join(item);
            let _ = if p.is_dir() {
                fs::remove_dir_all(&p)
            } else {
                fs::remove_file(&p)
            };
        }
        let _ = fs::remove_dir_all(&temp);
        if created {
            let _ = fs::remove_dir(to);
        }
    };
    for item in &items {
        if let Err(e) = fs::rename(temp.join(item), to.join(item)) {
            undo(&placed);
            return Err(e.into());
        }
        placed.push(item);
    }
    let _ = fs::remove_dir_all(&temp);
    let real_to = real(to);
    cfg.data_folder = (real_to != real(&default_folder())).then(|| normalize(to));
    if let Err(e) = settings::save(&mut cfg) {
        undo(&placed);
        return Err(e.into());
    }
    let _ = fs::remove_file(to.join(MOVED_FILENAME)); // moving back into a folder it once left
    if created {
        private(to, 0o700);
    }
    private(&to.join(DATABASE_FILENAME), 0o600);
    for f in FOLDERS {
        if to.join(f).is_dir() {
            private(&to.join(f), 0o700);
        }
    }
    write_marker(from, &normalize(to), now_ms())?;
    Ok(Report {
        from: normalize(from),
        to: normalize(to),
        chats,
        files,
        bytes: size_to_move(to),
        data_folder: cfg.data_folder.clone(),
    })
}

/// What removing a moved archive's old copy deleted.
#[derive(Debug, Clone, PartialEq)]
pub struct Removed {
    pub files: i64,
    pub bytes: u64,
}

/// Delete the old copy left in `from` after a move: the archive and ChatRecall's folders. The `MOVED.json` marker
/// stays, so nothing starts a new archive there; so do the settings file and anything ChatRecall didn't make.
pub fn remove_moved(from: &Path) -> Result<Removed, Error> {
    if moved_to(from).is_none() {
        return Err(Error::Mismatch(format!(
            "{} hasn't been moved, so it isn't removed",
            from.display()
        )));
    }
    let Some(alone) = InUse::exclusive(from)? else {
        return Err(Error::InUse(from.to_path_buf()));
    };
    let mut removed = Removed { files: 0, bytes: 0 };
    let db = from.join(DATABASE_FILENAME);
    for p in [
        db.clone(),
        PathBuf::from(format!("{}-wal", db.display())),
        PathBuf::from(format!("{}-shm", db.display())),
    ] {
        if let Ok(m) = fs::metadata(&p) {
            fs::remove_file(&p)?;
            removed.files += 1;
            removed.bytes += m.len();
        }
    }
    for f in FOLDERS {
        let p = from.join(f);
        if p.exists() {
            removed.bytes += tree_size(&p);
            removed.files += file_list(&p)?.len() as i64;
            fs::remove_dir_all(&p)?;
        }
    }
    drop(alone);
    let _ = fs::remove_file(from.join(crate::lock::LOCK_FILENAME));
    let _ = fs::remove_file(from.join(IN_USE_FILENAME));
    Ok(removed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::database;

    fn archive(folder: &Path) {
        let conn = database::open(folder.join(DATABASE_FILENAME).to_str().unwrap()).unwrap();
        conn.execute_batch(
            "INSERT INTO conversations (source, source_id, title, first_seen_at, last_synced_at) \
             VALUES ('jan', 'a', 'Canoe trip', 1, 1);",
        )
        .unwrap();
        fs::create_dir_all(folder.join("exports")).unwrap();
        fs::write(folder.join("exports").join("one.md"), "# Canoe trip\n").unwrap();
        fs::create_dir_all(folder.join("chats.noindex").join("Jan")).unwrap();
        fs::write(folder.join("chats.noindex").join("Jan").join("a.md"), "x").unwrap();
    }

    #[test]
    fn a_move_copies_checks_switches_and_marks_the_old_folder() {
        let dir = tempfile::tempdir().unwrap();
        let (from, to, cfg) = (
            dir.path().join("old"),
            dir.path().join("new"),
            dir.path().join("s.json"),
        );
        archive(&from);
        let mut stages = Vec::new();
        let report = move_archive(&from, &to, &cfg, false, &mut |s| stages.push(s)).unwrap();
        assert_eq!((report.chats, report.files), (1, 2));
        assert_eq!(stages.len(), 4);
        assert!(to.join(DATABASE_FILENAME).is_file());
        assert_eq!(
            fs::read_to_string(to.join("exports").join("one.md")).unwrap(),
            "# Canoe trip\n"
        );
        assert_eq!(moved_to(&from), Some(Some(normalize(&to))));
        assert_eq!(
            settings::load(&cfg).unwrap().data_folder,
            Some(normalize(&to))
        );
        assert!(
            from.join(DATABASE_FILENAME).exists(),
            "the old copy stays until removed"
        );
        let removed = remove_moved(&from).unwrap();
        assert_eq!(removed.files, 3);
        assert!(!from.join(DATABASE_FILENAME).exists() && from.join(MOVED_FILENAME).exists());
    }

    #[test]
    fn nothing_moves_while_the_archive_is_open() {
        let dir = tempfile::tempdir().unwrap();
        let (from, to) = (dir.path().join("old"), dir.path().join("new"));
        archive(&from);
        let held = InUse::shared(&from).unwrap().unwrap();
        let err =
            move_archive(&from, &to, &dir.path().join("s.json"), true, &mut |_| {}).unwrap_err();
        assert!(matches!(err, Error::InUse(_)));
        assert!(!to.exists());
        drop(held);
        let _alone = InUse::exclusive(&from).unwrap().unwrap();
        assert!(
            InUse::shared(&from).unwrap().is_none(),
            "a move in progress keeps openers out"
        );
    }

    #[test]
    fn refusals_and_warnings() {
        let dir = tempfile::tempdir().unwrap();
        let from = dir.path().join("old");
        archive(&from);
        let codes = |to: &Path| {
            check_target(&from, to)
                .into_iter()
                .map(|f| f.code)
                .collect::<Vec<_>>()
        };
        assert_eq!(codes(&from), ["same"]);
        assert_eq!(codes(&from.join("inner")), ["nested"]);
        assert_eq!(codes(Path::new("relative")), ["relative"]);
        let taken = dir.path().join("taken");
        archive(&taken);
        assert!(codes(&taken).contains(&"has_archive"));
        assert!(codes(&dir.path().join("fresh")).is_empty());
        let home = Path::new("/home/u");
        assert_eq!(
            cloud_service(Path::new("/home/u/Dropbox/notes"), home),
            Some("Dropbox")
        );
        assert_eq!(
            cloud_service(Path::new("/home/u/OneDrive - Work/x"), home),
            Some("OneDrive")
        );
        assert_eq!(cloud_service(Path::new("/home/u/data"), home), None);
        let marked = dir.path().join("synced");
        fs::create_dir_all(marked.join("sub")).unwrap();
        fs::write(marked.join(".dropbox"), "").unwrap();
        assert_eq!(cloud_service(&marked.join("sub"), home), Some("Dropbox"));
    }

    #[test]
    fn a_mismatch_changes_nothing() {
        let dir = tempfile::tempdir().unwrap();
        let from = dir.path().join("old");
        archive(&from);
        let old = rusqlite::Connection::open(from.join(DATABASE_FILENAME)).unwrap();
        let other = dir.path().join("other.db");
        old.execute(&format!("VACUUM INTO '{}'", other.display()), [])
            .unwrap();
        let changed = rusqlite::Connection::open(&other).unwrap();
        changed
            .execute("UPDATE conversations SET title = 'Kayak trip'", [])
            .unwrap();
        drop(changed);
        assert!(matches!(verify(&old, &other), Err(Error::Mismatch(_))));
    }
}
