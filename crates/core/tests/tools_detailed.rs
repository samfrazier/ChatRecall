// SPDX-License-Identifier: AGPL-3.0-only
//! `tools::run_detailed`: the same text as `tools::run`, plus what the call found.

use chatrecall_core::json::{self, Json};
use chatrecall_core::models::{ConversationIn, MessageIn};
use chatrecall_core::tools::{self, CallStats, Context, Detailed, Found};
use chatrecall_core::{archive, database};

const DAY: i64 = 86_400_000;
const START: i64 = 1_700_000_000_000;
const NOW: i64 = START + 30 * DAY;
const ALL: [&str; 6] = [
    "recall_search",
    "recall_list",
    "recall_conversation",
    "recall_context",
    "recall_save",
    "recall_export",
];

fn add_chat(
    conn: &chatrecall_core::rusqlite::Connection,
    n: i64,
    title: &str,
    said: &[&str],
) -> i64 {
    let conv = ConversationIn {
        source: "jan".into(),
        source_id: format!("chat-{n}"),
        title: Some(title.into()),
        model: None,
        system_prompt: None,
        created_at: Some(START + n * DAY),
        updated_at: Some(START + n * DAY),
        metadata: Json::empty_object(),
    };
    let msgs: Vec<MessageIn> = said
        .iter()
        .enumerate()
        .map(|(i, text)| MessageIn {
            key: format!("m{i}"),
            position: i as i64,
            role: if i % 2 == 0 { "user" } else { "assistant" }.into(),
            content: (*text).into(),
            thinking: None,
            model: None,
            created_at: Some(START + n * DAY + i as i64),
            metadata: Json::empty_object(),
        })
        .collect();
    archive::sync_conversation(conn, &conv, &msgs, START + n * DAY)
        .unwrap()
        .conversation_id
}

/// Run the call both ways on twin archives (saving and exporting write), and check the texts match.
fn both(
    name: &str,
    args: &str,
    setup: &dyn Fn(&chatrecall_core::rusqlite::Connection) -> Vec<i64>,
) -> (Detailed, Vec<i64>) {
    let dirs = [tempfile::tempdir().unwrap(), tempfile::tempdir().unwrap()];
    let mut results = Vec::new();
    let mut ids = Vec::new();
    for (i, dir) in dirs.iter().enumerate() {
        let path = dir.path().join("chatrecall.db");
        let archive = database::Archive::open(path.to_str().unwrap()).unwrap();
        ids = setup(&archive);
        let mut ctx = Context::new(&ALL, NOW);
        ctx.db_path = Some(path.clone());
        let args = json::parse(args).unwrap();
        let mut stats = CallStats::default();
        let call = tools::prepare(name, &args, &ctx, &mut stats).unwrap();
        if i == 0 {
            results.push(Ok(tools::run(&archive, call, &ctx, &mut stats).unwrap()));
        } else {
            results.push(Err(
                tools::run_detailed(&archive, call, &ctx, &mut stats).unwrap()
            ));
        }
    }
    let (Ok(text), Err(detailed)) = (results.remove(0), results.remove(0)) else {
        unreachable!()
    };
    // Export file names hold the folder, which differs between the twins.
    let strip = |t: &str| {
        t.replace(dirs[0].path().to_str().unwrap(), "")
            .replace(dirs[1].path().to_str().unwrap(), "")
    };
    assert_eq!(
        strip(&detailed.text),
        strip(&text),
        "{name}: the model's text changed"
    );
    (detailed, ids)
}

fn garden(conn: &chatrecall_core::rusqlite::Connection) -> Vec<i64> {
    vec![
        add_chat(
            conn,
            1,
            "Tomatoes in pots",
            &[
                "Which tomatoes grow well in pots?",
                "Cherry tomatoes do well in pots.",
            ],
        ),
        add_chat(
            conn,
            2,
            "Bike repair",
            &[
                "My bike chain keeps slipping.",
                "Check the chain for wear first.",
            ],
        ),
        add_chat(
            conn,
            3,
            "More tomatoes",
            &[
                "How often should I water tomatoes?",
                "Water tomatoes deeply twice a week.",
            ],
        ),
    ]
}

#[test]
fn search_returns_the_messages_shown() {
    let (d, ids) = both("recall_search", r#"{"query":"tomatoes"}"#, &garden);
    let Found::Messages(hits) = &d.found else {
        panic!("{:?}", d.found)
    };
    assert!(!hits.is_empty());
    assert!(
        hits.iter()
            .all(|h| h.conversation_id == ids[0] || h.conversation_id == ids[2])
    );
    for h in hits {
        assert!(d.text.contains(&format!("Chat {}:", h.conversation_id)));
    }
    let (d, _) = both("recall_search", r#"{"query":"submarines"}"#, &garden);
    assert_eq!(d.found, Found::Nothing);
}

#[test]
fn list_returns_the_chats_listed() {
    let (d, ids) = both("recall_list", "{}", &garden);
    let Found::Chats(chats) = &d.found else {
        panic!("{:?}", d.found)
    };
    let listed: Vec<i64> = chats.iter().map(|s| s.conversation.id).collect();
    assert_eq!(listed, [ids[2], ids[1], ids[0]]); // most recent first, as in the text
    let (d, _) = both("recall_list", r#"{"title":"nothing like this"}"#, &garden);
    assert_eq!(d.found, Found::Nothing);
}

#[test]
fn conversation_context_save_and_export() {
    let (d, ids) = both("recall_conversation", r#"{"id":2}"#, &garden);
    assert_eq!(d.found, Found::Chat(ids[1]));

    let (d, _) = both("recall_context", r#"{"topic":"tomatoes"}"#, &garden);
    let Found::Package { chats, saved } = &d.found else {
        panic!("{:?}", d.found)
    };
    assert!(!chats.is_empty() && saved.is_empty());

    let (d, _) = both(
        "recall_save",
        r#"{"name":"Garden notes","text":"Cherry tomatoes suit pots."}"#,
        &garden,
    );
    let Found::Saved(pkg) = &d.found else {
        panic!("{:?}", d.found)
    };
    assert_eq!(pkg.name, "Garden notes");
    assert_eq!(pkg.origin, "model");

    let (d, ids) = both("recall_export", r#"{"id":1}"#, &garden);
    let Found::Exported { chat, path } = &d.found else {
        panic!("{:?}", d.found)
    };
    assert_eq!(*chat, ids[0]);
    assert_eq!(path.extension().and_then(|e| e.to_str()), Some("md"));
}

#[cfg(feature = "serde")]
#[test]
fn detailed_results_serialize() {
    let (d, ids) = both("recall_conversation", r#"{"id":1}"#, &garden);
    let v = serde_json::to_value(&d).unwrap();
    assert_eq!(
        v["found"],
        serde_json::json!({"kind": "chat", "found": ids[0]})
    );
    assert_eq!(v["text"].as_str().unwrap(), d.text);
    let (d, _) = both("recall_search", r#"{"query":"bike"}"#, &garden);
    let v = serde_json::to_value(&d).unwrap();
    assert_eq!(v["found"]["kind"], "messages");
    assert!(v["found"]["found"][0]["snippet"].is_string());
}
