// SPDX-License-Identifier: AGPL-3.0-only
//! The change log (schema v7): what was added, edited or deleted in the archive, in order.
//!
//! Triggers write it (see `schema/v7.sql`), so every write path is logged. It holds IDs and times only,
//! never text: deleting something still erases it, and the log keeps only the fact that it was deleted.
//! Nothing syncs yet; later, devices exchange this log instead of the database file.

use rusqlite::{Connection, OptionalExtension, params};

use crate::archive::Result;

/// One row of the log.
#[derive(Debug, Clone, PartialEq, Eq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct Change {
    /// Its place in this archive's log: 1, 2, ...
    pub id: i64,
    /// The device the change was made on.
    pub device: String,
    /// When, in Unix milliseconds.
    pub at: i64,
    /// "chat", "message" or "package".
    pub kind: String,
    /// The item's uid, the same on every device.
    pub uid: String,
    /// The chat's uid, for a chat or a message.
    pub chat: Option<String>,
    /// "added", "edited" or "deleted".
    pub action: String,
    /// The item's number in this archive (chat ID, message ID, package number), if it's still here.
    pub local_id: Option<i64>,
    /// For a chat or a message: the chat's ID in this archive, if it's still here.
    pub chat_id: Option<i64>,
}

/// This archive's device ID, made once by the schema upgrade. Moving the data folder keeps it.
pub fn device_id(conn: &Connection) -> Result<String> {
    Ok(conn
        .prepare_cached("SELECT value FROM settings WHERE key = 'device_id'")?
        .query_row([], |r| r.get(0))?)
}

/// The newest change's number, or 0 if nothing has changed since the log began.
pub fn latest(conn: &Connection) -> Result<i64> {
    Ok(conn
        .prepare_cached("SELECT COALESCE(MAX(id), 0) FROM changes")?
        .query_row([], |r| r.get(0))?)
}

