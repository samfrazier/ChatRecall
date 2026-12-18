# SPDX-License-Identifier: AGPL-3.0-only
"""The Rust core must reproduce what the Python code it replaced stored, byte for byte.

Every archive already holds ``content_hash`` values and metadata JSON written by Python. If Rust computed a
hash or wrote JSON even slightly differently, every message would look changed on the next sync. The Python
versions below are the specification (copied from the code before the port), checked on many values.
"""

from __future__ import annotations

import hashlib
import json
import random
import struct

import pytest

from chatrecall import _core


def py_content_hash(role: str, content: str, thinking: str | None) -> str:
    h = hashlib.sha256()
    for part in (role, content, thinking or ""):
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def py_dump(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def py_is_incognito(title: str | None) -> bool:
    if not title:
        return False
    return title.lstrip().startswith("\U0001f576") or "[incognito]" in title.lower()


RND = random.Random(2026)
CHARS = 'abcé😀\u0000\u0001\u001f"\\/\n\r\t\b\f\u2028\u00a0日本 _-'


def rstr() -> str:
    return "".join(RND.choice(CHARS) for _ in range(RND.randint(0, 8)))


def rfloat() -> float:
    k = RND.random()
    if k < 0.4:
        return struct.unpack("d", struct.pack("Q", RND.getrandbits(64)))[0]
    if k < 0.7:
        return RND.randint(-(10**16), 10**16) / 4  # many exact ties
    return RND.choice([0.0, -0.0, 1e-4, 1e-5, 1e15, 1e16, 0.1, 1 / 3, 5e-324, float("inf"), float("nan")])


def rval(depth: int = 0):
    k = RND.random()
    if depth > 3 or k < 0.5:
        return RND.choice(
            [None, True, False, RND.randint(-(10**20), 10**20), RND.randint(-5, 5), rfloat(), rstr()]
        )
    if k < 0.75:
        return [rval(depth + 1) for _ in range(RND.randint(0, 4))]
    return {rstr(): rval(depth + 1) for _ in range(RND.randint(0, 4))}


def test_json_matches_python():
    for _ in range(5000):
        value = {rstr(): rval() for _ in range(RND.randint(0, 5))}
        text = py_dump(value)
        assert _core.json_dumps(value) == text
        assert py_dump(_core.json_loads(text)) == text  # reads back to the same value


def test_floats_match_python():
    for _ in range(50000):
        f = rfloat()
        assert _core.json_dumps(f) == json.dumps(f), repr(f)


def test_json_edge_cases():
    assert _core.json_dumps({"b": 1, "a": [1.0, None]}) == '{"a":[1.0,null],"b":1}'
    for key in (1, -3, 2.5, True, None):  # non-str keys are written as Python writes them
        assert _core.json_dumps({key: 0}) == py_dump({key: 0})
    # Known difference: Python sorts all-number keys as numbers, the core sorts them as text. Metadata comes
    # from JSON files, whose keys are always text, so this doesn't occur in practice.
    assert py_dump({10: 0, 2: 0}) == '{"2":0,"10":0}' and _core.json_dumps({10: 0, 2: 0}) == '{"10":0,"2":0}'
    assert _core.json_loads('{"a": 1, "a": 2}') == {"a": 2}
    assert (
        _core.json_loads("[NaN, Infinity, -Infinity, 123456789012345678901234567890]")[3]
        == 123456789012345678901234567890
    )
    with pytest.raises(TypeError, match="not JSON serializable"):
        _core.json_dumps({"a": object()})
    with pytest.raises(ValueError):
        _core.json_loads("[1,]")


def test_content_hash_matches_python():
    for _ in range(5000):
        role = RND.choice(["user", "assistant", "system", "tool"])
        content, thinking = rstr() * RND.randint(0, 3), RND.choice([None, "", rstr()])
        assert _core.content_hash(role, content, thinking) == py_content_hash(role, content, thinking)
        msg = _core.MessageIn("k", 0, role, content, thinking=thinking)
        assert msg.content_hash == py_content_hash(role, content, thinking)


def test_is_incognito_matches_python_for_every_character():
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        c = chr(cp)
        for title in (c + "\U0001f576 trip", c + "Trip [INCOGNITO]" + c):
            assert _core.is_incognito(title) == py_is_incognito(title), hex(cp)


def test_data_types_behave_like_the_dataclasses():
    a = _core.MessageIn("0", 0, "user", "hi", metadata={"x": 1})
    b = _core.MessageIn(key="0", position=0, role="user", content="hi", metadata={"x": 1})
    assert a == b and hash(_core.SyncResult(1, True)) == hash(_core.SyncResult(1, True))
    assert a != _core.MessageIn("0", 0, "user", "hi")
    assert repr(_core.SyncResult(1, False, added=2)).startswith(
        "SyncResult(conversation_id=1, created=False, added=2"
    )
    assert a.metadata is a.metadata and isinstance(a.metadata, dict)
    with pytest.raises(AttributeError):
        a.content = "changed"
    with pytest.raises(ValueError, match="unknown role 'narrator'"):
        _core.MessageIn("0", 0, "narrator", "x")
    assert _core.MessageIn("0", 0, "user", "x").metadata == {}
    assert _core.MessageIn("0", 0, "user", "x").metadata is not _core.MessageIn("1", 0, "user", "x").metadata


# ---------------------------------------------------------------------------------------------- search (R3)
import re  # noqa: E402

from chatrecall.core import Archive, ConversationIn, MessageIn, open_database  # noqa: E402
from chatrecall.core.models import INCOGNITO_SQL  # noqa: E402

_PY_PHRASE_OR_WORD = re.compile(r'"([^"]+)"|(\w+)', re.UNICODE)
_PY_WORD = re.compile(r"\w+", re.UNICODE)


def py_build_match_query(text: str, *, any_words: bool = False) -> str | None:
    terms = []
    for phrase, word in _PY_PHRASE_OR_WORD.findall(text):
        if phrase:
            words = _PY_WORD.findall(phrase)
            if words:
                terms.append('"' + " ".join(words) + '"')
        else:
            terms.append(f'"{word}"')
    return (" OR " if any_words else " ").join(terms) if terms else None


def py_search(conn, text, *, source=None, conversation_id=None, include_superseded=False, include_thinking=False,
              any_words=False, snippet_words=16, marks=("[", "]"), created_before=None, exclude_incognito=False,
              limit=20):  # fmt: skip
    query = py_build_match_query(text, any_words=any_words)
    if query is None or limit <= 0:
        return []
    columns = "{content thinking}" if include_thinking else "{content}"
    sql = [
        "SELECT m.id, m.conversation_id, c.source, c.source_id, c.title, m.key, m.revision, m.position,",
        "       m.role, m.superseded_at, m.created_at, COALESCE(c.updated_at, c.created_at) AS chat_time,",
        "       snippet(messages_fts, -1, ?, ?, '…', ?) AS snip, bm25(messages_fts) AS rank",
        "FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid JOIN conversations c ON c.id = m.conversation_id",
        "WHERE messages_fts MATCH ?",
    ]
    params: list = [marks[0], marks[1], max(1, min(snippet_words, 64)), f"{columns} : ({query})"]
    if not include_superseded:
        sql.append("AND m.superseded_at IS NULL")
    if exclude_incognito:
        sql.append("AND NOT " + INCOGNITO_SQL.format(t="c.title"))
    if source is not None:
        sql.append("AND c.source = ?")
        params.append(source)
    if created_before is not None:
        sql.append(
            "AND NOT (CASE WHEN m.created_at IS NOT NULL THEN m.created_at >= ?"
            " ELSE m.role = 'user' AND m.first_seen_at >= ? AND m.position = (SELECT MAX(p.position)"
            " FROM messages p WHERE p.conversation_id = m.conversation_id AND p.superseded_at IS NULL) END)"
        )
        params += [created_before, created_before]
    if conversation_id is not None:
        sql.append("AND m.conversation_id = ?")
        params.append(conversation_id)
    sql.append("ORDER BY rank, m.id LIMIT ?")
    params.append(limit)
    return [
        (
            r["id"],
            r["conversation_id"],
            r["source"],
            r["source_id"],
            r["title"],
            r["key"],
            r["revision"],
            r["position"],
            r["role"],
            r["snip"],
            -r["rank"],
            r["superseded_at"] is None,
            r["created_at"],
            r["chat_time"],
        )  # fmt: skip
        for r in conn.execute("\n".join(sql), params)
    ]


def as_tuple(h):
    return (h.message_id, h.conversation_id, h.source, h.source_id, h.conversation_title, h.key, h.revision,
            h.position, h.role, h.snippet, h.score, h.is_current, h.created_at, h.chat_time)  # fmt: skip


TRICKY = [
    "Running runners ran to the running track", "The café on Main Street", "the cafe is closed",
    "cafe\u0301 with decomposed accent", "a naïve plan about Ångström units", "x² plus ½ cup of flour",
    "日本語のテキストです 東京", "🎉 party at the lake", "under_score and snake_case names",
    "e-mail the co-op, it's fine, don't wait", "ﬁle with a ligature", "İstanbul and Straße STRASSE",
    "مرحبا بالعالم", "привет мир", "Garden_Party notes: tomatoes, basil, garden beds", "Tomato tomatoes TOMATO",
    "planning a trip to the falls trail", "NEAR AND OR NOT operators as words", 'quote "inside" text',
    "numbers 2026 and 3.14 and v0.1", "Ⅻ roman numeral and ⑤ circled", "ﾊﾟｰﾃｨｰ halfwidth katakana",
    "Ελληνικά κείμενο", "camelCaseWord here",
]  # fmt: skip
QUERIES = [
    "running", "run", "cafe", "café", "naive", "x²", "½", "東京", "🎉 party", "under_score", "e-mail", "it's",
    "file", "ﬁle", "istanbul", "strasse", "привет", "garden party", '"garden beds"', "tomato", "falls trail",
    "NEAR", "AND OR NOT", 'quote "inside', '"unterminated', "3.14", "Ⅻ ⑤", "ﾊﾟｰﾃｨｰ", "κείμενο", "*", "trail*",
    "NEAR(a b)", "", "   ", 'a"b"c', "_", "tomato -basil", "planning OR trip", "the", "cafe\u0301",
]  # fmt: skip
VARIANTS = [
    {}, {"any_words": True}, {"include_thinking": True}, {"include_superseded": True}, {"exclude_incognito": True},
    {"snippet_words": 4, "marks": ("<b>", "</b>")}, {"source": "jan"}, {"limit": 3}, {"limit": 0},
    {"created_before": 1_767_225_600_000 + 5000}, {"conversation_id": 1}, {"snippet_words": 999},
]  # fmt: skip


@pytest.fixture
def tricky_archive(tmp_path):
    from chatrecall.core.search import search

    conn = open_database(tmp_path / "t.db")
    a = Archive(conn, clock=iter(range(1_767_225_600_000, 1_767_225_700_000, 1000)).__next__)
    for i in range(0, len(TRICKY), 3):
        title = "\U0001f576 secret" if i == 6 else f"Chat {i}"
        msgs = [
            MessageIn(
                str(j),
                j,
                ("user", "assistant")[j % 2],
                t,
                thinking="thinking about tomatoes and the trail" if j == 1 else None,
                created_at=1_767_225_600_000 + i * 1000 + j if i % 2 == 0 else None,
            )  # fmt: skip
            for j, t in enumerate(TRICKY[i : i + 3])
        ]
        a.sync_conversation(ConversationIn("jan" if i % 2 else "lmstudio", f"c{i}", title=title), msgs)
    a.sync_conversation(
        ConversationIn("lmstudio", "c0", title="Chat 0"), [MessageIn("0", 0, "user", "walked")]
    )
    yield conn, search
    conn.close()


def test_search_matches_the_old_python_search(tricky_archive):
    conn, search = tricky_archive
    checked = 0
    for q in QUERIES:
        assert build_match_query_both(q)
        for v in VARIANTS:
            assert [as_tuple(h) for h in search(conn, q, **v)] == py_search(conn, q, **v), (q, v)
            checked += 1
    assert checked == len(QUERIES) * len(VARIANTS)


def build_match_query_both(q: str) -> bool:
    for any_words in (False, True):
        assert _core.build_match_query(q, any_words=any_words) == py_build_match_query(
            q, any_words=any_words
        ), q
    return True


def test_query_building_matches_python_on_random_text():
    # Characters this Python's Unicode version has assigned: the core's newer Unicode tables also count letters
    # added since then (e.g. U+1C8A, Unicode 16) as word characters, which is the one expected difference (R0).
    import unicodedata

    known = [
        chr(c)
        for c in range(0x20, 0x3000)
        if not 0xD800 <= c <= 0xDFFF and unicodedata.category(chr(c)) != "Cn"
    ]
    for _ in range(3000):
        q = "".join(RND.choice(known + ['"'] * 20 + [" "] * 40) for _ in range(RND.randint(0, 30)))
        build_match_query_both(q)
