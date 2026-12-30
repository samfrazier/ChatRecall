// SPDX-License-Identifier: AGPL-3.0-only
//! How recall finds and orders past messages, shared by the recall tools and memory packages.
//!
//! The rules were tuned on real cross-app tests (docs/design.md, "How recall_search orders results"):
//! 1. messages containing **all** the words, each chat's best match first;
//! 2. if there are fewer than asked for: more messages from **those same chats** with some of the words;
//! 3. then other chats' messages with some of the words, in relevance order.
//!
//! Lookup chats (where ChatRecall's own tools were used) repeat other chats, so original chats come first.
//! In Frazy's own chats that goes for single replies, not whole chats: a reply that looked something up is left out,
//! and the question it answered comes last. The rest of the chat is found like any other.
//! Chats in local incognito mode are never returned.

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::sync::LazyLock;

use regex::Regex;
use rusqlite::{Connection, types::Value};

use crate::search::{self, SearchHit};
use crate::text;
use crate::tools::FRAZY;

/// Tools whose use makes a chat a "lookup chat" (its answers repeat other chats). Not recall_info.
pub const LOOKUP_TOOLS: [&str; 4] = [
    "recall_search",
    "recall_list",
    "recall_conversation",
    "recall_context",
];

/// Dropped from a query only when no message contains all of its words.
pub const STOPWORD_TEXT: &str = "a about after again all also am an and any are as at be been before being both but by can
    could did do does doing done for from had has have having he her here hers him his how i if in into is it
    its just me more most my no nor not now of off on once only or other our ours out over own same she
    should so some such than that the their theirs them then there these they this those through to too
    under until up very was we were what when where which while who whom why will with would you your
    yours chat chats conversation conversations talk talked discuss discussed said say remember recall
    earlier previous before last time";

static STOPWORDS: LazyLock<HashSet<&'static str>> =
    LazyLock::new(|| STOPWORD_TEXT.split_whitespace().collect());

pub fn stopwords() -> Vec<&'static str> {
    let mut v: Vec<&str> = STOPWORDS.iter().copied().collect();
    v.sort_unstable();
    v
}

/// Letters and digits only: "Garden_Party" and "garden-party" are two words, as people read them.
/// (Python's `[^\W_]+`.)
static LETTER_WORD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"[\p{L}\p{N}]+").expect("valid regex"));

pub fn letter_words(text: &str) -> Vec<&str> {
    LETTER_WORD.find_iter(text).map(|m| m.as_str()).collect()
}

/// Python's `str.lower()`.
pub fn lower(s: &str) -> String {
    s.to_lowercase()
}

pub fn meaningful_words(text: &str) -> Vec<&str> {
    letter_words(text)
        .into_iter()
        .filter(|w| !STOPWORDS.contains(lower(w).as_str()))
        .collect()
}

/// The first line of every memory package. A chat where a package was pasted repeats other chats.
pub const PACKAGE_HEADER: &str = "# Memory package: ";

/// How small models *imitate* a tool call in their reply text instead of making one (seen with a 4B model in
/// Jan: "[[recall_search:query=...]]", followed by invented details presented as memory). A chat with such a
/// reply is treated like a lookup chat, so its made-up "recall" never feeds later recalls.
const IMITATION_PATTERNS: [&str; 5] = ["[[{t}", "{t}(", "{t}:", "\"name\": \"{t}\"", "<{t}"];

/// Markup small models put into text: imitated tool calls and made-up citations.
static MARKUP: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\[\[[^\[\]\n]{0,300}\]\]").expect("valid regex"));
static SPACES: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[ \t]{2,}").expect("valid regex"));

/// Remove `[[...]]` markup. Returns the cleaned text and how many pieces were removed.
pub fn strip_markup(text: &str) -> (String, usize) {
    let n = MARKUP.find_iter(text).count();
    let cleaned = MARKUP.replace_all(text, "");
    let squeezed = SPACES.replace_all(&cleaned, " ");
    (text::strip(&squeezed).to_string(), n)
}

fn like_escape_underscore(s: &str) -> String {
    s.replace('_', "\\_")
}

fn in_list(n: usize) -> String {
    vec!["?"; n].join(", ")
}

