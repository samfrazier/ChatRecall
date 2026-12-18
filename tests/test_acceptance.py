# SPDX-License-Identifier: AGPL-3.0-only
"""Phase 5's acceptance criterion, automated: a package for a project spread over several chats in both
apps fits its budget and carries every decision a model needs to continue the work.

(The live half, pasting the package into a fresh chat, was done by hand in Jan and LM Studio with a
different made-up project; see docs/design.md.)"""

from __future__ import annotations

import pytest

from chatrecall import packages
from chatrecall.context import build_package, tokens

from conftest import conv, msgs

# Each decision, as a phrase the package must contain.
DECISIONS = {
    "board": "ESP32",
    "display": "e-ink",
    "data source": "NOAA tide predictions",
    "refresh": "every 15 minutes",
    "battery": "deep sleep",
    "open question": "which harbor station",
    "next step": "3D-print the case",
}


@pytest.fixture
def tide_clock(archive):
    archive.sync_conversation(
        conv("t1", source="jan", title="Tide clock idea", created_at=1_000),
        msgs(
            "I want to build a tide clock for the kitchen that shows when high tide is.",
            "Fun project! For the tide clock, an ESP32 board works well: it has Wi-Fi and is cheap.",
            "Should the tide clock use an e-ink display or an LCD?",
            "Go with e-ink for the tide clock: readable in daylight and it keeps the image without power.",
        ),
    )
    archive.sync_conversation(
        conv("t2", source="lmstudio", title="Tide clock data", created_at=2_000),
        msgs(
            "Where should my tide clock get its data?",
            "Use the NOAA tide predictions API for the tide clock; it's free and needs no key.",
            "How often should the tide clock refresh?",
            "Refresh the tide clock every 15 minutes; tides change slowly.",
            "I still need to decide which harbor station the tide clock should use.",
            "Good open question: which harbor station is closest to you? Note it for later.",
        ),
    )
    archive.sync_conversation(
        conv("t3", source="jan", title="Tide clock battery", created_at=3_000),
        msgs(
            "The tide clock battery died in two days.",
            "Put the tide clock's ESP32 into deep sleep between refreshes; that should last months.",
            "That fixed it. What next for the tide clock?",
            "Next for the tide clock: 3D-print the case, then mount it by the window.",
        ),
    )
    # Shares a word, isn't the project.
    archive.sync_conversation(
        conv("x1", source="lmstudio", title="Alarm clock", created_at=4_000),
        msgs("My alarm clock is too loud.", "Most alarm clocks have a volume switch on the back."),
    )
    return archive


def test_default_package_carries_every_decision_within_budget(tide_clock):
    pkg = build_package(tide_clock.conn, "tide clock")
    assert pkg.tokens <= pkg.budget == 2000 and tokens(pkg.text) <= 2000
    assert sorted(pkg.chats) == [1, 2, 3]  # every project chat, from both apps; not the alarm clock
    missing = [what for what, phrase in DECISIONS.items() if phrase not in pkg.text]
    assert missing == []
    assert "Jan app" in pkg.text and "LM Studio" in pkg.text


def test_small_package_stays_within_budget_and_says_what_was_left(tide_clock):
    pkg = build_package(tide_clock.conn, "tide clock", budget=300)
    assert tokens(pkg.text) <= 300
    assert pkg.chats  # something useful still fits
    if pkg.left_out:
        assert "Not included, to stay within 300 tokens" in pkg.text


def test_saved_summary_comes_first(tide_clock):
    packages.save_user(
        tide_clock.conn,
        "tide clock",
        "ESP32 + e-ink, NOAA data every 15 min, deep sleep. Open: harbor station. Next: print the case.",
    )
    pkg = build_package(tide_clock.conn, "tide clock")
    assert pkg.saved == ["tide clock"]
    assert pkg.text.index("Open: harbor station") < pkg.text.index("NOAA tide predictions API")
    assert tokens(pkg.text) <= 2000


def test_longer_topics_keep_chats_with_most_of_the_words(tide_clock):
    # "Tide clock battery": chat 3 has all three words; chats 1 and 2 have two of three (still the
    # project); the alarm clock chat has one.
    pkg = build_package(tide_clock.conn, "tide clock battery")
    assert sorted(pkg.chats) == [1, 2, 3]


def test_chats_sharing_one_word_still_come_when_nothing_has_all_of_them(tide_clock):
    pkg = build_package(tide_clock.conn, "loud tide")  # no message has both words
    assert {1, 4} <= set(pkg.chats)


def test_long_replies_dont_crowd_out_the_other_chats(archive):
    """Seen on a real project (2026-11-24): replies of 400-900 tokens, mostly code, filled a 2,000-token
    package after two of four chats, leaving out the decisions made in the others."""
    code = "\n".join(f"    step_{n} = compute(step_{n - 1})  # tide clock helper" for n in range(1, 90))
    decisions = [
        "Decided: the tide clock uses an ESP32.",
        "Decided: the tide clock shows times on e-ink.",
        "Open question: which harbor station the tide clock uses.",
        "Next step for the tide clock: 3D-print the case.",
    ]
    for n, decision in enumerate(decisions, 1):
        archive.sync_conversation(
            conv(f"long{n}", source="jan" if n % 2 else "lmstudio", title=f"Tide clock part {n}"),
            msgs(decision, f"Here's the tide clock code:\n{code}"),
        )
    pkg = build_package(archive.conn, "tide clock")
    assert tokens(pkg.text) <= 2000
    assert sorted(pkg.chats) == [1, 2, 3, 4] and pkg.left_out == []
    assert [d for d in decisions if d not in pkg.text] == []
    assert "cut to fit the budget" in pkg.text  # the code was shortened, the decisions weren't
    # With room to spare, nothing is cut.
    roomy = build_package(archive.conn, "tide clock", budget=8000)
    assert "cut to fit the budget" not in roomy.text and roomy.text.count(code) == 4


def test_chats_are_shown_oldest_first_so_the_latest_word_comes_last(tide_clock):
    """Chosen by relevance, shown in time order: a model reading the package sees where the user left off
    (in testing, it skipped "the next step is…" when chats came in relevance order)."""
    pkg = build_package(tide_clock.conn, "tide clock")
    assert pkg.chats == [1, 2, 3]
    assert pkg.text.index("## Chat 1:") < pkg.text.index("## Chat 2:") < pkg.text.index("## Chat 3:")
    assert "oldest first" in pkg.text


def test_a_chat_where_a_package_was_pasted_is_a_lookup(tide_clock):
    """Pasting a package into a chat (the fallback for models without tools) copies other chats into it;
    seen in the acceptance test, where the paste-test chat then matched every topic word."""
    pasted = build_package(tide_clock.conn, "tide clock").text
    tide_clock.sync_conversation(
        conv("paste", source="lmstudio", title="Continue"),
        msgs(pasted + "\n\nLet's continue this project.", "Next: print the case."),
    )
    assert 5 not in build_package(tide_clock.conn, "tide clock").chats
