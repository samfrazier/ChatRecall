# SPDX-License-Identifier: AGPL-3.0-only
"""Generate synthetic chat fixtures that mirror the formats in docs/formats.md.

All content is invented. Re-run to regenerate: python3 scripts/make_fixtures.py
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

# ---------- Jan (structure confirmed on Jan 0.8.7) ----------
JAN = ROOT / "jan"
DATA = JAN / "data"


def jan_thread(tid, title, created_s, msgs, thread_meta=None):
    d = DATA / "threads" / tid
    d.mkdir(parents=True, exist_ok=True)
    updated_s = created_s + len(msgs) * 60
    thread = {
        "id": tid,
        "title": title,
        "model": {"provider": "llamacpp", "id": "example-model-7b-q4"},
        "updated": float(updated_s),
        "assistants": [
            {
                "avatar": "J",
                "id": "jan",
                "object": "assistant",
                "created_at": float(created_s),
                "name": "Jan",
                "description": "A default assistant.",
                "model": {"id": "example-model-7b-q4", "engine": "llamacpp"},
                "instructions": "You are a helpful assistant.",
                "tools": [
                    {
                        "type": "retrieval",
                        "enabled": False,
                        "useTimeWeightedRetriever": False,
                        "settings": {
                            "top_k": 2,
                            "chunk_size": 1024,
                            "chunk_overlap": 64,
                            "retrieval_template": "Use the context to answer: {CONTEXT} {QUESTION}",
                        },
                    }
                ],
                "file_ids": [],
                "parameters": {"temperature": 0.7, "top_k": 40, "top_p": 0.9, "repeat_penalty": 1.1},
            }
        ],
        "metadata": dict(thread_meta or {}),
        "object": "thread",
        "created": float(created_s),
    }
    (d / "thread.json").write_text(json.dumps(thread, indent=2) + "\n")
    lines, parent = [], None
    for i, (role, text, extra_meta) in enumerate(msgs):
        mid = f"{tid[:8]}msg{i:05d}"[:16]
        t_ms = (created_s + i * 60) * 1000
        meta = {"parentId": parent}
        if role == "assistant":
            meta.update(
                {
                    "finishReason": "stop",
                    "usage": {"inputTokens": 120 + i, "outputTokens": 40 + i, "totalTokens": 160 + 2 * i},
                    "tokenSpeed": {
                        "tokenSpeed": 31.5,
                        "promptSpeed": 410.2,
                        "tokenCount": 40 + i,
                        "durationMs": 1300,
                    },
                }
            )
        meta.update(extra_meta)
        lines.append(
            {
                "type": "text",
                "role": role,
                "content": [{"type": "text", "text": {"value": text, "annotations": []}}],
                "id": mid,
                "object": "thread.message",
                "thread_id": tid,
                "status": "ready",
                "created_at": t_ms,
                "completed_at": t_ms + 1500,
                "metadata": meta,
            }
        )
        parent = mid
    (d / "messages.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))


jan_thread(
    "11111111-1111-4111-8111-111111111111",
    "Planning a garden irrigation script",
    1767225600,
    [
        ("user", "I want a Python script that waters my garden on a schedule.", {}),
        ("assistant", "Sure. We can use the schedule library and a relay on GPIO pin 17.", {}),
        ("user", "Let's store watering history in SQLite.", {}),
        ("assistant", "Good idea. A table with zone, started_at and duration_seconds works.", {}),
    ],
)
jan_thread(
    "22222222-2222-4222-8222-222222222222",
    "Sourdough starter questions",
    1767312000,
    [
        ("user", "How often should I feed a sourdough starter?", {"activeChildId": "22222222msg00001"}),
        ("assistant", "Once a day at room temperature, or weekly if kept in the fridge.", {}),
    ],
)
# Seen in real data: a reply whose parentId points to a message in ANOTHER chat
# (likely from switching chats while a reply was generating). Chat membership = the file it's in.
jan_thread(
    "33333333-3333-4333-8333-333333333333",
    "Cross-chat link",
    1767398400,
    [
        ("user", "What is a good name for a cat?", {}),
        ("assistant", "How about Miso?", {"parentId": "11111111msg00002"}),
    ],
)
# Seen in real data: editing a message appends a NEW user message (parentId = the same reply as the
# original); the original and its reply stay. Jan displays everything in file order (0-5), so the
# links are metadata only. msg ids are "44444444msg0000N".
jan_thread(
    "44444444-4444-4444-8444-444444444444",
    "Weekend trip (edited)",
    1767484800,
    [
        ("user", "Help me plan a weekend trip.", {"activeChildId": "44444444msg00001"}),
        ("assistant", "Sure. Where would you like to go?", {"activeChildId": "44444444msg00004"}),
        ("user", "Somewhere warm.", {"parentId": "44444444msg00001", "activeChildId": "44444444msg00003"}),
        ("assistant", "Consider a beach town two hours south.", {"parentId": "44444444msg00002"}),
        (
            "user",
            "Somewhere warm and cheap, under $300.",
            {"parentId": "44444444msg00001", "activeChildId": "44444444msg00005"},
        ),
        (
            "assistant",
            "Try camping near the coast; sites cost about $40 a night.",
            {"parentId": "44444444msg00004"},
        ),
    ],
    thread_meta={"activeRootId": "44444444msg00000"},
)
(JAN / "settings.json").write_text(json.dumps({"data_folder": "<FIXTURE_ROOT>/jan/data"}, indent=2) + "\n")

# ---------- LM Studio (structure confirmed on LM Studio 0.4.26) ----------
LMS = ROOT / "lmstudio" / "conversations"
LMS.mkdir(parents=True, exist_ok=True)
for old in LMS.glob("*.conversation.json"):
    old.unlink()
MODEL = "example/model-4b"


def lms_user(text, edited=False):
    v = {"type": "singleStep", "role": "user", "content": [{"type": "text", "text": text}]}
    if edited:
        v["edited"] = True  # LM Studio sets this on edited user messages; the old text is not kept
    return v


def lms_block(sid, text, thinking=False, gen=False):
    b = {
        "type": "contentBlock",
        "stepIdentifier": sid,
        "content": [
            {
                "type": "text",
                "text": text,
                "tokensCount": max(1, len(text) // 4),
                "fromDraftModel": False,
                "isStructural": False,
            }
        ],
        "defaultShouldIncludeInContext": True,
        "shouldIncludeInContext": True,
    }
    if thinking:
        b.update(
            {
                "style": {
                    "type": "thinking",
                    "ended": True,
                    "forceRenderAsPlainText": False,
                    "title": "Thought for 2 seconds",
                },
                "prefix": "<think>",
                "suffix": "</think>",
            }
        )
    if gen:
        b["genInfo"] = {
            "identifier": MODEL,
            "indexedModelIdentifier": MODEL,
            "loadModelConfig": {
                "fields": [
                    {"key": "llm.load.contextLength", "value": 4096},
                    {"key": "llm.load.offloadKVCacheToGpu", "value": True},
                ]
            },
            "predictionConfig": {
                "fields": [
                    {"key": "llm.prediction.temperature", "value": 0.8},
                    {"key": "llm.prediction.maxPredictedTokens", "value": {"checked": False, "value": 1000}},
                    {"key": "llm.prediction.topKSampling", "value": 40},
                    {"key": "llm.prediction.topPSampling", "value": {"checked": True, "value": 0.95}},
                    {"key": "llm.prediction.minPSampling", "value": {"checked": True, "value": 0.05}},
                    {"key": "llm.prediction.repeatPenalty", "value": {"checked": True, "value": 1.1}},
                    {"key": "llm.prediction.stopStrings", "value": []},
                    {"key": "llm.prediction.tools", "value": {"type": "none"}},
                    {
                        "key": "llm.prediction.reasoning.parsing",
                        "value": {"enabled": True, "startString": "<think>", "endString": "</think>"},
                    },
                    {
                        "key": "llm.prediction.promptTemplate",
                        "value": {
                            "type": "jinja",
                            "jinjaPromptTemplate": {"template": "{{ messages }}"},
                            "stopStrings": [],
                        },
                    },
                    {"key": "llm.prediction.contextPrefill", "value": {"checked": False, "value": 0.0}},
                ]
            },
            "stats": {
                "stopReason": "eosFound",
                "tokensPerSecond": 28.4,
                "numGpuLayers": -1,
                "timeToFirstTokenSec": 0.31,
                "totalTimeSec": 2.2,
                "promptTokensCount": 30,
                "predictedTokensCount": 60,
                "totalTokensCount": 90,
            },
        }
    return b


def lms_assistant(sid, text, thinking=None):
    steps = []
    if thinking:
        steps.append(lms_block(sid + "t", thinking, thinking=True))
    steps.append(lms_block(sid + "a", text, gen=True))
    steps.append(
        {
            "type": "debugInfoBlock",
            "stepIdentifier": sid + "d",
            "debugInfo": "Conversation naming technique: 'prompt'",
        }
    )
    return {"type": "multiStep", "role": "assistant", "senderInfo": {"senderName": MODEL}, "steps": steps}


def lms_conv(chat_id, created_ms, name, messages):
    conv = {
        "name": name,
        "pinned": False,
        "createdAt": created_ms,
        "preset": "",
        "tokenCount": 90,
        "userLastMessagedAt": created_ms + 10_000,
        "assistantLastMessagedAt": created_ms + 15_000,
        "systemPrompt": "",
        "lastUsedModel": {
            "identifier": MODEL,
            "indexedModelIdentifier": MODEL,
            "instanceLoadTimeConfig": {
                "fields": [
                    {"key": "llm.load.contextLength", "value": 4096},
                    {"key": "llm.load.llama.flashAttention", "value": True},
                    {"key": "llm.load.numExperts", "value": 0},
                    {"key": "llm.load.offloadKVCacheToGpu", "value": True},
                    {"key": "llm.load.llama.useFp16ForKVCache", "value": False},
                ]
            },
            "instanceOperationTimeConfig": {"fields": []},
        },
        "messages": messages,
        "usePerChatPredictionConfig": True,
        "perChatPredictionConfig": {
            "fields": [{"key": "llm.prediction.reasoning.parsing.enabled", "value": True}]
        },
        "clientInput": "",
        "clientInputFiles": [],
        "userFilesSizeBytes": 0,
        "notes": [],
        "plugins": [],
        "pluginConfigs": {},
        "disabledPluginTools": [],
        "looseFiles": [],
    }
    (LMS / f"{chat_id}.conversation.json").write_text(json.dumps(conv, indent=2) + "\n")


# Confirmed shapes: plain answer, and answer with a thinking block.
lms_conv(
    1767398400000,
    1767398400000,
    "Trip packing list",
    [
        {"versions": [lms_user("Help me pack for a 3 day hike.")], "currentlySelected": 0},
        {
            "versions": [lms_assistant("s1", "Bring 3L of water, a rain shell and a paper map.")],
            "currentlySelected": 0,
        },
    ],
)
# createdAt intentionally differs from the file ID (seen in real data).
lms_conv(
    1767484800000,
    1767484801234,
    "Bread hydration",
    [
        {"versions": [lms_user("What hydration should a beginner use for bread?")], "currentlySelected": 0},
        {
            "versions": [
                lms_assistant(
                    "s2", "Start around 65% hydration.", thinking="Beginner, so keep dough easy to handle."
                )
            ],
            "currentlySelected": 0,
        },
    ],
)
# Confirmed: multi-turn chat with an edited user message (edited: true, single version).
BIKE_TURNS = [
    {"versions": [lms_user("What pressure for a road bike tyre?")], "currentlySelected": 0},
    {
        "versions": [lms_assistant("s3", "Usually 70-90 psi depending on your weight and tyre width.")],
        "currentlySelected": 0,
    },
    {"versions": [lms_user("I weigh about 75 kg with 28mm tyres.", edited=True)], "currentlySelected": 0},
    {"versions": [lms_assistant("s5", "Try about 75 psi rear and 70 psi front.")], "currentlySelected": 0},
]
lms_conv(1767571200000, 1767571200000, "Bike tyre pressure", BIKE_TURNS)

# Confirmed 2026-11-19 (LM Studio with ChatRecall's MCP server): a reply that calls a tool. The call and
# its result are items inside contentBlock steps; toolStatus / requestConfirmToolCall steps sit between.
# The result's content is the tool's whole output: it must never be imported as chat text.
TOOL_ANSWER = lms_assistant(
    "s8", "Your packing chat says: bring 3L of water.", thinking="Search their history."
)
TOOL_ANSWER["steps"][1:1] = [
    {
        "type": "contentBlock",
        "stepIdentifier": "s8c",
        "content": [
            {
                "type": "toolCallRequest",
                "callId": 1,
                "toolCallRequestId": "123456789",
                "name": "recall_search",
                "parameters": {"query": "packing"},
                "pluginIdentifier": "mcp/chatrecall",
            }
        ],
        "defaultShouldIncludeInContext": True,
        "shouldIncludeInContext": True,
    },
    {
        "type": "requestConfirmToolCall",
        "stepIdentifier": "s8q",
        "requestId": "req-1",
        "request": {
            "type": "confirmToolCall",
            "callId": 1,
            "pluginIdentifier": "mcp/chatrecall",
            "name": "recall_search",
            "parameters": {"query": "packing"},
        },
        "editingParams": "",
        "editingDenyReason": "",
        "showDenyReasonInput": False,
        "showEditParamsInput": False,
        "response": {
            "type": "confirmToolCall",
            "result": {"type": "allow", "toolArgsOverride": {"query": "packing"}},
        },
    },
    {
        "type": "toolStatus",
        "stepIdentifier": "s8s",
        "callId": 1,
        "statusState": {
            "status": {"type": "toolCallSucceeded", "timeMs": 12},
            "customStatus": "",
            "customWarnings": [],
        },
    },
    {
        "type": "contentBlock",
        "stepIdentifier": "s8r",
        "content": [
            {
                "type": "toolCallResult",
                "callId": 1,
                "toolCallRequestId": "123456789",
                "name": "recall_search",
                "content": "Found 1 matching message: TOOL-RESULT-TEXT-NOT-FOR-IMPORT",
            }
        ],
        "defaultShouldIncludeInContext": True,
        "shouldIncludeInContext": True,
    },
]
lms_conv(
    1767744000000,
    1767744000000,
    "Packing recall",
    [
        {"versions": [lms_user("What did I pack for my hike?")], "currentlySelected": 0},
        {"versions": [TOOL_ANSWER], "currentlySelected": 0},
    ],
)

# Before/after pair for revision tests: the same chat as ChatRecall might have seen it earlier,
# before the user edited message [2] (which also replaced reply [3]). Not a file LM Studio would hold
# at the same time; tests swap it in to simulate an overwrite.
BEFORE = ROOT / "lmstudio" / "before_edit"
BEFORE.mkdir(parents=True, exist_ok=True)
_saved_dir, LMS = LMS, BEFORE
lms_conv(
    1767571200000,
    1767571200000,
    "Bike tyre pressure",
    [
        BIKE_TURNS[0],
        BIKE_TURNS[1],
        {"versions": [lms_user("I weigh about 75 kg.")], "currentlySelected": 0},
        {"versions": [lms_assistant("s4", "Around 75 psi is a good start.")], "currentlySelected": 0},
    ],
)
LMS = _saved_dir

# PROVISIONAL: a message with 2 versions (currentlySelected: 1). Never seen in real data,
# even after regenerating; kept so the parser handles it if LM Studio ever writes one.
PROV = ROOT / "lmstudio" / "provisional"
PROV.mkdir(parents=True, exist_ok=True)
_saved_dir, LMS = LMS, PROV
lms_conv(
    1767657600000,
    1767657600000,
    "Multi-version reply",
    [
        {"versions": [lms_user("Name a good beginner houseplant.")], "currentlySelected": 0},
        {
            "versions": [
                lms_assistant("s6", "A pothos."),
                lms_assistant("s7", "A snake plant: it tolerates low light."),
            ],
            "currentlySelected": 1,
        },
    ],
)
LMS = _saved_dir
print("fixtures written to", ROOT)
