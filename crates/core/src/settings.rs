// SPDX-License-Identifier: AGPL-3.0-only
//! ChatRecall's settings file: one small JSON file in a fixed per-OS place.
//!
//! It records choices every command, MCP server and the service share, so app configs never need `--db`:
//!
//! ```json
//! {"version": 1, "data_folder": null, "jan_folder": null, "lmstudio_folder": null,
//!  "interval": 5, "mirror_deletions": false}
//! ```
//!
//! Missing keys mean "use the default". Each value is decided in this order: the command-line option, then
//! (for the data folder only) `CHATRECALL_HOME`, then this file, then the default.
//!
//! The file lives outside the data folder's control: on macOS and Windows it sits in the default data folder,
//! on Linux in the XDG config folder. A move of the archive never moves this file.
//!
//! Safety rules:
//! - A file that can't be read or holds a wrong value stops ChatRecall with a clear message; it is never
//!   overwritten or "repaired".
//! - Keys this version doesn't know are kept when the file is rewritten (a newer ChatRecall may use them).
//! - A file written by a newer ChatRecall (higher `version`) is read but never rewritten.
//! - Writes go to a temporary file that then replaces the original, so a crash can't leave half a file.

use std::fmt;
use std::io::{self, Write as _};
use std::path::{Path, PathBuf};

use crate::json::{self, Json, Style};
use crate::paths::{self, DATABASE_FILENAME, Env, normalize};
use crate::text;

pub const SETTINGS_FILENAME: &str = "settings.json";
pub const SETTINGS_VERSION: i64 = 1;
pub const DEFAULT_INTERVAL: f64 = 5.0;
pub const MIN_INTERVAL: f64 = 1.0;

pub const FOLDER_KEYS: [&str; 3] = ["data_folder", "jan_folder", "lmstudio_folder"];
pub const KNOWN_KEYS: [&str; 5] = [
    "data_folder",
    "jan_folder",
    "lmstudio_folder",
    "interval",
    "mirror_deletions",
];

/// `json.dumps(value, indent=2)`: how the file is written.
const FILE_STYLE: Style = Style {
    sort_keys: false,
    ensure_ascii: true,
    indent: Some(2),
    item_sep: ",",
    key_sep: ": ",
};

#[derive(Debug)]
pub enum Error {
    /// The file can't be used as it is: `what` says why.
    Problem {
        path: PathBuf,
        what: String,
    },
    /// Written by a newer ChatRecall: this version won't rewrite it.
    Newer {
        path: PathBuf,
        version: i64,
    },
    Io(io::Error),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Problem { path, what } => write!(
                f,
                "The settings file {} {what}. Fix it, or delete it to go back to the defaults \
                 (ChatRecall never changes a settings file it can't read).",
                path.display()
            ),
            Error::Newer { path, version } => write!(
                f,
                "The settings file {} was written by a newer version of ChatRecall (format {version}); \
                 this version won't change it. Update ChatRecall.",
                path.display()
            ),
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

pub type Result<T> = std::result::Result<T, Error>;

fn problem(path: &Path, what: impl Into<String>) -> Error {
    Error::Problem {
        path: path.to_path_buf(),
        what: what.into(),
    }
}

/// Where the settings file lives on `platform` (as Python's `sys.platform` names it).
pub fn settings_path(platform: &str, env: Env, home: &Path) -> PathBuf {
    let set = |key: &str| env(key).filter(|v| !v.is_empty());
    let folder = if platform == "darwin" {
        home.join("Library")
            .join("Application Support")
            .join(paths::APP_DIR_NAME)
    } else if platform.starts_with("win") {
        let base = set("LOCALAPPDATA").or_else(|| set("APPDATA"));
        base.map(PathBuf::from)
            .unwrap_or_else(|| home.join("AppData").join("Local"))
            .join(paths::APP_DIR_NAME)
    } else {
        let base = set("XDG_CONFIG_HOME");
        base.map(PathBuf::from)
            .unwrap_or_else(|| home.join(".config"))
            .join(paths::APP_DIR_NAME.to_lowercase())
    };
    normalize(&folder.join(SETTINGS_FILENAME))
}

/// The settings file on this computer.
pub fn default_settings_path() -> PathBuf {
    settings_path(
        paths::current_platform(),
        &paths::process_env,
        &paths::home_dir(),
    )
}

/// What the file says (None: not set). `extra` holds keys this version doesn't know, kept as they are.
#[derive(Debug, Clone, PartialEq)]
pub struct Settings {
    pub path: PathBuf,
    pub data_folder: Option<PathBuf>,
    pub jan_folder: Option<PathBuf>,
    pub lmstudio_folder: Option<PathBuf>,
    pub interval: Option<f64>,
    pub mirror_deletions: Option<bool>,
    pub version: i64,
    /// Keys in the order they were in the file.
    pub extra: Vec<(String, Json)>,
    pub exists: bool,
}

impl Settings {
    pub fn new(path: PathBuf) -> Self {
        Settings {
            path,
            data_folder: None,
            jan_folder: None,
            lmstudio_folder: None,
            interval: None,
            mirror_deletions: None,
            version: SETTINGS_VERSION,
            extra: Vec::new(),
            exists: false,
        }
    }

