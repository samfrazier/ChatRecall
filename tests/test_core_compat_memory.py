# SPDX-License-Identifier: AGPL-3.0-only
"""R4: the memory logic in the Rust core must behave exactly like the Python code it replaced.

The Python code is frozen in tests/reference/ as the specification. Each test builds an archive with many
kinds of chats (long replies that need cutting, lookup chats, imitated tool calls, a pasted package, an
incognito chat) and compares the Rust result with the reference on every field.
"""

from __future__ import annotations

import random
import shutil
import sys
import time
import unicodedata
from pathlib import Path

import pytest

from chatrecall import context, packages, recall
from chatrecall.core import Archive, ConversationIn, MessageIn, open_database
from reference import py_context, py_packages, py_recall

WORDS = [
    "garden",
    "watering",
    "script",
    "tide",
    "clock",
    "alarm",
    "sourdough",
    "bread",
    "hydration",
    "rye",
    "canoe",
    "lantern",
    "trail",
    "falls",
    "compost",
    "beagle",
    "biscuit",
    "recipe",
    "converter",
    "budget",
    "python",
    "error",
    "code",
    "timer",
    "plan",
    "trip",
    "map",
    "pump",
    "valve",
    "sensor",
    "moisture",
    "schedule",
]
START = 1_767_225_600_000


def sentence(rnd: random.Random, n: int) -> str:
    out = []
    for _ in range(n):
        w = rnd.choice(WORDS + ["the", "a", "and", "what", "remember", "I'd", "Garden_Party", "x²", "café"])
        out.append(w.capitalize() if rnd.random() < 0.1 else w)
    return " ".join(out) + rnd.choice([".", "?", "!", ""])


def build(path: Path, seed: int) -> Path:
    rnd = random.Random(seed)
    conn = open_database(path)
    ticks = iter(range(START, START + 10**9, 1000))
    a = Archive(conn, clock=lambda: next(ticks))
    for c in range(40):
        msgs = []
        for j in range(rnd.randint(1, 8)):
            role = "user" if j % 2 == 0 else rnd.choice(["assistant", "assistant", "tool", "system"])
            text = sentence(rnd, rnd.randint(3, 20))
            if role != "user" and rnd.random() < 0.3:
                text = "\n\n".join(
                    sentence(rnd, 60) for _ in range(rnd.randint(3, 25))
                )  # long: needs cutting
            meta = {}
            if role != "user" and rnd.random() < 0.12:
                meta["tools_used"] = [rnd.choice(["recall_search", "recall_context", "recall_info", "other"])]
            if role == "assistant" and rnd.random() < 0.05:
                text += " [[recall_search:query=garden]] made-up memory"
            if role == "user" and rnd.random() < 0.03:
                text = '# Memory package: "garden"\n' + text
            created = START + c * 3_600_000 + j * 1000 if c % 3 else None
            msgs.append(MessageIn(str(j), j, role, text, created_at=created, metadata=meta))
        title = rnd.choice(
            [sentence(rnd, 3), "", None, "\U0001f576 secret " + sentence(rnd, 2), "Plan [incognito]"]
        )
        source = rnd.choice(["jan", "lmstudio"])
        updated = rnd.choice([None, 0, START + c * 7_200_000])
        a.sync_conversation(ConversationIn(source, f"c{c}", title=title, updated_at=updated), msgs)
    conn.close()
    return path


@pytest.fixture(scope="module")
def archives(tmp_path_factory):
    d = tmp_path_factory.mktemp("compat_memory")
    return [build(d / f"a{seed}.db", seed) for seed in (1, 2, 3)]


TOPICS = [
    "garden watering script", "tide clock", "sourdough", "what was the plan for the trip?", "beagle biscuit",
    "Garden_Party", "remember the timer", "x² café", "nothing matches zzzz", "the", "", "pump valve sensor moisture",
    "recipe converter budget", '"garden watering"', "canoe lantern trail",
]  # fmt: skip


def ranked_tuple(r):
    hits = [(h.message_id, h.conversation_id, h.snippet, round(h.score, 9)) for h in r.hits]
    return (hits, r.match, r.note, r.app, r.app_fell_back, set(r.lookups), list(r.collapsed))


