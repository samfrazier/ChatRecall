// SPDX-License-Identifier: AGPL-3.0-only
//! The recall tools offered to chat models, written for small local models: their names, descriptions, input
//! schemas, and the text each one returns. The MCP server and the app both offer them from here.
//!
//! Results are plain readable text (small models handle it better than JSON), capped well below the host app's
//! limit (Jan cuts tool output at 40,000 characters). Lessons from testing with a 4B model in Jan shaped the
//! wording: name the trigger phrases, say "the Jan app" (not "Jan", which reads as the month), don't wrap matches
//! in brackets (models quote them), and don't trust an app filter blindly.
//!
//! A call runs in two parts: [`prepare`] checks the arguments without the archive, then [`run`] does the work.
//! `recall_info` describes the computer the archive is on, so each front end answers it itself.

use std::collections::BTreeSet;
use std::fmt;
use std::io::{self, Write as _};
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use regex::Regex;
use rusqlite::Connection;

use crate::archive;
use crate::context::{self, DEFAULT_BUDGET, MAX_BUDGET, MIN_BUDGET};
use crate::copies;
use crate::export;
use crate::json::Json;
use crate::models::{ConversationSummary, StoredConversation, is_incognito};
use crate::packages::{self, MODEL_MAX_TOKENS, SavedPackage, tokens};
use crate::paths::normalize;
use crate::recall::{self, Skip, current_chat_ids, letter_words, lookup_chat_ids, lower};
use crate::search::{self, SearchHit};
use crate::text::{self, app_name, py_repr};

pub const DEFAULT_MAX_CHARS: i64 = 20_000;
/// The apps whose chats ChatRecall imports. The tools name them, unless [`Context::apps`] says otherwise.
pub const APPS: [&str; 2] = ["jan", "lmstudio"];
/// The source of the chats that the Frazy app writes itself.
pub const FRAZY: &str = "frazy";
/// [`Context::apps`] for the tools inside Frazy: its own chats, and those imported into it.
pub const FRAZY_APPS: [&str; 3] = [FRAZY, "jan", "lmstudio"];
pub const SEARCH_DEFAULT_LIMIT: i64 = 10;
pub const SEARCH_MAX_LIMIT: i64 = 50;
pub const LIST_DEFAULT_LIMIT: i64 = 20;
pub const LIST_MAX_LIMIT: i64 = 100;
pub const READ_DEFAULT_MESSAGES: i64 = 40;
pub const READ_MAX_MESSAGES: i64 = 200;
/// Messages this recent are skipped by search: they're the question being asked right now. Not used when the
/// chat being asked in is known ([`Context::current_chat`]).
pub const RECENT_MS: i64 = 120_000;

/// Offered unless the user says otherwise. All of them only read.
pub const ALL_TOOLS: [&str; 5] = [
    "recall_search",
    "recall_list",
    "recall_conversation",
    "recall_context",
    "recall_info",
];
/// Tools that change something: only offered when the user names them.
pub const OPT_IN_TOOLS: [&str; 2] = ["recall_save", "recall_export"];
pub const KNOWN_TOOLS: [&str; 7] = [
    "recall_search",
    "recall_list",
    "recall_conversation",
    "recall_context",
    "recall_info",
    "recall_save",
    "recall_export",
];

/// Chats in which the model called ChatRecall's own tools are "lookup chats": their answers repeat other chats.
/// They stay saved and searchable, but originals come first so recall doesn't build answers on answers.
pub const LOOKUP_LABEL: &str = "a lookup of earlier chats";
pub const EXPORTS_FOLDER_NAME: &str = "exports";
/// Speaker labels as the model should read them ("You" would be ambiguous to a model).
pub const ROLE_LABELS: [(&str, &str); 4] = context::ROLE_LABELS;

fn role_label(role: &str) -> &str {
    ROLE_LABELS
        .iter()
        .find(|(r, _)| *r == role)
        .map(|(_, l)| *l)
        .unwrap_or(role)
}

/// What the tools need to know about where they run.
#[derive(Debug, Clone)]
pub struct Context {
    /// The tools that are on (descriptions point between them).
    pub enabled: Vec<String>,
    /// The time of the call, in milliseconds.
    pub now_ms: i64,
    pub max_chars: i64,
    /// The archive's path: exports go next to it.
    pub db_path: Option<PathBuf>,
    /// The app that connected, recorded with saved packages.
    pub client: Option<String>,
    /// Allowing recall_save in the app's approval prompt is the user's approval.
    pub trust_saves: bool,
    /// The apps that the descriptions name and the `app` filter takes: [`APPS`] or [`FRAZY_APPS`]. Chats from any
    /// other source are found all the same.
    pub apps: &'static [&'static str],
    /// The chat being asked in (its archive ID), if the caller knows it: all of it is left out of recall, since the
    /// model can see it already. None: whatever was written in the last [`RECENT_MS`] is taken for the question.
    pub current_chat: Option<i64>,
}

impl Context {
    /// The tools in `enabled` are on; `now_ms` is the time of the call in Unix milliseconds. Unless
    /// `current_chat` is set, it decides which chat counts as the question being asked right now (left out of
    /// recall), so it must be the real time of the call: make a new context per call, or set `now_ms` before each
    /// one.
    pub fn new(enabled: &[&str], now_ms: i64) -> Self {
        Context {
            enabled: enabled.iter().map(|s| s.to_string()).collect(),
            now_ms,
            max_chars: DEFAULT_MAX_CHARS,
            db_path: None,
            client: None,
            trust_saves: false,
            apps: &APPS,
            current_chat: None,
        }
    }

    /// What a search leaves out: the chat being asked in, or the newest messages if that isn't known.
    fn skip(&self) -> Skip {
        self.current_chat
            .map_or(Skip::Since(self.now_ms - RECENT_MS), Skip::Chat)
    }

    /// The chats being asked in right now.
    fn current_chats(&self, conn: &Connection) -> rusqlite::Result<BTreeSet<i64>> {
        match self.current_chat {
            Some(id) => Ok(BTreeSet::from([id])),
            None => current_chat_ids(conn, self.now_ms - RECENT_MS),
        }
    }

    /// The apps as a description names them ("the Jan app", since a bare "Jan" reads as the month), the last one
    /// after `and`.
    fn app_list(&self, and: &str) -> String {
        let names: Vec<String> = self
            .apps
            .iter()
            .map(|a| match *a {
                "lmstudio" => app_name(a).to_string(),
                a => format!("the {} app", app_name(a)),
            })
            .collect();
        match names.split_last() {
            Some((last, [])) => last.clone(),
            Some((last, others)) => format!("{}{and}{last}", others.join(", ")),
            None => "every app".to_string(),
        }
    }

    pub fn has(&self, tool: &str) -> bool {
        self.enabled.iter().any(|t| t == tool)
    }
}

/// What a tool call did, for the usage log. Never holds query text or results.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct CallStats {
    pub results: i64,
    pub query_chars: i64,
    pub match_: Option<String>,
}

