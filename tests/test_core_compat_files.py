# SPDX-License-Identifier: AGPL-3.0-only
"""R5: export and readable copies in the Rust core must match the Python code they replaced.

The Python code is frozen in tests/reference/ as the specification. Exports are compared format by format on
randomized chats; readable copies by running the same steps on twin archives and comparing the folders byte for
byte, and the bookkeeping rows.
"""

from __future__ import annotations

import random
import shutil
import unicodedata
from pathlib import Path

import pytest

from chatrecall import copies, export
from chatrecall.core import Archive, ConversationIn, MessageIn, open_database
from reference import py_copies, py_export

START = 1_767_225_600_000
BREAKS = ["\n", "\r\n", "\r", "\v", "\f", "\x1c", "\x85", "\u2028", "\u2029", "\n\n"]
KNOWN = [
    chr(c) for c in range(0x20, 0x2600) if not 0xD800 <= c <= 0xDFFF and unicodedata.category(chr(c)) != "Cn"
]


def rtext(rnd: random.Random, n: int) -> str:
    return "".join(rnd.choice(KNOWN + [" "] * 40 + BREAKS * 2 + list('<>:"/\\|?*.')) for _ in range(n))


def build(path: Path, seed: int) -> Path:
    rnd = random.Random(seed)
    conn = open_database(path)
    ticks = iter(range(START, START + 10**9, 1000))
    a = Archive(conn, clock=lambda: next(ticks))
    for c in range(25):
        conv = ConversationIn(
            rnd.choice(["jan", "lmstudio", "other-app"]),
            f"chat-{c}-{rnd.randint(0, 9999)}",
            title=rnd.choice([None, "", rtext(rnd, rnd.randint(1, 120)), "  ..Trip . ", "Ünïcode Trip"]),
            model=rnd.choice([None, "", "some-model-4b"]),
            system_prompt=rnd.choice([None, "", rtext(rnd, 80)]),
            created_at=rnd.choice([None, START + c * 86_400_000]),
            updated_at=rnd.choice([None, START + c * 90_000_000]),
            metadata=rnd.choice([{}, {"jan": {"x": 1.5, "y": [1, None, "é"]}}]),
        )

        def messages(edit: int):
            out = []
            for j in range(rnd.randint(1, 6)):
                role = ("user", "assistant", "tool", "system")[j % 4 if rnd.random() < 0.3 else j % 2]
                out.append(MessageIn(str(j), j, role, rtext(rnd, rnd.randint(0, 200)) + f" v{edit}",
                                     thinking=rnd.choice([None, "", rtext(rnd, 40)]),
                                     created_at=rnd.choice([None, START + j * 1000]),
                                     metadata=rnd.choice([{}, {"tools_used": ["recall_search"]}])))  # fmt: skip
            return out

        a.sync_conversation(conv, messages(1))
        if rnd.random() < 0.3:
            a.sync_conversation(conv, messages(2))  # earlier revisions
        if rnd.random() < 0.15:
            a.mark_source_deleted(conv.source, conv.source_id)
    conn.close()
    return path


@pytest.fixture(scope="module")
def archives(tmp_path_factory):
    d = tmp_path_factory.mktemp("compat_files")
    return [build(d / f"a{seed}.db", seed) for seed in (1, 2)]


def test_export_matches_the_reference(archives):
    for db in archives:
        conn = open_database(db)
        archive = Archive(conn)
        convs = archive.list_conversations()
        for revisions in (False, True):
            new = [export.conversation_record(archive, c, include_revisions=revisions) for c in convs]
            ref = [py_export.conversation_record(archive, c, include_revisions=revisions) for c in convs]
            assert new == ref
            for fmt in export.FORMATS:
                assert export.render(new, fmt, exported_at=START + 5) == py_export.render(
                    ref, fmt, exported_at=START + 5
                ), fmt
                assert export.render(new[:1], fmt, exported_at=0) == py_export.render(
                    ref[:1], fmt, exported_at=0
                )
                for rec in new:
                    assert export.filename(rec, fmt) == py_export.filename(rec, fmt)
            assert export.render([], "json", exported_at=0) == py_export.render([], "json", exported_at=0)
            assert export.to_markdown(new) == py_export.to_markdown(ref)
        conn.close()
    for ms in (None, 0, 1, START + 123, -1500, 4_102_444_799_999):  # up to the end of 2099
        assert export.iso(ms) == py_export.iso(ms)
    # Known difference: Python divided by 1000 as a float, which loses precision past about 2100; the core is exact.
    # (On Windows, Python can't make such a date at all: its C library stops around the year 3000.)
    assert export.iso(253_402_300_799_999) == "9999-12-31T23:59:59.999Z"
    try:
        far = py_export.iso(253_402_300_799_999)
    except OSError:
        far = None
    assert far in (None, "9999-12-31T23:59:59.998Z")
    with pytest.raises(ValueError, match="unknown export format 'pdf'"):
        export.render([], "pdf", exported_at=0)
    with pytest.raises(KeyError):
        export.filename({"id": 1, "title": "x"}, "pdf")