/// A condition for a reply `m` that imitated a recall tool call in its text, with its parameters.
fn imitation_sql(m: &str) -> (String, Vec<Value>) {
    let mut likes = Vec::new();
    let mut params = Vec::new();
    for tool in LOOKUP_TOOLS {
        for pattern in IMITATION_PATTERNS {
            likes.push(format!("{m}.content LIKE ? ESCAPE '\\'"));
            params.push(Value::Text(format!(
                "%{}%",
                like_escape_underscore(&pattern.replace("{t}", tool))
            )));
        }
    }
    (likes.join(" OR "), params)
}

/// A condition for a message `m` that is a reply in one of Frazy's own chats (`c`) which called a recall tool or
/// imitated such a call, with its parameters. It repeats other chats.
pub(crate) fn lookup_reply_sql(m: &str, c: &str) -> (String, Vec<Value>) {
    let (likes, imitations) = imitation_sql(m);
    let mut params: Vec<Value> = LOOKUP_TOOLS
        .iter()
        .map(|t| Value::Text((*t).into()))
        .collect();
    params.extend(imitations);
    let sql = format!(
        "({c}.source = '{FRAZY}' AND {m}.role = 'assistant' AND (EXISTS (SELECT 1 FROM \
         json_each({m}.metadata, '$.tools_used') t WHERE t.value IN ({})) OR {likes}))",
        in_list(LOOKUP_TOOLS.len())
    );
    (sql, params)
}

/// Which of these messages are questions that Frazy looked up: the user's messages right before such a reply. They
/// match the same words as the original chats, and say less.
fn looked_up_questions(conn: &Connection, hits: &[SearchHit]) -> rusqlite::Result<HashSet<i64>> {
    let ids: Vec<Value> = hits
        .iter()
        .filter(|h| h.source == FRAZY && h.role == "user")
        .map(|h| Value::Integer(h.message_id))
        .collect();
    if ids.is_empty() {
        return Ok(HashSet::new());
    }
    let (looked_up, mut params) = lookup_reply_sql("r", "c");
    let sql = format!(
        "SELECT q.id FROM messages q JOIN conversations c ON c.id = q.conversation_id \
         JOIN messages r ON r.conversation_id = q.conversation_id AND r.superseded_at IS NULL \
         AND r.position = (SELECT MIN(p.position) FROM messages p WHERE p.conversation_id = q.conversation_id \
         AND p.superseded_at IS NULL AND p.position > q.position) \
         WHERE {looked_up} AND q.id IN ({})",
        in_list(ids.len())
    );
    params.extend(ids);
    let mut stmt = conn.prepare_cached(&sql)?;
    let rows = stmt.query_map(rusqlite::params_from_iter(params.iter()), |r| r.get(0))?;
    rows.collect()
}

/// Which of these chats (or all, if `ids` is None) are lookup chats: a reply called one of ChatRecall's recall
/// tools or imitated such a call in its text, or a memory package was pasted in. Importers record tool names
/// (never inputs or outputs) in message metadata as `tools_used`. Never Frazy's own chats: one goes on about many
/// things, so only its replies that looked something up are left out (`lookup_reply_sql`).
pub fn lookup_chat_ids(
    conn: &Connection,
    ids: Option<&BTreeSet<i64>>,
) -> rusqlite::Result<BTreeSet<i64>> {
    if let Some(ids) = ids
        && ids.is_empty()
    {
        return Ok(BTreeSet::new());
    }
    let called = format!(
        "SELECT m.conversation_id FROM messages m, json_each(m.metadata, '$.tools_used') t \
         WHERE m.superseded_at IS NULL AND t.value IN ({})",
        in_list(LOOKUP_TOOLS.len())
    );
    let (likes, imitation_params) = imitation_sql("m");
    let imitated = format!(
        "SELECT m.conversation_id FROM messages m WHERE m.superseded_at IS NULL AND m.role = 'assistant' AND ({likes})"
    );
    let in_ids = ids
        .map(|ids| format!(" AND m.conversation_id IN ({})", in_list(ids.len())))
        .unwrap_or_default();
    let pasted = "SELECT m.conversation_id FROM messages m WHERE m.superseded_at IS NULL AND m.content LIKE ? ESCAPE '\\'";
    let sql = format!(
        "SELECT id FROM conversations WHERE source <> '{FRAZY}' AND id IN \
         ({called}{in_ids} UNION {imitated}{in_ids} UNION {pasted}{in_ids})"
    );
    let id_params: Vec<Value> = ids
        .map(|ids| ids.iter().map(|i| Value::Integer(*i)).collect())
        .unwrap_or_default();
    let mut params: Vec<Value> = LOOKUP_TOOLS
        .iter()
        .map(|t| Value::Text((*t).into()))
        .collect();
    params.extend(id_params.iter().cloned());
    params.extend(imitation_params);
    params.extend(id_params.iter().cloned());
    params.push(Value::Text(format!(
        "%{}%",
        like_escape_underscore(PACKAGE_HEADER).replace('%', "\\%")
    )));
    params.extend(id_params);
    let mut stmt = conn.prepare_cached(&sql)?;
    let rows = stmt.query_map(rusqlite::params_from_iter(params.iter()), |r| r.get(0))?;
    rows.collect()
}