def test_rank_matches_the_reference(archives):
    checked = 0
    for db in archives:
        conn = open_database(db)
        for topic in TOPICS:
            for kw in (
                {"limit": 5},
                {"limit": 1},
                {"limit": 20, "app": "jan"},
                {"limit": 8, "app": "lmstudio", "originals_only": True},
                {"limit": 8, "created_before": START + 20 * 3_600_000},
                {"limit": 80, "originals_only": True, "snippet_words": 8},
                {"limit": 3, "app": "nowhere"},
            ):
                assert ranked_tuple(recall.rank(conn, topic, **kw)) == ranked_tuple(
                    py_recall.rank(conn, topic, **kw)
                ), (topic, kw)
                checked += 1
        assert recall.lookup_chat_ids(conn) == py_recall.lookup_chat_ids(conn)
        some = set(range(1, 30, 2))
        assert recall.lookup_chat_ids(conn, some) == py_recall.lookup_chat_ids(conn, some)
        assert recall.lookup_chat_ids(conn, set()) == set()
        for since in (START, START + 10 * 3_600_000, START + 10**12):
            assert recall.current_chat_ids(conn, since) == py_recall.current_chat_ids(conn, since)
        ids = set(range(1, 41))
        for words in (["garden", "Script", "garden"], ["x²"], []):
            assert recall.chat_word_counts(conn, words, ids) == py_recall.chat_word_counts(conn, words, ids)
        conn.close()
    assert checked == 3 * len(TOPICS) * 7


def test_words_and_markup_match_the_reference():
    rnd = random.Random(5)
    known = [
        chr(c)
        for c in range(0x20, 0x3000)
        if not 0xD800 <= c <= 0xDFFF and unicodedata.category(chr(c)) != "Cn"
    ]
    for _ in range(3000):
        text = "".join(rnd.choice(known + list("[[]] _\t  ") * 30) for _ in range(rnd.randint(0, 60)))
        assert recall.WORD.findall(text) == py_recall.WORD.findall(text)
        assert recall.meaningful_words(text) == py_recall.meaningful_words(text)
        assert recall.strip_markup(text) == py_recall.strip_markup(text)
    assert recall.STOPWORDS == py_recall.STOPWORDS and recall.LOOKUP_TOOLS == py_recall.LOOKUP_TOOLS


def package_tuple(p):
    return (p.id, p.name, p.key, p.body, p.topic, p.origin, p.created_at, p.updated_at, p.approved_at,
            list(p.sources), p.saved_by, p.approved_in_app, p.trusted, p.label())  # fmt: skip


def outcome(f):
    try:
        r = f()
    except Exception as e:  # the two sides raise their own PackageError classes: compare name and text
        return ("error", type(e).__name__, str(e))
    if isinstance(r, tuple):
        return ("ok", package_tuple(r[0]), r[1])
    return ("ok", package_tuple(r) if r is not None else None)