    pub fn unknown_keys(&self) -> Vec<String> {
        let mut keys: Vec<String> = self.extra.iter().map(|(k, _)| k.clone()).collect();
        keys.sort();
        keys
    }

    /// Written by a newer ChatRecall: readable, but this version won't rewrite it.
    pub fn newer(&self) -> bool {
        self.version > SETTINGS_VERSION
    }

    /// The file's contents: version first, then the known keys that are set, then the unknown ones.
    pub fn as_json(&self) -> Json {
        let mut out: Vec<(String, Json)> = vec![(
            "version".into(),
            Json::Int(self.version.max(SETTINGS_VERSION)),
        )];
        let folder = |p: &Option<PathBuf>| {
            p.as_ref()
                .map(|p| Json::Str(normalize(p).to_string_lossy().into_owned()))
        };
        let known = [
            ("data_folder", folder(&self.data_folder)),
            ("jan_folder", folder(&self.jan_folder)),
            ("lmstudio_folder", folder(&self.lmstudio_folder)),
            ("interval", self.interval.map(interval_json)),
            ("mirror_deletions", self.mirror_deletions.map(Json::Bool)),
        ];
        for (key, value) in known {
            if let Some(value) = value {
                out.push((key.into(), value));
            }
        }
        // dict.update: a key already there keeps its place and takes the new value.
        for (key, value) in &self.extra {
            match out.iter_mut().find(|(k, _)| k == key) {
                Some(slot) => slot.1 = value.clone(),
                None => out.push((key.clone(), value.clone())),
            }
        }
        Json::Object(out)
    }
}

/// A whole number of seconds is written without ".0", as Python's `int(value)` did.
fn interval_json(value: f64) -> Json {
    if value.is_finite() && value.fract() == 0.0 {
        if value.abs() < 9.2e18 {
            return Json::Int(value as i64);
        }
        return Json::BigInt(format!("{value:.0}"));
    }
    Json::Float(value)
}

// ---------------------------------------------------------------------------------------------- interval
#[derive(Debug, Clone, PartialEq)]
pub enum IntervalError {
    /// Not a number at all.
    NotANumber,
    /// A number, but under one second (or not finite).
    TooSmall,
}

impl fmt::Display for IntervalError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            IntervalError::NotANumber => f.write_str("not a number"),
            IntervalError::TooSmall => write!(f, "must be at least {MIN_INTERVAL} second"),
        }
    }
}

/// Seconds between checks for new chats: at least 1.
pub fn check_interval(number: f64) -> std::result::Result<f64, IntervalError> {
    if !number.is_finite() || number < MIN_INTERVAL {
        return Err(IntervalError::TooSmall);
    }
    Ok(number)
}

