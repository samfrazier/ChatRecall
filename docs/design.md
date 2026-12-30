# ChatRecall — Design Notes

Carried over from the original ChatGPT planning conversation (moved here 2026-11-17).
Nothing has been implemented yet; this captures the agreed design.

## What it is

A lightweight, fully offline, open-source tool that **automatically archives local LLM
conversations** into a SQLite database, with **user-controlled intelligent memory** on top.

> ChatRecall saves your conversations automatically, but your memories belong to you.
> You decide what to retrieve, what to share, and when to use it.

## Core decisions

| Decision | Outcome |
|---|---|
| Scope | Storage as the foundation, intelligent memory as a feature users can enable |
| How chats are captured | **Read the files the apps already save** (no proxy, no app modification, originals never written to) |
| Proxy / middleman | **Dropped** from the MVP |
| How users reach memory | From **inside their LLM app** via a local **MCP server** (Jan and LM Studio both support MCP). Users should not need to open a separate ChatRecall app |
| Memory injection | **Never automatic.** Retrieval only when the user asks; use the client's tool-approval prompts |
| Fallback for models that can't call tools | Copy/export a "memory package" and paste it into chat |
| Plugins | Not required for archiving. MCP is the in-chat integration and is optional to enable |
| Offline | Must work with no internet after install (models and installer are the only downloads) |
| Inference dependency | Jan / LM Studio must keep working normally even when ChatRecall isn't running |

## MVP (v0.1.0) — Jan + LM Studio

Phased plan and exit criteria: see [ROADMAP.md](../ROADMAP.md). Scope revised 2026-11-17:
v0.1 is the core loop on macOS, Windows and Linux; semantic search and summaries move to v0.2.
Background saving: the MCP server by default, plus an optional always-on service.

Ollama clients are deferred to a later release (Ollama is a runtime and has no universal chat history).

- Automatic background archiving of Jan and LM Studio chats (incremental, de-duplicated)
- SQLite storage (WAL mode, transactions, parameterized SQL), FTS5 keyword search
- *(v0.2)* Semantic search using a small bundled CPU embedding model (optional add-on install); on-demand summaries using the user's Jan/LM Studio local server
- MCP server with tools: `recall_search`, `recall_context`, `recall_conversation`, `recall_list` (read-only), `recall_save` (requires approval)
- User-controlled context/token budget for memory packages
- Saved, reusable memory packages (e.g. `python-project.md`)
- Cross-application export: JSON / JSONL / Markdown
- Preserve archived chats even if source files are deleted (unless the user opts into syncing deletions)
- No telemetry; private conversations never appear in logs

## Known chat storage locations

| App | macOS location | Format |
|---|---|---|
| Jan | `~/Library/Application Support/Jan/data/threads/<thread_id>/` | `thread.json` + `messages.jsonl` |
| LM Studio | `~/.lmstudio/conversations/` (relocatable data dir) | `*.conversation.json`. LM Studio says this format may change, so importers must be version-aware |


## Planned repo layout

```
chatrecall/
├── src/chatrecall/
│   ├── core/          database.py, archive.py, search.py, models.py, paths.py  (Phase 1)
│   ├── importers/     base.py (shared sync loop), apps.py, jan.py (Phase 2), lmstudio.py (Phase 4)
│   ├── cli.py         the `chatrecall` command (Phase 2)
│   ├── export.py      JSON / JSONL / Markdown export (Phase 2)
│   ├── where.py       where your data is (Phase 4)
│   ├── mcp/           protocol.py, tools.py, server.py  (Phase 3)
│   └── memory/        retriever.py, embeddings.py, summarizer.py, context.py
├── tests/
├── docs/              architecture.md, integrations.md, privacy.md
├── README.md, LICENSE (AGPL-3.0-only), NOTICE, CLA.md, CONTRIBUTING.md, pyproject.toml
```

Tooling: Python 3.11+, pytest + GitHub Actions, Ruff, minimal core dependencies with optional extras.

## Milestones