/// The changes after number `after`, oldest first, at most `limit` of them.
pub fn since(conn: &Connection, after: i64, limit: Option<i64>) -> Result<Vec<Change>> {
    let mut stmt = conn.prepare_cached(
        "SELECT x.id, x.device, x.at, x.kind, x.uid, x.chat, x.action, \
         CASE x.kind WHEN 'chat' THEN c.id WHEN 'message' THEN m.id ELSE p.id END, c.id \
         FROM changes x \
         LEFT JOIN conversations c ON c.uid = x.chat \
         LEFT JOIN messages m ON x.kind = 'message' AND m.uid = x.uid \
         LEFT JOIN memory_items p ON x.kind = 'package' AND p.uid = x.uid \
         WHERE x.id > ? ORDER BY x.id LIMIT ?",
    )?;
    let rows = stmt.query_map(params![after, limit.unwrap_or(-1)], |r| {
        Ok(Change {
            id: r.get(0)?,
            device: r.get(1)?,
            at: r.get(2)?,
            kind: r.get(3)?,
            uid: r.get(4)?,
            chat: r.get(5)?,
            action: r.get(6)?,
            local_id: r.get(7)?,
            chat_id: r.get(8)?,
        })
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

/// A chat's uid, if it's in the archive.
pub fn chat_uid(conn: &Connection, conversation_id: i64) -> Result<Option<String>> {
    Ok(conn
        .prepare_cached("SELECT uid FROM conversations WHERE id = ?")?
        .query_row([conversation_id], |r| r.get(0))
        .optional()?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::archive;
    use crate::database;
    use crate::models::{ConversationIn, MessageIn};
    use crate::packages;

    fn open() -> Connection {
        database::open(":memory:").unwrap()
    }

    fn chat(source_id: &str, title: &str) -> ConversationIn {
        ConversationIn {
            source: "jan".into(),
            source_id: source_id.into(),
            title: Some(title.into()),
            model: None,
            system_prompt: None,
            created_at: None,
            updated_at: None,
            metadata: crate::json::Json::empty_object(),
        }
    }

    fn msg(key: &str, position: i64, content: &str) -> MessageIn {
        MessageIn {
            key: key.into(),
            position,
            role: "user".into(),
            content: content.into(),
            thinking: None,
            model: None,
            created_at: None,
            metadata: crate::json::Json::empty_object(),
        }
    }

    fn actions(conn: &Connection, after: i64) -> Vec<(String, String)> {
        since(conn, after, None)
            .unwrap()
            .into_iter()
            .map(|c| (c.kind, c.action))
            .collect()
    }

    fn pair(kind: &str, action: &str) -> (String, String) {
        (kind.into(), action.into())
    }

    #[test]
    fn a_new_archive_has_a_device_id_and_an_empty_log() {
        let conn = open();
        let id = device_id(&conn).unwrap();
        assert_eq!(id.len(), 32);
        assert!(id.chars().all(|c| c.is_ascii_hexdigit()));
        assert_eq!(latest(&conn).unwrap(), 0);
        assert_ne!(device_id(&open()).unwrap(), id);
    }

    #[test]
    fn syncing_a_chat_logs_it_and_an_unchanged_sync_logs_nothing() {
        let conn = open();
        let messages = [msg("a", 0, "First note"), msg("b", 1, "Second note")];
        archive::sync_conversation(&conn, &chat("t1", "Weekend trip"), &messages, 1000).unwrap();
        assert_eq!(
            actions(&conn, 0),
            [
                pair("chat", "added"),
                pair("message", "added"),
                pair("message", "added")
            ]
        );
        let all = since(&conn, 0, None).unwrap();
        let conv_uid = all[0].uid.clone();
        assert!(
            all.iter()
                .all(|c| c.chat.as_deref() == Some(conv_uid.as_str()))
        );
        assert!(
            all.iter()
                .all(|c| c.device == device_id(&conn).unwrap() && c.chat_id == Some(1))
        );
        assert_eq!(chat_uid(&conn, 1).unwrap(), Some(conv_uid));

        let before = latest(&conn).unwrap();
        archive::sync_conversation(&conn, &chat("t1", "Weekend trip"), &messages, 2000).unwrap();
        assert_eq!(latest(&conn).unwrap(), before);
    }

    #[test]
    fn edits_and_replaced_messages_are_logged() {
        let conn = open();
        archive::sync_conversation(&conn, &chat("t1", "Trip"), &[msg("a", 0, "One")], 1000)
            .unwrap();
        let start = latest(&conn).unwrap();
        // New title, and the message's text changed: the old one is superseded, a revision is added.
        archive::sync_conversation(
            &conn,
            &chat("t1", "Weekend trip"),
            &[msg("a", 0, "Two")],
            2000,
        )
        .unwrap();
        assert_eq!(
            actions(&conn, start),
            [
                pair("chat", "edited"),
                pair("message", "edited"),
                pair("message", "added")
            ]
        );
        // The chat's file is gone from its app: that's this device's own bookkeeping, not logged.
        let start = latest(&conn).unwrap();
        archive::mark_source_deleted(&conn, "jan", "t1", 3000).unwrap();
        assert_eq!(latest(&conn).unwrap(), start);
    }

    #[test]
    fn deleting_a_chat_leaves_one_deleted_row_and_no_text() {
        let conn = open();
        archive::sync_conversation(
            &conn,
            &chat("t1", "Weekend trip"),
            &[msg("a", 0, "Pack the tent")],
            1000,
        )
        .unwrap();
        let uid = chat_uid(&conn, 1).unwrap().unwrap();
        let start = latest(&conn).unwrap();
        archive::delete_conversation(&conn, 1, Some(2000)).unwrap();
        let after = since(&conn, start, None).unwrap();
        assert_eq!(after.len(), 1);
        assert_eq!(
            (after[0].kind.as_str(), after[0].action.as_str()),
            ("chat", "deleted")
        );
        assert_eq!(after[0].uid, uid);
        assert_eq!((after[0].local_id, after[0].chat_id), (None, None));
        let log: String = conn
            .query_row(
                "SELECT group_concat(id || device || at || kind || uid || COALESCE(chat, '') || action) \
                 FROM changes",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert!(!log.contains("tent") && !log.contains("Weekend"));
    }

    #[test]
    fn packages_are_logged() {
        let conn = open();
        packages::save_user(
            &conn,
            "Garden",
            "Water on Sundays",
            None,
            None,
            false,
            Some(1),
        )
        .unwrap();
        packages::save_model(&conn, "Bikes", "Oil the chain", None, None, false, Some(2)).unwrap();
        packages::approve(&conn, "Bikes", Some(3)).unwrap();
        packages::delete(&conn, "Garden").unwrap();
        assert_eq!(
            actions(&conn, 0),
            [
                pair("package", "added"),
                pair("package", "added"),
                pair("package", "edited"),
                pair("package", "deleted")
            ]
        );
        let all = since(&conn, 0, None).unwrap();
        assert!(all.iter().all(|c| c.chat.is_none()));
        assert_eq!(all[0].uid, all[3].uid);
        assert_eq!(all[3].local_id, None);
        assert!(all[2].local_id.is_some());
    }

    #[test]
    fn since_and_limit() {
        let conn = open();
        for i in 0..5 {
            packages::save_user(
                &conn,
                &format!("Note {i}"),
                "text",
                None,
                None,
                false,
                Some(i),
            )
            .unwrap();
        }
        let ids: Vec<i64> = since(&conn, 2, Some(2))
            .unwrap()
            .iter()
            .map(|c| c.id)
            .collect();
        assert_eq!(ids, [3, 4]);
        assert!(since(&conn, 5, None).unwrap().is_empty());
    }

    #[test]
    fn upgrading_a_v6_archive_gives_every_item_a_uid_from_this_device() {
        let conn = database::connect(":memory:").unwrap();
        database::configure(&conn, true).unwrap();
        database::migrate_with(&conn, &database::MIGRATIONS[..6]).unwrap();
        conn.execute_batch(
            "INSERT INTO conversations (source, source_id, first_seen_at, last_synced_at) VALUES ('jan', 't1', 0, 0);
             INSERT INTO messages (conversation_id, key, revision, position, role, content, first_seen_at, content_hash)
                 VALUES (1, 'a', 1, 0, 'user', 'Hello', 0, 'h');
             INSERT INTO memory_items (title, key, body, created_at, updated_at) VALUES ('Garden', 'garden', 'Water', 0, 0);",
        )
        .unwrap();
        database::migrate(&conn).unwrap();
        let device = device_id(&conn).unwrap();
        for table in ["conversations", "messages", "memory_items"] {
            let (uid, dev): (String, String) = conn
                .query_row(&format!("SELECT uid, device FROM {table}"), [], |r| {
                    Ok((r.get(0)?, r.get(1)?))
                })
                .unwrap();
            assert_eq!(uid.len(), 32, "{table}");
            assert_eq!(dev, device, "{table}");
        }
        // The log starts at the upgrade.
        assert_eq!(latest(&conn).unwrap(), 0);
    }
}
