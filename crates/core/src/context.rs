// SPDX-License-Identifier: AGPL-3.0-only
//! Memory packages: the most relevant parts of saved chats on one topic, within a size budget.
//!
//! Used by the `recall_context` tool and `chatrecall context`. Built with the same rules as search (`recall`):
//! * original chats only: lookup chats (retellings by a model) and incognito chats are left out;
//! * each chat's best part first, then more from the same chats, then other chats;
//! * a matching message travels with its neighbor, so a question comes with its answer;
//! * breadth first: every matching chat gets its best part (the user's words whole, a long reply cut to a fair
//!   share), then the room left goes to more detail, so one chat's long code can't crowd out the others;
//! * when some chats contain the whole topic, chats sharing only one of its words are left out.
//!
//! Sizes are in tokens, the units models count text in, estimated as characters ÷ 4.

use std::collections::hash_map::Entry;
use std::collections::{BTreeMap, BTreeSet, HashMap};

use rusqlite::Connection;

use crate::archive;
use crate::models::{StoredConversation, StoredMessage};
use crate::packages::{self, SavedPackage, tokens};
use crate::recall::{self, PACKAGE_HEADER, lower, meaningful_words};
use crate::text;

pub const DEFAULT_BUDGET: i64 = 2_000;
pub const MIN_BUDGET: i64 = 300;
pub const MAX_BUDGET: i64 = 8_000;
pub const ROLE_LABELS: [(&str, &str); 4] = [
    ("user", "User"),
    ("assistant", "Assistant"),
    ("system", "System prompt"),
    ("tool", "Tool output"),
];
/// Don't cut a message to less than this many tokens.
const MIN_CUT: i64 = 80;
/// Pass 1 gives each chat at least about this many tokens, so it stays useful.
const CHAT_SHARE: i64 = 250;
const CUT_NOTE: &str = " …(cut to fit the budget)";

#[derive(Debug, Clone, Default, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct Package {
    pub topic: String,
    pub budget: i64,
    pub text: String,
    pub tokens: i64,
    /// Chat IDs included, in order.
    pub chats: Vec<i64>,
    /// Messages included (whole or cut).
    pub messages: i64,
    /// Matching chats that didn't fit.
    pub left_out: Vec<i64>,
    pub lookups_left_out: i64,
    /// Saved packages included, by name.
    pub saved: Vec<String>,
}

impl Package {
    pub fn empty(&self) -> bool {
        self.chats.is_empty() && self.saved.is_empty()
    }
}

#[derive(Debug)]
pub enum Error {
    Archive(archive::Error),
    Packages(packages::Error),
    Sqlite(rusqlite::Error),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Error::Archive(e) => write!(f, "{e}"),
            Error::Packages(e) => write!(f, "{e}"),
            Error::Sqlite(e) => write!(f, "{e}"),
        }
    }
}

impl std::error::Error for Error {}

impl From<archive::Error> for Error {
    fn from(e: archive::Error) -> Self {
        Error::Archive(e)
    }
}
impl From<packages::Error> for Error {
    fn from(e: packages::Error) -> Self {
        Error::Packages(e)
    }
}
impl From<rusqlite::Error> for Error {
    fn from(e: rusqlite::Error) -> Self {
        Error::Sqlite(e)
    }
}

pub fn role_label(role: &str) -> &str {
    ROLE_LABELS
        .iter()
        .find(|(r, _)| *r == role)
        .map(|(_, l)| *l)
        .unwrap_or(role)
}

fn date(ms: Option<i64>) -> Option<String> {
    ms.filter(|m| *m != 0)
        .map(|m| text::local_time(m, "%Y-%m-%d %H:%M"))
}

/// `conv.updated_at or conv.created_at or conv.first_seen_at` (0 counts as missing, as in Python).
fn when(c: &StoredConversation) -> i64 {
    c.updated_at
        .filter(|v| *v != 0)
        .or(c.created_at.filter(|v| *v != 0))
        .unwrap_or(c.first_seen_at)
}

fn chat_heading(c: &StoredConversation) -> String {
    let app = text::app_name(&c.source);
    let where_ = match date(Some(when(c))) {
        Some(d) => format!("{app} app, {d}"),
        None => format!("{app} app"),
    };
    let title = c
        .title
        .as_deref()
        .filter(|t| !t.is_empty())
        .unwrap_or("(untitled)");
    format!("## Chat {}: \"{}\" ({})", c.id, title, where_)
}