#[derive(Debug)]
pub enum Error {
    /// A problem the model can fix (bad arguments, nothing found): shown to it as an error result.
    Tool(String),
    UnknownTool(String),
    Sqlite(rusqlite::Error),
    Archive(archive::Error),
    Context(context::Error),
    Packages(packages::Error),
    Io(io::Error),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Tool(m) => f.write_str(m),
            Error::UnknownTool(name) => write!(f, "unknown tool {name}"),
            Error::Sqlite(e) => e.fmt(f),
            Error::Archive(e) => e.fmt(f),
            Error::Context(e) => e.fmt(f),
            Error::Packages(e) => e.fmt(f),
            Error::Io(e) => e.fmt(f),
        }
    }
}

impl std::error::Error for Error {}

macro_rules! from_err {
    ($from:ty, $variant:ident) => {
        impl From<$from> for Error {
            fn from(e: $from) -> Self {
                Error::$variant(e)
            }
        }
    };
}
from_err!(rusqlite::Error, Sqlite);
from_err!(archive::Error, Archive);
from_err!(context::Error, Context);
from_err!(io::Error, Io);

pub type Result<T> = std::result::Result<T, Error>;

fn tool_err<T>(message: impl Into<String>) -> Result<T> {
    Err(Error::Tool(message.into()))
}

// ---------------------------------------------------------------------------------------------- arguments
fn get<'a>(args: &'a Json, name: &str) -> Option<&'a Json> {
    args.get(name)
}

/// A whole number, clamped to lo..hi. Small models sometimes send numbers as text, or as 3.0.
fn int_arg(args: &Json, name: &str, default: i64, lo: i64, hi: i64) -> Result<i64> {
    let bad = || {
        tool_err(format!(
            "`{name}` must be a whole number between {lo} and {hi}."
        ))
    };
    let value = match get(args, name) {
        None | Some(Json::Null) => return Ok(default),
        Some(Json::Str(s)) if s.is_empty() => return Ok(default),
        Some(v) => v,
    };
    let clamp = |n: i64| n.clamp(lo, hi.max(lo));
    match value {
        Json::Int(n) => Ok(clamp(*n)),
        Json::BigInt(d) => Ok(if d.starts_with('-') { lo } else { hi.max(lo) }),
        Json::Float(f) if f.is_finite() && f.fract() == 0.0 => Ok(clamp_f(*f, lo, hi)),
        Json::Str(s) => {
            let t = text::strip(s);
            if t.is_empty() || !t.bytes().all(|b| b.is_ascii_digit()) {
                return bad();
            }
            Ok(match t.parse::<i64>() {
                Ok(n) => clamp(n),
                Err(_) => hi.max(lo), // more digits than fit: as big as allowed
            })
        }
        _ => bad(),
    }
}

fn clamp_f(f: f64, lo: i64, hi: i64) -> i64 {
    let hi = hi.max(lo);
    if f <= lo as f64 {
        lo
    } else if f >= hi as f64 {
        hi
    } else {
        f as i64
    }
}

fn app_arg(args: &Json, ctx: &Context) -> Result<Option<&'static str>> {
    let app = get(args, "app");
    if let None | Some(Json::Null) = app {
        return Ok(None);
    }
    if let Some(Json::Str(s)) = app
        && matches!(s.as_str(), "" | "any" | "all")
    {
        return Ok(None);
    }
    let key = match app {
        Some(Json::Str(s)) => Some(lower(s).replace([' ', '_'], "")),
        _ => None,
    };
    match key.and_then(|k| ctx.apps.iter().find(|a| **a == k)) {
        Some(app) => Ok(Some(app)),
        None => tool_err(format!(
            "`app` must be one of: {} (or leave it out to search all apps).",
            ctx.apps.join(", ")
        )),
    }
}

fn str_arg(args: &Json, name: &str) -> Result<Option<String>> {
    match get(args, name) {
        None | Some(Json::Null) => Ok(None),
        Some(Json::Str(s)) if text::strip(s).is_empty() => Ok(None),
        Some(Json::Str(s)) => Ok(Some(text::strip(s).to_string())),
        Some(_) => tool_err(format!("`{name}` must be text.")),
    }
}

/// A non-blank text argument, kept as given.
fn required_text<'a>(args: &'a Json, name: &str) -> Option<&'a str> {
    match get(args, name) {
        Some(Json::Str(s)) if !text::strip(s).is_empty() => Some(s),
        _ => None,
    }
}

static CHAT_ID: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)^[\s\x1c-\x1f]*(?:chat[\s\x1c-\x1f]*#?[\s\x1c-\x1f]*)?([0-9]+)[\s\x1c-\x1f]*$")
        .unwrap()
});

/// A chat ID: a number, or text like "12" or "Chat 12". `Some(None)`: a number too big to be any chat's ID.
fn chat_id_arg(args: &Json) -> Result<Option<i64>> {
    let value = get(args, "id");
    let id = match value {
        Some(Json::Int(n)) => Some(*n),
        Some(Json::BigInt(_)) => None,
        Some(Json::Float(f)) if f.is_finite() && f.fract() == 0.0 => {
            (f.abs() < 9.2e18).then_some(*f as i64)
        }
        Some(Json::Str(s)) if CHAT_ID.is_match(s) => {
            let digits = &CHAT_ID.captures(s).unwrap()[1];
            digits.parse().ok()
        }
        _ => {
            return tool_err(
                "`id` is required: the chat number, e.g. 12 for 'Chat 12' in search results.",
            );
        }
    };
    Ok(id)
}

/// How a chat ID is shown in messages (Python showed the number it was given).
fn shown_id(args: &Json, id: Option<i64>) -> String {
    match (id, get(args, "id")) {
        (Some(n), _) => n.to_string(),
        (None, Some(Json::BigInt(d))) => d.trim_start_matches('+').to_string(),
        (None, Some(Json::Str(s))) => {
            let digits = CHAT_ID
                .captures(s)
                .map(|c| c[1].trim_start_matches('0').to_string())
                .unwrap_or_default();
            if digits.is_empty() {
                "0".into()
            } else {
                digits
            }
        }
        (None, Some(Json::Float(f))) => format!("{f:.0}"),
        _ => String::new(),
    }
}

// ---------------------------------------------------------------------------------------------- helpers
/// Python's `a or b` for optional times: 0 and None both fall through.
fn or_time(a: Option<i64>, b: Option<i64>) -> Option<i64> {
    a.filter(|v| *v != 0).or(b)
}

fn date(ms: Option<i64>) -> Option<String> {
    ms.map(|ms| text::local_time(ms, "%Y-%m-%d"))
}

fn where_(source: &str, ms: Option<i64>) -> String {
    match date(ms).filter(|d| !d.is_empty()) {
        Some(when) => format!("{} app, {when}", app_name(source)),
        None => format!("{} app", app_name(source)),
    }
}

