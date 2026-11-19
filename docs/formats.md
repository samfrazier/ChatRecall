# Chat storage formats (Phase 0 findings)

Last checked: 2026-11-17. ✅ = confirmed on a real install. ⚠️ = from docs or third-party code, still needs a real file.

How this was gathered: real files on macOS were read **structure-only** (field names, types and string
lengths, with all text redacted). No chat content was read or copied.

---

## Jan (checked: Jan 0.8.7, macOS)

### Locations

| OS | Default data folder | Status |
|---|---|---|
| macOS | `~/Library/Application Support/Jan/data` | ✅ |
| Windows | `%APPDATA%\Jan\data` | ⚠️ docs |
| Linux | `~/.local/share/Jan/data` (via `XDG_DATA_HOME`); some docs say `~/.config/Jan/data` | ⚠️ docs disagree, so check both |

**Custom data folder:** Jan stores the active location in `settings.json` **next to** the data folder
(e.g. `~/Library/Application Support/Jan/settings.json`), under the key `data_folder` ✅. ChatRecall should
read this key first and fall back to the defaults above.

Other files in the data folder: `mcp_config.json`, `settings.json`, `store.json`, `assistants/`, `db/`
(contains an empty `__status__.db`), `llamacpp/`, `mlx/`, `logs/`. Only `threads/` holds chats.

### Layout

```
<data_folder>/threads/<thread_id>/
├── thread.json      # metadata for one conversation (JSON object)
└── messages.jsonl   # one message per line, appended over time
```

The folder name is the `thread_id` (a 36-character UUID). There is no index file, so threads are discovered by listing the folder.

### `thread.json` ✅

| Field | Type | Notes |
|---|---|---|
| `id` | str (UUID) | Same as the folder name |
| `object` | `"thread"` | |
| `title` | str | |
| `created`, `updated` | float, **Unix seconds** | `updated` changes as you chat, which is useful for change detection |
| `model.id`, `model.provider` | str | e.g. provider `llamacpp` |
| `assistants[]` | list | Assistant name, `instructions` (**system prompt**), `parameters` (temperature, top_k…), `tools[]` (retrieval settings) |
| `metadata` | dict | Empty so far |

### `messages.jsonl` lines ✅

| Field | Type | Notes |
|---|---|---|
| `id` | str (16 chars) | Unique within the thread |
| `thread_id` | str | Matches `thread.json` |
| `object` | `"thread.message"` | |
| `type` | `"text"` | |
| `role` | `"user"` / `"assistant"` | No system or tool messages seen yet |
| `status` | `"ready"` | Other values (in progress, error) are likely; only import `ready` messages |
| `content[]` | list | Each part is `{type: "text", text: {value, annotations: []}}`; all seen messages have exactly 1 part |
| `created_at`, `completed_at` | int, **Unix milliseconds** | Thread times are in seconds, so the units differ |
| `metadata.parentId` | str or null | Links each message to the previous one; null on the first |
| `metadata.activeChildId` | str | Seen once; probably marks which branch is shown after a regenerate/edit |
| `metadata.finishReason` | str | `"stop"` on assistant messages |
| `metadata.usage` | dict | `inputTokens`, `outputTokens`, `totalTokens` |
| `metadata.tokenSpeed` | dict | Speed stats; `tokenSpeed` can be int or float, so parse loosely |

Sample size: 6 threads, 40 messages (20 user / 20 assistant), no branches, no broken parent links.

### How Jan writes while you chat ✅ (recorded live 2026-11-17, structure only, every 0.5 s)
- **Only finished messages are written.** Your message is saved when you send it; the reply only appears once it's complete. Every line seen had `status: "ready"`, and no partial reply was ever written
- **The file is sometimes rewritten, not just appended.** When a reply arrives, Jan rewrites `messages.jsonl` to fill in links: `parentId` on earlier messages (the first reply starts with no `parentId`) and `activeChildId` on the user message pointing to its current reply
- **Message IDs stay the same across rewrites**, so Jan messages can be matched by `id` (unlike LM Studio, which needs matching by position)
- `thread.json` gains `metadata.activeRootId` once a chat has more than one turn
- **Links can point to another chat.** One reply in chat B had a `parentId` pointing to a question in chat A: a question was saved in A, a reply to it was written into B 2 s later, and A got its own reply 30 s after that. Confirmed cause: switching chats while a reply is being generated, which makes Jan save the reply into whichever chat is open (a Jan bug). The importer must decide which chat a message belongs to **by the file it's in**, never by following `parentId`, and must tolerate links that point nowhere
- **Edits are added to the end of the file; nothing is replaced.** Editing a message adds a *new* user message (and then its reply) at the end of `messages.jsonl`. The original message and its reply stay where they were. Nothing was deleted and no text changed in place
- **Jan's screen shows file order, not the tree.** The user reported that an edited message appears **at the bottom of the chat and gets answered like a newly typed message**. So what the user sees is simply every line in file order
- **The tree links are written but not used for display.** The new message's `parentId` points to the same reply the original pointed to (so after 2 edits, that reply had 3 "child" user messages), and `activeChildId` switched to each new version, once switching back with no new message. These links don't match what's on screen, so treat them as background information only
- What context the model received for an edited message isn't recorded in the files
- **Regenerations: not seen.** No reply ever had a sibling reply. If Jan stores a regeneration, the same tree model covers it (a second reply with the same `parentId`)
- The file was sometimes rewritten with no message changes at all, so a change on disk doesn't always mean new content