/// Python's `float(text)`: surrounding whitespace, a sign, `_` between digits, `inf` and `nan` allowed.
pub fn parse_float(text: &str) -> Option<f64> {
    let t = text::strip(text);
    let bytes = t.as_bytes();
    for (i, b) in bytes.iter().enumerate() {
        if *b == b'_' {
            let digit =
                |j: Option<usize>| j.and_then(|j| bytes.get(j)).is_some_and(u8::is_ascii_digit);
            if !digit(i.checked_sub(1)) || !digit(Some(i + 1)) {
                return None;
            }
        }
    }
    let cleaned = t.replace('_', "");
    let lower = cleaned.to_ascii_lowercase();
    let unsigned = lower.trim_start_matches(['+', '-']);
    if lower.len() - unsigned.len() > 1 {
        return None;
    }
    if matches!(unsigned, "inf" | "infinity" | "nan") {
        let value = if unsigned == "nan" {
            f64::NAN
        } else {
            f64::INFINITY
        };
        return Some(if lower.starts_with('-') {
            -value
        } else {
            value
        });
    }
    if !unsigned
        .bytes()
        .all(|b| b.is_ascii_digit() || matches!(b, b'.' | b'e' | b'+' | b'-'))
    {
        return None;
    }
    cleaned.parse().ok()
}

/// An interval typed by a person ("30", "2.5").
pub fn parse_interval(text: &str) -> std::result::Result<f64, IntervalError> {
    check_interval(parse_float(text).ok_or(IntervalError::NotANumber)?)
}

/// An interval as the settings file holds it: a number, or text that is one (Python read both).
fn interval_from_json(value: &Json) -> std::result::Result<f64, IntervalError> {
    match value {
        Json::Int(n) => check_interval(*n as f64),
        Json::Float(f) => check_interval(*f),
        Json::BigInt(digits) => check_interval(digits.parse().unwrap_or(f64::INFINITY)),
        Json::Str(s) => parse_interval(s),
        _ => Err(IntervalError::NotANumber),
    }
}

// ---------------------------------------------------------------------------------------------- reading
/// The name of Python's exception for a failed read, which the message shows.
fn error_name(e: &io::Error) -> &'static str {
    match e.kind() {
        io::ErrorKind::PermissionDenied => "PermissionError",
        io::ErrorKind::IsADirectory => "IsADirectoryError",
        io::ErrorKind::NotADirectory => "NotADirectoryError",
        io::ErrorKind::InvalidData => "UnicodeDecodeError",
        _ => "OSError",
    }
}

fn folder(path: &Path, key: &str, value: Option<Json>) -> Result<Option<PathBuf>> {
    let value = match value {
        None | Some(Json::Null) => return Ok(None),
        Some(Json::Str(s)) if !text::strip(&s).is_empty() => s,
        Some(_) => {
            return Err(problem(
                path,
                format!("has a \"{key}\" that isn't a folder path"),
            ));
        }
    };
    let folder = paths::expanduser(Path::new(&value));
    if !folder.is_absolute() {
        return Err(problem(
            path,
            format!("has a \"{key}\" that isn't a full path ({value})"),
        ));
    }
    Ok(Some(normalize(&folder)))
}