def test_names_match_the_reference():
    rnd = random.Random(9)
    for _ in range(3000):
        title = rnd.choice([None, "", rtext(rnd, rnd.randint(0, 150))])
        assert copies.safe_name(title) == py_copies.safe_name(title)
        assert copies.safe_name(title, limit=10) == py_copies.safe_name(title, limit=10)
        when = rnd.choice([None, 0, START + rnd.randint(-(10**11), 10**11)])
        assert copies.file_name(7, title, when) == py_copies.file_name(7, title, when)


def tree(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def rows(conn) -> list[tuple]:
    return [
        tuple(r)
        for r in conn.execute("SELECT conversation_id, path, signature FROM readable_copies ORDER BY 1")
    ]


def refresh_tuple(r) -> tuple:
    return (r.written, r.removed, r.failed, r.total)


def test_readable_copies_match_the_reference(archives, tmp_path):
    for db in archives:
        sides = {}
        for name in ("ref", "new"):
            d = tmp_path / f"{db.stem}-{name}"
            d.mkdir()
            shutil.copy(db, d / "chatrecall.db")
            sides[name] = (open_database(d / "chatrecall.db"), d / "chats.noindex")
        (rc, rf), (nc, nf) = sides["ref"], sides["new"]
        assert copies.folder_for(nf.parent / "chatrecall.db") == py_copies.folder_for(
            nf.parent / "chatrecall.db"
        )

        def same(step: str, a, b, nf=nf, rf=rf, nc=nc, rc=rc):
            assert a == b, step
            assert tree(nf) == tree(rf), step
            assert rows(nc) == rows(rc), step

        same(
            "refresh while off",
            refresh_tuple(copies.refresh(nc, nf)),
            refresh_tuple(py_copies.refresh(rc, rf)),
        )
        same("turn on", refresh_tuple(copies.turn_on(nc, nf)), refresh_tuple(py_copies.turn_on(rc, rf)))
        same("again", refresh_tuple(copies.refresh(nc, nf)), refresh_tuple(py_copies.refresh(rc, rf)))
        for conn, archive_clock in (
            (nc, iter(range(START * 2, START * 3, 1000))),
            (rc, iter(range(START * 2, START * 3, 1000))),
        ):
            a = Archive(conn, clock=lambda clock=archive_clock: next(clock))
            first, second = a.list_conversations()[:2]
            a.sync_conversation(
                ConversationIn(first.source, first.source_id, title="Renamed: a/b"),
                [MessageIn("0", 0, "user", "new text")],
            )
            a.delete_conversation(second.id, forget=True)
        same(
            "after a rename and a delete",
            refresh_tuple(copies.refresh(nc, nf)),
            refresh_tuple(py_copies.refresh(rc, rf)),
        )
        (nf / "Jan").mkdir(exist_ok=True)
        (rf / "Jan").mkdir(exist_ok=True)
        (nf / "Jan" / "my own note.md").write_text("mine")
        (rf / "Jan" / "my own note.md").write_text("mine")
        same("counts", (copies.count_ours(nc, nf), copies.count_files(nf), copies.describe_state(nc, nf)),
             (py_copies.count_ours(rc, rf), py_copies.count_files(rf), py_copies.describe_state(rc, rf)))  # fmt: skip
        same("prune", copies.prune(nc, nf), py_copies.prune(rc, rf))
        same("turn off", copies.turn_off(nc, nf), py_copies.turn_off(rc, rf))
        same(
            "turn off and remove",
            copies.turn_off(nc, nf, remove=True),
            py_copies.turn_off(rc, rf, remove=True),
        )
        assert copies.is_on(nc) == py_copies.is_on(rc) is False
        assert copies.describe_state(None, nf) == py_copies.describe_state(None, rf)
        nc.close()
        rc.close()
