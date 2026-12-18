// SPDX-License-Identifier: AGPL-3.0-only
//! The optional `serde` feature: the types an app shows serialize, and the ones it writes read back.
#![cfg(feature = "serde")]

use chatrecall_core::json::{self, Json};
use chatrecall_core::models::{ConversationIn, MessageIn};
use chatrecall_core::{archive, database, search};
use serde_json::{Value, json};

fn chat() -> (ConversationIn, Vec<MessageIn>) {
    let conv = ConversationIn {
        source: "example".into(),
        source_id: "chat-1".into(),
        title: Some("Planning a garden".into()),
        model: Some("small-model".into()),
        system_prompt: None,
        created_at: Some(1_700_000_000_000),
        updated_at: None,
        metadata: json::parse(
            r#"{"b":1,"a":[true,null,2.5],"big":123456789012345678901234567890}"#,
        )
        .unwrap(),
    };
    let msg = |key: &str, position, role: &str, content: &str| MessageIn {
        key: key.into(),
        position,
        role: role.into(),
        content: content.into(),
        thinking: None,
        model: None,
        created_at: Some(1_700_000_000_000 + position),
        metadata: Json::empty_object(),
    };
    (
        conv,
        vec![
            msg("m1", 0, "user", "Which tomatoes grow well in pots?"),
            msg("m2", 1, "assistant", "Cherry tomatoes grow well in pots."),
        ],
    )
}

#[test]
fn json_keeps_order_and_big_integers() {
    let value = json::parse(r#"{"z":1,"a":{"y":[1,"two",null]},"n":99999999999999999999,"f":0.5}"#)
        .unwrap();
    assert_eq!(
        serde_json::to_string(&value).unwrap(),
        r#"{"z":1,"a":{"y":[1,"two",null]},"n":"99999999999999999999","f":0.5}"#
    );
    // Read back: the same value, except that a big integer comes back as its string.
    let back: Json = serde_json::from_str(r#"{"z":1,"a":{"y":[1,"two",null]},"f":0.5}"#).unwrap();
    assert_eq!(
        json::dump(&back),
        json::dump(&json::parse(r#"{"z":1,"a":{"y":[1,"two",null]},"f":0.5}"#).unwrap())
    );
    // An unsigned number too big for i64 is kept as its digits; a repeated key keeps its place, last value wins.
    let big: Json = serde_json::from_str(r#"{"k":18446744073709551615,"k2":1,"k":2}"#).unwrap();
    assert_eq!(
        big,
        Json::Object(vec![
            ("k".into(), Json::Int(2)),
            ("k2".into(), Json::Int(1)),
        ])
    );
    let unsigned: Json = serde_json::from_str("18446744073709551615").unwrap();
    assert_eq!(unsigned, Json::BigInt("18446744073709551615".into()));
}

#[test]
fn what_the_app_writes_reads_back() {
    let (conv, msgs) = chat();
    let text = serde_json::to_string(&conv).unwrap();
    let mut back: ConversationIn = serde_json::from_str(&text).unwrap();
    // The big integer comes back as text; everything else is identical.
    assert_eq!(
        back.metadata.get("big"),
        Some(&Json::Str("123456789012345678901234567890".into()))
    );
    back.metadata = conv.metadata.clone();
    assert_eq!(back, conv);
    let text = serde_json::to_string(&msgs).unwrap();
    let back: Vec<MessageIn> = serde_json::from_str(&text).unwrap();
    assert_eq!(back, msgs);
}

#[test]
fn what_the_app_shows_serializes() {
    let conn = database::open(":memory:").unwrap();
    let (conv, msgs) = chat();
    let result = archive::sync_conversation(&conn, &conv, &msgs, 1_700_000_100_000).unwrap();
    let id = result.conversation_id;
    assert_eq!(serde_json::to_value(&result).unwrap()["added"], json!(2));

    let stored = archive::get_conversation_by_id(&conn, id).unwrap().unwrap();
    let v = serde_json::to_value(&stored).unwrap();
    assert_eq!(v["title"], json!("Planning a garden"));
    assert_eq!(v["metadata"]["a"], json!([true, null, 2.5]));
    let keys: Vec<&String> = v["metadata"].as_object().unwrap().keys().collect();
    assert_eq!(keys.len(), 3);

    let stored_msgs = archive::messages(&conn, id, false).unwrap();
    let v = serde_json::to_value(&stored_msgs).unwrap();
    assert_eq!(v[1]["content"], json!("Cherry tomatoes grow well in pots."));

    let stats = serde_json::to_value(archive::stats(&conn).unwrap()).unwrap();
    assert_eq!(stats["conversations"], json!(1));
    assert_eq!(stats["messages"], json!(2));

    let hits = search::search(&conn, "tomatoes", &search::Options::default()).unwrap();
    let v: Value = serde_json::to_value(&hits).unwrap();
    assert_eq!(v.as_array().unwrap().len(), 2);
    assert_eq!(v[0]["conversation_id"], json!(id));
    assert!(v[0]["snippet"].as_str().unwrap().contains("omatoes"));
}
