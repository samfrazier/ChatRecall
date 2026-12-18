# SPDX-License-Identifier: AGPL-3.0-only
import sqlite3

import pytest

from chatrecall.core import MessageIn

from conftest import conv, msgs


def current_texts(archive, conv_id):
    return [m.content for m in archive.messages(conv_id)]


def test_first_sync_adds_everything(archive):
    r = archive.sync_conversation(conv(title="Trip"), msgs("hi", "hello", "plan a trip", "sure"))
    assert (r.created, r.added, r.changed) == (True, 4, True)
    assert current_texts(archive, r.conversation_id) == ["hi", "hello", "plan a trip", "sure"]
    stored = archive.get_conversation("lmstudio", "chat-1")
    assert stored.title == "Trip" and stored.first_seen_at == stored.last_synced_at


def test_resync_is_a_noop(archive):
    archive.sync_conversation(conv(), msgs("a", "b"))
    r = archive.sync_conversation(conv(), msgs("a", "b"))
    assert (r.created, r.unchanged, r.changed) == (False, 2, False)
    assert archive.stats() == {
        "conversations": 1,
        "messages": 2,
        "superseded_messages": 0,
        "source_deleted_conversations": 0,
    }


def test_rereading_an_unchanged_chat_keeps_its_last_synced_at(archive):
    archive.sync_conversation(conv(title="Trip"), msgs("a", "b"))
    before = archive.get_conversation("lmstudio", "chat-1").last_synced_at
    archive.sync_conversation(conv(title="Trip"), msgs("a", "b"))
    archive.sync_conversation(conv(title=None), msgs("a", "b"))  # a field the app didn't report this time
    assert archive.get_conversation("lmstudio", "chat-1").last_synced_at == before
    r = archive.sync_conversation(conv(title="Trip"), msgs("a", "b", "c"))
    assert archive.get_conversation("lmstudio", "chat-1").last_synced_at > before
    assert r.changed


def test_a_renamed_chat_counts_as_changed(archive):
    archive.sync_conversation(conv(title="Trip"), msgs("a", "b"))
    before = archive.get_conversation("lmstudio", "chat-1").last_synced_at
    r = archive.sync_conversation(conv(title="Spring trip"), msgs("a", "b"))
    assert (r.changed, r.details_changed, r.unchanged) == (True, True, 2)
    stored = archive.get_conversation("lmstudio", "chat-1")
    assert stored.title == "Spring trip" and stored.last_synced_at > before


def test_a_chat_back_in_its_app_counts_as_changed(archive):
    archive.sync_conversation(conv(), msgs("a", "b"))
    archive.mark_source_deleted("lmstudio", "chat-1")
    r = archive.sync_conversation(conv(), msgs("a", "b"))
    assert r.changed and archive.get_conversation("lmstudio", "chat-1").source_deleted_at is None


def test_metadata_only_change_updates_in_place(archive):
    archive.sync_conversation(conv(), msgs("a", "b"))
    r = archive.sync_conversation(conv(), msgs("a", "b", metadata={"tokens": 12}))
    assert (r.updated, r.revised) == (2, 0)
    m = archive.messages(r.conversation_id)
    assert m[0].metadata == {"tokens": 12} and m[0].revision == 1


def test_changed_text_saves_a_revision_and_keeps_the_old_one(archive):
    """LM Studio overwrites an edited message and the reply after it (Phase 0 finding)."""
    first = archive.sync_conversation(conv(), msgs("tyre pressure?", "70-90 psi", "I weigh 75 kg", "75 psi"))
    r = archive.sync_conversation(
        conv(), msgs("tyre pressure?", "70-90 psi", "75 kg, 28mm tyres", "75/70 psi")
    )
    assert (r.revised, r.unchanged) == (2, 2)
    assert current_texts(archive, first.conversation_id) == [
        "tyre pressure?",
        "70-90 psi",
        "75 kg, 28mm tyres",
        "75/70 psi",
    ]
    history = archive.history(first.conversation_id, "2")
    assert [(h.revision, h.content, h.is_current) for h in history] == [
        (1, "I weigh 75 kg", False),
        (2, "75 kg, 28mm tyres", True),
    ]
    assert archive.stats()["superseded_messages"] == 2


def test_role_or_thinking_change_is_a_revision(archive):
    archive.sync_conversation(conv(), [MessageIn("0", 0, "assistant", "answer", thinking="hmm")])
    r = archive.sync_conversation(conv(), [MessageIn("0", 0, "assistant", "answer", thinking="hmm, wait")])
    assert r.revised == 1


def test_messages_missing_from_source_are_superseded_not_deleted(archive):
    archive.sync_conversation(conv(), msgs("a", "b", "c", "d"))
    r = archive.sync_conversation(conv(), msgs("a", "b"))
    assert (r.superseded, r.unchanged) == (2, 2)
    assert current_texts(archive, r.conversation_id) == ["a", "b"]
    assert [m.content for m in archive.messages(r.conversation_id, include_superseded=True)] == [
        "a",
        "b",
        "c",
        "d",
    ]


