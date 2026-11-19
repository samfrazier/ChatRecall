# Test fixtures

Synthetic chats only. **Never put real conversations here.** Regenerate with `python3 scripts/make_fixtures.py`.

| Folder | Mirrors | Confidence |
|---|---|---|
| `jan/` | Jan 0.8.7 data folder (`settings.json` + `data/threads/<id>/thread.json` + `messages.jsonl`) | Confirmed structure (see `docs/formats.md`) |
| `lmstudio/conversations/` | LM Studio 0.4.26 `<13-digit id>.conversation.json` | Confirmed structure, including `edited: true` on an edited user message |
| `lmstudio/conversations/1767744000000` | A reply that calls a tool (`toolCallRequest` / `toolCallResult` items, `toolStatus` and `requestConfirmToolCall` steps), shaped like LM Studio's real output on 2026-11-19 | Confirmed structure; the result text must never be imported |
| `lmstudio/before_edit/` | The bike chat as it looked *before* an edit overwrote message [2] and reply [3] | For revision tests: swap it in to simulate LM Studio overwriting a chat |
| `lmstudio/provisional/` | A message with 2 versions (`currentlySelected: 1`) | **Provisional**: never seen in real data, even after regenerating |

`jan/settings.json` uses a `<FIXTURE_ROOT>` placeholder; tests should substitute the real path.
The second Jan thread includes `metadata.activeChildId` to cover the branching field seen in the real data.
`1767484800000` has a `createdAt` that differs from its file ID, as seen in real LM Studio data.
The third Jan thread (`33333333-…`) has a reply whose `parentId` points into the first thread, as seen in real Jan data.
The fourth Jan thread (`44444444-…`) contains an edit: message 4 is an edited version of message 2, added at the end of the file with links pointing to message 1. Jan displays all 6 messages in file order (0–5); the `activeRootId` / `activeChildId` links are kept as metadata only.
