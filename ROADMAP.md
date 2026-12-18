# ChatRecall Roadmap

Status: agreed 2026-11-17, reviewed 2026-11-19. **Direction changed 2026-12-16:** ChatRecall becomes the memory of
our own chat app, and Jan and LM Studio are no longer used (see [ChatRecall app](#chatrecall-app)). Phases 0–5 and Phase 6
Steps A–C are done; the rest of Phase 6 is re-scoped for the app and Phase 7 is dropped. Design background is in
[docs/design.md](docs/design.md).

**2026-12-18: this repository is the memory engine for the Frazy AI project.** The Rust port (R1–R8) is done. The app
itself moves to its own repository, Frazy, which starts with an F0 trial (the bundled model engine, a Tauri vs SwiftUI
comparison for the screens, and calling this core from outside Python). When it is created, the [ChatRecall app](#chatrecall-app)
section below moves there. See the "Frazy app" row under Decisions for what stays here and what moves.

## Decisions

| Topic | Decision |
|---|---|
| Core language | **Rust** (decided 2026-12-16), so one core runs on the Mac, the phone (Own copy mode, a model on the phone) and later Android. Ported **before** the app is built, module by module behind the existing Python tests (see [Porting the core to Rust](#porting-the-core-to-rust)). The database file and schema don't change |
| Model engine | **llama.cpp, built into the app; no other engine** (decided 2026-12-16). The app ships llama.cpp's `llama-server` and starts it itself, so nothing else needs installing, and the same engine can later run on the phone. No Ollama or other "bring your own engine" option. **Later: bring your own model**, i.e. load any compatible model file (GGUF) from disk or Hugging Face, not only the app's list |
| Direction | **Our own chat app, with ChatRecall as its memory** (decided 2026-12-16). Jan and LM Studio are no longer used: their chats are imported once into the app, and ChatRecall stops saving from them in the background. Not a fork of Jan |
| v0.1 scope | **Core loop first**: auto-archiving, keyword search, in-chat recall via MCP, memory packages, exports. Semantic search and summaries move to v0.2 |
| Background saving | *Replaced 2026-12-16: the app saves its own chats; the always-on service becomes the app's hub.* Before: **Both, user picks**: by default the MCP server saves chats while Jan/LM Studio is open and catches up when it starts; an optional always-on service is available for people who want it. `chatrecall sync` works any time |
| Platforms | *Changed 2026-12-16:* **macOS first** (the hub), the phone next; Windows and Linux later. Before: macOS, Windows and Linux from v0.1 |
| Supported apps | *Changed 2026-12-16:* **our own app only**; Jan and LM Studio as a one-time import. Before: Jan and LM Studio in v0.1; Ollama clients later |
| Name | **ChatRecall** (package and command `chatrecall`). Renamed from LocalRecall to avoid confusion with [mudler/LocalRecall](https://github.com/mudler/LocalRecall); PyPI name free as of 2026-11-17, publish before or at v0.1 to keep it |
| License | **AGPL-3.0-only**, with a contributor license agreement ([CLA.md](CLA.md)) (decided 2026-12-17; MIT before, never published). Open source, but copies must stay open, including ones run as a service. The CLA keeps app-store releases and dual (commercial) licensing possible. Every source file carries an SPDX tag, checked by a test. Names and logos are protected by trademark, not by the license |
| Frazy app | **Its own repository, open source under AGPL-3.0-only** with the same CLA (decided 2026-12-18). **Stays here:** the Rust memory core, the memory tool definitions, sync-ready storage (device IDs, change log, deletion records), the data folder and `move`, the CLI, the MCP server and the importers. **Moves to Frazy:** the screens, the bundled llama.cpp engine and model manager, the hub service (Phase 6 D and F), pairing and sync between devices, and the phone apps. The app uses this core as a tagged git dependency. Where the repository lives (a `frazyai`-style organization or the owner's account) is decided when it is created |
| GitHub repo | **Public** (as of 2026-12-18; the plan was private until v0.1, and it went public earlier, under the AGPL and the [CLA](CLA.md)), under the owner's personal account (the `ChatRecall` organization name is taken; `chat-recall` is free if one is ever needed). Created with docs only before Phase 1 |
| Tools and side effects | **Tools only read, unless you turn one on.** Every MCP tool only reads the archive. A tool that changes anything (saving a memory package, writing an export file) is off until the user enables it, so a model can never change anything they haven't allowed (agreed 2026-11-19) |
| Your data in the code | **Never.** Tests, fixtures and docs use made-up examples, never the owner's chats or what they typed in test chats. Before every commit, the new content is scanned against the real archive (chat titles and message passages, compared without printing them) plus paths, names and emails (agreed 2026-11-19) |
| Version numbers | **Semantic Versioning, starting at 0.1.** 0.x means "still taking shape": commands, tool names and the settings format may still change. **1.0** comes once they've held steady in real use (likely after v0.2); from then on nothing users rely on breaks without a 2.0. The archive database always upgrades in place, at any version (agreed 2026-11-19) |
| Model source for semantic search / summaries | **Hybrid**: a small bundled CPU embedding model for semantic search (optional add-on install), and the app's own model engine for summaries (changed 2026-12-16; before: the user's Jan/LM Studio local server) |

## v0.1 — Core loop

Every phase ends with something that works and has tests.

### Phase 0 — Research spike (no product code)
- Document Jan's `thread.json` / `messages.jsonl` and LM Studio's `*.conversation.json` fields (roles, timestamps, model, system prompt, tool calls, edits/regenerations)
- Confirm the default data folders on all three OSes, plus LM Studio's relocatable data directory
- Confirm how Jan and LM Studio configure and launch a local MCP server, and that a typical local model will actually call its tools
- Build **sanitized fixture files** (no real chat content) for tests

**Done when:** a short `docs/formats.md` covers both apps on all three OSes, and fixtures are in `tests/fixtures/`.

**Status (2026-11-17): done for macOS.** Jan and LM Studio formats, live write behaviour, edits, and both MCP configs confirmed; fixtures for both match real files field-for-field. The two open items below don't block Phase 1.
Remaining:
- [x] Survey real LM Studio chats: structure confirmed from 3 single-turn chats; fixtures match field-for-field
- [x] LM Studio edits and regenerations: overwritten in place (edited messages get `edited: true`, old text isn't kept); revision-tracking fixtures added
- [x] Jan live write behaviour: only finished messages are written, file is sometimes rewritten, IDs are stable, links can cross chats
- [x] Jan edits: added as a new message at the end of the chat; the original stays, and Jan displays everything in file order. Tree links are written but not used for display. Fixture added
- [ ] Confirm Windows/Linux paths (Linux docs disagree): CI covers them with fixtures; a real-install check moved to Phase 7
- [x] Whether local models call tools reliably: tested in Phase 3 (Jan) and Phase 4 (LM Studio): yes when the question mentions past chats; less reliably for natural questions

### Phase 1 — Storage core
- SQLite schema: `conversations`, `messages`, `memory_items`, FTS5 index, schema-version table
- WAL mode, transactions, parameterized SQL, per-OS data folder
- Duplicate-free inserts using the source app + source ID + a content hash

**Done when:** 10,000 test messages store, reopen and search correctly with no LLM app running.

**Status (2026-11-17): done**, CI green on Linux, Windows and macOS. `src/chatrecall/core/`: `database.py` (schema v1, WAL, migrations via
`PRAGMA user_version`), `archive.py` (`sync_conversation` with revisions), `search.py` (FTS5 + BM25, safe query building),
`paths.py` (per-OS data folder, `CHATRECALL_HOME` override). 50 tests pass locally; the 10,000-message check writes in
~0.3 s, searches in <1 ms, and re-syncs unchanged chats in ~0.06 s (5 MB database).

### Phase 2 — Jan importer + CLI
- Read-only Jan importer: incremental import that only picks up new or changed threads
- CLI: `chatrecall sync`, `search`, `list`, `show`, `export` (JSON / JSONL / Markdown), plus `status`
- Keep archived chats when the source is deleted (deletion syncing is opt-in)

Agreed 2026-11-17:
- Find Jan's data via `data_folder` in Jan's `settings.json`, then the per-OS defaults (both Linux candidates), with a `--jan-dir` override
- Change detection: a `sync_state` table (schema v2) stores each thread's file sizes and modified times; unchanged threads aren't opened. Files modified in the last 2 s are always re-checked next time
- Half-written files: if a line won't parse or the files change while being read, skip that thread this round and retry next sync (never save a partial picture)
- Deleted threads stay archived and are marked deleted. If the whole `threads/` folder is missing or empty, nothing is marked deleted
- CLI uses the standard library's `argparse` (zero dependencies)
- Chats get short numeric IDs; `show`/`export` also accept a prefix of the app's chat ID
- Real deletion (`chatrecall delete`) and opt-in deletion mirroring move to Phase 3
- Real-data check: sync the real Jan threads into a throwaway database and compare counts only, no chat text printed

**Done when:** your 6 real Jan threads import correctly, a second sync adds nothing, and the fixture tests pass on all 3 OSes in CI.

**Status (2026-11-17): done.** CI green on Linux, Windows and macOS; merged (PR #2). `src/chatrecall/importers/jan.py`, `cli.py`,
`export.py`, schema v2 (`sync_state`, `sync_runs`). 99 tests pass. Real-data check (`scripts/check_real_jan.py`,
counts only): all 8 current Jan threads (54 messages) import with exact counts; a second sync and a full re-read
add 0; Jan's files are byte-for-byte unchanged.

### Phase 3 — MCP server (first end-to-end milestone)
- Read-only tools: `recall_search`, `recall_list`, `recall_conversation`
- When the host app starts the server, it catches up first, then watches the chat folders while the app is open
- Setup docs and a config snippet for Jan and LM Studio
- Users choose which tools are enabled (e.g. a setting or `--tools recall_search,recall_list`), so `recall_save` can be switched off entirely *(idea from mudler/LocalRecall)*
- `chatrecall delete ID` (user-run, permanent) and an opt-in setting to mirror deletions from the chat apps (moved from Phase 2)

Agreed 2026-11-18:
- Our own small stdio MCP code (JSON-RPC 2.0: `initialize`, `tools/list`, `tools/call`, `ping`), zero runtime dependencies. Built *dual-era*: the `initialize` handshake (2025-11-25 and earlier, which Jan and LM Studio use) and the 2026-07-28 per-request style, which arrived during this phase. The official `mcp` SDK (28 packages) is a test-only dependency, used in CI to check our server against the real client
- Step A first, a tool-calling spike: the real protocol module with `recall_search` only, plus `chatrecall mcp-config jan` to print a paste-ready entry. The owner adds it in Jan's UI (ChatRecall never edits Jan's config) and tries ~10 prompts, explicit to natural. The server logs only tool name, time, result count and query length, never query text or results. Then decide: reliable → step B; shaky → better descriptions, fewer tools, recommended models, or memory packages earlier
- Tool output is plain readable text (not JSON), capped well below Jan's 40,000-character limit (default ~20,000) with "ask for the next part"
- stdout carries protocol messages only; all logging goes to stderr (a test enforces it)
- Background saving: answer tool calls immediately while a background thread catches up, then poll every few seconds using the Phase 2 fingerprints (no `watchdog` dependency). `--no-sync` and `--interval` flags. Several servers on one database are safe (WAL, transactions, idempotent syncs)
- Settings are command flags for now (`--tools`, `--mirror-deletions`, `--interval`); a settings file waits for Phase 6
- `chatrecall delete` uses SQLite `secure_delete`, so deleted chats are overwritten in the database file

**Done when:** the primary acceptance test passes in Jan: chat normally → chats archived automatically → ask Jan to recall something → correct result.

**Status (2026-11-19): done.** Acceptance test passed in Jan; merged (PR #3). Step A spike passed in Jan 0.8.7 with Jan-v3.5-4B: the
explicit and semi-natural prompts all called `recall_search` with sensible keywords and used the results. The
misses ("continue where we left off" didn't search; an unasked `app` filter returned nothing; "Jan" read as January;
`[brackets]` quoted) shaped Step B's tool wording. Step B adds `recall_list`, `recall_conversation`, automatic
saving while Jan is open, `chatrecall delete`, `--mirror-deletions` and [setup docs](docs/setup.md).

### Phase 4 — LM Studio importer
- Version-aware parser (LM Studio warns that its format may change) that detects the format version and handles unknown formats gracefully
- Detect a custom data directory, with a manual-path fallback

Agreed 2026-11-19:
- Step A first: add ChatRecall in LM Studio and run a few recall prompts, then read only the structure of the new chat files (step types and field names, no text) to learn how LM Studio stores tool calls, whether it asks for approval and whether it limits tool output
- Match messages by position; changed text at a position becomes a revision, dropped messages are superseded (the storage core already does both). Only the selected version is imported; other versions are kept as metadata. `edited: true` is metadata only
- Thinking stored separately, debug blocks skipped, tool calls keep the tool name only (as for Jan)
- No per-message timestamps in LM Studio: messages get the time ChatRecall first saw them. Search's "skip the question being asked" check then skips only an unanswered user question first seen in the last 2 minutes (changed during the acceptance test: the first version hid every recent chat)
- One shared sync loop in `importers/base.py` (list, fingerprint, read, save, deletions, run record); Jan and LM Studio only describe how to find and read their chats
- `chatrecall sync` and the server's automatic saving cover both apps; `--app` picks one; `--lmstudio-dir` override
- Unknown formats never crash and never save half a chat: the file is skipped with a reason and retried
- **Know where your data is** (agreed 2026-11-19; part one of three, see Phases 5 and 6):
  - `chatrecall where`: every path ChatRecall uses (archive, logs, settings once they exist), with sizes, chat counts per app and the last save
  - `chatrecall open`: opens the data folder in Finder / Explorer / the file manager
  - `recall_info`, a read-only MCP tool: answers "where are my chats saved?" with the folder, size, chats per app, last save and what the usage log holds. It can be switched off with `--tools`, like the others. Tools stay read-only: the model can tell you the path but never opens or changes anything

**Status (2026-11-19): done.** CI green on Linux, Windows and macOS; merged (PR #4). Step A: Gemma 4 E4B in LM Studio
recalled Jan chats on all 3 prompts (LM Studio asks before each call). The acceptance test passed on the 4th run: Jan
recalled details from an LM Studio chat, and LM Studio recalled the original Jan trip-planning chat. The runs changed
how search orders results (see docs/design.md): each chat's best match first, partial matches fill spare places,
lookup chats are named in one line when originals exist, and the wording covers "what was I thinking about…" and
opening chats without asking. Real-data check (`scripts/check_real_lmstudio.py`): all 6 LM Studio chats exact,
tool names only, no tool output imported, files untouched. 179 tests.

**Done when:** the same acceptance test passes in LM Studio, and search inside Jan finds LM Studio chats (and the other way round).

### Phase 5 — Memory packages
- `recall_context`: assembles relevant excerpts within a user-set token budget
  - Packages use **original chats only** and follow search's ordering (each chat's best part first). Lookup chats (where
    ChatRecall's tools were used) are retellings by a model and may contain mistakes, and failed attempts add nothing:
    left in, they'd use up the budget before the original chat got in. Incognito chats are left out too
- Saved, reusable packages (e.g. `python-project.md`) and `recall_save` (requires approval)
- Copy/export fallback for models that can't call tools
- **Your data as files** (part two of three, opt-in):
  - Readable copies: a setting that keeps a Markdown copy of every chat in `<data folder>/chats.noindex/` (the name keeps Spotlight out), updated automatically, so your history is also plain files any editor opens. Deleting a chat removes its copy too
  - In-chat export ("give me the file for the trip chat"): writes only into `<data folder>/exports/` and is off unless enabled, since it's the first tool with a side effect
- **Local incognito mode** (agreed 2026-11-19): rename a chat in Jan or LM Studio so its title starts with `🕶` or contains
  `[incognito]`, and ChatRecall keeps saving it but leaves it out of every recall tool (search, list, read, packages).
  Rename it back and it's findable again. Uses the apps' own rename, so it works from their screens with nothing to install.
  - Wording for the docs and the tool descriptions: *"Incognito chats are still saved in your archive, so you keep the
    record, but your model can't find, list or read them through ChatRecall. Switch it off and they're findable again."*
  - Be explicit that this differs from a browser's incognito mode, where nothing is saved
  - `chatrecall list` / `show` / `where` still show incognito chats (marked as such): they hide from the model, not from you
- **Usage log off by default** (agreed 2026-11-19, option D): `--usage-log` turns it on for troubleshooting; it records tool
  calls and connects only (no tool-list requests, which were ~90% of the lines), and keeps at most the latest ~1 MB. Even
  without content, its timestamps show when someone uses their chats, so no record is kept unless asked for

Agreed 2026-11-20:
- Step A: local incognito mode and the usage-log change. Step B: `recall_context` plus the copy/paste fallback
  (`chatrecall context "topic" [--copy]`). Step C: saved packages (`chatrecall package …`, `recall_save`). Step D:
  readable copies (`chatrecall copies on`; first planned as a `--readable-copies` flag) and `recall_export`. Step E: acceptance test with a made-up multi-chat project
- Side-effect tools (`recall_save`, `recall_export`) are off by default: they must be named in `--tools`, and the chat
  apps ask before each call
- Budgets in tokens, estimated as characters ÷ 4 (no tokenizer dependency): about 2,000 by default, 8,000 at most.
  Excerpts keep a matching message together with its neighbor, so questions travel with their answers
- Saved packages come back through `recall_context` (a saved package for the topic comes first), not a separate tool
- Asking `recall_conversation` for an incognito chat says it's incognito, without content
- Readable copies include incognito chats: they're the user's own files; incognito only hides chats from the model
- No new dependencies: the clipboard uses each OS's own command
- Saved packages (agreed 2026-11-20, option B): a package **you** save (`chatrecall package save`) comes first in
  `recall_context` for its topic. A package a **model** saves with `recall_save` is labeled "saved by a model, not checked
  by you" and only comes back after the original chats, until you approve it (`chatrecall package approve NAME`); then it
  comes first too. `recall_save` can't overwrite your packages or delete anything, its text is capped at ~2,000 tokens,
  and updating a model package needs approving again
- Approving in the app (agreed 2026-11-20): neither Jan 0.8.7 nor LM Studio announces any MCP client features (checked
  via the connect log), so ChatRecall can't ask the user directly (elicitation). Instead, `--trust-saves` makes the app's
  own Allow dialog the approval: allowed saves are stored approved, labeled "allowed by the user in the app when saved".
  Without it, `chatrecall package approve` as above; later, an approve button in the optional GUI

**Status (2026-11-20):** Step A done: local incognito mode and the usage-log change (off by default, capped). Step B done: `recall_context` and `chatrecall context [--copy]`. Step C done: saved packages (`chatrecall package …`) and the opt-in `recall_save` (option B: a model's packages wait for approval). Step D done (2026-11-24): readable copies (`chatrecall copies on|off|status`) and the opt-in `recall_export`. Step E done (2026-11-24): acceptance test passed.

**Done when:** a package for a multi-chat project fits its budget, and pasting it into a fresh chat lets the model continue the work.

**Status (2026-11-24): done.** Acceptance test passed with a made-up coding project over five chats in Jan and LM Studio
(plus an unrelated chat sharing a word). The 2,000-token package held every project chat and decision and left the
unrelated chat out; pasted into a fresh LM Studio chat with ChatRecall off, the model summarized the project correctly,
chat by chat, without asking for anything again. Caveat: the small model chose its own next step instead of the one the
chats named, even with the chats in date order; saying the next step outright works with any model.
Fixes found along the way: packages cover every chat before adding detail (long code replies had crowded out two of four
chats), show chats oldest first with times, leave out chats sharing only one topic word, and treat chats where a package
was pasted as lookups. `tests/test_acceptance.py` keeps the automated half in CI. Follow-up: chat IDs can be reused after
a deletion (SQLite rowid reuse); fixed in Phase 6 Step A.

### Phase 6 — Optional always-on service
**Paused 2026-12-16 after Step C**, because the core moves to Rust: Steps D–F are built in Rust after the port, as part of
the hub, instead of being built in Python and ported. Steps A–C (Python) are done and are ported with the rest.

**Re-scoped 2026-12-16 for our own app** (proposed, to confirm): Step D becomes **macOS only**, because the service is the
app's hub; Windows and Linux service code waits. Step E stays (the app needs a safe home for its memory, and the
guard rails carry over). Step F changes: instead of "both apps' chats saved with the apps closed, on 3 OSes", the check
is that **the hub runs on its own on macOS, survives a log-out and restart, and saves nothing twice**. `--usage-log`,
`--trust-saves` and the MCP server stay as they are until the app plan decides their future.

Agreed 2026-12-01:
- Step A: deletion fixes (below). Step B: a trial service on macOS, to check access and idle use before building the rest.
  Step C: settings file (JSON). Step D: `chatrecall service`. Step E: choose and move the data folder. Step F: acceptance test
- A chat the user deletes stays deleted (only its IDs and the time are remembered); `chatrecall restore` undoes that
- Settings hold the data folder, app folders, interval and deletion mirroring; tools and `--trust-saves` stay per app.
  Order: `--db`, `CHATRECALL_HOME`, settings file, default
- Only one process saves at a time (a lock); the others answer and take over if it stops
- `move` refuses while a server is active and marks the old archive as moved; a moved folder is readable only by its owner

**Step A (2026-12-01), built:** planning tests showed that deleting a chat could leave its text in readable copies (with copies
off) or exports, skip the erase step if a file was locked, be undone by the next sync, and pass its ID to another chat.

**Step B (2026-12-02), trial passed on macOS:** `chatrecall service run` (saving, readable copies, clean stop on SIGTERM)
ran as a launchd user agent (`ProcessType Background`) for about 23 minutes. It read both apps' chat folders with no
permission prompt, and with ChatRecall switched off in each app it saved a new chat and its reply within one 5-second
round. Idle: about 0.5% of one core and 13 MB. Found and fixed: a chat re-read while a reply streamed in had its readable
copy rewritten every round. Also seen: an app starts its MCP server briefly while ChatRecall is being switched off, and
that server saves too (harmless today; the Step C lock decides who saves). To decide in Step D: a longer default interval
for the service (most idle use is the 5-second check).

**Step C (2026-12-16), built:** `settings.json` in a fixed per-OS place (on Linux the XDG config folder),
versioned so later settings fit in without breaking older files. `chatrecall config show / set / unset`. Every
command, MCP server and the service decide values in the agreed order. A damaged file stops ChatRecall with a
message and is never rewritten; unknown keys are kept; a file from a newer version is read but not rewritten.
The data folder can be read from the file, but `config set data-folder` waits for Step E (`move`). One saver at a
time: an OS file lock (`saver.lock`, released by the OS even after a crash); the others keep answering tools and
take over within one round.

- `chatrecall service install / uninstall / status` using each OS's native mechanism (launchd, Windows startup task, systemd user service)
- Low idle resource use; only changed files get processed
**Step E (2026-12-18), built, in Rust:** `chatrecall move FOLDER` (and `config set data-folder FOLDER`, the same move)
copies the archive with SQLite's own snapshot and ChatRecall's folders (readable copies, exports, logs), checks the copy
(SQLite's integrity check, every table row by row, every file byte for byte), and only then switches the settings file
over. The old folder gets a `MOVED.json` marker, so nothing starts a new, empty archive there (opening it says where the
archive went); removing the old copy is asked for, or `--remove-old`, or later `move --remove-old-copy OLD_FOLDER`. Every
ChatRecall process that has the archive open holds the folder's new **in-use lock**, so a move refuses while a chat
app's MCP server, the service or another command uses it (older savers are caught by the saver lock). Refused: network
drives, a folder inside the current one (or the reverse), a folder that already holds an archive or ChatRecall's
folders, too little free space, a move chosen by `--db` or `CHATRECALL_HOME`. Warned and confirmed: folders that iCloud
Drive, Dropbox, OneDrive, Google Drive, Box or Nextcloud sync (on macOS also Desktop and Documents), removable drives. A
moved folder is readable only by its owner. Moving back to the default folder clears the setting. `config unset
data-folder` points to `move` instead of leaving the archive behind. Decided: no `chatrecall setup` (the app asks on
first run, with the core's folder check); D and F move to Frazy (see Decisions). Checked on a copy of the real archive:
81 chats, all 12 tables and 89 files identical after the move. 437 Python and 29 Rust tests pass.

- **Choose where your data lives** (part three of three; needs the settings file this phase introduces):
  - `chatrecall setup` asks where to keep your chats on first run (default offered); `chatrecall config data-folder PATH` changes it later
  - One small settings file in a fixed per-OS place records the choice; every command, MCP server and the service read it, so app configs never need `--db`
  - `chatrecall move PATH` copies the archive safely, verifies the copy, switches over, and only then offers to remove the old one. It asks you to close the chat apps first, so nothing writes mid-move
  - Guard rails: warn about folders synced by iCloud, Dropbox, OneDrive or Google Drive (sync can corrupt a live SQLite database, and would upload your chats); refuse network drives (no WAL support)

**Done when** (changed 2026-12-16): the service installs, runs and stops cleanly on macOS, survives a log-out and a restart,
and only one process saves. Before: chats from both apps are archived with Jan and LM Studio closed and MCP off, on all 3 OSes.

### Phase 7 — Release v0.1.0 (dropped 2026-12-16)
A release of ChatRecall as a memory add-on for Jan and LM Studio no longer fits: the first release is the app itself. What
carries over to the app's own release: a full test with the internet off; the README privacy promises (local-only, no
telemetry, user-controlled deletion); CONTRIBUTING, SECURITY and the license (now AGPL-3.0-only, see Decisions); and re-checking the `chatrecall` name on PyPI
if a package is still published. Dropped: checking Jan's and LM Studio's folders on Windows and Linux, `mcp-config` for
`pipx` / `uv tool` installs, and the README model tips for Jan and LM Studio (the lesson stays: small models need an
instruction telling them to look things up, so the app's own instructions should say so).

## v0.2 — Intelligent memory
- First, check whether v0.1 keyword search is already good enough in real use; that decides how much v0.2 needs
- Semantic search: a small bundled CPU embedding model shipped as an optional add-on (`chatrecall[semantic]`), with a vector index (e.g. sqlite-vec) combined with keyword search
  - Weighted blend of keyword (BM25) and meaning scores, with the weights adjustable in settings *(idea from mudler/LocalRecall)*
  - Split very long messages into overlapping chunks before embedding, so meaning isn't lost at chunk boundaries; results still point back to the whole message *(idea from mudler/LocalRecall)*
  - One fixed embedding model; the database records which model made the embeddings, and changing models triggers a re-index
  - Downloaded at install time, fully offline after that; works even when no model is loaded
- On-demand summaries using the app's own model engine
  - Only available while a model is loaded; everything else keeps working without it
  - In chat, the model the user is talking to can summarize recall results directly, so saved summaries are a convenience, not a requirement

## ChatRecall app
**Direction decided 2026-12-16; the details below are for review.** Nothing in this section starts until the open
questions in Step 0 are settled.

**The idea:** a memory-first chat app of our own, with ChatRecall's core inside it, running local models through its own
model engine, on the Mac first and then the phone. It is not a fork of Jan: a fork would mean rewriting the memory layer
in Rust/TypeScript, merging a fast-moving upstream forever, and carrying Jan's own memory alongside ours.

### What carries over, and what changes
Carries over unchanged: the archive and keyword search, recall ranking, memory packages and their approval, local incognito
mode, deletions that really erase and stay erased, readable copies, exports, the settings file, the one-saver lock and the
always-on service (which becomes the hub).

Changes:
- **Chats are written by the app straight into the archive**, as their own source, instead of being read from another app's files
- **Recall is built in.** The app calls ChatRecall's core directly instead of going through MCP. The model still gets recall as
  tools, using the same tool definitions and descriptions that were tuned in Phases 3–5
- **Jan and LM Studio become a one-time import:** the existing importers bring the user's history into the app once; after
  that ChatRecall stops saving from them (turned off in both apps). The importers stay, but aren't kept up to date with
  future versions of Jan or LM Studio
- **The MCP server stays as it is** but isn't developed further until its future is decided (Step 0)

### Porting the core to Rust
Decided 2026-12-16; **this plan is for review**, and the port starts only on the go-ahead.

**What gets ported** (about 3,000 lines of Python): the core (database and schema upgrades, archive, search, settings,
lock), the memory logic (recall ranking, packages, context, readable copies, export) and the tool definitions and
descriptions. **What stays in Python, for now:** the Jan and LM Studio importers (a one-time import, Mac only), the CLI and
the MCP server, which call the Rust core during the port. Their future is decided with the app (Step 0).

**How:** a Rust crate, `chatrecall-core`, built as a Python module with PyO3/maturin. (R0 found that this needs one SQLite copy per process; see R0 results.) One module at a time is rewritten in
Rust, the Python module becomes a thin wrapper around it, and **the existing Python tests must pass unchanged** (only tests
of private helpers may move into Rust's own tests). Then the Python version of that module is deleted, so two working
copies of the same logic never live longer than one step. Bindings for Swift and Kotlin (UniFFI) come when the phone does.

**Ground rules for the port**
- **No behaviour changes during the port.** Fixes and features wait, or happen in Rust after their module is ported; a
  bug found in the Python version is fixed in both only if it can't wait
- **The archive file stays the same:** same schema (v6), same upgrades, and a newer archive is still refused cleanly.
  The user's real archive is backed up before the first run of Rust code against it
- **Same promises:** deletions really erase (secure delete, no leftovers), deleted chats stay deleted and their IDs are never
  reused, incognito chats are left out of recall, nothing is logged that holds chat text
- **CI builds and tests the Rust core on macOS, Windows and Linux**, as it does for Python today (cheap to keep, and Windows
  and Linux may matter again later)
- The data scan runs before every commit, Rust files included

**Port steps**
- **R0 — Spike (no product code):** install the Rust toolchain (rustup, on the go-ahead); a tiny crate that opens a copy of
  a test archive through `rusqlite` (with SQLite and FTS5 built in) and runs the same full-text search as Python, to check
  the results and their order match (Python uses SQLite 3.54.1 today); `maturin develop` working with the editable
  install and pytest; and a build of the crate for the iPhone (`aarch64-apple-ios`), to prove the phone path on day one.
  **Done when:** all three work, or what doesn't is known and has a plan
  **R0 results (2026-12-16): passed, with one finding that changes how the port runs.**
  - Rust 1.100.1 installed with rustup (in `~/.cargo`; shell profile left unchanged). `maturin` 1.16 added to the venv
  - **Search matches exactly.** The same full-text search through `rusqlite` (its own SQLite 3.55.0) gave identical
    results, order, scores and snippets to Python (SQLite 3.54.1): 360 runs on a made-up archive with tricky text
    (accents, decomposed accents, CJK, Arabic, Cyrillic, emoji, ligatures, stemming, FTS operators typed as words,
    stray quotes), and 185 runs / 3,160 hits on a temporary copy of the real archive (only counts compared; copy deleted)
  - **One porting rule found:** Rust's `\w` isn't Python's. Using `[\p{L}\p{N}_]` instead matches Python for every
    character Python 3.13 knows (Unicode 15.1); it differs only for ~4,400 characters added in newer Unicode versions,
    which Python will pick up too when it updates. Without this, queries like `x²` or `½` found nothing
  - **The iPhone build works:** SQLite with FTS5 and the Unicode regex compile for the iPhone and its simulator
    (`aarch64-apple-ios`, `aarch64-apple-ios-sim`); not yet run inside an iPhone app
  - **A Rust module loads next to the editable install** and Python calls it (`maturin develop`, abi3 for Python 3.11+)
  - **Finding: two copies of SQLite in one process break locking.** With Python holding a write transaction, a Rust
    module using its own bundled SQLite opened and closed the archive, which silently released Python's lock: another
    process then got the write lock too (shown in a test). Two writers at once can corrupt the archive, and ChatRecall
    runs several processes. So Python and Rust must never use **different** SQLite copies on the archive in one process.
    Two fixes, both shown or sized in R0:
    - **A. Rust links Python's own SQLite** (tested on this Mac: Homebrew's library; the lock held). Smallest change, but
      tied to how each Python is built: fragile on Windows and in CI, and the end-state app uses a bundled SQLite anyway
    - **B. Rust owns every connection from R1.** `open_database` returns a Rust connection with the small part of the
      sqlite3 API ChatRecall uses (`execute`, rows by name and index, `fetchone`/`fetchall`, `executescript`,
      `in_transaction`, `close`; autocommit with explicit `BEGIN`, which keeps it simple). Python's sqlite3 never opens the
      archive again, every OS uses the same bundled SQLite as the final app, and the modules on top port as planned
    - **Decided 2026-12-16: B.** Python's sqlite3 never opens the archive once R1 is done

- **R1 — Database and connection:** Rust owns every connection (option B above): opening, creating and upgrading the
  archive, the schema, the connection settings, and the small sqlite3-style connection Python uses. The data types move with R2
  **R1 results (2026-12-16): done** on branch `rust-r1-connection`. `crates/core` opens the archive, applies its settings and
  upgrades (schema v1–v6 unchanged) with SQLite 3.55.0 bundled; `crates/py` gives Python a connection with the part of the
  sqlite3 API ChatRecall uses, raising sqlite3's own exception classes. The build moved from hatchling to maturin; CI builds
  the core and runs `cargo fmt`, `clippy` and `cargo test`. A guard makes the whole test suite fail if Python's sqlite3 opens
  anything, and a regression test checks that a write lock survives another connection opening and closing. 319 Python
  and 3 Rust tests pass. A copy of the real archive read identically through the old and new code (chats, messages,
  search scores and snippets, summaries, `where`, context packages). Rows are read in full when a statement runs (fine
  for ChatRecall's queries; revisit if a query ever returns very many rows)
- **R2 — Archive and data types:** saving chats, revisions, deletions (`forgotten_chats`, secure erase, ID never reused), restore
  **R2 results (2026-12-17): done.** Decided: the data types are **Rust classes shaped exactly like the dataclasses**
  (same constructors, read-only attributes, equality, hashing and repr), with a type stub (`_core.pyi`) that a test keeps
  in step with the module. `metadata` stays a real dict, made once per object (a read-only mapping was planned but would
  break `json.dumps` in exports and `isinstance(..., dict)` in the tools). `crates/core` now has `json` (writes exactly what
  Python's `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False)` wrote and reads what `json.loads` read,
  including `NaN` and big integers; a float tie found by testing is rounded half to even, as Python does), `models`
  (the types, `content_hash`, the incognito check) and `archive` (every read and write). `Archive` in Python is a thin
  wrapper that keeps the connection and the clock; the clock is read exactly where it was before.
  Checks: 323 Python and 11 Rust tests pass; the 320 existing tests are unchanged except one that patched a private method
  to simulate a mid-sync failure (it now uses a temporary trigger, same assertions). New permanent tests compare the core
  with the old Python code as a reference: JSON on random values and 50,000 floats, `content_hash`, and the incognito
  check for every Unicode character. On a copy of the real archive: every stored hash and JSON value is reproduced, and
  the old and new code, syncing the same real chats and then test chats with edits and deletions under the same fake
  clock, produced identical tables. Known, harmless differences: dict keys that are all numbers are sorted as text, not
  as numbers (metadata keys come from JSON, so always text); `find_conversations` treats only ASCII digits as an ID;
  a wrong type for a field (e.g. a float position) is refused when the object is built instead of being stored as is
- **R3 — Search:** building the full-text query and the search itself
  **R3 results (2026-12-17): done.** `crates/core/src/search.rs` builds the safe full-text query (words are
  `[\p{L}\p{N}_]`, as found in R0) and runs the search with the same SQL; `core/search.py` is a thin wrapper with the
  same arguments. New permanent tests keep the old Python search as the reference: 40 tricky queries × 12 option sets on
  an archive of tricky text (accents, CJK, Arabic, emoji, ligatures, FTS operators typed as words), and query building on
  random text, all identical. On a copy of the real archive, 518 searches with 7,898 results matched exactly. The one
  expected difference stays as in R0: characters added in Unicode versions newer than Python's count as word characters
- **R4 — Memory logic:** recall ranking, lookup and incognito rules, context packages, saved packages
  **R4 results (2026-12-17): done.** `crates/core` now has `recall` (ranking, lookup and current-chat rules, word
  counts), `packages` (saved packages) and `context` (memory packages), plus `text` (Python's character counting,
  cutting and whitespace; local-time dates) and plain `json.dumps` output (saved packages store metadata that way). The
  three Python modules are thin wrappers with the same names, arguments and defaults; `Ranked`, `Package` and
  `SavedPackage` are Rust classes, the first two with changeable attributes as before. Error messages that quote a name
  still use Python's `repr`. The Python code is frozen in `tests/reference/` as the specification, and new permanent
  tests compare against it on randomized archives (long replies, lookup chats, imitated tool calls, a pasted package,
  incognito chats): every ranking field, every saved-package operation (rows written, labels, error texts) and full
  memory packages over many topics and budgets, in four time zones. 339 Python and 14 Rust tests pass, the existing
  ones unchanged. On a copy of the real archive: 104 rankings and 104 memory packages identical, same 39 lookup chats.
  Found: the core's time library re-reads the time zone about once a second (Python on `tzset()`), so after a
  time-zone change the dates can lag by up to a second. Known differences, as before: only ASCII digits count as a
  package number; a non-text `saved_by` (which ChatRecall never writes) is shown as JSON
- **R5 — Files:** readable copies and export
  **R5 results (2026-12-17): done.** `crates/core` now has `export` (records; JSON, JSONL and Markdown; file names)
  and `copies` (readable copies: names, writes through a temporary file, refresh, prune, on/off). The JSON writer is one
  configurable writer for every way the Python code called `json.dumps` (archive, saved packages, JSON and JSONL
  exports). Copies on Windows keep CRLF line endings, as Python's text-mode writes gave them. `export.py` and
  `copies.py` are thin wrappers; `leftovers.py` (finding exported files that hold a deleted chat) stays in Python for
  now. The one test that patched a private function now uses a really locked file (read-only folder; on Windows, the
  file held open). Compatibility tests against the frozen Python: export records, all formats and file names on
  randomized chats (every kind of line break, revisions, chats deleted in their app); readable copies on twin
  archives through on, edits, a rename, a delete, prune and off with remove, with byte-identical folders and
  bookkeeping. 342 Python and 15 Rust tests pass. Real archive copy: 81 chats exported identically in every format, and
  81 readable copies byte-identical. Known difference: timestamps after about the year 2100 are exact in the core,
  where Python's float division could be a millisecond off
- **R6 — Settings and the saver lock**
  **R6 results (2026-12-17): done.** `crates/core` now has `settings` (where the file lives on each OS, reading
  with the same checks and messages, writing through a temporary file with unknown keys kept and newer files left
  alone, and the order values are decided in), `lock` (the saver lock) and `paths` (the default data folder, `~`
  expansion, and paths written the way Python wrote them). `settings.py`, `lock.py` and `paths.py` are thin wrappers;
  the `chatrecall config` commands stay in Python. The lock now uses the OS's whole-file lock; on Windows that covers
  the one byte the Python code locked, so an older ChatRecall and this one still keep each other out (tested both
  ways). Compatibility tests against the frozen Python: 1,500 random settings files read alike (same values, or the
  same message), 600 rewritten byte for byte, odd files (empty, a byte-order mark, not UTF-8, NaN, repeated keys, a
  folder in the file's place), 800 random resolutions, the interval parser, and the lock held by one version and
  tried by the other. 412 Python and 21 Rust tests pass. On this Mac the real settings resolve identically. Known
  differences, none of which ChatRecall writes: `~name/...` (another user's home) isn't expanded, so it's refused as
  not a full path; text that isn't valid Unicode (a lone surrogate) is refused as not valid JSON; a `version` too big
  for 64 bits is refused; an interval written with non-ASCII digits is refused; a huge interval number stops with the
  usual message where Python crashed
- **R7 — Tool definitions:** the tools' names, descriptions and results, as data the app and the MCP server both use
  **R7 results (2026-12-18): done.** `crates/core` now has `tools`: each tool's name, title, description (which
  points to the other tools that are on), input schema and hints, and the full call: checking the arguments the way
  small models send them, then the result text for `recall_search`, `recall_list`, `recall_conversation`,
  `recall_context`, `recall_save` and `recall_export`. A call checks its arguments before opening the archive, as
  before. `recall_info` describes this computer's folders and the chat apps found on it, so the MCP server still
  answers it in Python, and the app will answer it its own way. `mcp/tools.py` is a thin wrapper; the MCP protocol
  stays in Python. Python's quoting of text in results (`repr`) is in the core too. Compatibility tests against the
  frozen Python: about 1,700 calls on randomized archives with five different sets of tools turned on, odd arguments of
  every kind, long chats that need cutting, every description and schema, saving (twin archives, both with and without
  `--trust-saves`) and exporting (byte-identical files). 423 Python and 25 Rust tests pass. Real archive copy: 608 tool
  calls give identical answers, 162 exports are byte-identical, and a saved package is stored identically. Known
  differences: a chat ID too big for the archive is "no saved chat" where Python crashed; a number written with
  non-ASCII digits isn't read as a number; an export's timestamp and its time check share one clock reading;
  characters newer than Python's Unicode version may be quoted unescaped
- **R8 — Check:** the whole test suite on the Rust core on all 3 OSes; the Python CLI and MCP server run on it against a
  copy of the real archive; idle CPU and memory no worse than the Python service
  **R8 results (2026-12-18): passed; the port is done.** Checked against the last pure-Python version (just before R1),
  run side by side on twin copies of the real archive:
  - **CLI:** 344 commands (status, list, search, show, context, export, packages, copies on/off, sync, delete, restore,
    erase, config, errors) give identical output; the 142 files they wrote are identical except the export time inside
    20 JSON exports
  - **MCP server:** 292 responses over stdio are identical: the handshake, tool lists in both protocol eras, discovery,
    errors, and every tool, saving and exporting included
  - **The original tests:** the pre-port test suite, unchanged, passes on the Rust core (312 of 315); the 3 others
    patched private functions that are now inside the core, and were rewritten in R2 and R5 to test the same thing
  - **Idle cost of the service** (3 minutes side by side, optimized build): CPU 0.20% vs Python's 0.23%, memory 28.1 MB
    vs 29.6 MB. Full sync, search with memory packages, and export all ran faster too
  - **All 3 OSes:** the whole suite runs on the Rust core in CI on macOS, Windows and Linux. One timing test was flaky on
    Windows (a new chat copied file by file could be saved half-copied, then again); it now appears in one rename
  - **iPhone:** the core builds for the iPhone and its simulator, and its own tests pass on the iPhone simulator (SQLite
    with search, file locks, settings, the archive). CI now builds it for both on every change
  - **Still in Python, as planned:** the CLI, the MCP server and its protocol, the Jan and LM Studio importers, and
    `recall_info` (where.py). Also still in Python: `leftovers.py` (finding exported files that hold a deleted chat,
    kept in Python in R5)

**Done when:** every module above runs in Rust, all tests pass on all 3 OSes, the Python versions are gone, and the core
builds for the iPhone.

### How devices work together: the user picks
One device is the **hub** (normally the Mac, running the Phase 6 service). Every other device picks a mode in its settings:

| Mode | Where the memory is | Works when the hub is unreachable? |
|---|---|---|
| **Remote** | Only on the hub; the device asks the hub | No |
| **Own copy** | A full copy on the device, synced with the hub when both can reach each other | Yes (recall from its copy) |
| **Automatic** | A copy on the device; uses the hub when reachable, its own copy otherwise | Yes |

The app looks and behaves the same in every mode; only where the memory comes from changes. The mode can be changed later:
switching to Remote offers to erase the device's copy, and switching to Own copy downloads it.

### Ground rules
- **AGPL's network rule:** whenever another device uses the app's screens through the hub (Remote mode), the app shows an
  **About → Source code** link to the source of the exact version it runs
- **No cloud, in any mode.** Devices talk directly, on the home network or through a private link the user sets up
  (e.g. Tailscale). No ChatRecall server exists. If a relay is ever offered, it only sees encrypted data
- **Devices pair explicitly** (a code or QR shown on the hub); an unpaired device gets nothing. Unpairing removes its
  access, and in Own copy mode offers to erase its copy
- **Sync-ready data from day one**, even though syncing ships later: every chat and memory item records which device made it,
  changes are kept as a log (added / edited / deleted), and deletions leave a record (as `forgotten_chats` does today), so
  a chat deleted on one device is deleted on all of them and never comes back from a device that was offline
- **Never sync the database file itself** (iCloud/Dropbox can corrupt a live SQLite file, see Phase 6); devices exchange the change log
- **Existing promises carry over:** tools only read unless turned on, model saves need approval, incognito chats are never
  saved or synced, deletions really erase, no telemetry
- Own copy mode puts all of the user's chats on that device; the app says so plainly when the mode is picked
- Small models need to be told to look things up (learned in Phases 3–5): the app's own instructions to the model say so

### Steps
- **Step 0 — Decide:** the open questions below
- **Port — the core to Rust:** steps R0–R8 above
- **Step 1 — Finish Phase 6 for the hub, in Rust:** Step E (data folder and `move`) done here (2026-12-18); Step D (the hub service, macOS) and Step F (the hub check) are built in Frazy, with Remote mode (see Decisions)
- **Step 2 — Sync-ready storage:** schema change for device IDs, the change log and deletion records, on the current archive.
  No syncing yet. Useful on its own: the log makes "what changed since…" cheap.
  **Built (2026-12-18), schema v7:**
  - **Device ID:** made once per archive (`settings.device_id`); `move` keeps it. A backup copied to a second machine
    carries the same ID, which pairing (Step 4) must catch
  - **uids:** every chat, message and memory package has a random `uid` (the same on every device, unlike the numbered
    IDs) and records the `device` that made it. Existing items get one in the upgrade
  - **The change log** (`changes`): order number, device, time, kind (chat / message / package), uid, the chat's uid,
    and added / edited / deleted. IDs and times only, never text, so deleting still erases. Database triggers write it,
    so no write path can skip it. Not logged: when a chat was last read, and whether its file is still in its app
    (this device's own bookkeeping). A deleted chat is one row (its messages go with it). The log starts at the
    upgrade (what was there before isn't written into it) and is never cleaned up yet (Step 5)
  - **Deletion records:** a deleted chat or package leaves a "deleted" row with its uid. `forgotten_chats` still stops
    a deleted imported chat from being saved again; a restored chat comes back as a new item with a new uid
  - **`chatrecall changes [--since N] [--json]`:** reads the log, naming items as they are now
  - **Checked:** an unchanged sync (also `--full`) logs nothing; every write path logs (import, edit in the app,
    replaced message, delete, mirrored deletion, package save by the user or a model, approve, delete); the log holds no
    chat text; `move` keeps the device ID and the log. On a copy of a real v6 archive (81 chats, 291 messages): the
    upgrade takes 7 ms, every table is identical, the file grows from 958 KB to 1.03 MB. A full sync of the real apps
    into a new archive takes the same time as before (0.16 s) and logs 80 chats and 240 messages
  - **Left for later:** the "sensitive" marker for defender facts waits for the defender's design; the conflict rule
    and log cleanup are Step 5
- **Step 3 — The Mac app:** screens built with Tauri 2 (proposed: web-tech screens around the Rust core, which also run on
  phones and can be served to a phone's browser for Remote mode), chat window, the bundled llama.cpp engine (started and stopped by the app), a small model manager
  (a short list of tested models, downloads from Hugging Face only when the user asks, a check that a model fits in
  memory), recall built in, chats saved into the archive, and the one-time import of Jan and LM Studio history. The app
  talks to the engine only through its OpenAI-style chat API, so engine updates stay contained.
  **Done when:** a new chat in the app can recall an earlier one, including an imported one; deleting a chat in the app
  really erases it; incognito chats aren't saved; it works with the internet off
- **Step 4 — Remote mode:** pairing, and the phone (or another computer) using the hub over the home network or a private link
- **Step 5 — Own copy mode, then Automatic:** sync through the change log, the conflict rule, re-sync after long offline gaps
- **Later — bring your own model:** load any compatible GGUF model from disk or Hugging Face, with a warning that untested
  models may be worse at recall
- **Step 6 — Optional model on the phone (llama.cpp there too):** only after a test shows a ~4B model handles recall acceptably on a phone
  (speed, battery, heat)

**Done when (whole plan):** on a Mac and a phone, a chat saved on one is recallable on the other in every mode the user picks;
a chat deleted on either is gone on both, including after one was offline; and nothing ever leaves the user's devices.

### Defender: helping people defend themselves online
Decided 2026-12-18. The project's second intention: help people defend their online presence against scammers, other
attackers and AI agents. It builds on what makes the app different, a private AI that knows its user, instead of competing
head-on with the protections Google, Apple and security companies already ship. In this order:

1. **Scams first, as a personal second opinion.** Start inside the app with **"Is this a scam?"**: the user pastes or
   shares a message (text, email, a link, a call they describe) and the local model checks it, including against what the
   memory knows about them: which bank they really use, who their real contacts are, a family code word they chose. For
   example: *"This says it's from your bank, but you bank somewhere else."* Generic filters know scam patterns; only a
   private memory knows the person. Natural extension: **family protection**, e.g. helping someone check things for an
   older parent
2. **An agent guard, built into the app from the day it gets tools** (web pages, files, email): content from outside is
   marked as untrusted, hidden instructions in it are never followed, and actions need the user's approval. A safety
   feature of the app, not a separate product
3. **Exposure later** (data brokers, leaked accounts, what's public about the user): most likely by working with an
   existing open-source tool rather than building one

Ground rules for the defender:
- **Local only.** Messages checked never leave the device; the same promises as the rest of the app (no cloud, no telemetry)
- **Nothing is read without being asked.** The app checks what the user gives it; watching mail or messages automatically,
  if ever, is opt-in and per source
- **A second opinion, not a guarantee.** Answers explain the warning signs and say how sure they are, and the app says
  plainly that a message it doesn't flag can still be a scam
- **Personal facts for the defender are memory the user controls**: they see, edit and delete them like any memory package

Background (2026-12-18): AI-powered scams are the largest harm (the FBI logged about $893 million in reported AI-related
losses for 2025); Google already runs on-device scam detection in Android's Phone and Messages apps; data-broker removal is
crowded (paid services, plus several open-source local tools in 2026); defence against prompt injection is mostly
enterprise tooling so far.

### Open questions (Step 0)
- ~~Model engine~~ — decided 2026-12-16: llama.cpp built in, no other engine (see Decisions)
- ~~Core language~~ — decided 2026-12-16: Rust, ported first (see Decisions)
- **Screens:** Tauri 2 (proposed; web-tech screens on Mac, iPhone and Android around the Rust core) or native SwiftUI on Apple
  devices (calls the Rust core through UniFFI; best feel, Apple only)
- **Phone platform first:** iPhone, Android, or the web page
- **What the agent does:** memory-first chat only (recall and saving), or later also actions (files, reminders, web)? On
  2026-12-12 the answer was "neither for now"; this plan assumes memory-first chat only
- **Conflict rule** for a memory package edited on two devices while apart: keep both and show them, or newest wins
- **Which settings follow the user** to every device (incognito marker, tool switches) and which stay per device (mode, data folder)
- **The MCP server's future:** keep it so other apps that speak MCP can still reach the memory, or retire it
- ~~Audience~~ — decided 2026-12-17: **others too**, not only the owner. The app needs real packaging (signed and notarized,
  updates), a privacy policy, setup that picks a model the Mac can handle, and a small beta before a public release

## Later
- Optional encryption at rest
- Ideas saved for the app's interface:
  - An on/off **incognito toggle** per chat (the same setting as the title marker)
  - The "know where your data is" view: paths, sizes, chats per source, open-folder button