/// Read the settings file. A missing file is not an error: every value is then the default.
pub fn load(path: &Path) -> Result<Settings> {
    let mut settings = Settings::new(normalize(path));
    let path = settings.path.clone();
    let text = match std::fs::read_to_string(&path) {
        Ok(text) => text,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(settings),
        Err(e) => {
            return Err(problem(
                &path,
                format!("can't be read ({})", error_name(&e)),
            ));
        }
    };
    let Ok(data) = json::parse(&text) else {
        return Err(problem(&path, "isn't valid JSON"));
    };
    let Json::Object(mut data) = data else {
        return Err(problem(&path, "should hold a JSON object ({...})"));
    };
    let mut pop = |key: &str| {
        let i = data.iter().position(|(k, _)| k == key)?;
        Some(data.remove(i).1)
    };

    settings.exists = true;
    settings.version = match pop("version") {
        None => SETTINGS_VERSION,
        Some(Json::Int(v)) if v >= 1 => v,
        // A version too big for 64 bits is refused (Python read it as "newer").
        Some(_) => {
            return Err(problem(
                &path,
                "has a \"version\" that isn't a whole number",
            ));
        }
    };
    settings.data_folder = folder(&path, "data_folder", pop("data_folder"))?;
    settings.jan_folder = folder(&path, "jan_folder", pop("jan_folder"))?;
    settings.lmstudio_folder = folder(&path, "lmstudio_folder", pop("lmstudio_folder"))?;
    match pop("interval") {
        None | Some(Json::Null) => {}
        Some(value) => settings.interval = Some(interval_from_json(&value).map_err(|_| {
            problem(
                &path,
                format!(
                    "has an \"interval\" that isn't a number of seconds, at least {MIN_INTERVAL}"
                ),
            )
        })?),
    }
    match pop("mirror_deletions") {
        None | Some(Json::Null) => {}
        Some(Json::Bool(b)) => settings.mirror_deletions = Some(b),
        Some(_) => {
            return Err(problem(
                &path,
                "has a \"mirror_deletions\" that isn't true or false",
            ));
        }
    }
    settings.extra = data;
    Ok(settings)
}

// ---------------------------------------------------------------------------------------------- writing
/// Write the settings atomically. Refuses a file made by a newer ChatRecall.
pub fn save(settings: &mut Settings) -> Result<()> {
    if settings.newer() {
        return Err(Error::Newer {
            path: normalize(&settings.path),
            version: settings.version,
        });
    }
    let path = &settings.path;
    let parent = match path.parent() {
        Some(p) if !p.as_os_str().is_empty() => p.to_path_buf(),
        _ => PathBuf::from("."),
    };
    std::fs::create_dir_all(&parent)?;
    let mut text = json::dump_with(&settings.as_json(), &FILE_STYLE) + "\n";
    if cfg!(windows) {
        text = text.replace('\n', "\r\n"); // Python wrote it in text mode
    }
    let (tmp, mut file) = temp_file(&parent)?;
    let written = (|| {
        file.write_all(text.as_bytes())?;
        file.sync_all()?;
        drop(file);
        std::fs::rename(&tmp, path)
    })();
    if let Err(e) = written {
        let _ = std::fs::remove_file(&tmp);
        return Err(e.into());
    }
    settings.exists = true;
    Ok(())
}

/// A new file next to the settings file, readable only by this user (only paths, but nobody else needs them).
fn temp_file(dir: &Path) -> io::Result<(PathBuf, std::fs::File)> {
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let seed = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    for n in 0..100u128 {
        let name = format!(
            ".settings-{}-{:x}.tmp",
            std::process::id(),
            seed.wrapping_add(n)
        );
        let tmp = dir.join(name);
        match options.open(&tmp) {
            Ok(file) => return Ok((tmp, file)),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e),
        }
    }
    Err(io::Error::new(
        io::ErrorKind::AlreadyExists,
        "no free temporary name",
    ))
}

// ---------------------------------------------------------------------------------------------- resolving
/// Where a value in effect came from (for `chatrecall config show`).
pub const FROM_OPTION: &str = "option";
pub const FROM_FILE: &str = "settings file";
pub const FROM_DEFAULT: &str = "default";

/// What the command line gave. A folder given as empty text means "given, but none".
#[derive(Debug, Clone, Default)]
pub struct Options {
    pub db: Option<PathBuf>,
    pub jan_dir: Option<PathBuf>,
    pub lmstudio_dir: Option<PathBuf>,
    pub interval: Option<f64>,
    pub mirror_deletions: bool,
}

/// The values in effect, each with where it came from.
#[derive(Debug, Clone, PartialEq)]
pub struct Resolved {
    pub db_path: PathBuf,
    /// "--db", "CHATRECALL_HOME", "settings file" or "default".
    pub db_from: &'static str,
    pub jan_folder: Option<PathBuf>,
    pub lmstudio_folder: Option<PathBuf>,
    pub interval: f64,
    pub interval_from: &'static str,
    pub mirror_deletions: bool,
    pub mirror_from: &'static str,
}