/// Join whole blocks until the cap. Returns the text and how many blocks fit.
fn cap(blocks: &[String], max_chars: i64) -> (String, usize) {
    let mut out: Vec<&str> = Vec::new();
    let mut used = 0i64;
    for block in blocks {
        let n = text::len(block) as i64;
        if !out.is_empty() && used + n + 2 > max_chars {
            break;
        }
        out.push(block);
        used += n + 2;
    }
    (out.join("\n\n"), out.len())
}

fn title(conv: &StoredConversation) -> &str {
    conv.title
        .as_deref()
        .filter(|t| !t.is_empty())
        .unwrap_or("(untitled)")
}

fn plural(n: usize) -> &'static str {
    if n == 1 { "" } else { "s" }
}

fn id_list(ids: &[i64]) -> String {
    let mut shown: Vec<String> = ids.iter().take(8).map(i64::to_string).collect();
    if ids.len() > 8 {
        shown.push("…".into());
    }
    shown.join(", ")
}

/// Appended to results that load background, when recall_save is on. In testing, a model asked to "load my
/// plan, then save a summary" wrote the summary into its reply and stopped; this is the moment to remind it.
pub fn save_reminder(ctx: &Context, sep: &str) -> String {
    if !ctx.has("recall_save") {
        return String::new();
    }
    format!(
        "{sep}If the user asked you to save or remember something, call recall_save now with your summary."
    )
}

fn no_chat(ctx: &Context, shown: &str) -> Error {
    let hint = if ctx.has("recall_list") {
        " Use recall_search or recall_list to find chat IDs."
    } else {
        ""
    };
    Error::Tool(format!("There is no saved chat with ID {shown}.{hint}"))
}

// ---------------------------------------------------------------------------------------------- descriptions
pub fn description(name: &str, ctx: &Context) -> Option<String> {
    Some(match name {
        "recall_search" => {
            let mut then = String::new();
            if ctx.has("recall_conversation") {
                then += " To read a whole chat, call recall_conversation with its chat ID.";
            }
            if ctx.has("recall_context") {
                then += " To pick up a whole project or topic, recall_context gathers more background in one go.";
            }
            if ctx.has("recall_save") {
                then += " But when the user gives you NEW information to keep ('remember that the party is on \
                         Saturday'), that's not a search: save it with recall_save.";
            }
            format!(
                "Search the user's saved chat history: all their past conversations in {}. ",
                ctx.app_list(" and ")
            ) + "Use it whenever the user refers to anything from before this conversation, for example \
             'what did we decide about…', 'remember when…', 'what did we figure out about…', 'find the chat \
             where…', 'like last time', 'continue / pick up where we left off on…'. Also use it when the user \
             asks about their own plans, choices or ideas as if you should know them, e.g. 'what was I \
             thinking about getting?', 'which one did I pick?', 'what name did I choose?', 'what was my plan \
             for…?': they may have said it in another chat. Search first, before saying you don't know, \
             that you can't access their thoughts, or asking them to repeat it. \
             Pass a few distinctive keywords (names, topics, technical terms), not a whole sentence. \
             Returns the best-matching messages with chat ID, chat title, app, date, who wrote it, and an \
             excerpt. If nothing is found, try other keywords or synonyms before telling the user."
                + &then
        }
        "recall_list" => {
            let then = if ctx.has("recall_conversation") {
                " Then use recall_conversation with a chat ID to read one."
            } else {
                ""
            };
            format!(
                "List the user's saved chats (from {}), most recently active first, with ",
                ctx.app_list(" and ")
            ) + "chat ID, title, app, date and number of messages. Use it when the user asks what they chatted \
             about recently, wants to browse their chats, or names a chat by its title. For finding a topic \
             inside chats, recall_search is usually better."
                + then
        }
        "recall_conversation" => "Read one saved chat in full, by its chat ID (the number shown as 'Chat 12' by \
             recall_search or recall_list). Use it when search excerpts aren't enough: to see the whole \
             discussion, the final decision, or the code that was written, or to continue a past project where \
             it left off. Open it yourself when you need it; there's no need to ask the user first. Long \
             chats come in parts; the result says how to get the next part."
            .to_string(),
        "recall_context" => format!(
            "Gather background from the user's saved chats ({}) on one ",
            ctx.app_list(" and ")
        ) + "topic: the most relevant parts of their earlier conversations, grouped by chat, within a size \
             budget. Use it when the user wants to continue or pick up a past project ('let's keep working \
             on…', 'where were we with…'), asks you to load, bring in or get up to speed on a topic from earlier \
             chats, or when a few search results aren't enough background. Pass the topic as a few keywords \
             (e.g. 'garden watering script'). Then work from it directly: don't ask the user to repeat what it \
             contains.",
        "recall_info" => format!(
            "Tell the user where ChatRecall saves their chat history on this computer: the folder \
             and file, its size, how many chats are saved from each app ({}), where those ",
            ctx.app_list(", ")
        ) + "chats are read from, and when something was last saved. Use it when the user asks where their \
             chats, history or memories are stored, how much is saved, or whether their data leaves their \
             computer. Give them the paths exactly as written.",
        "recall_save" => {
            let approval = if ctx.trust_saves {
                "The user approves the save in the app's approval prompt."
            } else {
                "The user is asked to approve the save, and until they also approve it with ChatRecall, it's \
                 marked as written by a model and not checked."
            };
            "Save a short note or memory package you wrote, so it can be brought back in later chats: e.g. a \
             summary of a project's decisions, open questions and next steps, or a single fact ('my sister's \
             birthday is June 5'). Use it ONLY when the user asks you to keep something, in any words: 'save \
             this', 'save that', 'remember this', 'remember that…', 'don't forget that…', 'keep a note of…', \
             'make a note', 'store this for later'. 'Remember that …' followed by new information means: save it \
             (don't search for it). Writing the summary in your reply does NOT save it: \
             to save, you must call this tool with the text. Write the text yourself, from this conversation and \
             what you looked up; include only what was actually said or decided, never guesses, and no tool-call \
             or citation markup. Give it a short \
             name for the topic (e.g. 'garden watering script'). "
                .to_string()
                + approval
        }
        "recall_export" => {
            let find = if ctx.has("recall_search") {
                " Find the chat ID with recall_search or recall_list first."
            } else {
                ""
            };
            "Save one of the user's saved chats as a file on their computer, when they ask for a file, copy, \
             export or download of a chat ('give me the file for the trip chat', 'export that conversation', \
             'save that chat as a document'). Needs the chat ID (the number shown as 'Chat 12')."
                .to_string()
                + find
                + " Markdown (default) opens in any text editor; JSON is for programs. The file goes into \
                   ChatRecall's exports folder, never anywhere else, and never replaces an earlier file. Give the \
                   user the path exactly as returned. If no saved chat matches what the user asked for, say so; \
                   never export a different chat instead. Don't use it to read a chat yourself: use \
                   recall_conversation."
        }
        _ => return None,
    })
}