1. **Storage foundation**: schema (`conversations`, `messages`, `memory_items`, FTS5 table), incremental import, search
2. **Jan integration**: importer + MCP retrieval
3. **LM Studio integration**: importer + MCP retrieval
4. **Intelligent memory**: embeddings, summarization, context budgets
5. **v0.1.0 release**: offline end-to-end test, exports, docs, packaging

## Phase 0 progress (2026-11-17)

Findings are in [docs/formats.md](formats.md); synthetic fixtures are in `tests/fixtures/` (rebuild with `scripts/make_fixtures.py`).
What's left is listed under Phase 0 in [ROADMAP.md](../ROADMAP.md). Key findings: Jan adds an edited message to the end of the chat and keeps the original (display is plain file order); LM Studio overwrites edited and regenerated messages, so ChatRecall only keeps LM Studio versions it saved before the overwrite (watching while the app is open matters). The storage schema must support message revisions (for LM Studio) and keep source order. Still open: Windows/Linux paths (CI fixtures for now) and tool-calling reliability (Phase 3).

## Original next step

Inspect real Jan and LM Studio conversation files to confirm what they contain
(model names, timestamps, system prompts, tool calls), then build the storage engine and first importer.

**Primary acceptance test:** Install ChatRecall once → use Jan normally → conversations are archived
automatically → ask Jan to recall something whenever you want.

## Storage design (Phase 1)

- **One write path:** importers call `Archive.sync_conversation(conversation, messages)` with the chat's *current*
  state in the source app. It's idempotent: re-syncing an unchanged chat changes nothing.
- **Message slots and revisions:** each message has a `key` (Jan: its stable id; LM Studio: its position). If a slot's
  text changes, a new revision is saved and the old one gets `superseded_at`. Messages that vanish from the source
  are superseded, never deleted. A slot that comes back unchanged is restored rather than duplicated.
- **Metadata vs content:** only role, text and thinking define a revision (`content_hash`); position, model and raw
  fields are updated in place.
- **Chats whose source file disappears** keep everything and get `source_deleted_at`; syncing them again clears it.
- **Frazy's own chats** have the source `frazy`. The app writes them straight into its archive through the core's
  `sync_conversation`, with no importer: `source_id` is a random ID of the app's, a message's `key` is `m` and its
  position, and what is only the app's goes under `frazy` in `metadata` (e.g. `{"frazy": {"stopped": true}}`). The rules
  for importers hold for it too: a chat in incognito mode is never written, and a reply that used the recall tools names
  them in `tools_used`, so that recall leaves that reply out (not the whole chat, see "Lookup chats" below). The archive
  is the only place these chats are in: deleting one there is deleting it.
- **Search** covers current message text by default; superseded revisions and thinking text are opt-in.
- **Safety:** every sync is one transaction; migrations run in a transaction and refuse a newer schema.

## Importing (Phase 2)

- **Importers only read.** They open the chat apps' files for reading and hand each chat's current state to
  `Archive.sync_conversation`. A test checks the fixture files are byte-identical after syncing.
- **Change detection:** `sync_state` (schema v2) stores a fingerprint per chat (file sizes + modified times). If it
  matches, the chat isn't opened. Files modified in the last 2 s get an empty fingerprint so they're re-read next
  time (timestamps can be too coarse to notice a second change within the same tick). `sync --full` ignores it.
- **Never save a half-read chat:** if a line won't parse or the fingerprint changes during the read, the chat is
  skipped this round (`ThreadUnreadable`, with a reason that never includes chat text) and retried next sync.
- **Deletions:** chats whose folder is gone are marked `source_deleted_at` and stay searchable. If the whole
  `threads/` folder is missing or empty, nothing is marked (guard against unplugged drives or reinstalls).
- **Sync history:** each sync writes a `sync_runs` row with its counts, shown by `chatrecall status`.
- **CLI:** standard-library `argparse`, zero dependencies. Chats are referred to by ChatRecall's numeric ID or a
  prefix of the app's chat ID. Exports use UTC ISO 8601 times; the terminal shows local time.