/// What recall leaves out, so that a question doesn't find itself.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Skip {
    Nothing,
    /// Messages from this time (ms) on: a guess, for callers that can't tell which chat is being asked in.
    Since(i64),
    /// The chat being asked in (its archive ID), old messages and all. Other chats are found however new they are.
    Chat(i64),
}

impl From<Option<i64>> for Skip {
    fn from(created_before: Option<i64>) -> Self {
        created_before.map_or(Skip::Nothing, Skip::Since)
    }
}

/// Chats that are probably being asked in right now. The apps save the question before the model calls a tool,
/// and Jan titles a new chat after it, so "give me my garden chat" would otherwise find itself.
pub fn current_chat_ids(conn: &Connection, since: i64) -> rusqlite::Result<BTreeSet<i64>> {
    let mut stmt = conn.prepare_cached(
        "SELECT m.conversation_id FROM messages m WHERE m.superseded_at IS NULL AND m.role = 'user' AND (\
           (m.created_at IS NOT NULL AND m.created_at >= ?)\
           OR (m.created_at IS NULL AND m.first_seen_at >= ? AND m.position = (SELECT MAX(p.position)\
               FROM messages p WHERE p.conversation_id = m.conversation_id AND p.superseded_at IS NULL)))",
    )?;
    let rows = stmt.query_map([since, since], |r| r.get(0))?;
    rows.collect()
}

/// How many of `words` each chat contains anywhere in its current messages (with the same word matching as
/// search, so "clocks" counts for "clock").
pub fn chat_word_counts(
    conn: &Connection,
    words: &[&str],
    chat_ids: &BTreeSet<i64>,
) -> rusqlite::Result<BTreeMap<i64, i64>> {
    let mut counts: BTreeMap<i64, i64> = chat_ids.iter().map(|c| (*c, 0)).collect();
    if chat_ids.is_empty() {
        return Ok(counts);
    }
    let sql = format!(
        "SELECT DISTINCT m.conversation_id FROM messages_fts f JOIN messages m ON m.id = f.rowid \
         WHERE messages_fts MATCH ? AND m.superseded_at IS NULL AND m.conversation_id IN ({})",
        in_list(chat_ids.len())
    );
    let mut seen = HashSet::new();
    for word in words.iter().map(|w| lower(w)) {
        if !seen.insert(word.clone()) {
            continue;
        }
        let mut params = vec![Value::Text(format!(
            "{{content}} : \"{}\"",
            word.replace('"', "")
        ))];
        params.extend(chat_ids.iter().map(|c| Value::Integer(*c)));
        let mut stmt = conn.prepare_cached(&sql)?;
        let ids: Vec<i64> = stmt
            .query_map(rusqlite::params_from_iter(params.iter()), |r| r.get(0))?
            .collect::<rusqlite::Result<_>>()?;
        for cid in ids {
            *counts.entry(cid).or_insert(0) += 1;
        }
    }
    Ok(counts)
}

