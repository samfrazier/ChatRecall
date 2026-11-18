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
│   ├── importers/     jan.py (Phase 2), lmstudio.py  (ollama_clients.py later)
│   ├── cli.py         the `chatrecall` command (Phase 2)
│   ├── export.py      JSON / JSONL / Markdown export (Phase 2)
│   ├── memory/        retriever.py, embeddings.py, summarizer.py, context.py
│   └── integrations/  mcp_server.py
├── tests/
├── docs/              architecture.md, integrations.md, privacy.md
├── README.md, LICENSE (MIT), pyproject.toml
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