pub fn title_of(name: &str) -> Option<&'static str> {
    Some(match name {
        "recall_search" => "Search past chats",
        "recall_list" => "List saved chats",
        "recall_conversation" => "Read a saved chat",
        "recall_context" => "Gather background on a topic",
        "recall_info" => "Where your chats are saved",
        "recall_save" => "Save a memory package",
        "recall_export" => "Save a chat as a file",
        _ => return None,
    })
}

// ---------------------------------------------------------------------------------------------- schemas
fn obj(items: Vec<(&str, Json)>) -> Json {
    Json::Object(items.into_iter().map(|(k, v)| (k.to_string(), v)).collect())
}

fn s(text: &str) -> Json {
    Json::Str(text.to_string())
}

fn prop(kind: &str, description: &str) -> Json {
    obj(vec![("type", s(kind)), ("description", s(description))])
}

fn int_prop(min: i64, max: Option<i64>, description: &str) -> Json {
    let mut items = vec![("type", s("integer")), ("minimum", Json::Int(min))];
    if let Some(max) = max {
        items.push(("maximum", Json::Int(max)));
    }
    items.push(("description", s(description)));
    obj(items)
}

fn app_prop(ctx: &Context) -> Json {
    obj(vec![
        ("type", s("string")),
        ("enum", Json::Array(ctx.apps.iter().map(|a| s(a)).collect())),
        (
            "description",
            s("Leave this out. Only set it if the user explicitly asks for chats from one app."),
        ),
    ])
}

fn schema_of(properties: Vec<(&str, Json)>, required: &[&str]) -> Json {
    let mut items = vec![("type", s("object")), ("properties", obj(properties))];
    if !required.is_empty() {
        items.push((
            "required",
            Json::Array(required.iter().map(|r| s(r)).collect()),
        ));
    }
    items.push(("additionalProperties", Json::Bool(false)));
    obj(items)
}

const CHAT_ID_HELP: &str = "The chat ID, e.g. 12 for 'Chat 12'.";

pub fn input_schema(name: &str, ctx: &Context) -> Option<Json> {
    Some(match name {
        "recall_search" => schema_of(
            vec![
                (
                    "query",
                    prop(
                        "string",
                        "Keywords to look for, e.g. 'sourdough starter' or 'password coach'.",
                    ),
                ),
                (
                    "limit",
                    int_prop(
                        1,
                        Some(SEARCH_MAX_LIMIT),
                        &format!("Maximum number of results (default {SEARCH_DEFAULT_LIMIT})."),
                    ),
                ),
                ("app", app_prop(ctx)),
            ],
            &["query"],
        ),
        "recall_list" => schema_of(
            vec![
                (
                    "title",
                    prop(
                        "string",
                        "Only chats whose title contains these words, e.g. 'password coach'.",
                    ),
                ),
                (
                    "limit",
                    int_prop(
                        1,
                        Some(LIST_MAX_LIMIT),
                        &format!("Maximum number of chats (default {LIST_DEFAULT_LIMIT})."),
                    ),
                ),
                ("app", app_prop(ctx)),
            ],
            &[],
        ),
        "recall_conversation" => schema_of(
            vec![
                ("id", int_prop(1, None, CHAT_ID_HELP)),
                (
                    "start",
                    int_prop(
                        1,
                        None,
                        "Message number to start from (default 1). Use it to read the next part.",
                    ),
                ),
                (
                    "max_messages",
                    int_prop(
                        1,
                        Some(READ_MAX_MESSAGES),
                        &format!(
                            "Maximum number of messages to return (default {READ_DEFAULT_MESSAGES})."
                        ),
                    ),
                ),
            ],
            &["id"],
        ),
        "recall_context" => schema_of(
            vec![
                (
                    "topic",
                    prop(
                        "string",
                        "The project or topic, as a few keywords, e.g. 'garden watering script'.",
                    ),
                ),
                (
                    "budget",
                    int_prop(
                        MIN_BUDGET,
                        Some(MAX_BUDGET),
                        &format!(
                            "Maximum size in tokens (default {DEFAULT_BUDGET}). Larger gives more detail."
                        ),
                    ),
                ),
            ],
            &["topic"],
        ),
        "recall_info" => obj(vec![
            ("type", s("object")),
            ("properties", Json::empty_object()),
            ("additionalProperties", Json::Bool(false)),
        ]),
        "recall_save" => schema_of(
            vec![
                (
                    "name",
                    prop(
                        "string",
                        "A short name for the topic, e.g. 'garden watering script'.",
                    ),
                ),
                (
                    "text",
                    prop(
                        "string",
                        &format!(
                            "The package: plain text or Markdown, at most about {MODEL_MAX_TOKENS} tokens."
                        ),
                    ),
                ),
                (
                    "sources",
                    obj(vec![
                        ("type", s("array")),
                        ("items", obj(vec![("type", s("integer"))])),
                        (
                            "description",
                            s("Chat IDs it's based on, if you looked any up (e.g. [12, 15])."),
                        ),
                    ]),
                ),
            ],
            &["name", "text"],
        ),
        "recall_export" => schema_of(
            vec![
                ("id", int_prop(1, None, CHAT_ID_HELP)),
                (
                    "format",
                    obj(vec![
                        ("type", s("string")),
                        ("enum", Json::Array(vec![s("md"), s("json")])),
                        ("description", s("md (Markdown, the default) or json.")),
                    ]),
                ),
            ],
            &["id"],
        ),
        _ => return None,
    })
}

/// One tool as offered to a model.
#[derive(Debug, Clone, PartialEq)]
pub struct Definition {
    pub name: &'static str,
    pub title: &'static str,
    pub description: String,
    pub input_schema: Json,
    pub annotations: Json,
}

/// The tools that are on, in a fixed order.
pub fn definitions(ctx: &Context) -> Vec<Definition> {
    KNOWN_TOOLS
        .iter()
        .filter(|name| ctx.has(name))
        .map(|name| Definition {
            name,
            title: title_of(name).unwrap_or_default(),
            description: description(name, ctx).unwrap_or_default(),
            input_schema: input_schema(name, ctx).unwrap_or_else(Json::empty_object),
            // recall_save and recall_export write (a package, a new file); the others only read.
            annotations: obj(vec![
                ("readOnlyHint", Json::Bool(!OPT_IN_TOOLS.contains(name))),
                ("destructiveHint", Json::Bool(false)),
                ("openWorldHint", Json::Bool(false)),
            ]),
        })
        .collect()
}

// ---------------------------------------------------------------------------------------------- calls
/// A call whose arguments were checked.
#[derive(Debug, Clone)]
pub enum Prepared {
    Search {
        query: String,
        limit: i64,
        app: Option<&'static str>,
    },
    List {
        limit: i64,
        app: Option<&'static str>,
        title: Option<String>,
    },
    Conversation {
        id: Option<i64>,
        shown: String,
        args: Json,
    },
    Context {
        topic: String,
        budget: i64,
    },
    Save {
        name: Option<String>,
        text: String,
        sources: Vec<Json>,
    },
    Export {
        id: Option<i64>,
        shown: String,
        ext: &'static str,
    },
}

