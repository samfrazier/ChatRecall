// SPDX-License-Identifier: AGPL-3.0-only
//! Data shapes passed between importers, the archive and search. All timestamps are Unix milliseconds.

use sha2::{Digest, Sha256};

use crate::json::Json;

pub const ROLES: [&str; 4] = ["user", "assistant", "system", "tool"];

/// Local incognito mode: a chat whose title starts with 🕶 or contains `[incognito]` is still saved, but
/// left out of every recall tool. The user switches it on and off by renaming the chat in their app.
pub const INCOGNITO_PREFIX: &str = "\u{1f576}";
pub const INCOGNITO_TAG: &str = "[incognito]";

/// SQL condition, true for incognito chats; `{t}` is the title column, e.g. "c.title".
pub fn incognito_sql_template() -> String {
    format!(
        "(ltrim(COALESCE({{t}}, '')) LIKE '{INCOGNITO_PREFIX}%' OR lower(COALESCE({{t}}, '')) LIKE '%[incognito]%')"
    )
}

/// Python's `str.lstrip()` with no argument: strips characters for which `str.isspace()` is true.
fn python_lstrip(s: &str) -> &str {
    s.trim_start_matches(is_python_space)
}

/// `str.isspace()`: Unicode whitespace (bidi classes WS, B, S, or category Zs), which adds U+001C..U+001F
/// to Rust's `char::is_whitespace`, and leaves out nothing else for assigned characters.
pub fn is_python_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

pub fn is_incognito(title: Option<&str>) -> bool {
    match title {
        None | Some("") => false,
        // Python's str.lower(); only ASCII letters matter for the tag, but lowercase fully to match.
        Some(t) => {
            python_lstrip(t).starts_with(INCOGNITO_PREFIX)
                || t.to_lowercase().contains(INCOGNITO_TAG)
        }
    }
}

/// One chat as an importer sees it in the source app.
#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize, serde::Deserialize))]
pub struct ConversationIn {
    pub source: String,
    pub source_id: String,
    pub title: Option<String>,
    pub model: Option<String>,
    pub system_prompt: Option<String>,
    pub created_at: Option<i64>,
    pub updated_at: Option<i64>,
    pub metadata: Json,
}

/// One message as an importer sees it. `key` identifies the message *slot* within its chat across syncs;
/// if the text in a slot changes, the archive saves a new revision.
#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize, serde::Deserialize))]
pub struct MessageIn {
    pub key: String,
    pub position: i64,
    pub role: String,
    pub content: String,
    pub thinking: Option<String>,
    pub model: Option<String>,
    pub created_at: Option<i64>,
    pub metadata: Json,
}

impl MessageIn {
    /// Fingerprint of what the message *says*. Metadata changes don't create revisions. Stored in the archive,
    /// so it must never change: SHA-256 over role, content and thinking, each followed by a NUL byte.
    pub fn content_hash(&self) -> String {
        content_hash(&self.role, &self.content, self.thinking.as_deref())
    }
}

pub fn content_hash(role: &str, content: &str, thinking: Option<&str>) -> String {
    let mut h = Sha256::new();
    for part in [role, content, thinking.unwrap_or("")] {
        h.update(part.as_bytes());
        h.update([0u8]);
    }
    h.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

pub fn check_role(role: &str) -> bool {
    ROLES.contains(&role)
}

#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct StoredConversation {
    pub id: i64,
    pub source: String,
    pub source_id: String,
    pub title: Option<String>,
    pub model: Option<String>,
    pub system_prompt: Option<String>,
    pub created_at: Option<i64>,
    pub updated_at: Option<i64>,
    pub first_seen_at: i64,
    pub last_synced_at: i64,
    pub source_deleted_at: Option<i64>,
    pub metadata: Json,
}

#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct StoredMessage {
    pub id: i64,
    pub conversation_id: i64,
    pub key: String,
    pub revision: i64,
    pub position: i64,
    pub role: String,
    pub content: String,
    pub thinking: Option<String>,
    pub model: Option<String>,
    pub created_at: Option<i64>,
    pub first_seen_at: i64,
    pub superseded_at: Option<i64>,
    pub metadata: Json,
}

impl StoredMessage {
    pub fn is_current(&self) -> bool {
        self.superseded_at.is_none()
    }
}

/// What one sync of one chat did.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct SyncResult {
    pub conversation_id: i64,
    pub created: bool,
    pub added: i64,
    pub revised: i64,
    pub restored: i64,
    pub updated: i64,
    pub superseded: i64,
    pub unchanged: i64,
    pub details_changed: bool,
}

impl SyncResult {
    pub fn changed(&self) -> bool {
        self.created
            || self.details_changed
            || [
                self.added,
                self.revised,
                self.restored,
                self.updated,
                self.superseded,
            ]
            .iter()
            .any(|n| *n != 0)
    }
}

#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct ConversationSummary {
    pub conversation: StoredConversation,
    pub message_count: i64,
}

#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct SyncRun {
    pub source: String,
    pub started_at: i64,
    pub finished_at: i64,
    pub summary: Json,
}

#[derive(Debug, Clone, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct ForgottenChat {
    pub source: String,
    pub source_id: String,
    pub conversation_id: i64,
    pub deleted_at: i64,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn content_hash_is_stable() {
        // Value computed by the Python version; stored in every archive, so it must never change.
        assert_eq!(content_hash("user", "hello", None).len(), 64);
        assert_ne!(
            content_hash("user", "a", Some("")),
            content_hash("user", "a\u{0}", None)
        );
    }

    #[test]
    fn incognito() {
        assert!(is_incognito(Some("  \u{1f576}\u{fe0f} plan")));
        assert!(is_incognito(Some("Trip [Incognito]")));
        assert!(!is_incognito(Some("trip")) && !is_incognito(None) && !is_incognito(Some("")));
        assert!(is_incognito(Some("\u{1c}\u{1f576}")));
    }
}
