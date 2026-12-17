# Setting up ChatRecall in your chat app

ChatRecall runs as an **MCP server** that your chat app starts. It works with **Jan** and **LM Studio**,
and you can add it to both: each finds chats from either app. Once it's added:

- your chats are **saved automatically** while the app is open (checked every 5 seconds), and
- your model can **look things up in your past chats** when you ask about them.

ChatRecall never edits your chat app's settings or files. You add it yourself, once, in the app's
MCP settings.

## 1. Install ChatRecall and save your existing chats

Until ChatRecall is on PyPI (v0.1), install it from the repository:

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/chatrecall sync      # save your existing Jan and LM Studio chats now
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

## 3b. Add it in LM Studio

1. Open the **Program** tab (right sidebar) → **Install** → **Edit mcp.json**.
2. Add the `chatrecall` entry that `chatrecall mcp-config lmstudio` printed inside `"mcpServers"`
   (if the file has no other servers, you can replace its contents with the whole printed JSON). Save:
   LM Studio reloads its MCP servers.
3. Switch on **mcp/chatrecall** in the integrations list. Its tools are set to **Ask** by default, so
   LM Studio asks before each call (Proceed / Deny); tick "Always allow" if you don't want to approve
   each search. All of ChatRecall's tools only read.
4. Use a model that supports tool use, and start a new chat with **chatrecall** shown in the message box.

**LM Studio overwrites messages when you edit or regenerate them**, and keeps no old copy. ChatRecall
keeps the earlier text only if it saved it before the overwrite, which it does every 5 seconds while
Jan or LM Studio has the server running. With only an occasional `chatrecall sync`, earlier versions
in between are lost.

## 4. Try it

In a new chat, ask about something from an older chat:

- "Search my chat history for *sourdough*."
- "What did we decide about *the garden script*?"
- "Let's continue *the password coach project* where we left off."