/// Check a call's arguments, before the archive is opened.
pub fn prepare(name: &str, args: &Json, ctx: &Context, stats: &mut CallStats) -> Result<Prepared> {
    match name {
        "recall_search" => {
            let Some(query) = required_text(args, "query") else {
                return tool_err("`query` is required: give a few keywords to search for.");
            };
            stats.query_chars = text::len(query) as i64;
            let limit = int_arg(args, "limit", SEARCH_DEFAULT_LIMIT, 1, SEARCH_MAX_LIMIT)?;
            let app = app_arg(args, ctx)?;
            if search::build_match_query(query, false).is_none() {
                return tool_err("`query` has no searchable words: use letters or numbers.");
            }
            Ok(Prepared::Search {
                query: query.to_string(),
                limit,
                app,
            })
        }
        "recall_list" => {
            let limit = int_arg(args, "limit", LIST_DEFAULT_LIMIT, 1, LIST_MAX_LIMIT)?;
            let app = app_arg(args, ctx)?;
            let title = str_arg(args, "title")?;
            stats.query_chars = title.as_deref().map(text::len).unwrap_or(0) as i64;
            Ok(Prepared::List { limit, app, title })
        }
        "recall_conversation" => {
            let id = chat_id_arg(args)?;
            Ok(Prepared::Conversation {
                id,
                shown: shown_id(args, id),
                args: args.clone(),
            })
        }
        "recall_context" => {
            let Some(topic) = required_text(args, "topic") else {
                return tool_err(
                    "`topic` is required: give a few keywords for the project or topic.",
                );
            };
            if search::build_match_query(topic, false).is_none() {
                return tool_err("`topic` has no searchable words: use letters or numbers.");
            }
            stats.query_chars = text::len(topic) as i64;
            let budget = int_arg(args, "budget", DEFAULT_BUDGET, MIN_BUDGET, MAX_BUDGET)?;
            Ok(Prepared::Context {
                topic: text::strip(topic).to_string(),
                budget,
            })
        }
        "recall_save" => {
            let Some(Json::Str(body)) = get(args, "text") else {
                return tool_err("`text` is required: the package you wrote, as text.");
            };
            let name = match get(args, "name") {
                Some(Json::Str(n)) => Some(n.clone()),
                _ => None,
            };
            let sources = match get(args, "sources") {
                Some(Json::Array(items)) => items
                    .iter()
                    .filter_map(|x| match x {
                        Json::Int(_) | Json::BigInt(_) => Some(x.clone()),
                        Json::Float(f) if f.is_finite() => Some(Json::Int(f.trunc() as i64)),
                        _ => None,
                    })
                    .collect(),
                _ => Vec::new(),
            };
            stats.query_chars = name.as_deref().map(text::len).unwrap_or(0) as i64;
            Ok(Prepared::Save {
                name,
                text: body.clone(),
                sources,
            })
        }
        "recall_export" => {
            let id = chat_id_arg(args)?;
            let fmt = get(args, "format").filter(|v| v.truthy());
            let ext = match fmt {
                None => Some(".md"),
                Some(Json::Str(f)) => match lower(f).trim_matches([' ', '.']) {
                    "md" | "markdown" => Some(".md"),
                    "json" => Some(".json"),
                    _ => None,
                },
                Some(_) => None,
            };
            let Some(ext) = ext else {
                return tool_err("`format` must be md or json.");
            };
            if ctx.db_path.is_none() {
                return tool_err("ChatRecall can't tell where its data folder is from here.");
            }
            Ok(Prepared::Export {
                id,
                shown: shown_id(args, id),
                ext,
            })
        }
        other => Err(Error::UnknownTool(other.to_string())),
    }
}

/// Do a prepared call against the archive. Returns the text shown to the model.
pub fn run(
    conn: &Connection,
    call: Prepared,
    ctx: &Context,
    stats: &mut CallStats,
) -> Result<String> {
    run_detailed(conn, call, ctx, stats).map(|d| d.text)
}

/// What a call found, besides its text for the model: for an app to show what the model looked up (e.g. "it
/// remembered this" under a reply). Only what the model was shown: the hits or chats that fit in its text.
#[derive(Debug, Clone, Default, PartialEq)]
#[cfg_attr(
    feature = "serde",
    derive(serde::Serialize),
    serde(tag = "kind", content = "found", rename_all = "snake_case")
)]
pub enum Found {
    /// Nothing matched.
    #[default]
    Nothing,
    /// `recall_search`: the matching messages shown, best first.
    Messages(Vec<SearchHit>),
    /// `recall_list`: the chats listed, in the order shown.
    Chats(Vec<ConversationSummary>),
    /// `recall_conversation`: the chat opened (by its ID).
    Chat(i64),
    /// `recall_context`: the chats and saved packages (by name) in the memory package.
    Package { chats: Vec<i64>, saved: Vec<String> },
    /// `recall_save`: the package as saved.
    Saved(SavedPackage),
    /// `recall_export`: the chat exported and the file written.
    Exported { chat: i64, path: PathBuf },
}

/// A call's result: the same text [`run`] gives the model, and what it found.
#[derive(Debug, Clone, Default, PartialEq)]
#[cfg_attr(feature = "serde", derive(serde::Serialize))]
pub struct Detailed {
    pub text: String,
    pub found: Found,
}

/// [`run`], also returning what the call found. The text is exactly what [`run`] returns.
pub fn run_detailed(
    conn: &Connection,
    call: Prepared,
    ctx: &Context,
    stats: &mut CallStats,
) -> Result<Detailed> {
    let mut found = Found::Nothing;
    let text = run_into(conn, call, ctx, stats, &mut found)?;
    Ok(Detailed { text, found })
}

fn run_into(
    conn: &Connection,
    call: Prepared,
    ctx: &Context,
    stats: &mut CallStats,
    found: &mut Found,
) -> Result<String> {
    match call {
        Prepared::Search { query, limit, app } => {
            search_run(conn, ctx, stats, &query, limit, app, found)
        }
        Prepared::List { limit, app, title } => {
            list_run(conn, ctx, stats, limit, app, title, found)
        }
        Prepared::Conversation { id, shown, args } => {
            conversation_run(conn, ctx, stats, id, &shown, &args, found)
        }
        Prepared::Context { topic, budget } => {
            // Skip the question being asked right now, as search does.
            let pkg = context::build_package(conn, &topic, budget, None, ctx.skip(), true)?;
            stats.results = pkg.chats.len() as i64;
            if pkg.empty() {
                return Ok(pkg.text);
            }
            *found = Found::Package {
                chats: pkg.chats.clone(),
                saved: pkg.saved.clone(),
            };
            if ctx.has("recall_conversation") {
                return Ok(pkg.text
                    + "\nTo read one of these chats in full, call recall_conversation with its chat ID.\n"
                    + &save_reminder(ctx, "\n"));
            }
            Ok(pkg.text + &save_reminder(ctx, "\n"))
        }
        Prepared::Save {
            name,
            text: body,
            sources,
        } => save_run(conn, ctx, stats, name, &body, sources, found),
        Prepared::Export { id, shown, ext } => export_run(conn, ctx, stats, id, &shown, ext, found),
    }
}

