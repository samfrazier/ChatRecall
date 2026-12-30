// SPDX-License-Identifier: AGPL-3.0-only
//! Looking something up in one of Frazy's own chats leaves only that reply out of recall: the rest of the chat is
//! found like any other. In the other apps such a chat is a lookup chat as a whole, as before.

use chatrecall_core::json::{self, Json};
use chatrecall_core::models::{ConversationIn, MessageIn};
use chatrecall_core::tools::{self, CallStats, Context, FRAZY_APPS, KNOWN_TOOLS};
use chatrecall_core::{archive, database::Archive, recall, search};

const NOW: i64 = 1_700_000_000_000;
const DAY: i64 = 86_400_000;

struct Chats {
    _dir: tempfile::TempDir,
    archive: Archive,
}

impl Chats {
    fn new() -> Self {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("chatrecall.db");
        let archive = Archive::open(path.to_str().unwrap()).unwrap();
        Chats { _dir: dir, archive }
    }

    /// The user's and the model's messages in turn; a tool's name goes with each reply that called it.
    fn add(&self, source: &str, title: &str, days_ago: i64, messages: &[(&str, &str)]) -> i64 {
        let start = NOW - days_ago * DAY;
        let conv = ConversationIn {
            source: source.into(),
            source_id: title.into(),
            title: Some(title.into()),
            model: None,
            system_prompt: None,
            created_at: Some(start),
            updated_at: Some(start),
            metadata: Json::empty_object(),
        };
        let messages: Vec<MessageIn> = messages
            .iter()
            .enumerate()
            .map(|(i, (text, tool))| MessageIn {
                key: format!("m{i}"),
                position: i as i64,
                role: if i % 2 == 0 { "user" } else { "assistant" }.into(),
                content: (*text).into(),
                thinking: None,
                model: None,
                created_at: Some(start + i as i64),
                metadata: match *tool {
                    "" => Json::empty_object(),
                    t => json::parse(&format!(r#"{{"tools_used":["{t}"]}}"#)).unwrap(),
                },
            })
            .collect();
        archive::sync_conversation(&self.archive, &conv, &messages, NOW).unwrap();
        archive::summaries(&self.archive, None, false)
            .unwrap()
            .iter()
            .find(|s| s.conversation.source == source && s.conversation.source_id == title)
            .unwrap()
            .conversation
            .id
    }

    fn call(&self, name: &str, args: &str) -> String {
        let mut ctx = Context::new(&KNOWN_TOOLS, NOW);
        ctx.apps = &FRAZY_APPS;
        let args = json::parse(args).unwrap();
        let mut stats = CallStats::default();
        tools::call(&self.archive, name, &args, &ctx, &mut stats).unwrap()
    }
}

const ORIGINAL: [(&str, &str); 4] = [
    ("I need a name for a small sourdough bakery.", ""),
    ("Ideas: Slow Loaf, or The Proving Room.", ""),
    ("The Proving Room is it!", ""),
    ("A good name for a bakery.", ""),
];
/// Asks about the bakery's name, then goes on to something new.
const LATER: [(&str, &str); 4] = [
    ("Which name did I choose for the bakery?", ""),
    (
        "You chose the name The Proving Room for the bakery.",
        "recall_search",
    ),
    ("The bakery's shop front will be dark green.", ""),
    ("Dark green suits the bakery.", ""),
];

#[test]
fn only_the_reply_that_looked_something_up_is_left_out() {
    let c = Chats::new();
    c.add("frazy", "Bakery name", 30, &ORIGINAL);
    let later = c.add("frazy", "Shop front", 5, &LATER);

    let text = c.call("recall_search", r#"{"query":"bakery"}"#);
    assert!(!text.contains("You chose the name"), "{text}");
    assert!(text.contains("will be dark green"), "{text}");
    assert!(text.contains("small sourdough bakery"), "{text}");
    assert!(!text.contains("earlier lookup"), "{text}");
    // Words that only the left-out reply has together.
    let text = c.call("recall_search", r#"{"query":"dark green"}"#);
    assert!(text.contains("Dark green suits"), "{text}");

    let list = c.call("recall_list", "{}");
    assert!(list.starts_with("2 saved chats"), "{list}");
    assert!(list.contains("Shop front"), "{list}");

    // Nothing is hidden from the user's own search, or when the chat is opened.
    let own = search::search(&c.archive, "chose name", &search::Options::default()).unwrap();
    assert_eq!(own.len(), 1);
    let whole = c.call("recall_conversation", &format!(r#"{{"id":{later}}}"#));
    assert!(whole.contains("You chose the name"), "{whole}");
}

#[test]
fn a_question_that_was_looked_up_comes_after_the_original_chat() {
    let c = Chats::new();
    c.add("frazy", "Bakery name", 30, &ORIGINAL);
    c.add("frazy", "Shop front", 5, &LATER);
    let text = c.call("recall_search", r#"{"query":"name bakery"}"#);
    let at = |s: &str| {
        text.find(s)
            .unwrap_or_else(|| panic!("{s:?} isn't in {text}"))
    };
    let question = at("Which name did I choose");
    assert!(at("I need a name for a small sourdough bakery") < question);
    assert!(at("A good name for a bakery") < question, "{text}");
    assert!(at("will be dark green") < question, "{text}");
}

#[test]
fn a_question_without_a_lookup_keeps_its_place() {
    let c = Chats::new();
    let mut plain = LATER;
    plain[1].1 = "";
    c.add("frazy", "Shop front", 5, &plain);
    let text = c.call("recall_search", r#"{"query":"name bakery"}"#);
    assert!(text.contains("You chose the name"), "{text}");
    // recall_info only describes the archive.
    plain[1].1 = "recall_info";
    c.add("frazy", "Another", 4, &plain);
    let text = c.call("recall_search", r#"{"query":"name bakery"}"#);
    assert_eq!(text.matches("You chose the name").count(), 2, "{text}");
}

#[test]
fn an_imitated_lookup_is_left_out_too() {
    let c = Chats::new();
    let mut made_up = LATER;
    made_up[1] = ("[[recall_search:bakery]] You chose the name Crumb.", "");
    c.add("frazy", "Shop front", 5, &made_up);
    let text = c.call("recall_search", r#"{"query":"bakery"}"#);
    assert!(!text.contains("Crumb"), "{text}");
    assert!(text.contains("will be dark green"), "{text}");
}

#[test]
fn in_the_other_apps_the_whole_chat_still_counts_as_a_lookup() {
    let c = Chats::new();
    c.add("frazy", "Bakery name", 30, &ORIGINAL);
    let jan = c.add("jan", "Shop front", 5, &LATER);
    let frazy = c.add("frazy", "Shop front", 5, &LATER);
    let lookups = recall::lookup_chat_ids(&c.archive, None).unwrap();
    assert!(lookups.contains(&jan) && !lookups.contains(&frazy));
    let text = c.call("recall_search", r#"{"query":"dark green"}"#);
    assert!(text.contains(&format!("Chat {frazy}:")), "{text}");
    assert!(!text.contains(&format!("Chat {jan}:")), "{text}");
    assert!(text.contains("in 1 earlier lookup"), "{text}");
}