## MCP server (Phase 3)

- **Own protocol code, no dependencies.** `mcp/protocol.py` speaks newline-delimited JSON-RPC over stdio and is
  *dual-era*: legacy clients (2025-11-25 and earlier, including Jan 0.8.x) open with `initialize`; modern ones
  (2026-07-28) put the version in each request's `_meta`, get `resultType` and caching hints (`ttlMs: 0`,
  `cacheScope: "private"`) back, and can call `server/discover`. `ping` exists only in the legacy era. CI drives
  the real server with the official `mcp` SDK client in legacy, auto and 2026-07-28 modes (test-only dependency).
- **stdout is protocol only.** While serving, `sys.stdout` points at stderr, so a stray `print` can't corrupt
  the conversation. Logging goes to stderr.
- **Tools for small models** (`mcp/tools.py`): plain-text results capped at 20,000 characters (Jan cuts at 40,000)
  with "how to get the next part"; descriptions name the phrases that should trigger a search ("continue where
  we left off", "what did we decide") and tell the model to search before asking the user. Lessons from the
  Step A spike with Jan-v3.5-4B: say "Jan app" (bare "Jan" was read as January), don't wrap matches in brackets
  (models quote them), and if an app filter finds nothing, search all apps (the model set the filter unasked).
  The descriptions and the `app` filter name Jan and LM Studio; inside Frazy (`FRAZY_APPS`) they name Frazy as well.
  Messages from the last 2 minutes are left out of search, since they're the question being asked.
- **Lookup chats:** chats in which the model called ChatRecall's tools repeat other chats. Importers keep the
  names of tools a message called (`tools_used`, never inputs or outputs), and the tools label these chats and
  list them after the originals, so recall doesn't build answers on earlier answers (seen in the Phase 3
  acceptance test). They stay saved and searchable.
- **Automatic saving:** a background thread (`Saver`) with its own connection syncs at start, then every 5 s.
  Fingerprints make quiet rounds cheap, and quiet rounds don't write `sync_runs` rows. Several servers (one per
  chat app) can share the archive: WAL, transactions and idempotent syncs; a test runs two at once.
- **Deletion:** `chatrecall delete` and opt-in `--mirror-deletions`. `PRAGMA secure_delete` zeroes freed pages,
  an FTS5 `optimize` drops deleted words from the index, and a `wal_checkpoint(TRUNCATE)` clears the WAL; a test
  checks a deleted word no longer appears anywhere in the database files.
- **Usage log** (`logs/mcp-usage.jsonl`): method and tool names, times, durations, result counts and query
  length only, never query text or results.
- **Tests never see real chats:** an autouse fixture gives every test (and every server it starts) an empty
  fake home folder.

## LM Studio and both apps (Phase 4)

- **One sync loop** (`importers/base.py`): listing, fingerprints, "skip and retry" for unreadable chats, the
  2-second distrust window, deletions with the empty-folder guard, opt-in mirroring and run records are shared.
  Each app is a small `ChatSource` (list chats, fingerprint, files, read). `importers/apps.py` lists the apps for
  the CLI, the server and `where`.
- **LM Studio** (`importers/lmstudio.py`): found via `~/.lmstudio-home-pointer`, then `~/.lmstudio/conversations`;
  chats in sidebar folders (subfolders) are found too. Messages are keyed by position, so an overwrite becomes a
  revision and a shorter chat supersedes the dropped messages. The selected version is imported, others kept as
  metadata. Answer text comes from `contentBlock` text items; thinking separately; tool calls keep only the tool
  name (`tools_used`), and `toolCallResult` content is never imported (for ChatRecall's own tools it's archived
  text). A last reply with no stop reason in a file modified in the last 2 minutes is treated as still being
  written: left out, and the chat re-read next round, so half-finished replies don't become revisions.