**Import rules this implies:**
- Match by `id`; a changed line with a known `id` is a metadata update unless the text changed (then save a revision)
- **The conversation = every `ready` line in file order**, which matches what Jan shows. Don't hide or supersede the pre-edit messages: the user still sees them
- Store `parentId` / `activeChildId` / `activeRootId` as raw metadata only; don't use them to order, filter or group messages
- Skip anything not `status: "ready"` (defensive; never observed)
- Never assume append-only; re-read the file when it changes

**Compared with LM Studio:** Jan keeps the old message when you edit (an edit is just another message at the bottom), so ChatRecall gets everything even with an occasional manual sync. LM Studio overwrites, so ChatRecall only has what it saved before the overwrite.

### Still unknown for Jan
- Whether regenerating a reply is stored (expected: a sibling reply)
- Messages with tool calls, images or attachments (none in the sample)
- Windows/Linux paths, which need a real install or a user report

---

## LM Studio (checked: LM Studio 0.4.26, macOS, 3 single-turn test chats)

### Locations

| OS | Default | Status |
|---|---|---|
| macOS / Linux | `~/.lmstudio/conversations/` | ✅ folder exists (empty) |
| Windows | `%USERPROFILE%\.lmstudio\conversations\` | ⚠️ docs |

**Custom location:** `~/.lmstudio-home-pointer` is a plain-text file containing the LM Studio home path ✅.
Read it first, then use `<home>/conversations/`.

### Files ✅
- One file per chat: `<chatId>.conversation.json`, where `chatId` is a 13-digit millisecond timestamp
- `chatId` usually equals `createdAt`, **but not always** (1 of 3 differed), so use the filename as the ID and `createdAt` as the time
- **The whole file is rewritten** on every change (its modified time matches the last assistant reply), so importers must compare per message, not append
- Related folders: `<home>/working-directories/<chatId>/`, `<home>/user-files/` (attachments)
- LM Studio's docs say **not** to rely on this structure, so the parser must be version-aware and must not crash on unknown fields

### Top level ✅

| Field | Type | Notes |
|---|---|---|
| `name` | str | Chat title |
| `createdAt` | int, **Unix ms** | |
| `userLastMessagedAt`, `assistantLastMessagedAt` | int, Unix ms | **The only other timestamps in the file** |
| `systemPrompt` | str | Empty in all test chats |
| `lastUsedModel.identifier` / `.indexedModelIdentifier` | str | e.g. `google/gemma-4-e4b` |
| `tokenCount` | int | Context size of the chat |
| `pinned` | bool | |
| `messages[]` | list | See below |
| Also present | | `clientInput` (unsent draft: **don't import**), `clientInputFiles`, `looseFiles`, `notes`, `plugins`, `pluginConfigs`, `disabledPluginTools`, `preset`, `perChatPredictionConfig`, `usePerChatPredictionConfig`, `userFilesSizeBytes`, `lastUsedModel.instance*Config` |

### Messages ✅

```
messages[] = {
  "currentlySelected": 0,                 // index into versions (all 0 in sample)
  "versions": [
    // user (type "singleStep")
    {"type": "singleStep", "role": "user",
     "content": [{"type": "text", "text": "..."}]},

    // assistant (type "multiStep")
    {"type": "multiStep", "role": "assistant",
     "senderInfo": {"senderName": "google/gemma-4-e4b"},
     "steps": [
       {"type": "contentBlock", "stepIdentifier": "...",
        "style": {"type": "thinking", "title": "...", "ended": true, "forceRenderAsPlainText": false},
        "prefix": "...", "suffix": "...",            // reasoning block (only when the model thinks)
        "content": [{"type": "text", "text": "...", "tokensCount": 0,
                     "fromDraftModel": false, "isStructural": false}],
        "defaultShouldIncludeInContext": true, "shouldIncludeInContext": true},
       {"type": "contentBlock", ... },               // the visible answer (no "style")
       {"type": "debugInfoBlock", "stepIdentifier": "...", "debugInfo": "..."}   // skip
     ]}
  ]
}
```

Generation details live in `steps[].genInfo` on the answer block: `identifier` (model), `stats`
(`stopReason` e.g. `eosFound`, `promptTokensCount`, `predictedTokensCount`, `tokensPerSecond`, `timeToFirstTokenSec`…),
plus `loadModelConfig` / `predictionConfig` (including the Jinja prompt template). Only `identifier` and the token
counts are worth archiving.

### Edits and regenerations ✅ (tested 2026-11-17: multi-turn chats, regenerated replies, edits made mid-reply)
- **LM Studio overwrites in place.** After regenerating and editing, every message still had exactly **1 version** with `currentlySelected: 0`
- An edited user message gets `"edited": true` on its version, but **its original text is not kept**
- A regenerated reply is simply replaced: no flag, no old copy
- Editing while the model was still replying left no partial reply behind: every saved reply ended with `stopReason: "eosFound"`
- Editing a message replaces the replies that follow it, so the chat's later messages change too
- `versions` arrays with more than one entry never appeared. The parser still supports them in case another feature or version creates them

**Import rules this implies:**
- Answer text = `contentBlock` steps **without** `style.type == "thinking"`; store thinking separately (searchable, off by default)
- Skip `debugInfoBlock` steps
- Use the version at `currentlySelected` as the main line; keep other versions as alternates
- **No per-message timestamps.** Each message gets the time ChatRecall first saw it, and the newest user/assistant message gets `userLastMessagedAt` / `assistantLastMessagedAt`
- **Match messages by position and compare content.** If the text at a position changes, save the new text as a new revision and **mark the old one superseded rather than deleting it**. If the chat gets shorter, mark the dropped messages superseded too
- **ChatRecall only keeps pre-edit text if it saved it before LM Studio overwrote it.** Watching while the app is open (MCP server or always-on service) keeps almost every version; an occasional manual `chatrecall sync` only sees the latest state. Say this plainly in the docs

### Tool calls ✅ (checked 2026-11-19: LM Studio with ChatRecall's MCP server, Gemma 4 E4B, 3 chats)
- A tool call lives in the assistant's `steps`, as `contentBlock` steps whose `content[]` holds non-text items:
  - `{"type": "toolCallRequest", "callId", "toolCallRequestId", "name", "parameters", "pluginIdentifier"}`: `name` is the tool (e.g. `recall_search`), `pluginIdentifier` the server (`mcp/chatrecall`)
  - `{"type": "toolCallResult", "callId", "toolCallRequestId", "name", "content"}`: `content` is the tool's whole output as a string
- Two more step types: `toolStatus` (`statusState.status.type`, e.g. `toolCallSucceeded`) and `requestConfirmToolCall` (the approval prompt and its answer)
- `genInfo.predictionConfig` lists every tool **offered** to the model; that's not a call
- LM Studio asks before each call (Proceed / Deny / Deny with reason, set per tool to "Ask"), with "always allow" options. No output limit was visible
- Thinking blocks appear before and after the tool call (`style.type: "thinking"`)

**Import rules this implies:**
- Answer text = only `text` items of non-thinking `contentBlock` steps. **Never import `toolCallResult` content**: it repeats other chats (for ChatRecall's own tools, it's archived text)
- Keep tool names from `toolCallRequest` items as `tools_used` (names only), so lookup chats are recognized as for Jan
- Skip `toolStatus`, `requestConfirmToolCall` and `debugInfoBlock` steps

### Still unknown for LM Studio
- Attachments
- Non-empty `systemPrompt`, and what a chat looks like while a reply is still generating

---

## MCP setup

| | Jan | LM Studio |
|---|---|---|
| Config file | `<data_folder>/mcp_config.json` ✅ | `~/.lmstudio/mcp.json` ✅ |
| Format | `{"mcpServers": {name: {command, args, env, active}}, "mcpSettings": {...}}` ✅ | `{"mcpServers": {name: {command, args, env}}}` (Cursor-style) ✅ |
| UI | Settings → MCP Servers | Program tab → Install → Edit mcp.json |
| Tool approval | Per-call approval showing the arguments; "Allow All" option | Tool-call confirmation (per docs; not checked) |
| Model requirement | Tool calling must be enabled on the model (Model Capabilities) | Model must support tool use |
| Limits | `toolCallTimeoutSeconds: 30`, **`maxToolOutputChars: 40000`** ✅ | Not documented; local models have small context windows |

**Effect on the design:**
- One server entry (`command: chatrecall`, `args: ["mcp"]`) can work in both apps; Phase 3 will ship a copy-paste snippet for each
- Recall results must stay **well under 40,000 characters** and return within **30 seconds**. The startup catch-up sync must not hold up the first tool call: answer from the existing archive and sync in the background
- Jan's `"active": false` flag means a user can install the server and leave it off; archiving would then rely on `chatrecall sync` or the optional always-on service
- Still to test in Phase 3: whether the installed small local models (e.g. Gemma 4 E4B) reliably call tools

## Sources
- [Jan data folder docs](https://www.jan.ai/docs/desktop/data-folder), [docs.jan.ai data folder](https://docs.jan.ai/local-server/data-folder)
- [Jan MCP docs](https://docs.jan.ai/desktop/mcp)
- [LM Studio chat docs](https://lmstudio.ai/docs/app/basics/chat) (storage location, "don't rely on structure")
- [LM Studio MCP docs](https://lmstudio.ai/docs/app/mcp)
- Third-party LM Studio export plugin: [common.js](https://www.lmstudio.ai/ceveyne/export-chat/files/dist/tools/common.js), [source adapter](https://lmstudio.ai/ceveyne/user-docs/files/src/sources/adapters/lmStudioConversationSourceAdapter.ts)
