# SPDX-License-Identifier: AGPL-3.0-only
"""Phase 1 exit check: 10,000 messages store, reopen and search correctly with no LLM app running."""

import time

from chatrecall.core import Archive, ConversationIn, MessageIn, open_database, search

CHATS, PER_CHAT = 200, 50  # 10,000 messages
WORDS = ["garden", "bread", "python", "bike", "trip", "budget", "recipe", "camera", "guitar", "novel"]


def build(chat: int) -> tuple[ConversationIn, list[MessageIn]]:
    c = ConversationIn(
        source="jan" if chat % 2 else "lmstudio", source_id=f"chat-{chat}", title=f"Chat {chat}"
    )
    ms = [
        MessageIn(
            key=str(i),
            position=i,
            role="user" if i % 2 == 0 else "assistant",
            content=f"message {i} of chat {chat} about {WORDS[(chat + i) % len(WORDS)]} "
            + ("zebracorn" if (chat, i) == (137, 21) else "")
            + " lorem ipsum dolor sit amet " * 8,
        )
        for i in range(PER_CHAT)
    ]
    return c, ms


def test_ten_thousand_messages(db_path):
    t0 = time.perf_counter()
    conn = open_database(db_path)
    archive = Archive(conn)
    for chat in range(CHATS):
        r = archive.sync_conversation(*build(chat))
        assert r.added == PER_CHAT
    conn.close()
    t_write = time.perf_counter() - t0

    conn = open_database(db_path)  # reopen from disk
    archive = Archive(conn)
    assert archive.stats() == {
        "conversations": CHATS,
        "messages": CHATS * PER_CHAT,
        "superseded_messages": 0,
        "source_deleted_conversations": 0,
    }

    t1 = time.perf_counter()
    hits = search(conn, "zebracorn")
    t_search = time.perf_counter() - t1
    assert [(h.source_id, h.key) for h in hits] == [("chat-137", "21")]
    assert len(search(conn, "guitar", limit=50)) == 50

    t2 = time.perf_counter()
    for chat in range(CHATS):  # re-syncing everything unchanged must be a no-op
        assert archive.sync_conversation(*build(chat)).changed is False
    t_resync = time.perf_counter() - t2
    assert archive.stats()["messages"] == CHATS * PER_CHAT
    conn.close()

    size_mb = db_path.stat().st_size / 1e6
    print(
        f"\nwrite {t_write:.2f}s | search {t_search * 1000:.1f}ms | resync {t_resync:.2f}s | db {size_mb:.1f} MB"
    )
    # Generous bounds so slow CI machines pass; these catch accidental O(n^2) behaviour.
    assert t_write < 60 and t_resync < 60 and t_search < 2