fn pick<T>(flag: Option<T>, saved: Option<T>, default: T) -> (T, &'static str) {
    match (flag, saved) {
        (Some(v), _) => (v, FROM_OPTION),
        (None, Some(v)) => (v, FROM_FILE),
        (None, None) => (default, FROM_DEFAULT),
    }
}

fn app_folder(flag: &Option<PathBuf>, saved: &Option<PathBuf>) -> Option<PathBuf> {
    let (chosen, _) = pick(flag.clone(), saved.clone(), PathBuf::new());
    (!chosen.as_os_str().is_empty()).then(|| normalize(&paths::expanduser(&chosen)))
}

/// Apply the order: command-line option, CHATRECALL_HOME (data folder only), settings file, default.
pub fn resolve(
    settings: &Settings,
    options: &Options,
    env: Env,
    platform: &str,
    home: &Path,
) -> Resolved {
    let chatrecall_home = env("CHATRECALL_HOME").filter(|v| !v.is_empty());
    let (db_path, db_from) =
        if let Some(db) = options.db.as_ref().filter(|d| !d.as_os_str().is_empty()) {
            (paths::expanduser(db), "--db")
        } else if let Some(custom) = chatrecall_home {
            (
                paths::expanduser(Path::new(&custom)).join(DATABASE_FILENAME),
                "CHATRECALL_HOME",
            )
        } else if let Some(folder) = &settings.data_folder {
            (folder.join(DATABASE_FILENAME), FROM_FILE)
        } else {
            let without = |key: &str| {
                if key == "CHATRECALL_HOME" {
                    None
                } else {
                    env(key)
                }
            };
            (
                paths::default_home(platform, &without, home).join(DATABASE_FILENAME),
                FROM_DEFAULT,
            )
        };
    let (interval, interval_from) = pick(options.interval, settings.interval, DEFAULT_INTERVAL);
    // --mirror-deletions can only turn mirroring on; leaving it out means "whatever the settings say".
    let flag = options.mirror_deletions.then_some(true);
    let (mirror_deletions, mirror_from) = pick(flag, settings.mirror_deletions, false);
    Resolved {
        db_path: normalize(&db_path),
        db_from,
        jan_folder: app_folder(&options.jan_dir, &settings.jan_folder),
        lmstudio_folder: app_folder(&options.lmstudio_dir, &settings.lmstudio_folder),
        interval,
        interval_from,
        mirror_deletions,
        mirror_from,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn floats_like_python() {
        for (text, want) in [
            ("30", Some(30.0)),
            (" 2.5\n", Some(2.5)),
            ("1_000", Some(1000.0)),
            ("1e1_0", Some(1e10)),
            ("+.5", Some(0.5)),
            ("1_", None),
            ("_1", None),
            ("1__0", None),
            ("1_.5", None),
            ("--1", None),
            ("0x10", None),
            ("fast", None),
            ("", None),
        ] {
            assert_eq!(parse_float(text), want, "{text:?}");
        }
        assert!(parse_float("-Infinity").unwrap().is_infinite());
        assert!(parse_float("nan").unwrap().is_nan());
        assert_eq!(parse_interval("0.5"), Err(IntervalError::TooSmall));
        assert_eq!(parse_interval("inf"), Err(IntervalError::TooSmall));
    }

    #[test]
    fn round_trip_keeps_unknown_keys() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("cfg").join(SETTINGS_FILENAME);
        let mut s = load(&path).unwrap();
        assert!(!s.exists);
        s.interval = Some(20.0);
        s.extra
            .push(("device_mode".into(), Json::Str("remote".into())));
        save(&mut s).unwrap();
        let text = std::fs::read_to_string(&path)
            .unwrap()
            .replace("\r\n", "\n");
        assert_eq!(
            text,
            "{\n  \"version\": 1,\n  \"interval\": 20,\n  \"device_mode\": \"remote\"\n}\n"
        );
        let again = load(&path).unwrap();
        assert_eq!((again.interval, again.exists), (Some(20.0), true));
        assert_eq!(again.unknown_keys(), vec!["device_mode".to_string()]);
    }
}
