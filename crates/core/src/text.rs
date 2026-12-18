// SPDX-License-Identifier: AGPL-3.0-only
//! Text handling exactly as the Python code did it: lengths and cuts count characters (code points), and
//! whitespace is what Python's `str.isspace()` calls whitespace.

use chrono::{Local, TimeZone};

pub use crate::models::is_python_space;

/// `str.strip()`.
pub fn strip(s: &str) -> &str {
    s.trim_matches(is_python_space)
}

/// `str.rstrip()`.
pub fn rstrip(s: &str) -> &str {
    s.trim_end_matches(is_python_space)
}

/// `str.split()` with no argument.
pub fn split(s: &str) -> Vec<&str> {
    s.split(is_python_space).filter(|p| !p.is_empty()).collect()
}

/// `len(s)`.
pub fn len(s: &str) -> usize {
    s.chars().count()
}

/// `s[:n]` for n >= 0.
pub fn prefix(s: &str, n: usize) -> &str {
    match s.char_indices().nth(n) {
        Some((i, _)) => &s[..i],
        None => s,
    }
}

/// `datetime.fromtimestamp(ms / 1000).strftime(fmt)` in the computer's local time zone.
pub fn local_time(ms: i64, fmt: &str) -> String {
    let secs = ms.div_euclid(1000);
    let nanos = (ms.rem_euclid(1000) * 1_000_000) as u32;
    match Local.timestamp_opt(secs, nanos).single() {
        Some(t) => t.format(fmt).to_string(),
        None => String::new(),
    }
}

/// How an app is named for people ("jan" is "Jan").
pub fn app_name(source: &str) -> &str {
    match source {
        "jan" => "Jan",
        "lmstudio" => "LM Studio",
        other => other,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_like() {
        assert_eq!(strip("\u{1c} a b \n"), "a b");
        assert_eq!(split("  a\u{a0}b\tc  "), ["a", "b", "c"]);
        assert_eq!(prefix("héllo", 2), "hé");
        assert_eq!(prefix("hé", 9), "hé");
        assert_eq!(len("😀é"), 2);
    }
}
