# SPDX-License-Identifier: AGPL-3.0-only
import pytest

from chatrecall.core import MessageIn, search
from chatrecall.core.search import build_match_query

from conftest import conv, msgs


@pytest.fixture
def filled(archive):
    archive.sync_conversation(
        conv("garden", source="jan", title="Garden script"),
        msgs(
            "Write a Python script that waters my garden",
            "Use the schedule library and GPIO pin 17",
            keys=["j1", "j2"],
        ),
    )
    archive.sync_conversation(
        conv("bread", source="lmstudio", title="Bread"),
        [
            MessageIn("0", 0, "user", "What hydration for sourdough bread?"),
            MessageIn(
                "1", 1, "assistant", "Start around 65% hydration.", thinking="beginner, keep the dough easy"
            ),
        ],
    )
    return archive


def test_finds_words_with_stemming(filled):
    hits = search(filled.conn, "watering garden")
    assert [h.conversation_title for h in hits] == ["Garden script"]
    assert "[garden]" in hits[0].snippet.lower()
    assert hits[0].source == "jan" and hits[0].role == "user" and hits[0].is_current


def test_all_words_must_match(filled):
    assert search(filled.conn, "garden sourdough") == []


def test_phrases(filled):
    assert len(search(filled.conn, '"GPIO pin"')) == 1
    assert search(filled.conn, '"pin GPIO"') == []


def test_thinking_is_opt_in(filled):
    assert search(filled.conn, "dough") == []
    hits = search(filled.conn, "dough", include_thinking=True)
    assert [h.key for h in hits] == ["1"]


def test_source_and_conversation_filters(filled):
    assert {h.source for h in search(filled.conn, "hydration")} == {"lmstudio"}
    assert search(filled.conn, "hydration", source="jan") == []
    bread = filled.get_conversation("lmstudio", "bread")
    assert len(search(filled.conn, "hydration", conversation_id=bread.id)) == 2


def test_old_revisions_are_opt_in(filled):
    filled.sync_conversation(
        conv("bread", source="lmstudio"), [MessageIn("0", 0, "user", "Rye flour ratio?")]
    )
    assert search(filled.conn, "sourdough") == []
    old = search(filled.conn, "sourdough", include_superseded=True)
    assert len(old) == 1 and not old[0].is_current
    assert search(filled.conn, "rye")[0].revision == 2


def test_more_relevant_first(archive):
    archive.sync_conversation(conv(), msgs("python once", "python python python is great python"))
    hits = search(archive.conn, "python")
    assert [h.key for h in hits] == ["1", "0"] and hits[0].score >= hits[1].score


@pytest.mark.parametrize(
    "text",
    [
        "sql AND OR NOT",
        'unbalanced "quote',
        "(paren",
        "star*",
        "col:on",
        "-minus",
        "NEAR(a b)",
        "^caret",
        "'single'",
    ],
)
def test_odd_input_never_errors(filled, text):
    search(filled.conn, text)  # must not raise


def test_no_searchable_words(filled):
    assert search(filled.conn, "  !!! ") == []
    assert search(filled.conn, "garden", limit=0) == []


def test_build_match_query():
    assert build_match_query('hello "big world" x') == '"hello" "big world" "x"'
    assert build_match_query('say "AND" OR') == '"say" "AND" "OR"'
    assert build_match_query("...") is None


def test_any_words_mode(filled):
    assert build_match_query("a b", any_words=True) == '"a" OR "b"'
    hits = search(filled.conn, "garden sourdough", any_words=True)
    assert {h.conversation_title for h in hits} == {"Garden script", "Bread"}


def test_snippet_length(filled):
    short = search(filled.conn, "garden", snippet_words=2)[0].snippet
    long = search(filled.conn, "garden", snippet_words=64)[0].snippet
    assert len(short) < len(long)


def test_exclude_incognito(archive):
    from conftest import conv as c
    from conftest import msgs as m

    archive.sync_conversation(c("a", title="Plans"), m("kayak plans"))
    archive.sync_conversation(c("b", title="  \U0001f576\ufe0f Secret"), m("kayak secret"))
    assert len(search(archive.conn, "kayak")) == 2
    assert [h.conversation_title for h in search(archive.conn, "kayak", exclude_incognito=True)] == ["Plans"]
