# ChatRecall

**Your local LLM chats, saved automatically and recallable from any app.**

ChatRecall quietly archives the conversations you have in [Jan](https://jan.ai) and
[LM Studio](https://lmstudio.ai) into one private, searchable SQLite database on your own machine.
When you want something from a past chat, you ask your model, and ChatRecall finds it through
a local MCP server, even if the chat happened in the other app or with a different model.

> ChatRecall saves your conversations automatically, but your memories belong to you.
> You decide what to retrieve, what to share, and when to use it.

> **Status: early development.** The storage core (SQLite archive + keyword search) is built; the Jan importer
> and command-line tool are next. Not usable yet. See the [roadmap](ROADMAP.md).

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

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

## Docs

- [Roadmap](ROADMAP.md): phases, decisions and exit criteria
- [Design notes](docs/design.md): goals and architecture
- [Chat storage formats](docs/formats.md): how Jan and LM Studio store chats, and what that means for importing

## Not to be confused with

[mudler/LocalRecall](https://github.com/mudler/LocalRecall), an unrelated project: a general-purpose
knowledge base and RAG API for AI agents. ChatRecall is focused on archiving and recalling your own chat history.

## License

[MIT](LICENSE)