/// Check and run a call in one go.
pub fn call(
    conn: &Connection,
    name: &str,
    args: &Json,
    ctx: &Context,
    stats: &mut CallStats,
) -> Result<String> {
    let prepared = prepare(name, args, ctx, stats)?;
    run(conn, prepared, ctx, stats)
}

// ---------------------------------------------------------------------------------------------- recall_search
fn format_hit(n: usize, h: &SearchHit, lookup: bool) -> String {
    let snippet = text::split(&h.snippet).join(" ");
    let mut where_text = where_(&h.source, or_time(h.created_at, h.chat_time));
    if lookup {
        where_text += &format!("; {LOOKUP_LABEL}");
    }
    let t = h
        .conversation_title
        .as_deref()
        .filter(|t| !t.is_empty())
        .unwrap_or("(untitled)");
    format!(
        "{n}. Chat {}: \"{t}\" ({where_text})\n   {}: {snippet}",
        h.conversation_id,
        role_label(&h.role)
    )
}

fn search_run(
    conn: &Connection,
    ctx: &Context,
    stats: &mut CallStats,
    query: &str,
    limit: i64,
    app: Option<&str>,
    found: &mut Found,
) -> Result<String> {
    // Skip the question the user is asking right now (it's saved before the model searches).
    let r = recall::rank(conn, query, limit, app, ctx.skip(), 32, false)?;
    stats.match_ = r.match_.clone();
    let scope = r
        .app
        .as_deref()
        .map(|a| format!(" in {} app chats", app_name(a)))
        .unwrap_or_default();
    let shown_query = py_repr(query);
    if r.hits.is_empty() {
        stats.results = 0;
        return Ok(format!(
            "No saved messages{scope} match {shown_query}. Try different keywords, synonyms, or fewer words. \
             (Only chats that ChatRecall has saved can be found.)"
        ));
    }
    let blocks: Vec<String> = r
        .hits
        .iter()
        .enumerate()
        .map(|(i, h)| format_hit(i + 1, h, r.lookups.contains(&h.conversation_id)))
        .collect();
    let (text, shown) = cap(&blocks, ctx.max_chars - 400); // leave room for the header and footer
    stats.results = shown as i64;
    *found = Found::Messages(r.hits[..shown].to_vec());
    let total = r.hits.len();
    let more = if shown < total {
        format!(" Showing the first {shown}; use narrower keywords for fewer.")
    } else {
        String::new()
    };
    let noun = if total == 1 { "message" } else { "messages" };
    let header = format!(
        "Found {total} matching {noun}{scope} for {shown_query}, best first.{more}\n{}\n",
        r.note
    );
    let mut footer = String::new();
    if !r.collapsed.is_empty() {
        let n = r.collapsed.len();
        footer += &format!(
            "\n\nAlso mentioned in {n} earlier lookup{} (chat {}), which only repeat \
             other chats; the results above are the original chats.",
            plural(n),
            id_list(&r.collapsed)
        );
    }
    if r.hits[..shown]
        .iter()
        .any(|h| r.lookups.contains(&h.conversation_id))
    {
        footer += &format!(
            "\n\nResults marked \"{LOOKUP_LABEL}\" come from chats where you already looked things up; \
             prefer the original chats."
        );
    }
    if ctx.has("recall_conversation") {
        footer += "\n\nIf these excerpts don't fully answer the user's question, call recall_conversation with the \
                   best chat's ID now and answer from it; don't ask the user whether to open it.";
    }
    Ok(header + &text + &footer)
}

// ---------------------------------------------------------------------------------------------- recall_list
fn list_run(
    conn: &Connection,
    ctx: &Context,
    stats: &mut CallStats,
    limit: i64,
    app: Option<&str>,
    wanted: Option<String>,
    found: &mut Found,
) -> Result<String> {
    // The chat being asked in isn't a past chat.
    let current = ctx.current_chats(conn)?;
    let mut summaries: Vec<_> = archive::summaries(conn, app, false)?
        .into_iter()
        .filter(|s| {
            !is_incognito(s.conversation.title.as_deref()) && !current.contains(&s.conversation.id)
        })
        .collect();
    if let Some(t) = &wanted {
        let words: Vec<String> = letter_words(t).into_iter().map(lower).collect();
        summaries.retain(|s| {
            let have = lower(s.conversation.title.as_deref().unwrap_or(""));
            words.iter().all(|w| have.contains(w.as_str()))
        });
    }
    let scope = app
        .map(|a| format!(" from the {} app", app_name(a)))
        .unwrap_or_default();
    let named = wanted
        .as_deref()
        .map(|t| format!(" with {} in the title", py_repr(t)))
        .unwrap_or_default();
    if summaries.is_empty() {
        stats.results = 0;
        let hint = if wanted.is_some() {
            " Try fewer title words, or recall_search to search inside chats."
        } else {
            ""
        };
        return Ok(format!("No saved chats{scope}{named}.{hint}"));
    }
    let ids: BTreeSet<i64> = summaries.iter().map(|s| s.conversation.id).collect();
    let lookups = lookup_chat_ids(conn, Some(&ids))?;
    let mut collapsed: Vec<i64> = Vec::new();
    if summaries
        .iter()
        .any(|s| !lookups.contains(&s.conversation.id))
    {
        // As in search: when original chats exist, lookups are only named, not listed (in testing a model still
        // opened listed lookups first, labels or not).
        collapsed = summaries
            .iter()
            .map(|s| s.conversation.id)
            .filter(|id| lookups.contains(id))
            .collect();
        summaries.retain(|s| !lookups.contains(&s.conversation.id));
    }
    let lines: Vec<String> = summaries
        .iter()
        .take(limit.max(0) as usize)
        .map(|s| {
            let c = &s.conversation;
            let when = or_time(or_time(c.updated_at, c.created_at), Some(c.first_seen_at));
            let mut gone = if c.source_deleted_at.is_some_and(|d| d != 0) {
                format!(", deleted in the {} app but kept here", app_name(&c.source))
            } else {
                String::new()
            };
            if lookups.contains(&c.id) {
                gone += &format!("; {LOOKUP_LABEL}");
            }
            let noun = if s.message_count == 1 {
                "message"
            } else {
                "messages"
            };
            format!(
                "Chat {}: \"{}\" ({}, {} {noun}{gone})",
                c.id,
                title(c),
                where_(&c.source, when),
                s.message_count
            )
        })
        .collect();
    let (text, shown) = cap(&lines, ctx.max_chars - 300);
    let text = text.replace("\n\n", "\n");
    stats.results = shown as i64;
    *found = Found::Chats(summaries[..shown].to_vec());
    let total = summaries.len();
    let count = format!("{total} saved chat{}{scope}{named}", plural(total));
    let more = if shown < total {
        format!("; showing the first {shown}")
    } else {
        String::new()
    };
    let mut order = "most recent first".to_string();
    let mut footer = String::new();
    if !collapsed.is_empty() {
        let n = collapsed.len();
        footer = format!(
            "\n\nAlso {n} earlier lookup{} (chat {}), which only repeat other chats; the chats above are the \
             originals.",
            plural(n),
            id_list(&collapsed)
        );
    } else if !lookups.is_empty() {
        order += &format!("; all of them are {LOOKUP_LABEL}s");
    }
    Ok(format!("{count}{more}, {order}:\n\n{text}{footer}"))
}

