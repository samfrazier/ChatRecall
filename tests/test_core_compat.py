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