fn line(m: &StoredMessage, text: Option<&str>) -> String {
    format!(
        "{}: {}",
        role_label(&m.role),
        text::strip(text.unwrap_or(&m.content))
    )
}

/// Assemble a package for `topic` that fits `budget` tokens (clamped to MIN..MAX_BUDGET).
///
/// Saved packages about the topic come in too: trusted ones (the user's, or approved) first, then the chats, then
/// a model's unchecked packages at the end if there's room, labeled as such.
pub fn build_package(
    conn: &Connection,
    topic: &str,
    budget: i64,
    app: Option<&str>,
    created_before: Option<i64>,
    include_saved: bool,
) -> Result<Package, Error> {
    let budget = budget.clamp(MIN_BUDGET, MAX_BUDGET);
    let mut r = recall::rank(conn, topic, 80, app, created_before, 32, true)?;
    let mut words: Vec<String> = Vec::new();
    for w in meaningful_words(topic) {
        let w = lower(w);
        if !words.contains(&w) {
            words.push(w);
        }
    }
    if matches!(r.match_.as_deref(), Some("all") | Some("all+any")) && words.len() >= 2 {
        // Some chats are about the whole topic, so leave out chats that only share a word with it: the others need
        // most of its words somewhere in the chat (all of two, all but one of more).
        let need = if words.len() == 2 {
            words.len()
        } else {
            words.len() - 1
        } as i64;
        let ids: BTreeSet<i64> = r.hits.iter().map(|h| h.conversation_id).collect();
        let refs: Vec<&str> = words.iter().map(String::as_str).collect();
        let counts = recall::chat_word_counts(conn, &refs, &ids)?;
        r.hits
            .retain(|h| counts.get(&h.conversation_id).copied().unwrap_or(0) >= need);
    }
    let mut pkg = Package {
        topic: topic.to_string(),
        budget,
        lookups_left_out: r.collapsed.len() as i64,
        ..Default::default()
    };
    let header = format!(
        "{PACKAGE_HEADER}\"{topic}\"\nBackground from the user's earlier chats, saved by ChatRecall. It's what was said \
         at the time, which may have changed since. Chats are listed oldest first, so the last one is the most recent."
    );
    let mut convs: HashMap<i64, StoredConversation> = HashMap::new();
    let mut msgs: HashMap<i64, Vec<StoredMessage>> = HashMap::new();
    // chat -> {message index: text (None = whole)}
    let mut chosen: HashMap<i64, BTreeMap<usize, Option<String>>> = HashMap::new();
    let mut order: Vec<i64> = Vec::new(); // chats in the order they were first included
    let mut used = tokens(&header) + 40; // room for the footer
    let saved = if include_saved {
        packages::for_topic(conn, topic)?
    } else {
        Vec::new()
    };
    let (trusted, unchecked): (Vec<SavedPackage>, Vec<SavedPackage>) =
        saved.into_iter().partition(|p| p.trusted());
    let mut saved_parts: Vec<String> = Vec::new();
    let mut late_parts: Vec<String> = Vec::new();

    let saved_section = |p: &SavedPackage, room: i64| -> Option<String> {
        let heading = format!("## Saved package: \"{}\" ({})", p.name, p.label());
        let body = text::strip(&p.body);
        let full = format!("{heading}\n\n{body}");
        if tokens(&full) + 2 <= room {
            return Some(full);
        }
        if room - tokens(&heading) >= MIN_CUT {
            let n = ((room - tokens(&heading)) * 4 - 60).max(0) as usize;
            return Some(format!(
                "{heading}\n\n{}{CUT_NOTE}",
                text::rstrip(text::prefix(body, n))
            ));
        }
        None
    };

    for p in &trusted {
        if let Some(section) = saved_section(p, budget - used) {
            used += tokens(&section) + 2;
            saved_parts.push(section);
            pkg.saved.push(p.name.clone());
        }
    }

    let mut matched: Vec<i64> = Vec::new(); // every chat with a match, in rank order
    let mut units: Vec<(i64, Vec<usize>)> = Vec::new(); // (chat, message indexes): a match and its neighbor
    for hit in &r.hits {
        let cid = hit.conversation_id;
        if let Entry::Vacant(slot) = msgs.entry(cid) {
            let Some(conv) = archive::get_conversation_by_id(conn, cid)? else {
                continue;
            };
            convs.insert(cid, conv);
            slot.insert(archive::messages(conn, cid, false)?);
        }
        let chat = &msgs[&cid];
        let Some(idx) = chat.iter().position(|m| m.id == hit.message_id) else {
            continue;
        };
        if !matched.contains(&cid) {
            matched.push(cid);
        }
        // The matching message and its neighbor: a question with its answer, an answer with its question.
        let mut unit = vec![idx];
        if chat[idx].role == "user" && idx + 1 < chat.len() && chat[idx + 1].role != "user" {
            unit.push(idx + 1);
        } else if chat[idx].role != "user" && idx > 0 && chat[idx - 1].role == "user" {
            unit.insert(0, idx - 1);
        }
        let covered = units
            .iter()
            .any(|(c, u)| *c == cid && unit.iter().all(|i| u.contains(i)));
        if !covered {
            units.push((cid, unit));
        }
    }

    let cost =
        |msgs: &HashMap<i64, Vec<StoredMessage>>, cid: i64, i: usize, text: Option<&str>| -> i64 {
            tokens(&line(&msgs[&cid][i], text)) + 1
        };
    let cut = |msgs: &HashMap<i64, Vec<StoredMessage>>,
               cid: i64,
               i: usize,
               room: i64|
     -> Option<String> {
        if room < MIN_CUT {
            return None;
        }
        let n = (room * 4 - 60).max(0) as usize;
        Some(format!(
            "{}{CUT_NOTE}",
            text::rstrip(text::prefix(text::strip(&msgs[&cid][i].content), n))
        ))
    };
    let heading_cost = |chosen: &HashMap<i64, BTreeMap<usize, Option<String>>>,
                        convs: &HashMap<i64, StoredConversation>,
                        cid: i64| {
        if chosen.contains_key(&cid) {
            0
        } else {
            tokens(&chat_heading(&convs[&cid])) + 2
        }
    };
    let take = |chosen: &mut HashMap<i64, BTreeMap<usize, Option<String>>>,
                order: &mut Vec<i64>,
                cid: i64,
                i: usize,
                t: Option<String>| {
        chosen.entry(cid).or_default().insert(i, t);
        if !order.contains(&cid) {
            order.push(cid);
        }
    };

    // Pass 1, breadth: every matching chat (best first) gets its best piece, the user's words whole and the reply
    // cut to a fair share, so one chat's long answers can't crowd out the decisions made in the others.
    let firsts: Vec<Vec<usize>> = matched
        .iter()
        .map(|cid| {
            units
                .iter()
                .find(|(c, _)| c == cid)
                .map(|(_, u)| u.clone())
                .unwrap_or_default()
        })
        .collect();
    let room = budget - used;
    let count = (matched.len() as i64)
        .min(room.div_euclid(CHAT_SHARE))
        .max(1);
    for (n, (cid, unit)) in matched
        .iter()
        .take(count.max(0) as usize)
        .zip(firsts.iter())
        .enumerate()
    {
        let cid = *cid;
        let share = (budget - used).div_euclid(count - n as i64);
        let mut spend = heading_cost(&chosen, &convs, cid);
        let mut plan: Vec<(usize, Option<String>)> = Vec::new();
        let mut sorted = unit.clone();
        sorted.sort_by_key(|i| msgs[&cid][*i].role != "user"); // the user's words first (stable)
        for i in sorted {
            let left = share - spend;
            if cost(&msgs, cid, i, None) <= left {
                plan.push((i, None));
                spend += cost(&msgs, cid, i, None);
            } else if let Some(t) = cut(&msgs, cid, i, left) {
                spend += cost(&msgs, cid, i, Some(&t));
                plan.push((i, Some(t)));
            }
        }
        if !plan.is_empty() && used + spend <= budget {
            for (i, t) in plan {
                take(&mut chosen, &mut order, cid, i, t);
            }
            used += spend;
        }
    }

    // Pass 2, depth: in rank order, finish the cut messages and add more pieces, whole while they fit, then one
    // last cut with whatever room is left.
    for (cid, unit) in &units {
        let cid = *cid;
        for &i in unit {
            let room = budget - used;
            if room < MIN_CUT {
                break;
            }
            let current: Option<Option<String>> = chosen.get(&cid).and_then(|c| c.get(&i)).cloned();
            if let Some(current) = current {
                let Some(current_text) = current else {
                    continue;
                }; // already whole
                let have = cost(&msgs, cid, i, Some(&current_text));
                if cost(&msgs, cid, i, None) - have <= room {
                    take(&mut chosen, &mut order, cid, i, None);
                    used += cost(&msgs, cid, i, None) - have;
                } else if let Some(t) = cut(&msgs, cid, i, have + room)
                    && text::len(&t) > text::len(&current_text)
                {
                    used += cost(&msgs, cid, i, Some(&t)) - have;
                    take(&mut chosen, &mut order, cid, i, Some(t));
                }
                continue;
            }
            let heading = heading_cost(&chosen, &convs, cid);
            if heading + cost(&msgs, cid, i, None) <= room {
                used += heading + cost(&msgs, cid, i, None);
                take(&mut chosen, &mut order, cid, i, None);
            } else if let Some(t) = cut(&msgs, cid, i, room - heading) {
                used += heading + cost(&msgs, cid, i, Some(&t));
                take(&mut chosen, &mut order, cid, i, Some(t));
            }
        }
    }

    for p in &unchecked {
        // A model's unchecked packages: only after the chats, and only if there's room.
        if let Some(section) = saved_section(p, budget - used) {
            used += tokens(&section) + 2;
            late_parts.push(section);
            pkg.saved.push(p.name.clone());
        }
    }

    pkg.left_out = matched
        .iter()
        .copied()
        .filter(|c| !chosen.contains_key(c))
        .collect();
    if order.is_empty() && pkg.saved.is_empty() {
        pkg.text = format!("No saved chats match \"{topic}\". Try other keywords or fewer words.");
        if pkg.lookups_left_out != 0 {
            pkg.text
                .push_str(" (Only earlier lookups matched, and packages leave those out.)");
        }
        pkg.tokens = tokens(&pkg.text);
        return Ok(pkg);
    }

    // Chosen by relevance, shown in time order: the package reads as the project's history and ends with the
    // latest word.
    order.sort_by_key(|cid| (when(&convs[cid]), *cid));
    let mut parts: Vec<String> = vec![header];
    parts.extend(saved_parts);
    for cid in &order {
        let chat = &msgs[cid];
        let mut lines = vec![chat_heading(&convs[cid])];
        let mut last: Option<usize> = None;
        for (i, t) in &chosen[cid] {
            if let Some(l) = last
                && *i > l + 1
            {
                lines.push("…".into());
            }
            lines.push(line(&chat[*i], t.as_deref()));
            last = Some(*i);
        }
        parts.push(lines.join("\n\n"));
        pkg.messages += chosen[cid].len() as i64;
    }
    parts.extend(late_parts);
    let mut notes = Vec::new();
    if !pkg.left_out.is_empty() {
        let shown: Vec<String> = pkg.left_out.iter().take(8).map(i64::to_string).collect();
        let ids = shown.join(", ") + if pkg.left_out.len() > 8 { ", …" } else { "" };
        let n = pkg.left_out.len();
        notes.push(format!(
            "Not included, to stay within {budget} tokens: {n} more matching chat{} (chat {ids}).",
            if n != 1 { "s" } else { "" }
        ));
    }
    if pkg.lookups_left_out != 0 {
        let n = pkg.lookups_left_out;
        notes.push(format!(
            "Left out {n} earlier lookup chat{}, which only repeat other chats.",
            if n != 1 { "s" } else { "" }
        ));
    }
    if !notes.is_empty() {
        let footer = format!("---\n{}", notes.join("\n"));
        let mut with = parts.clone();
        with.push(footer.clone());
        if tokens(&with.join("\n\n")) <= budget {
            parts.push(footer);
        }
    }
    pkg.text = parts.join("\n\n") + "\n";
    pkg.tokens = tokens(&pkg.text);
    pkg.chats = order;
    Ok(pkg)
}