// ---------------------------------------------------------------------------------------------- recall_conversation
fn find_chat(
    conn: &Connection,
    ctx: &Context,
    id: Option<i64>,
    shown: &str,
) -> Result<StoredConversation> {
    let found = match id {
        Some(id) => archive::get_conversation_by_id(conn, id)?,
        None => None,
    };
    found.ok_or_else(|| no_chat(ctx, shown))
}

/// The parts of a message that weren't text, as the importer listed them.
fn non_text_parts(metadata: &Json) -> Option<String> {
    let extra = metadata.get("non_text_parts").filter(|v| v.truthy())?;
    let parts: Vec<String> = match extra {
        Json::Array(items) => items.iter().map(Json::py_str).collect(),
        Json::Str(s) => s.chars().map(String::from).collect(),
        Json::Object(items) => items.iter().map(|(k, _)| k.clone()).collect(),
        other => vec![other.py_str()],
    };
    Some(parts.join(", "))
}

fn conversation_run(
    conn: &Connection,
    ctx: &Context,
    stats: &mut CallStats,
    id: Option<i64>,
    shown_id: &str,
    args: &Json,
    found: &mut Found,
) -> Result<String> {
    let conv = find_chat(conn, ctx, id, shown_id)?;
    if is_incognito(conv.title.as_deref()) {
        return tool_err(format!(
            "Chat {shown_id} is in local incognito mode: the user chose to keep it saved but out of recall, so its \
             content isn't available. Don't guess what it says."
        ));
    }
    if ctx.current_chat == Some(conv.id) {
        return tool_err(format!(
            "Chat {shown_id} is the conversation happening right now, not an earlier chat. To find an earlier chat, \
             use recall_search."
        ));
    }
    *found = Found::Chat(conv.id);
    let messages = archive::messages(conn, conv.id, false)?;
    let total = messages.len() as i64;
    let start = int_arg(args, "start", 1, 1, total.max(1))?;
    let count = int_arg(
        args,
        "max_messages",
        READ_DEFAULT_MESSAGES,
        1,
        READ_MAX_MESSAGES,
    )?;

    let when = or_time(conv.created_at, Some(conv.first_seen_at));
    let mut gone = if conv.source_deleted_at.is_some_and(|d| d != 0) {
        format!(
            " It was deleted in the {} app; ChatRecall kept this copy.",
            app_name(&conv.source)
        )
    } else {
        String::new()
    };
    if !lookup_chat_ids(conn, Some(&BTreeSet::from([conv.id])))?.is_empty() {
        gone += " In this chat, earlier chats were looked up, so its answers repeat them; the original chats \
                 are the better source.";
    }
    let header = format!(
        "Chat {}: \"{}\" ({}), {total} messages.{gone}\n",
        conv.id,
        title(&conv),
        where_(&conv.source, when)
    );
    if total == 0 {
        stats.results = 0;
        return Ok(header + "\nThis chat has no saved messages.");
    }

    let budget = ctx.max_chars - text::len(&header) as i64 - 300;
    let mut blocks: Vec<String> = Vec::new();
    let mut used = 0i64;
    let mut end = start - 1; // last message number included
    let mut cut_inside = false;
    let first = (start - 1) as usize;
    let last = (first + count as usize).min(messages.len());
    for (offset, m) in messages[first..last].iter().enumerate() {
        let number = start + offset as i64;
        let mut label = format!("[{number}] {}", role_label(&m.role));
        if let Some(at) = m.created_at.filter(|v| *v != 0) {
            label += &format!(" ({})", text::local_time(at, "%Y-%m-%d %H:%M"));
        }
        if let Some(extra) = non_text_parts(&m.metadata) {
            label += &format!(" [also had: {extra}]");
        }
        let content = text::strip(&m.content);
        let mut block = format!(
            "{label}:\n{}",
            if content.is_empty() {
                "(no text)"
            } else {
                content
            }
        );
        let n = text::len(&block) as i64;
        if used + n + 2 > budget {
            if blocks.is_empty() {
                // A single huge message: show its start rather than nothing.
                let keep = (budget - 60).max(200) as usize;
                block =
                    text::rstrip(text::prefix(&block, keep)).to_string() + "\n…(message cut here)";
                blocks.push(block);
                end = number;
                cut_inside = true;
            }
            break;
        }
        blocks.push(block);
        used += n + 2;
        end = number;
    }
    stats.results = blocks.len() as i64;

    let shown = if end > start {
        format!("Showing messages {start}–{end}.")
    } else {
        format!("Showing message {start}.")
    };
    let footer = if end < total {
        format!(
            "\n\n(Messages {}–{total} not shown. To read on, call recall_conversation with id={} and start={}.)",
            end + 1,
            conv.id,
            end + 1
        )
    } else if cut_inside {
        "\n\n(The end of that message was too long to show.)".to_string()
    } else {
        "\n\n(End of chat.)".to_string()
    };
    Ok(format!(
        "{header}{shown}\n\n{}{footer}{}",
        blocks.join("\n\n"),
        save_reminder(ctx, "\n\n")
    ))
}

// ---------------------------------------------------------------------------------------------- recall_save
fn save_run(
    conn: &Connection,
    ctx: &Context,
    stats: &mut CallStats,
    name: Option<String>,
    body: &str,
    sources: Vec<Json>,
    found: &mut Found,
) -> Result<String> {
    let Some(name) = name else {
        return tool_err(packages::Error::NoName.to_string());
    };
    let sources = Json::Array(sources);
    let saved = packages::save_model(
        conn,
        &name,
        body,
        ctx.client.as_deref(),
        Some(&sources),
        ctx.trust_saves,
        None, // saved at the real time, as before (not the call's clock)
    );
    let (saved, updated) = match saved {
        Ok(ok) => ok,
        Err(packages::Error::Sqlite(e)) => return Err(Error::Sqlite(e)),
        Err(packages::Error::BadJson(m)) => {
            return Err(Error::Packages(packages::Error::BadJson(m)));
        }
        Err(packages::Error::UserOwns(n)) => {
            return tool_err(format!(
                "The user already has a package named {}, and a model can't change it. Pick another name.",
                py_repr(&n)
            ));
        }
        Err(e) => return tool_err(e.to_string()),
    };
    stats.results = 1;
    *found = Found::Saved(saved.clone());
    let verb = if updated { "Updated" } else { "Saved" };
    let size = tokens(&saved.body);
    if saved.trusted() {
        return Ok(format!(
            "{verb} the package \"{}\" (about {size} tokens). It's marked as written by a \
             model and was approved when the user allowed the save, so recall will use it for this topic. \
             Tell the user it was saved.",
            saved.name
        ));
    }
    Ok(format!(
        "{verb} the package \"{n}\" (about {size} tokens). It's marked as written by a model \
         and not checked: until the user approves it (they can review it with `chatrecall package show \
         \"{n}\"` and approve it with `chatrecall package approve \"{n}\"`), recall uses it only \
         after their original chats. Tell the user it was saved and that they can approve it.",
        n = saved.name
    ))
}