/// Each chat's best match first (in rank order), then the rest. Keeps one chat that repeats the search words
/// many times from filling every place.
pub fn one_per_chat_first(hits: Vec<SearchHit>) -> Vec<SearchHit> {
    let mut firsts = Vec::new();
    let mut rest = Vec::new();
    let mut seen = HashSet::new();
    for h in hits {
        if seen.insert(h.conversation_id) {
            firsts.push(h);
        } else {
            rest.push(h);
        }
    }
    firsts.extend(rest);
    firsts
}

#[derive(Debug, Clone, Default)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct Ranked {
    /// Best first, at most `limit`.
    pub hits: Vec<SearchHit>,
    /// "all", "any" or "all+any".
    #[cfg_attr(feature = "serde", serde(rename = "match"))]
    pub match_: Option<String>,
    /// How the results were found, for the model.
    pub note: String,
    /// The app filter that was actually applied (None: all apps).
    pub app: Option<String>,
    /// An app filter found nothing, so all apps were searched.
    pub app_fell_back: bool,
    /// Lookup chats among the results.
    pub lookups: BTreeSet<i64>,
    /// Lookup chats left out because originals exist.
    pub collapsed: Vec<i64>,
}

/// Python's `seq[:n]`, including negative `n`.
fn python_cut<T>(mut v: Vec<T>, n: i64) -> Vec<T> {
    let len = v.len() as i64;
    let keep = if n < 0 { (len + n).max(0) } else { n.min(len) };
    v.truncate(keep as usize);
    v
}

