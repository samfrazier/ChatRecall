# ChatRecall

**The memory engine for Frazy AI: your AI chats, kept private and recalled when you ask.**

ChatRecall is the open-source memory behind **Frazy AI**, a private chat app that runs local models on your own
devices (in development at [frazyai/frazyai](https://github.com/frazyai/frazyai)). ChatRecall keeps every conversation in one private, searchable
archive on your machine and gives the model tools to look things up in it: search, recall of earlier chats,
memory packages you approve, local incognito mode, and deletions that really erase. Its core is written in Rust,
so the same engine can run on the Mac and, later, the phone.

Today ChatRecall also works on its own: it archives the chats you have in [Jan](https://jan.ai) and
[LM Studio](https://lmstudio.ai), and your model can recall them through a local MCP server, even if the chat
happened in the other app or with a different model.

> ChatRecall saves your conversations automatically, but your memories belong to you.
> You decide what to retrieve, what to share, and when to use it.

> **Status: early development.** The port of the core from Python to Rust is done (December 2026). ChatRecall
> is now the memory engine for the Frazy AI app, developed at [frazyai/frazyai](https://github.com/frazyai/frazyai). Everything
> described below works today; Jan and LM Studio will become a one-time import into the app. See
> [Where it's going](#where-its-going) and the [roadmap](ROADMAP.md).

## Principles

- **100% local and offline.** No cloud, no accounts, no telemetry. Your chats never leave your machine
- **Read-only toward your apps.** ChatRecall reads the chat files Jan and LM Studio already save. It never modifies them, and it needs no proxy or app plugins
- **Memory only when you ask.** Nothing is injected into your chats automatically. Recall happens through tools your chat app asks you to approve
- **Lightweight.** Saving and keyword search need no extra AI model

## What works today

- Automatic archiving of Jan and LM Studio chats
- Keyword search across all your chats, from the command line or inside your chat app
- In-chat recall via MCP: `recall_search`, `recall_list`, `recall_conversation`, `recall_context`, and more
- Reusable "memory packages" sized to fit your model's context, local incognito mode, readable copies
- Export to JSON, JSONL and Markdown; deletions that really erase and stay erased

## Where it's going

Decided 2026-12-16 (details and open questions in [Frazy's roadmap](https://github.com/frazyai/frazyai/blob/main/ROADMAP.md)):

- **Frazy AI, our own chat app, with ChatRecall built in as its memory.** Not a fork of Jan. Jan and LM Studio
  are no longer the target; your existing chats from them come in once, through a one-time import
- **Two repositories:** this one is the memory engine (the Rust core, the memory tools, the CLI, the MCP server
  and the importers). The app (its screens, the model engine, the hub, sync between devices and the phone apps)
  lives in the Frazy repository. Both are open source under the AGPL
- **Models run inside the app** with llama.cpp built in: nothing else to install. Bringing your own model
  file comes later
- **Across your devices, your choice:** the Mac is the hub; each other device either uses the hub
  (Remote), keeps its own copy and syncs (Own copy), or switches between the two (Automatic). No cloud in any mode
- **A Rust core** shared by every device. The port from Python is done (steps R1–R8): the archive, search,
  recall, memory packages, copies, export, settings and the memory tools all run in Rust, behind the
  unchanged Python tests
- The same promises carry over: local only, no telemetry, nothing saved without your say, deletions that
  really erase

Semantic (meaning-based) search and summaries are still planned, now using the app's own model engine.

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
chatrecall changes                 # what was added, edited or deleted, in order (IDs and times, no text)
chatrecall mcp-config jan          # settings to add ChatRecall in Jan (see docs/setup.md)
```

To keep a chat saved but out of recall, rename it in Jan or LM Studio so its title starts with 🕶 or
contains `[incognito]` ([local incognito mode](docs/setup.md#local-incognito-mode)).

To use it inside Jan or LM Studio, follow [docs/setup.md](docs/setup.md). While either app is open,
ChatRecall saves new and changed chats from both automatically. Without it, run `chatrecall sync` whenever you like; it only reads chats that
changed. Chats you delete in an app stay in the archive, marked as deleted in that app, unless you turn on
`--mirror-deletions`.

## Development

The core is Rust (`crates/`), so building ChatRecall needs the Rust toolchain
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

ChatRecall is free software under the [GNU Affero General Public License, version 3 only](LICENSE)
(AGPL-3.0-only); see [NOTICE](NOTICE). You may use, change and share it, including commercially, as long as
what you share (or run for others over a network) stays open source under the same license.
Commercial licenses without the AGPL's terms are available from the owner on request.

Contributions are welcome under the [Contributor License Agreement](CLA.md); see [CONTRIBUTING](CONTRIBUTING.md).
The project's names and logos aren't covered by the code license.