The model should call `recall_search` (you'll see the call in the chat), then answer from what it found.

### Tip: help small models remember to look

Small local models (around 4B) reliably search when you mention your history ("search my chats for…",
"in an earlier chat…"), but may not when you ask naturally ("what dog breed was I thinking about
getting?"); some offer to search instead of searching. A line in the app's instructions fixes most of
that:

- **Jan:** Settings → Assistants → edit your assistant → Instructions
- **LM Studio:** the chat's System Prompt

> When I ask about my own plans, choices, ideas or anything I may have said before, search my saved
> chats with recall_search before answering, instead of saying you don't know or offering to search.

If you've turned on `recall_save` (see [Saved packages](#saved-packages)), add:

> When I ask you to save or remember something, use recall_save.

You don't need to name the tool when you ask: "save that", "remember this for later" or "make a note
that…" are enough.

### Watch for made-up recalls

Small models sometimes *pretend* to look something up: they write something like
`[[recall_search:query="…"]]` in their reply instead of actually calling the tool, then present
invented details as if they were your earlier plans. A real lookup shows up in the app as a tool call
(Jan and LM Studio show it, and ask for approval). If an answer about your past chats has no tool call,
don't trust it: ask again with "search my saved chats for …".

ChatRecall recognizes these imitated calls when it saves the chat and treats the chat like a lookup, so
the invented details aren't fed into later recalls or memory packages.

The same goes for saving: a model may say "I've saved that" when nothing was saved, especially if
`recall_save` isn't turned on for that chat. A real save shows up as a `recall_save` tool call (and,
unless you chose "Always allow", Jan or LM Studio asks first); `chatrecall package list` shows it.

## The tools

| Tool | What the model can do with it |
|---|---|
| `recall_search` | Keyword search across all saved chats; returns chat ID, title, app, date and an excerpt |
| `recall_list` | List saved chats, most recent first, optionally by title words |
| `recall_conversation` | Read one saved chat in full, in parts if it's long |
| `recall_context` | Gather background on one topic from several chats (a memory package), within a size budget |
| `recall_save` | *Opt-in.* Save a short package the model wrote (e.g. a project summary), pending your approval |
| `recall_info` | Say where your chats are saved, how much is saved per app, and when something was last saved |
| `recall_export` | *Opt-in.* Save one chat as a Markdown or JSON file in ChatRecall's `exports` folder |

The first five only read and are on by default. `recall_save` and `recall_export` write something (a
package, a new file), so they're off unless you name them in `--tools` (see
[Saved packages](#saved-packages) and [Your chats as files](#your-chats-as-files)). To offer fewer tools, add one argument such as
`--tools=recall_search,recall_conversation`. Keep it in one box with the `=`: as two boxes, the list
must come right after `--tools`, or ChatRecall won't start ("expected one argument").

## Options

Add these to the arguments after `mcp`, one per box:

| Option | Effect |
|---|---|
| `--no-sync` | Don't save chats automatically; only answer the model's questions |
| `--interval 10` | Check for new chats every 10 seconds instead of 5 |
| `--trust-saves` | With `recall_save` on: allowing a save in the app's approval prompt counts as approving it |
| `--mirror-deletions` | When you delete a chat in Jan or LM Studio, delete it from the archive too (default: keep it, marked as deleted in its app) |
| `--jan-dir PATH` | Jan's data folder, if it isn't found automatically |
| `--lmstudio-dir PATH` | LM Studio's home or conversations folder, if it isn't found automatically |
| `--tools NAMES` | Comma-separated tools to offer (default: all) |
| `--usage-log` | Keep a usage log for troubleshooting (off by default; see Privacy) |

`--db PATH` (a different archive) goes **before** `mcp`, e.g. `-m`, `chatrecall`, `--db`, `/path/to.db`, `mcp`.

### Settings that apply everywhere

Instead of repeating options in each app, you can save them once. Every command, both apps' MCP servers
and the background service read the same settings file:

```bash
chatrecall config show                      # each setting, its value and where it comes from
chatrecall config set interval 10
chatrecall config set mirror-deletions on
chatrecall config set jan-folder "/path/to/Jan/data"
chatrecall config unset interval            # back to the default
```

An option in an app's arguments still wins over the settings file. The order is: the option, then (for the
data folder) the `CHATRECALL_HOME` environment variable, then the settings file, then the default.
`--mirror-deletions` can only turn mirroring on; to turn it off, leave the option out and set
`mirror-deletions off`. Which tools an app offers, and `--trust-saves`, stay in each app's own settings.

ChatRecall reads its settings when it starts, so restart it in your chat apps (turn it off and on in the
app's MCP settings) after a change. The data folder can't be changed with `config set` yet; moving the
archive safely comes in a later update.

The file is `settings.json` in ChatRecall's folder (macOS: `~/Library/Application Support/ChatRecall`,
Windows: `%LOCALAPPDATA%\ChatRecall`, Linux: `~/.config/chatrecall`). If it gets damaged, ChatRecall stops
with a message naming the file and never overwrites it: fix it, or delete it to go back to the defaults.

### Only one ChatRecall saves at a time

With ChatRecall on in both Jan and LM Studio (and perhaps the service running), each one answers its own
app's questions, but only one of them saves chats. The others take over within a few seconds if it stops.
This uses a small `saver.lock` file in the data folder, which is safe to leave alone.

## Memory packages

A memory package is the most relevant parts of your saved chats on one topic, grouped by chat and kept
within a size budget, so a model can pick up where you left off.

- **In a chat:** ask to continue a past project ("let's keep working on the garden script") and the
  model can call `recall_context` to load the background itself.
- **With any model, even ones that can't use tools:** build the package yourself and paste it in:

  ```bash
  .venv/bin/chatrecall context garden watering script --copy
  ```

  `--copy` puts it on your clipboard; without it, it's printed. `--budget 4000` makes it bigger
  (300 to 8,000 tokens; the default is 2,000, roughly 1,500 words).

Packages cover every matching chat first (your own messages whole, long replies such as code shortened
if needed), then use the room left for more detail. Tip: when you continue a project in a new chat, name
it ("for my garden script: …"), so that chat can be found too; "change that setting" on its own can't.

Packages follow the same rules as search: only your original chats (chats where you already looked
something up, and chats in local incognito mode, are left out), each chat's best part first, and every
matching message comes with its question or answer. The package says which matching chats didn't fit.

## Saved packages

A saved package is a named memory package you can reuse: your own notes on a project, or a snapshot of
what your chats say about it. When a recall about its topic happens, **your** saved package comes first.

```bash
.venv/bin/chatrecall package save garden script              # build one from your chats and save it
.venv/bin/chatrecall package save garden script --from-file notes.md   # or save your own notes
.venv/bin/chatrecall package list                            # all saved packages
.venv/bin/chatrecall package show garden script              # read one
.venv/bin/chatrecall package export garden script -o ~/Desktop   # as a Markdown file
.venv/bin/chatrecall package delete garden script            # permanently
```

### Letting a model save packages (`recall_save`, opt-in)

With `recall_save` turned on, you can ask in a chat: "save a summary of what we decided about the garden
script". The model writes the summary and saves it. Because a model can get things wrong:

- It's **off** until you name it in `--tools`, e.g. the one argument
  `--tools=recall_search,recall_list,recall_conversation,recall_context,recall_info,recall_save`
  (paste it: autocorrect likes to change it).
- Just ask in your own words: "save that", "remember this for later", "make a note that…". Small
  models sometimes write the summary into their reply and stop there; if nothing was saved, say
  "save it" again.
- A model can't change or delete your packages, and its text is capped at about 2,000 tokens.

**Approving what a model saves.** Pick one:

- **In the app (recommended): add `--trust-saves`** to ChatRecall's arguments, and let Jan or LM Studio
  ask before each tool call (don't choose "Always allow" for ChatRecall). Each save then pops up in the
  app with the text; clicking **Allow** saves it as approved. One click, without leaving the chat.
- **Without `--trust-saves`:** a model's package is labeled **"written by a model, not checked by the
  user"** and only used **after** your original chats, until you approve it:

  ```bash
  .venv/bin/chatrecall package show garden script      # read what the model wrote
  .venv/bin/chatrecall package approve garden script   # then it comes first, like yours
  ```

  `chatrecall package list` shows what's waiting for approval. If the model updates its package later,
  the update needs approving again.

"Always allow" for ChatRecall covers every ChatRecall tool, including ones you turn on later such as
`recall_save`. Combined with `--trust-saves`, a model's summaries are trusted without anyone reading
them first; they stay labeled "written by a model", and you can still `show` and `delete` them.
**Jan remembers "Always allow" by the server's name.** Removing ChatRecall and adding it again under the
same name keeps the old choice, so Jan still won't ask. To get the approval prompt back, add it under a
new name, e.g. `ChatRecall Local`, and remove the old entry.

Jan 0.8.7 and LM Studio can't show ChatRecall's own approval question (MCP "elicitation"), which is why
approval goes through their Allow dialog.

## Local incognito mode

Rename a chat in Jan or LM Studio so its title **starts with 🕶** or **contains `[incognito]`** (e.g.
"🕶 Gift ideas" or "Gift ideas [incognito]"), and it goes into local incognito mode:

> Incognito chats are still saved in your archive, so you keep the record, but your model can't find,
> list or read them through ChatRecall. Switch it off and they're findable again.

To switch it off, rename the chat back. It takes effect on the next save (within about 5 seconds while
ChatRecall is running), with nothing to restart.

This is **not** a browser's incognito mode, where nothing is saved: ChatRecall keeps the chat, it only
keeps it out of recall. You still see incognito chats yourself: `chatrecall list` and `show` mark them,
your own `chatrecall search` finds them, and `chatrecall where` counts them. If you'd rather not keep a
chat at all, run `chatrecall delete ID` and delete it in the app too.

## Where your data is

- `chatrecall where` shows every path ChatRecall uses (the archive, the usage log, and where it reads
  each app's chats from), with sizes, chats per app and the last save.
- `chatrecall open` opens the data folder in Finder, Explorer or your file manager.
- In a chat, ask "where are my chats saved?": the model can answer with `recall_info`.

### Your chats as files

**Readable copies** keep a Markdown file of every saved chat, so your history is also plain files that
any text editor opens. They're off until you switch them on, once:

```bash
.venv/bin/chatrecall copies on       # write them now and keep them up to date
.venv/bin/chatrecall copies          # on or off, and how many files
.venv/bin/chatrecall copies off      # stop updating them (the files stay)
.venv/bin/chatrecall copies off --remove   # stop, and delete the copies ChatRecall wrote
```

- They're in the `chats.noindex` folder next to the archive, one folder per app, named like
  `2026-03-14 Garden script (12).md` (12 is the chat's ChatRecall ID). `chatrecall open` shows the folder.
- They're updated whenever ChatRecall saves: every 5 seconds while Jan or LM Studio runs it, and on
  `chatrecall sync`. The switch is stored in the archive, so there's nothing to add to the apps' settings.
- Renaming a chat renames its file. Deleting a chat from the archive (`chatrecall delete`,
  `--mirror-deletions`) deletes its copy, even while copies are off; a chat deleted only in its app keeps its
  copy, marked as deleted. A copy you renamed yourself is yours: `chatrecall delete` lists it and asks.
- Each file shows the current version of every message. Earlier versions of edited messages stay in the
  archive: `chatrecall export ID --revisions`.
- Incognito chats are included: they're your files. Local incognito mode only hides chats from the model.
- The `.noindex` at the end of the folder's name keeps your chats out of Spotlight search (otherwise
  they'd show up in system-wide searches). The `exports` folder isn't kept out of Spotlight. The files are as private as the rest of your user folder;
  if your data folder is in a synced or backed-up place, the copies go there too.
- `copies off --remove` only deletes files ChatRecall wrote; anything else you put in the folder stays.

**Exporting from a chat** (`recall_export`, opt-in): add `recall_export` to `--tools`, and you can ask
"give me the file for the garden script chat". The model picks the chat; ChatRecall names the file after
the chat's title and writes it into the `exports` folder next to the archive, never anywhere else, and never
over an earlier file (a second export gets "(2)"). The app asks before each export. Chats in local
incognito mode can't be exported from a chat; `chatrecall export ID` still works for you.

## Privacy

- Everything stays on your machine. ChatRecall makes no network connections.
- The **usage log** is **off** unless you add `--usage-log` (useful for troubleshooting). When on, it
  writes to `logs/mcp-usage.jsonl` next to the archive: which app connected, which tools ran, when, how
  long they took, how many results came back and the length of the search text. It never records what
  was searched for or found, and it keeps only the newest ~1 MB. It's off by default because even
  without content, its times show when you use your chats.
- When a model uses a tool in Jan or LM Studio, ChatRecall saves only the tool's **name** with the
  message, never the tool's input or output (for ChatRecall's own tools, that output is your history).
- `chatrecall delete ID` permanently deletes one chat from the archive. Deleted text is overwritten in
  the database files, not just hidden. (If another program is reading the archive at that moment, it says
  so; `chatrecall erase` finishes the job.) Its readable copy goes too.
  - **It stays deleted**, even if the app still has it: ChatRecall remembers the app's chat ID, the ID the
    chat had and when you deleted it, nothing else. If you keep writing in that chat, the new messages
    aren't saved either. `chatrecall restore` lists deleted chats; `chatrecall restore ID` lets one be saved
    again. It isn't deleted from the app itself: do that there. Chats removed by `--mirror-deletions` aren't
    remembered this way: if one returns to its app, it's saved again.
  - **Files you asked for are listed, and you're asked about them:** exports (and renamed copies) in
    ChatRecall's folders. With `--yes` they're kept unless you add `--files`. A file that also holds other
    chats is never deleted.
  - **What it can't reach:** files exported or copied elsewhere, backups, and other chats or saved packages
    that repeat what was said (packages built from the chat are named). Files are deleted normally, not
    overwritten.
  - **Restart ChatRecall in Jan and LM Studio after updating it:** a server still running an older version
    doesn't know about deleted chats and could save one again.

## Troubleshooting

| Problem | Fix |
|---|---|
| No green dot / server error in Jan | Run the command and arguments from `mcp-config` in a terminal: it should print "MCP server ready" and wait. Press Ctrl-D to stop it. |
| "unrecognized arguments" or "expected one argument" | An argument box is left over or out of order. Each box holds one argument; for the tool list use a single `--tools=…` box and delete any other box with tool names. |
| The model says it can't access your history | Start a **new chat** and check for the wrench icon. Make sure Tools is on for the model. |
| The model never calls the tool | Smaller models sometimes need a nudge: "search my chat history for …". Mentioning earlier chats helps. |
| A new chat isn't found | Saving runs every 5 seconds while the app is open; `chatrecall status` shows the last save. |
