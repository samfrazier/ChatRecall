// SPDX-License-Identifier: AGPL-3.0-only
//! The recall tools inside the Frazy app: they name its own chats besides the imported ones. For everyone else
//! nothing changes.

use chatrecall_core::json::{self, Json};
use chatrecall_core::models::{ConversationIn, MessageIn};
use chatrecall_core::tools::{self, CallStats, Context, FRAZY, FRAZY_APPS, KNOWN_TOOLS};
use chatrecall_core::{archive, database::Archive};

const NOW: i64 = 1_700_000_000_000;
const DAY: i64 = 86_400_000;

fn in_frazy() -> Context {
    let mut ctx = Context::new(&KNOWN_TOOLS, NOW);
    ctx.apps = &FRAZY_APPS;
    ctx
}

fn add_chat(a: &Archive, source: &str, text: &str) {
    let conv = ConversationIn {
        source: source.into(),
        source_id: format!("{source}-1"),
        title: Some(format!("Tomatoes ({source})")),
        model: None,
        system_prompt: None,
        created_at: Some(NOW - DAY),
        updated_at: Some(NOW - DAY),
        metadata: Json::empty_object(),
    };
    let message = MessageIn {
        key: "m0".into(),
        position: 0,
        role: "user".into(),
        content: text.into(),
        thinking: None,
        model: None,
        created_at: Some(NOW - DAY),
        metadata: Json::empty_object(),
    };
    archive::sync_conversation(a, &conv, &[message], NOW - DAY).unwrap();
}

fn call(a: &Archive, ctx: &Context, args: &str) -> tools::Result<String> {
    let args = json::parse(args).unwrap();
    let mut stats = CallStats::default();
    let call = tools::prepare("recall_search", &args, ctx, &mut stats)?;
    tools::run(a, call, ctx, &mut stats)
}

#[test]
fn the_descriptions_name_frazy_only_inside_frazy() {
    let named = |ctx: &Context, tool| tools::description(tool, ctx).unwrap();
    let outside = Context::new(&KNOWN_TOOLS, NOW);
    for (tool, apps) in [
        ("recall_search", "the Frazy app, the Jan app and LM Studio"),
        ("recall_list", "the Frazy app, the Jan app and LM Studio"),
        ("recall_context", "the Frazy app, the Jan app and LM Studio"),
        ("recall_info", "the Frazy app, the Jan app, LM Studio"),
    ] {
        let inside = named(&in_frazy(), tool);
        assert!(inside.contains(apps), "{inside}");
        assert_eq!(
            inside.replace("the Frazy app, ", ""),
            named(&outside, tool),
            "{tool}"
        );
    }
    for d in tools::definitions(&outside) {
        let schema = json::dump(&d.input_schema);
        assert!(!schema.contains(FRAZY), "{schema}");
    }
}

#[test]
fn chats_can_be_filtered_by_frazy() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("chatrecall.db");
    let a = Archive::open(path.to_str().unwrap()).unwrap();
    add_chat(&a, FRAZY, "Tomatoes on the balcony");
    add_chat(&a, "jan", "Tomatoes in the garden");

    let own = call(&a, &in_frazy(), r#"{"query":"tomatoes","app":"Frazy"}"#).unwrap();
    assert!(
        own.contains("Frazy app") && own.contains("balcony"),
        "{own}"
    );
    assert!(!own.contains("garden"), "{own}");

    // Elsewhere it isn't an app to choose, but its chats are found like any others.
    let outside = Context::new(&KNOWN_TOOLS, NOW);
    assert!(call(&a, &outside, r#"{"query":"tomatoes","app":"frazy"}"#).is_err());
    let all = call(&a, &outside, r#"{"query":"tomatoes"}"#).unwrap();
    assert!(all.contains("balcony") && all.contains("garden"), "{all}");
}