// ---------------------------------------------------------------------------------------------- recall_export
/// Where recall_export writes files (and nowhere else).
pub fn exports_folder(db_path: &Path) -> PathBuf {
    db_path
        .parent()
        .unwrap_or(Path::new(""))
        .join(EXPORTS_FOLDER_NAME)
}

/// Create a file that didn't exist before: "name.md", else "name (2).md", … Never overwrites.
fn new_file(folder: &Path, stem: &str, ext: &str) -> Result<(PathBuf, std::fs::File)> {
    std::fs::create_dir_all(folder)?;
    for n in 1..1000 {
        let name = if n == 1 {
            format!("{stem}{ext}")
        } else {
            format!("{stem} ({n}){ext}")
        };
        let path = folder.join(name);
        match std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
        {
            Ok(f) => return Ok((path, f)),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(e.into()),
        }
    }
    tool_err("Too many exports of this chat already; ask the user to tidy the exports folder.")
}

fn export_run(
    conn: &Connection,
    ctx: &Context,
    stats: &mut CallStats,
    id: Option<i64>,
    shown_id: &str,
    ext: &str,
    found: &mut Found,
) -> Result<String> {
    let Some(db_path) = &ctx.db_path else {
        return tool_err("ChatRecall can't tell where its data folder is from here.");
    };
    let conv = find_chat(conn, ctx, id, shown_id)?;
    if ctx.current_chats(conn)?.contains(&conv.id) {
        return tool_err(format!(
            "Chat {shown_id} is the conversation happening right now, not an earlier chat, so it isn't exported. \
             If the user asked for an earlier chat, find it with recall_search or recall_list; if none \
             matches, tell them so instead of exporting something else."
        ));
    }
    if is_incognito(conv.title.as_deref()) {
        return tool_err(format!(
            "Chat {shown_id} is in local incognito mode, so it can't be exported from a chat. The user can export \
             it themselves with `chatrecall export {shown_id}`."
        ));
    }
    let rec = export::conversation_record(conn, &conv, false)?;
    let fmt = if ext == ".json" { "json" } else { "md" };
    let mut text = export::render(std::slice::from_ref(&rec), fmt, ctx.now_ms)
        .map_err(|e| Error::Tool(format!("{e:?}")))?;
    if cfg!(windows) {
        text = text.replace('\n', "\r\n"); // Python wrote it in text mode
    }
    // The name comes from the chat's own title and ID, never from the model.
    let file_name = copies::file_name(
        conv.id,
        conv.title.as_deref(),
        or_time(conv.created_at, Some(conv.first_seen_at)),
    );
    let stem = file_name.strip_suffix(".md").unwrap_or(&file_name);
    let (path, mut file) = new_file(&exports_folder(db_path), stem, ext)?;
    file.write_all(text.as_bytes())?;
    drop(file);
    stats.results = 1;
    *found = Found::Exported {
        chat: conv.id,
        path: path.clone(),
    };
    let kind = if ext == ".json" { "JSON" } else { "Markdown" };
    let count = match rec.get("messages") {
        Some(Json::Array(m)) => m.len(),
        _ => 0,
    };
    let lookup = if lookup_chat_ids(conn, Some(&BTreeSet::from([conv.id])))?.is_empty() {
        ""
    } else {
        " Tell the user that in this chat, earlier chats were looked up with ChatRecall, so it mostly repeats \
         them; if they meant an original chat, offer to find it."
    };
    Ok(format!(
        "Saved chat {} \"{}\" ({count} messages) as a {kind} file:\n{}\n\
         Give the user this path exactly. They can open the folder in a terminal with `chatrecall open`.{lookup}",
        conv.id,
        title(&conv),
        normalize(&path).display()
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(pairs: &[(&str, Json)]) -> Json {
        obj(pairs.iter().map(|(k, v)| (*k, v.clone())).collect())
    }

    #[test]
    fn numbers_from_small_models() {
        let a = args(&[
            ("a", Json::Str(" 12 ".into())),
            ("b", Json::Float(3.0)),
            ("c", Json::Int(999)),
            ("d", Json::Bool(true)),
            ("e", Json::Str("".into())),
            ("f", Json::BigInt("-99999999999999999999".into())),
        ]);
        assert_eq!(int_arg(&a, "a", 1, 1, 50).unwrap(), 12);
        assert_eq!(int_arg(&a, "b", 1, 1, 50).unwrap(), 3);
        assert_eq!(int_arg(&a, "c", 1, 1, 50).unwrap(), 50);
        assert!(int_arg(&a, "d", 1, 1, 50).is_err());
        assert_eq!(int_arg(&a, "e", 7, 1, 50).unwrap(), 7);
        assert_eq!(int_arg(&a, "f", 7, 1, 50).unwrap(), 1);
        assert_eq!(int_arg(&a, "missing", 7, 1, 50).unwrap(), 7);
    }

    #[test]
    fn chat_ids_as_models_send_them() {
        for (raw, want) in [
            (Json::Str("Chat 12".into()), Some(12)),
            (Json::Str(" chat #7 ".into()), Some(7)),
            (Json::Float(5.0), Some(5)),
            (Json::Int(3), Some(3)),
        ] {
            assert_eq!(chat_id_arg(&args(&[("id", raw)])).unwrap(), want);
        }
        assert!(chat_id_arg(&args(&[("id", Json::Str("twelve".into()))])).is_err());
        assert!(chat_id_arg(&args(&[("id", Json::Bool(true))])).is_err());
    }

    #[test]
    fn definitions_follow_the_enabled_tools() {
        let ctx = Context::new(&["recall_search", "recall_save"], 1_700_000_000_000);
        assert_eq!(ctx.now_ms, 1_700_000_000_000);
        let defs = definitions(&ctx);
        assert_eq!(
            defs.iter().map(|d| d.name).collect::<Vec<_>>(),
            ["recall_search", "recall_save"]
        );
        assert!(defs[0].description.ends_with("save it with recall_save."));
        assert_eq!(
            defs[1].annotations.get("readOnlyHint"),
            Some(&Json::Bool(false))
        );
    }
}
