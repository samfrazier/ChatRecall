// SPDX-License-Identifier: AGPL-3.0-only
//! Where ChatRecall keeps its own data (never inside a git repo or an app's folder), and the small path rules
//! the Python code got from `pathlib`: `~` expansion and the way a path is written out.
//!
//! Override the data folder with the CHATRECALL_HOME environment variable.

use std::path::{Path, PathBuf};

pub const APP_DIR_NAME: &str = "ChatRecall";
pub const DATABASE_FILENAME: &str = "chatrecall.db";

/// Looks up an environment variable. Tests pass a fixed map; [`process_env`] reads the real one.
pub type Env<'a> = &'a dyn Fn(&str) -> Option<String>;

pub fn process_env(key: &str) -> Option<String> {
    std::env::var(key).ok()
}

/// This OS as Python's `sys.platform` names it ("darwin", "win32", "linux", ...).
pub fn current_platform() -> &'static str {
    if cfg!(target_os = "macos") {
        "darwin"
    } else if cfg!(windows) {
        "win32"
    } else if cfg!(target_os = "ios") {
        "ios"
    } else if cfg!(target_os = "android") {
        "android"
    } else {
        "linux"
    }
}

/// The user's home folder (`Path.home()`): HOME on macOS and Linux, USERPROFILE on Windows.
pub fn home_dir() -> PathBuf {
    std::env::home_dir().unwrap_or_default()
}

/// A value that is set and not empty (Python's `env.get(key)` used as a truth value).
fn set(env: Env, key: &str) -> Option<String> {
    env(key).filter(|v| !v.is_empty())
}

/// The per-OS data folder.
pub fn default_home(platform: &str, env: Env, home: &Path) -> PathBuf {
    if let Some(custom) = set(env, "CHATRECALL_HOME") {
        return normalize(&expanduser(Path::new(&custom)));
    }
    let folder = if platform == "darwin" {
        home.join("Library")
            .join("Application Support")
            .join(APP_DIR_NAME)
    } else if platform.starts_with("win") {
        let base = set(env, "LOCALAPPDATA").or_else(|| set(env, "APPDATA"));
        base.map(PathBuf::from)
            .unwrap_or_else(|| home.join("AppData").join("Local"))
            .join(APP_DIR_NAME)
    } else {
        // Linux and other Unix-likes: follow the XDG base directory spec.
        let base = set(env, "XDG_DATA_HOME");
        base.map(PathBuf::from)
            .unwrap_or_else(|| home.join(".local").join("share"))
            .join(APP_DIR_NAME.to_lowercase())
    };
    normalize(&folder)
}

/// `Path.expanduser()` for a leading `~` (the user's own home). `~name` is left as it is.
pub fn expanduser(path: &Path) -> PathBuf {
    let text = path.to_string_lossy();
    let Some(rest) = text.strip_prefix('~') else {
        return path.to_path_buf();
    };
    let at_sep = |c: char| c == '/' || (cfg!(windows) && c == '\\');
    if !(rest.is_empty() || rest.starts_with(at_sep)) {
        return path.to_path_buf();
    }
    let home = home_dir();
    let home = home.to_string_lossy();
    let home = home.trim_end_matches(at_sep);
    let joined = format!("{home}{rest}");
    PathBuf::from(if joined.is_empty() { "/" } else { &joined })
}

/// A path written the way `pathlib` writes it, so saved paths and messages match the Python code: repeated
/// separators and `.` parts dropped, no trailing separator; on Windows, backslashes.
pub fn normalize(path: &Path) -> PathBuf {
    if cfg!(windows) {
        // Forward slashes count as separators everywhere, also in a `//server/share` start.
        let slashed = PathBuf::from(path.to_string_lossy().replace('/', "\\"));
        let out: PathBuf = slashed.components().collect();
        return if out.as_os_str().is_empty() {
            PathBuf::from(".")
        } else {
            out
        };
    }
    let text = path.to_string_lossy();
    let leading = text.len() - text.trim_start_matches('/').len();
    // POSIX keeps exactly two leading slashes (they may mean something); three or more are one.
    let root = match leading {
        0 => "",
        2 => "//",
        _ => "/",
    };
    let parts: Vec<&str> = text
        .split('/')
        .filter(|p| !p.is_empty() && *p != ".")
        .collect();
    let out = format!("{root}{}", parts.join("/"));
    PathBuf::from(if out.is_empty() { "." } else { &out })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_like_pathlib() {
        if cfg!(windows) {
            return;
        }
        for (raw, want) in [
            ("/a//b/./c/", "/a/b/c"),
            ("//a/b", "//a/b"),
            ("///a", "/a"),
            ("a/./b", "a/b"),
            ("./", "."),
            ("", "."),
            ("/", "/"),
            ("a/../b", "a/../b"),
        ] {
            assert_eq!(normalize(Path::new(raw)), PathBuf::from(want), "{raw:?}");
        }
    }

    #[test]
    fn default_home_per_os() {
        let none = |_: &str| None;
        let home = Path::new("/home/u");
        assert_eq!(
            default_home("linux", &none, home),
            PathBuf::from("/home/u/.local/share/chatrecall")
        );
        assert_eq!(
            default_home("darwin", &none, home),
            PathBuf::from("/home/u/Library/Application Support/ChatRecall")
        );
        let custom = |k: &str| (k == "CHATRECALL_HOME").then(|| "/custom/".to_string());
        assert_eq!(
            default_home("win32", &custom, home),
            PathBuf::from("/custom")
        );
    }
}
