// SPDX-License-Identifier: AGPL-3.0-only
//! Recall when the caller knows which chat is being asked in: that chat is left out, however old its messages are,
//! and other chats are found, however new. Without it, the newest messages are left out, as before.

use chatrecall_core::json::{self, Json};
use chatrecall_core::models::{ConversationIn, MessageIn};
use chatrecall_core::tools::{self, CallStats, Context, KNOWN_TOOLS};
use chatrecall_core::{archive, database::Archive};

const NOW: i64 = 1_700_000_000_000;
const MINUTE: i64 = 60_000;
const HOUR: i64 = 60 * MINUTE;

/// A chat whose messages were written at these times.
fn add_chat(a: &Archive, id: &str, title: &str, messages: &[(i64, &str)]) -> i64 {
    let conv = ConversationIn {
        source: "frazy".into(),
        source_id: id.into(),
        title: Some(title.into()),
        model: None,
        system_prompt: None,
        created_at: Some(messages[0].0),
        updated_at: Some(messages[messages.len() - 1].0),
        metadata: Json::empty_object(),
    };
    let messages: Vec<MessageIn> = messages
        .iter()
        .enumerate()
        .map(|(i, (at, text))| MessageIn {
            key: format!("m{i}"),
            position: i as i64,
            role: if i % 2 == 0 { "user" } else { "assistant" }.into(),
            content: (*text).into(),
            thinking: None,
            model: None,
            created_at: Some(*at),
            metadata: Json::empty_object(),
        })
        .collect();
    archive::sync_conversation(a, &conv, &messages, NOW).unwrap();
    let all = archive::summaries(a, None, false).unwrap();
    all.iter()
        .find(|s| s.conversation.source_id == id)
        .unwrap()
        .conversation
        .id
}

struct Chats {
    _dir: tempfile::TempDir,
    archive: Archive,
    path: std::path::PathBuf,
    /// Started an hour ago; its last message is the question being asked.
    asking: i64,
    /// Finished a minute ago.
    just_now: i64,
    earlier: i64,
}

fn chats() -> Chats {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("chatrecall.db");
    let a = Archive::open(path.to_str().unwrap()).unwrap();
    let asking = add_chat(
        &a,
        "asking",
        "Tomato questions",
        &[
            (NOW - HOUR, "Do tomatoes like shade?"),
            (NOW - HOUR + MINUTE, "Tomatoes prefer full sun."),
            (NOW - 1_000, "Which tomatoes did I choose?"),
        ],
    );
    let just_now = add_chat(
        &a,
        "just-now",
        "Tomato order",
        &[
            (NOW - MINUTE, "I ordered the yellow tomatoes."),
            (NOW - MINUTE + 1_000, "Yellow tomatoes are mild."),
        ],
    );
    let earlier = add_chat(
        &a,
        "earlier",
        "Tomato bed",
        &[
            (NOW - 48 * HOUR, "The tomatoes go by the south wall."),
            (NOW - 48 * HOUR + MINUTE, "Tomatoes will be warm there."),
        ],
    );
    Chats {
        _dir: dir,
        archive: a,
        path,
        asking,
        just_now,
        earlier,
    }
}

impl Chats {
    fn context(&self, current_chat: Option<i64>) -> Context {
        let mut ctx = Context::new(&KNOWN_TOOLS, NOW);
        ctx.db_path = Some(self.path.clone());
        ctx.current_chat = current_chat;
        ctx
    }

    fn call(&self, current: Option<i64>, name: &str, args: &str) -> tools::Result<String> {
        let args = json::parse(args).unwrap();
        let mut stats = CallStats::default();
        tools::call(
            &self.archive,
            name,
            &args,
            &self.context(current),
            &mut stats,
        )
    }
}

#[test]
fn search_leaves_out_the_whole_chat_being_asked_in() {
    let c = chats();
    let text = c
        .call(Some(c.asking), "recall_search", r#"{"query":"tomatoes"}"#)
        .unwrap();
    assert!(!text.contains("Tomato questions"), "{text}");
    assert!(!text.contains("full sun"), "{text}");
    assert!(text.contains("yellow tomatoes"), "{text}");
    assert!(text.contains("south wall"), "{text}");
    assert!(text.starts_with("Found 4 matching messages"), "{text}");

    // Words that only this chat has aren't found, not even one by one.
    let text = c
        .call(Some(c.asking), "recall_search", r#"{"query":"full shade"}"#)
        .unwrap();
    assert!(text.starts_with("No saved messages match"), "{text}");
}

#[test]
fn without_a_current_chat_the_newest_messages_are_left_out() {
    let c = chats();
    let text = c
        .call(None, "recall_search", r#"{"query":"tomatoes"}"#)
        .unwrap();
    assert!(text.contains("full sun"), "{text}");
    assert!(!text.contains("did I choose"), "{text}");
    assert!(!text.contains("yellow"), "{text}");
    assert!(text.contains("south wall"), "{text}");
    let id = format!(r#"{{"id":{}}}"#, c.asking);
    assert!(c.call(None, "recall_conversation", &id).is_ok());
}

#[test]
fn list_and_context_leave_it_out_too() {
    let c = chats();
    let list = c.call(Some(c.asking), "recall_list", "{}").unwrap();
    assert!(list.starts_with("2 saved chats"), "{list}");
    assert!(!list.contains("Tomato questions"), "{list}");
    assert!(list.contains("Tomato order"), "{list}");
    let list = c.call(None, "recall_list", "{}").unwrap();
    assert!(list.starts_with("1 saved chat,"), "{list}");

    let package = c
        .call(Some(c.asking), "recall_context", r#"{"topic":"tomatoes"}"#)
        .unwrap();
    assert!(!package.contains("Tomato questions"), "{package}");
    assert!(!package.contains("full sun"), "{package}");
    assert!(package.contains("yellow tomatoes"), "{package}");
    assert!(package.contains("south wall"), "{package}");
}

#[test]
fn it_cant_be_opened_or_exported_as_an_earlier_chat() {
    let c = chats();
    for tool in ["recall_conversation", "recall_export"] {
        let args = |id| format!(r#"{{"id":{id}}}"#);
        let e = c.call(Some(c.asking), tool, &args(c.asking)).unwrap_err();
        assert!(e.to_string().contains("happening right now"), "{tool}: {e}");
        for other in [c.just_now, c.earlier] {
            let text = c.call(Some(c.asking), tool, &args(other)).unwrap();
            assert!(text.contains("Tomato"), "{tool}: {text}");
        }
    }
}
