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
        "frazy" => "Frazy",
        "jan" => "Jan",
        "lmstudio" => "LM Studio",
        other => other,
    }
}

/// `str.isprintable()` for one character: not a control, format, surrogate, private-use, unassigned or
/// separator character, except the plain space.
pub fn is_printable(c: char) -> bool {
    use unicode_general_category::{GeneralCategory as G, get_general_category};
    if c == ' ' {
        return true;
    }
    !matches!(
        get_general_category(c),
        G::Control
            | G::Format
            | G::Surrogate
            | G::PrivateUse
            | G::Unassigned
            | G::LineSeparator
            | G::ParagraphSeparator
            | G::SpaceSeparator
    )
}

/// `repr(s)`: in single quotes unless the text has a single quote and no double quote; backslashes, the quote,
/// tabs and line breaks escaped, and other unprintable characters as `\xNN`, `\uNNNN` or `\UNNNNNNNN`.
pub fn py_repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if is_printable(c) => out.push(c),
            c if (c as u32) < 0x100 => out.push_str(&format!("\\x{:02x}", c as u32)),
            c if (c as u32) < 0x10000 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push_str(&format!("\\U{:08x}", c as u32)),
        }
    }
    out.push(quote);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repr_like_python() {
        assert_eq!(py_repr("plain"), "'plain'");
        assert_eq!(py_repr("it's"), "\"it's\"");
        assert_eq!(py_repr("it's \"x\""), "'it\\'s \"x\"'");
        assert_eq!(py_repr("a\\b\n\t\r"), "'a\\\\b\\n\\t\\r'");
        assert_eq!(
            py_repr("\u{7}\u{a0}\u{200b}é\u{1f600}\u{e000}"),
            "'\\x07\\xa0\\u200bé\u{1f600}\\ue000'"
        );
    }

    #[test]
    fn python_like() {
        assert_eq!(strip("\u{1c} a b \n"), "a b");
        assert_eq!(split("  a\u{a0}b\tc  "), ["a", "b", "c"]);
        assert_eq!(prefix("héllo", 2), "hé");
        assert_eq!(prefix("hé", 9), "hé");
        assert_eq!(len("😀é"), 2);
    }
}
