# ChatRecall

**Your local LLM chats, saved automatically and recallable from any app.**

ChatRecall quietly archives the conversations you have in [Jan](https://jan.ai) and
[LM Studio](https://lmstudio.ai) into one private, searchable SQLite database on your own machine.
When you want something from a past chat, you ask your model, and ChatRecall finds it through
a local MCP server, even if the chat happened in the other app or with a different model.

> ChatRecall saves your conversations automatically, but your memories belong to you.
> You decide what to retrieve, what to share, and when to use it.

> **Status: early development.** Jan and LM Studio chats are saved automatically while either app has
> ChatRecall running, and your model can recall chats from both apps in either one. Memory packages are
> next. See the [roadmap](ROADMAP.md).

## Principles

- **100% local and offline.** No cloud, no accounts, no telemetry. Your chats never leave your machine
- **Read-only toward your apps.** ChatRecall reads the chat files Jan and LM Studio already save. It never modifies them, and it needs no proxy or app plugins
- **Memory only when you ask.** Nothing is injected into your chats automatically. Recall happens through tools your chat app asks you to approve
- **Lightweight.** Saving and keyword search need no extra AI model

## Planned for v0.1

- Automatic archiving of Jan and LM Studio chats (macOS, Windows, Linux)
- Keyword search across all your chats, from the command line or inside your chat app
- In-chat recall via MCP: `recall_search`, `recall_list`, `recall_conversation`, `recall_context`
- Reusable "memory packages" sized to fit your model's context
- Export to JSON, JSONL and Markdown

Semantic (meaning-based) search and summaries are planned for v0.2.

## Try it (development version)

```bash
chatrecall sync                    # archive new or changed Jan and LM Studio chats (read-only toward both)
chatrecall list                    # one line per chat, with short IDs
chatrecall search sourdough        # keyword search; "quotes" for exact phrases
chatrecall show 3                  # read a chat (or use the start of Jan's chat ID)
chatrecall export 3 -f md          # Markdown, JSON (-f json) or JSONL (-f jsonl); -o FILE or FOLDER
chatrecall status                  # where the archive is and what's in it
chatrecall delete 3                # permanently delete one chat from the archive (restore: allow it again)
chatrecall context garden script --copy   # a memory package to paste into any chat
chatrecall package save garden script      # save it for reuse (also: list, show, export, approve, delete)
chatrecall copies on               # keep a readable Markdown file of every chat, updated automatically
chatrecall where                   # where your data is saved and where chats are read from
chatrecall open                    # open the data folder
chatrecall mcp-config jan          # settings to add ChatRecall in Jan (see docs/setup.md)
```

To keep a chat saved but out of recall, rename it in Jan or LM Studio so its title starts with 🕶 or
contains `[incognito]` ([local incognito mode](docs/setup.md#local-incognito-mode)).

To use it inside Jan or LM Studio, follow [docs/setup.md](docs/setup.md). While either app is open,
ChatRecall saves new and changed chats from both automatically. Without it, run `chatrecall sync` whenever you like; it only reads chats that
changed. Chats you delete in an app stay in the archive, marked as deleted in that app, unless you turn on
`--mirror-deletions`.

## Development

The core is being ported to Rust (`crates/`), so building ChatRecall needs the Rust toolchain
([rustup](https://rustup.rs)). The Rust core is built into the package as `chatrecall._core`, and it owns every
connection to the archive: Python's `sqlite3` never opens it.

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # builds the Rust core too
.venv/bin/maturin develop                                    # rebuild after changing Rust code
.venv/bin/pytest
cargo test --workspace
.venv/bin/ruff check . && .venv/bin/ruff format --check .
cargo fmt --all --check && cargo clippy --all-targets -- -D warnings
.venv/bin/python scripts/check_real_jan.py        # optional: check against your real Jan chats (counts only)
.venv/bin/python scripts/check_real_lmstudio.py   # optional: the same for LM Studio
```

## Docs

- [Setup](docs/setup.md): adding ChatRecall to Jan and LM Studio, the tools, options and privacy
- [Roadmap](ROADMAP.md): phases, decisions and exit criteria
- [Design notes](docs/design.md): goals and architecture
- [Chat storage formats](docs/formats.md): how Jan and LM Studio store chats, and what that means for importing

## Not to be confused with

[mudler/LocalRecall](https://github.com/mudler/LocalRecall), an unrelated project: a general-purpose
knowledge base and RAG API for AI agents. ChatRecall is focused on archiving and recalling your own chat history.

## License

[MIT](LICENSE)
