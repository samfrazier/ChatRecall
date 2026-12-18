# SPDX-License-Identifier: AGPL-3.0-only
"""The archive: saving chats into SQLite without ever losing what was saved before.

The work is done by the Rust core (``crates/core/src/archive.rs``); this class keeps the archive's
connection and clock and passes them along.

``Archive.sync_conversation`` is the one write path importers use. Given the *current* state of a
chat in its source app, it:

* adds messages it hasn't seen,
* leaves unchanged messages alone (re-syncing is a no-op),
* updates metadata (position, model, raw fields) in place when only those changed,
* saves a **new revision** when a message's text changed, marking the old one superseded,
* marks messages that disappeared from the source as superseded (never deletes them).

Every sync runs in one transaction, so a failure leaves the archive exactly as it was.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence

from chatrecall import _core
from chatrecall.core.database import Connection, Row
from chatrecall.core.models import ConversationIn, MessageIn, StoredConversation, StoredMessage

SyncResult = _core.SyncResult
ConversationSummary = _core.ConversationSummary
SyncRun = _core.SyncRun
# The user deleted this chat from the archive, so it isn't saved again (`chatrecall restore` undoes it).
ForgottenChat = _core.ForgottenChat


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class Archive:
    def __init__(self, conn: Connection, *, clock: Callable[[], int] = _now_ms) -> None:
        self.conn = conn
        self.clock = clock

    # ------------------------------------------------------------------ writes
    def sync_conversation(self, conv: ConversationIn, messages: Sequence[MessageIn]) -> SyncResult:
        """Make the archive reflect the source's current view of one chat."""
        return _core.archive_sync_conversation(self.conn, conv, messages, self.clock)

    def mark_source_deleted(self, source: str, source_id: str) -> bool:
        """Record that a chat's source file is gone. The archived chat is kept.

        Returns False if the chat isn't in the archive. Syncing it again clears the mark.
        """
        return _core.archive_mark_source_deleted(self.conn, source, source_id, self.clock)

    def delete_conversation(self, conversation_id: int, *, forget: bool = False) -> bool:
        """Permanently delete one chat and all its messages. Returns False if there's no such chat.

        ``forget``: the user chose to delete it, so later syncs don't save it again.

        Call :meth:`erase_leftovers` afterwards so the deleted text is also gone from the database files.
        """
        return _core.archive_delete_conversation(self.conn, conversation_id, forget, self.clock)

    def is_forgotten(self, source: str, source_id: str) -> bool:
        return _core.archive_is_forgotten(self.conn, source, source_id)

    def forgotten(self) -> list[Row]:
        return _core.archive_forgotten(self.conn)

    def device_id(self) -> str:
        """This archive's device ID, made once; moving the data folder keeps it."""
        return _core.archive_device_id(self.conn)

    def latest_change(self) -> int:
        """The newest change's number in the change log (0 if nothing has changed since it began)."""
        return _core.archive_latest_change(self.conn)

    def changes(self, since: int = 0, *, limit: int | None = None) -> list[Row]:
        """The change log after number ``since``, oldest first: IDs and times only, never text."""
        return _core.archive_changes(self.conn, since, limit)

    def restore(self, conversation_id: int) -> bool:
        """Let a deleted chat be saved again by the next sync, if its app still has it."""
        return _core.archive_restore(self.conn, conversation_id)

    def erase_leftovers(self) -> bool:
        """Make deleted text unrecoverable from the database files.

        Returns False if another program reading the archive kept the checkpoint from finishing.
        """
        return _core.archive_erase_leftovers(self.conn)

    # ------------------------------------------------------------------ reads
    def get_conversation(self, source: str, source_id: str) -> StoredConversation | None:
        return _core.archive_get_conversation(self.conn, source, source_id)

    def get_conversation_by_id(self, conversation_id: int) -> StoredConversation | None:
        return _core.archive_get_conversation_by_id(self.conn, conversation_id)

    def list_conversations(self, *, source: str | None = None) -> list[StoredConversation]:
        return _core.archive_list_conversations(self.conn, source)

    def messages(self, conversation_id: int, *, include_superseded: bool = False) -> list[StoredMessage]:
        """Messages in display order. Superseded revisions follow the current ones when included."""
        return _core.archive_messages(self.conn, conversation_id, include_superseded)

    def history(self, conversation_id: int, key: str) -> list[StoredMessage]:
        """Every revision of one message slot, oldest first."""
        return _core.archive_history(self.conn, conversation_id, key)

    def stats(self) -> dict[str, int]:
        return _core.archive_stats(self.conn)

    def summaries(
        self, *, source: str | None = None, deleted_only: bool = False
    ) -> list[ConversationSummary]:
        """Chats with their current message counts, most recently updated first."""
        return _core.archive_summaries(self.conn, source, deleted_only)

    def find_conversations(self, ref: str) -> list[StoredConversation]:
        """Resolve what a user typed: a ChatRecall ID (``3``) or a prefix of the app's chat ID.

        Returns every match, so callers can report "not found" or "ambiguous".
        """
        return _core.archive_find_conversations(self.conn, ref)

    def active_source_ids(self, source: str, *, include_deleted: bool = False) -> set[str]:
        """Chat IDs from ``source`` that aren't marked as deleted in the app (or all, if asked)."""
        return _core.archive_active_source_ids(self.conn, source, include_deleted)

    # ------------------------------------------------------------------ sync bookkeeping
    def sync_fingerprint(self, source: str, source_id: str) -> str | None:
        return _core.archive_sync_fingerprint(self.conn, source, source_id)

    def set_sync_fingerprint(self, source: str, source_id: str, fingerprint: str) -> None:
        _core.archive_set_sync_fingerprint(self.conn, source, source_id, fingerprint, self.clock)

    def clear_sync_fingerprint(self, source: str, source_id: str) -> None:
        _core.archive_clear_sync_fingerprint(self.conn, source, source_id)

    def record_sync_run(self, source: str, started_at: int, finished_at: int, summary: dict) -> None:
        _core.archive_record_sync_run(self.conn, source, started_at, finished_at, summary)

    def last_sync_runs(self) -> dict[str, SyncRun]:
        """The most recent sync of each source app."""
        return _core.archive_last_sync_runs(self.conn)