def test_slot_that_comes_back_unchanged_is_restored(archive):
    archive.sync_conversation(conv(), msgs("a", "b", "c"))
    archive.sync_conversation(conv(), msgs("a", "b"))
    r = archive.sync_conversation(conv(), msgs("a", "b", "c"))
    assert (r.restored, r.added, r.revised) == (1, 0, 0)
    assert archive.stats() == {
        "conversations": 1,
        "messages": 3,
        "superseded_messages": 0,
        "source_deleted_conversations": 0,
    }


def test_slot_that_comes_back_different_gets_a_new_revision(archive):
    archive.sync_conversation(conv(), msgs("a", "b", "c"))
    archive.sync_conversation(conv(), msgs("a", "b"))
    r = archive.sync_conversation(conv(), msgs("a", "b", "c2"))
    assert r.revised == 1
    assert [h.content for h in archive.history(r.conversation_id, "2")] == ["c", "c2"]


def test_jan_edit_is_just_a_new_message(archive):
    """Jan appends an edited message with a new id; the original stays visible (Phase 0 finding)."""
    keys = ["m1", "m2", "m3", "m4"]
    archive.sync_conversation(conv(source="jan"), msgs("q", "a", "q2", "a2", keys=keys))
    r = archive.sync_conversation(
        conv(source="jan"), msgs("q", "a", "q2", "a2", "q2 edited", "a3", keys=[*keys, "m5", "m6"])
    )
    assert (r.added, r.superseded, r.unchanged) == (2, 0, 4)
    assert current_texts(archive, r.conversation_id) == ["q", "a", "q2", "a2", "q2 edited", "a3"]


def test_display_order_follows_position(archive):
    m = [MessageIn("b", 1, "assistant", "second"), MessageIn("a", 0, "user", "first")]
    r = archive.sync_conversation(conv(source="jan"), m)
    assert current_texts(archive, r.conversation_id) == ["first", "second"]


def test_unknown_fields_keep_earlier_values(archive):
    archive.sync_conversation(conv(title="Named", model="gemma"), msgs("a"))
    archive.sync_conversation(conv(title=None, model=None), msgs("a"))
    stored = archive.get_conversation("lmstudio", "chat-1")
    assert (stored.title, stored.model) == ("Named", "gemma")


def test_same_source_id_in_different_apps_are_different_chats(archive):
    archive.sync_conversation(conv(source="jan", source_id="1"), msgs("from jan"))
    archive.sync_conversation(conv(source="lmstudio", source_id="1"), msgs("from lm studio"))
    assert archive.stats()["conversations"] == 2
    assert [c.source for c in archive.list_conversations(source="jan")] == ["jan"]


def test_source_deleted_keeps_chat_and_resync_clears_mark(archive):
    archive.sync_conversation(conv(), msgs("keep me"))
    assert archive.mark_source_deleted("lmstudio", "chat-1") is True
    stored = archive.get_conversation("lmstudio", "chat-1")
    assert stored.source_deleted_at is not None
    assert current_texts(archive, stored.id) == ["keep me"]
    archive.sync_conversation(conv(), msgs("keep me"))
    assert archive.get_conversation("lmstudio", "chat-1").source_deleted_at is None
    assert archive.mark_source_deleted("lmstudio", "never-seen") is False


def test_duplicate_keys_are_rejected(archive):
    with pytest.raises(ValueError, match="duplicate"):
        archive.sync_conversation(conv(), msgs("a", "b", keys=["x", "x"]))
    assert archive.stats()["conversations"] == 0


def test_unknown_role_is_rejected():
    with pytest.raises(ValueError, match="role"):
        MessageIn("0", 0, "narrator", "text")


def test_failed_sync_leaves_archive_unchanged(archive):
    archive.sync_conversation(conv(), msgs("a"))
    # A failure in the middle of a sync (here the third message, after the second was written): nothing of
    # it may stay. Injected with a temporary trigger, since the archive's insides are in Rust now.
    archive.conn.execute(
        "CREATE TEMP TRIGGER fail_once BEFORE INSERT ON messages WHEN new.content = 'c'"
        " BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="disk full"):
        archive.sync_conversation(conv(), msgs("a", "b", "c"))
    archive.conn.execute("DROP TRIGGER temp.fail_once")
    assert archive.stats() == {
        "conversations": 1,
        "messages": 1,
        "superseded_messages": 0,
        "source_deleted_conversations": 0,
    }
    assert not archive.conn.in_transaction


def test_data_survives_reopen(db_path):
    from chatrecall.core import Archive, open_database

    c1 = open_database(db_path)
    Archive(c1).sync_conversation(conv(), msgs("persist", "me"))
    c1.close()
    c2 = open_database(db_path)
    a2 = Archive(c2)
    assert current_texts(a2, a2.get_conversation("lmstudio", "chat-1").id) == ["persist", "me"]
    c2.close()