/// Find and order messages for `query`. `originals_only` drops lookup chats entirely (memory packages);
/// otherwise they're only returned when nothing else matches (recall_search).
pub fn rank(
    conn: &Connection,
    query: &str,
    limit: i64,
    app: Option<&str>,
    skip: Skip,
    snippet_words: i64,
    originals_only: bool,
) -> rusqlite::Result<Ranked> {
    let (created_before, except_chat) = match skip {
        Skip::Nothing => (None, None),
        Skip::Since(ms) => (Some(ms), None),
        Skip::Chat(id) => (None, Some(id)),
    };
    let run = |text: &str, any_words: bool, source: Option<&str>| {
        search::search(
            conn,
            text,
            &search::Options {
                source: source.map(str::to_owned),
                any_words,
                snippet_words,
                marks: (String::new(), String::new()),
                created_before,
                except_chat,
                exclude_incognito: true,
                exclude_lookup_replies: true,
                limit: (limit * 4).max(40), // a pool to group by chat and drop lookups from, then cut
                ..Default::default()
            },
        )
    };
    let find = |source: Option<&str>| -> rusqlite::Result<(Vec<SearchHit>, String, String)> {
        let hits = run(query, false, source)?;
        if !hits.is_empty() {
            return Ok((hits, String::new(), "all".into()));
        }
        // Models often pass whole sentences. Fall back to messages containing any of the meaningful words; BM25
        // still ranks messages with more (and rarer) words first.
        let words = meaningful_words(query);
        if !words.is_empty() && letter_words(query).len() > 1 {
            let hits = run(&words.join(" "), true, source)?;
            if !hits.is_empty() {
                return Ok((
                    hits,
                    "No message contained all the words, so these contain some of them.\n".into(),
                    "any".into(),
                ));
            }
            return Ok((Vec::new(), String::new(), "any".into()));
        }
        Ok((Vec::new(), String::new(), "all".into()))
    };

    let mut out = Ranked {
        app: app.map(str::to_owned),
        ..Default::default()
    };
    let (mut hits, note, m) = find(app)?;
    out.note = note;
    out.match_ = Some(m);
    if hits.is_empty()
        && let Some(a) = app
        && !a.is_empty()
    {
        // Small models set the app filter without being asked. Don't let it hide the answer.
        let (h, note, m) = find(None)?;
        hits = h;
        out.note = note;
        out.match_ = Some(m);
        if !hits.is_empty() {
            out.note = format!(
                "Nothing matched in {} app chats, so these are from all apps.\n{}",
                text::app_name(a),
                out.note
            );
            out.app = None;
            out.app_fell_back = true;
        }
    }
    if hits.is_empty() {
        return Ok(out);
    }

    let cids = |hs: &[SearchHit]| {
        hs.iter()
            .map(|h| h.conversation_id)
            .collect::<BTreeSet<_>>()
    };
    let mut lookups = lookup_chat_ids(conn, Some(&cids(&hits)))?;
    let words = meaningful_words(query);
    let full_originals: Vec<SearchHit> = hits
        .iter()
        .filter(|h| !lookups.contains(&h.conversation_id))
        .cloned()
        .collect();
    let mut partial: HashSet<i64> = HashSet::new(); // message IDs that contain only some of the words
    if out.match_.as_deref() == Some("all")
        && words.len() > 1
        && (full_originals.len() as i64) < limit
    {
        // Fill the remaining places with messages containing some of the words. Order: all words, then some
        // words; original chats before lookups.
        let seen: HashSet<i64> = hits.iter().map(|h| h.message_id).collect();
        let extra: Vec<SearchHit> = run(&words.join(" "), true, out.app.as_deref())?
            .into_iter()
            .filter(|h| !seen.contains(&h.message_id))
            .collect();
        lookups.extend(lookup_chat_ids(conn, Some(&cids(&extra)))?);
        let extra_originals: Vec<SearchHit> = extra
            .iter()
            .filter(|h| !lookups.contains(&h.conversation_id))
            .cloned()
            .collect();
        if !extra_originals.is_empty() {
            out.match_ = Some("all+any".into());
            partial = extra.iter().map(|h| h.message_id).collect();
            let full_lookups: Vec<SearchHit> = hits
                .iter()
                .filter(|h| lookups.contains(&h.conversation_id))
                .cloned()
                .collect();
            let extra_lookups: Vec<SearchHit> = extra
                .iter()
                .filter(|h| lookups.contains(&h.conversation_id))
                .cloned()
                .collect();
            out.note.push_str(if full_originals.is_empty() {
                "Only earlier lookups contained all the words, so original chats containing some of them come first.\n"
            } else {
                "Messages containing all the words come first, then messages containing some of them.\n"
            });
            hits = full_originals
                .into_iter()
                .chain(extra_originals)
                .chain(full_lookups)
                .chain(extra_lookups)
                .collect();
        }
    }
    let originals: Vec<SearchHit> = hits
        .iter()
        .filter(|h| !lookups.contains(&h.conversation_id))
        .cloned()
        .collect();
    if !originals.is_empty() || originals_only {
        // Small models pick lookup chats by their tempting titles even when labeled, so when original chats were
        // found, lookups are only named, not returned.
        let mut seen = HashSet::new();
        out.collapsed = hits
            .iter()
            .filter(|h| lookups.contains(&h.conversation_id) && seen.insert(h.conversation_id))
            .map(|h| h.conversation_id)
            .collect();
        hits = originals;
    }
    let in_hits = cids(&hits);
    out.lookups = lookups.intersection(&in_hits).copied().collect();
    let asked = looked_up_questions(conn, &hits)?;
    let (asked, hits): (Vec<SearchHit>, Vec<SearchHit>) = hits
        .into_iter()
        .partition(|h| asked.contains(&h.message_id));
    // Order: messages with all the words (each chat's best first), then more from those same chats, then other
    // chats' messages with some of the words. Questions that were looked up come last.
    let full: Vec<SearchHit> = hits
        .iter()
        .filter(|h| !partial.contains(&h.message_id))
        .cloned()
        .collect();
    let full_chats = cids(&full);
    let more_same: Vec<SearchHit> = hits
        .iter()
        .filter(|h| partial.contains(&h.message_id) && full_chats.contains(&h.conversation_id))
        .cloned()
        .collect();
    let others: Vec<SearchHit> = hits
        .iter()
        .filter(|h| partial.contains(&h.message_id) && !full_chats.contains(&h.conversation_id))
        .cloned()
        .collect();
    let ordered: Vec<SearchHit> = one_per_chat_first(full)
        .into_iter()
        .chain(more_same)
        .chain(others)
        .chain(asked)
        .collect();
    out.hits = python_cut(ordered, limit);
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn words_and_markup() {
        assert_eq!(
            meaningful_words("What was the Garden_Party plan?"),
            ["Garden", "Party", "plan"]
        );
        assert_eq!(
            strip_markup("a [[recall_search:query=x]]  b [[cite:y]]"),
            ("a b".to_string(), 2)
        );
        assert_eq!(python_cut(vec![1, 2, 3], -1), [1, 2]);
    }
}