- **No per-message times in LM Studio:** search's "skip the question being asked" check uses the time ChatRecall
  first saw a message instead, but only for the last two messages of a chat, so a freshly imported history is
  still searchable. Results without a message time show the chat's date.
- **Both apps everywhere:** `sync` (and `--app`), the server's automatic saving and `where` cover every installed
  app; an app that isn't installed is reported, not an error. One server (in either app) saves both apps' chats.
- **Where your data is** (`where.py`): `chatrecall where`, `chatrecall open` and the read-only `recall_info` tool
  share one description of paths, sizes and counts. `recall_info` doesn't make a chat a lookup chat.
- **How `recall_search` orders results** (tuned on the Phase 4 acceptance runs):
  1. Messages containing **all** the words, each chat's best match first (repeated failed questions in one chat
     can't fill every place)
  2. If there are fewer than asked for: more messages from **those same chats** containing some of the words
     (the name "Biscuit" was in the user's message, which lacked the word "breed")
  3. Then other chats' messages containing some of the words, in relevance order
  - **Lookup chats** (where ChatRecall's tools were used) repeat other chats word for word and have tempting titles.
    When any original chat matches, lookups are only **named in one line**, not listed; they're listed (labeled)
    only when nothing else matches. If only lookups contain all the words, originals with some of them come first
  - **Frazy's own chats** are never lookup chats: with recall built in, one lookup would hide everything else decided in
    a long chat. Only the replies that looked something up are left out, and the questions they answered come last
  - The candidate pool is at least 40 messages, so grouping and dropping lookups still leaves enough

## Memory packages and privacy controls (Phase 5)

- **Local incognito mode:** decided by the chat's title at query time (`🕶` prefix or `[incognito]`, any case), so
  renaming takes effect on the next save, with no schema change. `core.models.is_incognito` / `INCOGNITO_SQL` are the one
  definition. The recall tools exclude these chats (`search(exclude_incognito=True)`, `recall_list`, and
  `recall_conversation` answers that the chat is incognito, with no content); the user's own CLI (`list`, `show`,
  `search`, `where`) still shows them, marked.
- **Usage log:** off unless `--usage-log`. Logs connections (`initialize`) and tool calls only, not tool-list requests or
  notifications. Kept under ~1 MB by dropping the oldest half of the lines (written via a temporary file).
- **Memory packages** (`context.py`): `build_package` asks `recall.rank` (the same ordering as `recall_search`, moved
  out of the MCP tool so both share it) for original chats only, then fills the budget: each matching message with its
  neighbor (question ↔ answer), in rank order; a piece that doesn't fit is skipped so smaller ones further down still
  get in; leftover space goes to the best skipped piece, whole messages first and then one cut. The footer (chats that
  didn't fit, lookups left out) is only added if it fits, so a package never exceeds its budget (checked on 48 real
  packages). Tokens are estimated as characters ÷ 4. `recall_context` (a read-only tool, and a lookup tool) and
  `chatrecall context [--copy]` both use it; the clipboard uses `pbcopy`, `clip` (UTF-16) or `wl-copy`/`xclip`/`xsel`.
- **Imitated tool calls:** a 4B model in Jan wrote `[[recall_search:query=…]]` as reply text and then invented "earlier"
  details. `recall.lookup_chat_ids` also counts a chat as a lookup when an assistant message imitates a recall tool call
  (`[[tool`, `tool(`, `tool:`, `"name": "tool"`, `<tool`, for the four recall tools; checked at query time, so already
  saved chats are covered). Plain mentions and user messages don't count. On the real archive it flagged exactly the one
  fake chat.
- **Saved packages** (`packages.py`, schema v3 adds `key`, `topic`, `origin`, `approved_at` to `memory_items`): yours
  (`chatrecall package save`) are trusted; a model's (`recall_save`, opt-in via `KNOWN_TOOLS` / `OPT_IN_TOOLS`) wait for
  `chatrecall package approve`. `build_package` puts trusted saved packages first, then the chats, then unchecked ones
  only if there's room, labeled "written by a model in <app>, not checked by the user". A package belongs to a topic when
  the meaningful words of its name (or topic) and the topic asked about contain one another. `recall_save` can't change
  the user's packages or delete anything; text is capped at ~2,000 tokens; an update resets approval. The app name comes
  from the MCP `clientInfo` at connect (LM Studio reports `lmstudio-mcp-server-session`, shown as "LM Studio").
- **Tried in Jan (2026-11-19):** asked to "load my plan, then save a summary", Jan-v3.5-4B made five recall calls, wrote
  the summary into its reply and never called `recall_save`; asked directly afterwards, it saved it. Jan didn't prompt,
  because "Always allow ChatRecall" (chosen in Phase 3) covers every tool of the server, new ones included; ChatRecall's
  own approval (option B) is what still stands between a model's summary and the top of recall. `recall_save` is now
  annotated `readOnlyHint: false`. `recall_list`, like search, names lookup chats in one line when originals exist (the
  model had opened listed lookups first).
- **Approval in the app:** the connect line of the usage log records the MCP client features each app announces (names
  only). Jan 0.8.7 and LM Studio announce none, so no elicitation. `--trust-saves` makes the app's own per-call Allow dialog
  the approval (`approved_in_app` in the package's metadata; approving later with the CLI replaces it). `recall_save`'s
  description and result say which mode is on. Save wording: everyday phrases in the description, and when `recall_save`
  is on, `recall_context` / `recall_conversation` results end with a reminder to call it if the user asked to save.
- **Tried `--trust-saves` in Jan (2026-11-19):** "Remember that <a new detail>" was taken as a
  recall (an imitated `[[recall_search:…]]` and "noted in memory"); "yes save it" then saved, approved in the app. The
  saved text carried the imitated markup and a name with underscores (like `Garden_Party_2026`). Fixes: `recall.WORD` is letters and
  digits only (underscores split words; schema v4 re-keys saved packages), `[[…]]` markup is stripped from a model's
  saves, and the descriptions say that "remember that …" with new information means save (the search description says so
  too when `recall_save` is on). With the tool off, the model claimed "I've saved the detail" anyway: docs say how to tell.
- **Readable copies** (`copies.py`, agreed 2026-11-24): one switch, `chatrecall copies on|off`, stored in the archive
  (schema v5 adds a `settings` table) instead of a `--readable-copies` flag: with a flag, Jan's server, LM Studio's server
  and `sync` would each need it, and copies would silently stop when one lacked it. `copies.refresh` runs after every
  Saver round, after `sync` and after `delete`. Schema v5's `readable_copies` table maps each chat to its file and a
  signature (format version, `last_synced_at`, deleted-in-app time, title, count and newest ID of current messages); a
  chat is re-rendered only when its signature, file name or file is missing or different. `last_synced_at` moves only
  when the archived chat changes (not each time it is re-read), so a reply streaming in doesn't rewrite the copy every
  round. It has no foreign key on purpose: a row whose chat is gone names the file to remove. Files are `chats.noindex/<App>/<date> <title> (<id>).md`, written
  to a temporary file and renamed (two servers may refresh at once), with the current version of each message only.
  Incognito chats are included. The `.noindex` folder name keeps Spotlight out: tested on macOS, the data folder in
  Application Support is indexed, and a `.metadata_never_index` file has no effect on a folder (only on a volume). `copies off --remove`
  deletes only the files listed in the table, then the folder if it's empty.
- **`recall_export`** (opt-in, `readOnlyHint: false`): the model passes a chat ID and `md`/`json`; the file name comes from
  the chat's title and ID through the same `safe_name`, never from the model, and goes into `exports/` next to the
  archive, opened with mode `x` so nothing is overwritten ("(2)", "(3)", … on repeats). Incognito chats are refused, as
  in `recall_conversation`. `where` / `recall_info` show both folders.
- **Tried in Jan (2026-11-24):** asked for "the file for my garden chat" with no such chat saved, Jan-v3.5-4B called
  `recall_list(title=garden)`, which found the chat being asked in (Jan titles a new chat after its first question), and
  exported that. `recall.current_chat_ids` (for Jan, any question of the user's from the last 2 minutes, since Jan saves a half-written reply between tool calls; for LM Studio, an unanswered last question) now keeps that chat out of `recall_list`, and `recall_export` refuses it with a hint to say no
  chat matched. Also seen: a copy renamed in Finder is left alone (it's the user's file now) and the copy is written again
  under its proper name.
- **Acceptance test (2026-11-24), part 1:** a made-up coding project over five chats in both apps (plus an unrelated chat
  sharing one word). The first package (2,000 tokens) held only two chats: the model's replies were 400-1,500 tokens,
  mostly code, while the decisions sat in the user's 20-50-token messages in the other chats. `build_package` now fills
  in two passes: breadth (each matching chat, best first, gets its best piece: the user's words whole, the reply cut to
  a fair share of what's left, at least ~250 tokens per chat) and then depth (in rank order, finish cut messages and add
  more pieces). After the change the package held all five project chats and every decision, and none of 260 real
  packages (four budgets) went over budget. Also: when some chats contain all of a topic's words, chats with only one of
  them are left out (an "alarm clock" chat for "tide clock"; all but one word for longer topics,
  `recall.chat_word_counts`). Seen too: a follow-up typed into a new chat without naming the project (a bare
  "change that setting") can't be found by any topic search; the setup docs suggest naming the project. And LM
  Studio can put a new conversation into an older, empty chat, which keeps that chat's ID.
- **`tests/test_acceptance.py`** keeps the automated half in CI: a multi-chat project in both apps, every decision in the
  package within budget, the one-shared-word chat left out, long replies not crowding out other chats, saved summary first.
- **Acceptance test, part 2 (paste):** with only the pasted package, LM Studio's model continued the project with the right
  decisions but skipped the next step the user had named: the chats were in relevance order, all dated the same day.
  Packages now show the chosen chats oldest first, with times, and say so, so they end with the latest word. The paste
  test also showed that a chat where a package was pasted matches every topic word; `recall.lookup_chat_ids` now counts
  a message containing `PACKAGE_HEADER` as a lookup. (Also seen: SQLite reuses the ID of the newest chat after it's
  deleted, so a ChatRecall ID can later name a different chat. Left for a later phase; it needs a table rebuild.)
- **Acceptance test, result:** second paste, chats in date order ending with the user's stated next step: the
  LM Studio model's status table was right chat by chat (each decision, the bug fix, the open question, the plan) and it asked for nothing again, but it again proposed its own next step and stopped before writing code.
  Counted as passed (agreed 2026-11-24): the package carries what's needed in the right order; following a stated next
  step is the model's part.

## Deletion (Phase 6 Step A)

- **Order:** delete the rows and remember the chat (one transaction), then its copy (`copies.prune`, whether copies are on or
  off; a locked file is counted and retried, never raised), then erase, in a `finally` and last, because the copy's row
  held the title. `erase_leftovers` reports a checkpoint blocked by a reader; `delete` says so, `chatrecall erase` retries.
- **Stays deleted:** `forgotten_chats` (schema v6) holds the app, its chat ID, the old ChatRecall ID and the time. Checked before
  reading a chat and again inside `sync_conversation`'s transaction, since another process may have read it before the
  delete. Mirrored deletions aren't remembered: the app deleted those, and a restored backup should be saved again.
- **Permanent IDs:** `settings.last_chat_id`, kept by a delete trigger and used when inserting, so the table needs no rebuild.
  The upgrade starts it above IDs that only copies or packages still mention.
- **Leftover files** (`leftovers.py`) are matched by the app's chat ID where our exports write it, not by file name, and never
  deleted if they hold another chat. Only ChatRecall's own folders are searched.
- `tests/test_delete_everywhere.py`: 16 of the first 18 tests failed on the code before this step; breaking any of the
  15 rules they cover makes one fail.
