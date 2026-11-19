# Setting up ChatRecall in your chat app

ChatRecall runs as an **MCP server** that your chat app starts. Once it's added:

- your chats are **saved automatically** while the app is open (checked every 5 seconds), and
- your model can **look things up in your past chats** when you ask about them.

ChatRecall never edits your chat app's settings or files. You add it yourself, once, in the app's
MCP settings.

## 1. Install ChatRecall and save your existing chats

Until ChatRecall is on PyPI (v0.1), install it from the repository:

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/chatrecall sync      # save your existing Jan chats now
.venv/bin/chatrecall status    # check: shows how many chats were saved
```

## 2. Get the settings for your app

```bash
.venv/bin/chatrecall mcp-config jan        # or: mcp-config lmstudio
```

This prints the exact command and arguments to enter, using the full path to the Python that has
ChatRecall installed (your chat app doesn't know about your virtual environment).

## 3. Add it in Jan

1. Open **Settings → MCP Servers** and click **+ Add MCP Server**.
2. **Server Name:** `ChatRecall`. **Transport Type:** `STDIO`.
3. **Command:** the full Python path that `mcp-config` printed (ending in `/python`).
4. **Arguments:** one per box, in order: `-m`, `chatrecall`, `mcp`. Click **+** to add boxes.
5. Leave **Environment Variables** empty and click **Save**. A green dot means it's running.
6. Make sure your model has tool calling on: **Settings → Model Providers → (your provider)**, click the
   pencil on the model and turn **Tools** on. Tool-capable models show a wrench icon.
7. **Start a new chat.** Tools only reach chats opened after the server is running and Tools is on.
   Check that the message box shows a **wrench icon**; clicking it should list ChatRecall's tools.

Jan asks for approval the first time a tool runs. ChatRecall's tools only read your archive, so
**Always allow ChatRecall** is safe if you don't want to approve each search.

## 4. Try it

In a new chat, ask about something from an older chat:

- "Search my chat history for *sourdough*."
- "What did we decide about *the garden script*?"
- "Let's continue *the password coach project* where we left off."

The model should call `recall_search` (you'll see the call in the chat), then answer from what it found.

## The tools

| Tool | What the model can do with it |
|---|---|
| `recall_search` | Keyword search across all saved chats; returns chat ID, title, app, date and an excerpt |
| `recall_list` | List saved chats, most recent first, optionally by title words |
| `recall_conversation` | Read one saved chat in full, in parts if it's long |

All three only read. To offer fewer tools, add `--tools` to the arguments, for example the two
arguments `--tools` and `recall_search,recall_conversation`.

## Options

Add these to the arguments after `mcp`, one per box:

| Option | Effect |
|---|---|
| `--no-sync` | Don't save chats automatically; only answer the model's questions |
| `--interval 10` | Check for new chats every 10 seconds instead of 5 |
| `--mirror-deletions` | When you delete a chat in Jan, delete it from the archive too (default: keep it, marked as deleted in Jan) |
| `--jan-dir PATH` | Jan's data folder, if it isn't found automatically |
| `--tools NAMES` | Comma-separated tools to offer (default: all) |
| `--no-usage-log` | Don't keep the usage log (see below) |

`--db PATH` (a different archive) goes **before** `mcp`, e.g. `-m`, `chatrecall`, `--db`, `/path/to.db`, `mcp`.

## Privacy

- Everything stays on your machine. ChatRecall makes no network connections.
- The **usage log** (`logs/mcp-usage.jsonl` next to the archive) records only which tools and protocol
  requests ran, when, how long they took, how many results came back and the length of the search text.
  It never records what was searched for or found. Turn it off with `--no-usage-log`.
- `chatrecall delete ID` permanently deletes one chat from the archive. Deleted text is overwritten in
  the database files, not just hidden. If the chat still exists in Jan, the next save brings it back:
  delete it in Jan too, or use `--mirror-deletions`.

## Troubleshooting

| Problem | Fix |
|---|---|
| No green dot / server error in Jan | Run the command and arguments from `mcp-config` in a terminal: it should print "MCP server ready" and wait. Press Ctrl-D to stop it. |
| The model says it can't access your history | Start a **new chat** and check for the wrench icon. Make sure Tools is on for the model. |
| The model never calls the tool | Smaller models sometimes need a nudge: "search my chat history for …". Mentioning earlier chats helps. |
| A new chat isn't found | Saving runs every 5 seconds while the app is open; `chatrecall status` shows the last save. |