def test_saved_packages_match_the_reference(archives, tmp_path):
    a, b = tmp_path / "ref.db", tmp_path / "new.db"
    shutil.copy(archives[0], a)
    shutil.copy(archives[0], b)
    ref, new = open_database(a), open_database(b)
    steps = [
        ("save_user", ("Garden script", "Water at dawn.\n"), {"topic": "garden watering", "now": START}),
        ("save_user", ("garden   SCRIPT", "again"), {"now": START + 1}),
        (
            "save_user",
            ("garden script", "replaced é😀"),
            {"replace": True, "sources": [3, 1], "now": START + 2},
        ),
        ("save_user", ("  ", "x"), {}),
        ("save_user", ("x" * 81, "x"), {}),
        ("save_user", ("!!!", "x"), {}),
        ("save_user", ("Tide clock", "   "), {}),
        (
            "save_model",
            ("Tide clock", "The tide clock [[recall_search:q=tide]]  uses a  servo."),
            {"saved_by": "Jan 0.8.7", "now": START + 3},
        ),
        (
            "save_model",
            ("tide CLOCK", "Updated: café ✓"),
            {"saved_by": "LM Studio", "approved_in_app": True, "sources": [7], "now": START + 4},
        ),
        ("save_model", ("Garden script", "a model tries to overwrite"), {"now": START + 5}),
        ("save_model", ("Lantern", "[[cite:x]]"), {}),
        ("save_model", ("Lantern", "word " * 3000), {}),
        ("save_model", (5, "x"), {}),
        ("save_model", ("Lantern", 7), {}),
        ("save_model", ("Lantern canoe", "Canoes at the falls trail."), {"saved_by": "", "now": START + 6}),
        ("approve", ("lantern canoe",), {"now": START + 7}),
        ("approve", ("tide clock",), {"now": START + 8}),
        ("approve", ("no such",), {}),
        ("get", ("1",), {}),
        ("get", (" Tide   Clock ",), {}),
        ("get", (99,), {}),
        ("delete", ("lantern canoe",), {}),
        ("delete", ("lantern canoe",), {}),
    ]
    for name, args, kw in steps:
        r = outcome(lambda name=name, args=args, kw=kw: getattr(py_packages, name)(ref, *args, **kw))
        n = outcome(lambda name=name, args=args, kw=kw: getattr(packages, name)(new, *args, **kw))
        assert n == r, (name, args)
    for topic in ["garden", "garden watering script", "tide", "the", "", "clock tide extra"]:
        assert [package_tuple(p) for p in packages.for_topic(new, topic)] == [
            package_tuple(p) for p in py_packages.for_topic(ref, topic)
        ], topic
    assert [packages.as_dict(p) for p in packages.all_packages(new)] == [
        py_packages.as_dict(p) for p in py_packages.all_packages(ref)
    ]
    rows = "SELECT id, title, key, body, topic, origin, created_at, updated_at, approved_at, source_message_ids, metadata FROM memory_items ORDER BY id"
    assert [tuple(r) for r in new.execute(rows)] == [tuple(r) for r in ref.execute(rows)]
    assert packages.normalize("Garden_Party  Plan!") == py_packages.normalize("Garden_Party  Plan!")
    ref.close()
    new.close()


def package_fields(p):
    return (p.topic, p.budget, p.text, p.tokens, list(p.chats), p.messages, list(p.left_out), p.lookups_left_out,
            list(p.saved), p.empty)  # fmt: skip


@pytest.mark.parametrize("tz", ["", "UTC", "America/Los_Angeles", "Asia/Kolkata"])
def test_memory_packages_match_the_reference(archives, tmp_path, monkeypatch, tz):
    if tz:
        if sys.platform.startswith("win"):
            pytest.skip("time zones by name need tzset (Unix)")
        monkeypatch.setenv("TZ", tz)
        time.tzset()
        # The core's time library re-reads the time zone about once a second (Python does it on tzset()), so a
        # zone changed while ChatRecall runs is picked up within a second. Wait for that here.
        time.sleep(1.1)
    try:
        for db in archives if not tz else archives[:1]:  # other time zones: one archive is enough
            work = tmp_path / f"{tz.replace('/', '_') or 'local'}-{db.name}"
            shutil.copy(db, work)
            conn = open_database(work)
            py_packages.save_user(
                conn, "Garden script", "The user's own notes on the garden script. " * 30, now=START
            )
            py_packages.save_model(
                conn, "tide clock", "A model's notes on the tide clock.", saved_by="Jan", now=START + 1
            )
            for topic in TOPICS + ["garden", "tide clock"]:
                for kw in (
                    {},
                    {"budget": 300},
                    {"budget": 100},
                    {"budget": 9999},
                    {"budget": 800.7, "app": "jan"},
                    {"budget": "1200", "include_saved": False},
                    {"created_before": START + 15 * 3_600_000},
                ):
                    got = package_fields(context.build_package(conn, topic, **kw))
                    want = package_fields(py_context.build_package(conn, topic, **kw))
                    assert got == want, (topic, kw)
            conn.close()
    finally:
        if tz:
            monkeypatch.delenv("TZ")
            time.tzset()
            time.sleep(1.1)


def test_tokens_match():
    for s in ["", "a", "abcd", "abcde", "😀" * 7, "é" * 9]:
        assert context.tokens(s) == py_context.tokens(s)
    assert (context.DEFAULT_BUDGET, context.MIN_BUDGET, context.MAX_BUDGET) == (
        py_context.DEFAULT_BUDGET, py_context.MIN_BUDGET, py_context.MAX_BUDGET,
    )  # fmt: skip
    assert context.ROLE_LABELS == py_context.ROLE_LABELS
