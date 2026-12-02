"""The archive: saving chats into SQLite without ever losing what was saved before.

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

import json
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from chatrecall.core.models import ConversationIn, MessageIn, StoredConversation, StoredMessage


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _dump(meta: dict) -> str:
    return json.dumps(meta, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class SyncResult:
    conversation_id: int
    created: bool  # the conversation was new to the archive
    added: int = 0  # new message slots
    revised: int = 0  # slots whose text changed (new revision saved)
    restored: int = 0  # slots that disappeared earlier and came back unchanged
    updated: int = 0  # metadata-only changes
    superseded: int = 0  # slots no longer present at the source
    unchanged: int = 0
    details_changed: bool = False  # the chat's own fields (title, model, ...) changed

    @property
    def changed(self) -> bool:
        return (
            self.created
            or self.details_changed
            or any((self.added, self.revised, self.restored, self.updated, self.superseded))
        )


class ForgottenChat(Exception):
    """The user deleted this chat from the archive, so it isn't saved again (`chatrecall restore` undoes it)."""


class Archive:
    def __init__(self, conn: sqlite3.Connection, *, clock: Callable[[], int] = _now_ms) -> None:
        self.conn = conn
        self.clock = clock

    # ------------------------------------------------------------------ transactions
    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    # ------------------------------------------------------------------ writes
    def sync_conversation(self, conv: ConversationIn, messages: Sequence[MessageIn]) -> SyncResult:
        """Make the archive reflect the source's current view of one chat."""
        keys = [m.key for m in messages]
        if len(keys) != len(set(keys)):
            dupes = sorted({k for k in keys if keys.count(k) > 1})
            raise ValueError(f"duplicate message keys in one sync: {dupes}")

        now = self.clock()
        with self._transaction():
            # Checked inside the transaction: the chat may have been deleted while it was being read.
            if self.is_forgotten(conv.source, conv.source_id):
                raise ForgottenChat
            conv_id, created, details_changed = self._upsert_conversation(conv, now)
            counts = dict(added=0, revised=0, restored=0, updated=0, superseded=0, unchanged=0)

            current = {
                row["key"]: row
                for row in self.conn.execute(
                    "SELECT * FROM messages WHERE conversation_id = ? AND superseded_at IS NULL", (conv_id,)
                )
            }
            for msg in messages:
                row = current.pop(msg.key, None)
                if row is None:
                    counts[self._add_or_restore(conv_id, msg, now)] += 1
                elif row["content_hash"] != msg.content_hash:
                    self._supersede(row["id"], now)
                    self._insert(conv_id, msg, now, revision=row["revision"] + 1)
                    counts["revised"] += 1
                elif self._metadata_differs(row, msg):
                    self.conn.execute(
                        "UPDATE messages SET position = ?, model = ?, created_at = ?, metadata = ? WHERE id = ?",
                        (msg.position, msg.model, msg.created_at, _dump(msg.metadata), row["id"]),
                    )
                    counts["updated"] += 1
                else:
                    counts["unchanged"] += 1

            # Whatever is left was current before but is gone from the source now.
            for row in current.values():
                self._supersede(row["id"], now)
                counts["superseded"] += 1

            result = SyncResult(
                conversation_id=conv_id, created=created, details_changed=details_changed, **counts
            )
            if result.changed and not created:
                # last_synced_at is when the archived chat last changed, not when it was last read: an app
                # rewrites a chat's file many times while a reply streams in, and readable copies are only
                # rewritten when this moves.
                self.conn.execute("UPDATE conversations SET last_synced_at = ? WHERE id = ?", (now, conv_id))
        return result

    def mark_source_deleted(self, source: str, source_id: str) -> bool:
        """Record that a chat's source file is gone. The archived chat is kept.

        Returns False if the chat isn't in the archive. Syncing it again clears the mark.
        """
        with self._transaction():
            cur = self.conn.execute(
                "UPDATE conversations SET source_deleted_at = ? "
                "WHERE source = ? AND source_id = ? AND source_deleted_at IS NULL",
                (self.clock(), source, source_id),
            )
            exists = cur.rowcount > 0 or self._conversation_id(source, source_id) is not None
        return exists

    def delete_conversation(self, conversation_id: int, *, forget: bool = False) -> bool:
        """Permanently delete one chat and all its messages. Returns False if there's no such chat.

        ``forget``: the user chose to delete it, so later syncs don't save it again.

        Call :meth:`erase_leftovers` afterwards so the deleted text is also gone from the database files.
        """
        with self._transaction():
            row = self.conn.execute(
                "SELECT source, source_id FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if row is None:
                return False
            self.conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
            self.conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            self.conn.execute(
                "DELETE FROM sync_state WHERE source = ? AND source_id = ?", (row["source"], row["source_id"])
            )
            if forget:
                self.conn.execute(
                    "INSERT OR REPLACE INTO forgotten_chats VALUES (?, ?, ?, ?)",
                    (row["source"], row["source_id"], conversation_id, self.clock()),
                )
        return True

    def is_forgotten(self, source: str, source_id: str) -> bool:
        sql = "SELECT 1 FROM forgotten_chats WHERE source = ? AND source_id = ?"
        return self.conn.execute(sql, (source, source_id)).fetchone() is not None

    def forgotten(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM forgotten_chats ORDER BY deleted_at DESC").fetchall()

    def restore(self, conversation_id: int) -> bool:
        """Let a deleted chat be saved again by the next sync, if its app still has it."""
        cur = self.conn.execute("DELETE FROM forgotten_chats WHERE conversation_id = ?", (conversation_id,))
        return cur.rowcount > 0

    def erase_leftovers(self) -> bool:
        """Make deleted text unrecoverable from the database files.

        ``secure_delete`` (set by :func:`open_database`) zeroes freed pages; rebuilding the full-text
        index drops the deleted words it still held; the checkpoint clears old pages from the WAL file.
        Returns False if another program reading the archive kept the checkpoint from finishing.
        """
        self.conn.execute("INSERT INTO messages_fts (messages_fts) VALUES ('optimize')")
        return self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0

    # ------------------------------------------------------------------ reads
    def get_conversation(self, source: str, source_id: str) -> StoredConversation | None:
        row = self.conn.execute(
            "SELECT * FROM conversations WHERE source = ? AND source_id = ?", (source, source_id)
        ).fetchone()
        return _conversation(row) if row else None

    def get_conversation_by_id(self, conversation_id: int) -> StoredConversation | None:
        row = self.conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        return _conversation(row) if row else None

    def list_conversations(self, *, source: str | None = None) -> list[StoredConversation]:
        sql = "SELECT * FROM conversations"
        params: tuple = ()
        if source is not None:
            sql += " WHERE source = ?"
            params = (source,)
        sql += " ORDER BY COALESCE(updated_at, created_at, first_seen_at) DESC, id DESC"
        return [_conversation(r) for r in self.conn.execute(sql, params)]

    def messages(self, conversation_id: int, *, include_superseded: bool = False) -> list[StoredMessage]:
        """Messages in display order. Superseded revisions follow the current ones when included."""
        sql = "SELECT * FROM messages WHERE conversation_id = ?"
        if not include_superseded:
            sql += " AND superseded_at IS NULL"
        sql += " ORDER BY superseded_at IS NOT NULL, position, key, revision"
        return [_message(r) for r in self.conn.execute(sql, (conversation_id,))]

    def history(self, conversation_id: int, key: str) -> list[StoredMessage]:
        """Every revision of one message slot, oldest first."""
        rows = self.conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? AND key = ? ORDER BY revision",
            (conversation_id, key),
        )
        return [_message(r) for r in rows]

    def stats(self) -> dict[str, int]:
        q = self.conn.execute
        return {
            "conversations": q("SELECT COUNT(*) FROM conversations").fetchone()[0],
            "messages": q("SELECT COUNT(*) FROM messages WHERE superseded_at IS NULL").fetchone()[0],
            "superseded_messages": q(
                "SELECT COUNT(*) FROM messages WHERE superseded_at IS NOT NULL"
            ).fetchone()[0],
            "source_deleted_conversations": q(
                "SELECT COUNT(*) FROM conversations WHERE source_deleted_at IS NOT NULL"
            ).fetchone()[0],
        }

    def summaries(
        self, *, source: str | None = None, deleted_only: bool = False
    ) -> list[ConversationSummary]:
        """Chats with their current message counts, most recently updated first."""
        sql = [
            "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id"
            " AND m.superseded_at IS NULL) AS message_count FROM conversations c WHERE 1 = 1"
        ]
        params: list = []
        if source is not None:
            sql.append("AND c.source = ?")
            params.append(source)
        if deleted_only:
            sql.append("AND c.source_deleted_at IS NOT NULL")
        sql.append("ORDER BY COALESCE(c.updated_at, c.created_at, c.first_seen_at) DESC, c.id DESC")
        out = []
        for row in self.conn.execute(" ".join(sql), params):
            data = dict(row)
            count = data.pop("message_count")
            out.append(ConversationSummary(conversation=_conversation_from_dict(data), message_count=count))
        return out

    def find_conversations(self, ref: str) -> list[StoredConversation]:
        """Resolve what a user typed: a ChatRecall ID (``3``) or a prefix of the app's chat ID.

        Returns every match, so callers can report "not found" or "ambiguous".
        """
        ref = ref.strip()
        if not ref:
            return []
        if ref.isdigit():
            conv = self.get_conversation_by_id(int(ref))
            if conv is not None:
                return [conv]
        pattern = ref.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = self.conn.execute(
            "SELECT * FROM conversations WHERE source_id LIKE ? ESCAPE '\\' ORDER BY id", (pattern,)
        )
        return [_conversation(r) for r in rows]

    def active_source_ids(self, source: str, *, include_deleted: bool = False) -> set[str]:
        """Chat IDs from ``source`` that aren't marked as deleted in the app (or all, if asked)."""
        sql = "SELECT source_id FROM conversations WHERE source = ?"
        if not include_deleted:
            sql += " AND source_deleted_at IS NULL"
        return {r[0] for r in self.conn.execute(sql, (source,))}

    # ------------------------------------------------------------------ sync bookkeeping
    def sync_fingerprint(self, source: str, source_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT fingerprint FROM sync_state WHERE source = ? AND source_id = ?", (source, source_id)
        ).fetchone()
        return row[0] if row else None

    def set_sync_fingerprint(self, source: str, source_id: str, fingerprint: str) -> None:
        self.conn.execute(
            "INSERT INTO sync_state (source, source_id, fingerprint, checked_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (source, source_id) DO UPDATE SET fingerprint = excluded.fingerprint,"
            " checked_at = excluded.checked_at",
            (source, source_id, fingerprint, self.clock()),
        )

    def clear_sync_fingerprint(self, source: str, source_id: str) -> None:
        self.conn.execute("DELETE FROM sync_state WHERE source = ? AND source_id = ?", (source, source_id))

    def record_sync_run(self, source: str, started_at: int, finished_at: int, summary: dict) -> None:
        self.conn.execute(
            "INSERT INTO sync_runs (source, started_at, finished_at, summary) VALUES (?, ?, ?, ?)",
            (source, started_at, finished_at, _dump(summary)),
        )

    def last_sync_runs(self) -> dict[str, SyncRun]:
        """The most recent sync of each source app."""
        rows = self.conn.execute(
            "SELECT r.* FROM sync_runs r WHERE r.id = (SELECT MAX(id) FROM sync_runs WHERE source = r.source)"
            " ORDER BY r.source"
        )
        return {
            r["source"]: SyncRun(
                source=r["source"],
                started_at=r["started_at"],
                finished_at=r["finished_at"],
                summary=json.loads(r["summary"]),
            )
            for r in rows
        }

    # ------------------------------------------------------------------ helpers
    def _conversation_id(self, source: str, source_id: str) -> int | None:
        row = self.conn.execute(
            "SELECT id FROM conversations WHERE source = ? AND source_id = ?", (source, source_id)
        ).fetchone()
        return row["id"] if row else None

    def _upsert_conversation(self, conv: ConversationIn, now: int) -> tuple[int, bool, bool]:
        """Returns (ID, created, existing chat's fields changed)."""
        existing = self._conversation_id(conv.source, conv.source_id)
        if existing is None:
            cur = self.conn.execute(
                "INSERT INTO conversations (id, source, source_id, title, model, system_prompt, created_at,"
                " updated_at, first_seen_at, last_synced_at, metadata) VALUES (1 + MAX("
                " (SELECT COALESCE(MAX(id), 0) FROM conversations),"
                " (SELECT CAST(value AS INTEGER) FROM settings WHERE key = 'last_chat_id')),"
                " ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    conv.source,
                    conv.source_id,
                    conv.title,
                    conv.model,
                    conv.system_prompt,
                    conv.created_at,
                    conv.updated_at,
                    now,
                    now,
                    _dump(conv.metadata),
                ),
            )
            return cur.lastrowid, True, False
        # Keep earlier values when the importer doesn't know a field this time (None). Only a chat whose
        # fields differ is written, so an unchanged chat keeps its last_synced_at.
        values = (
            conv.title,
            conv.model,
            conv.system_prompt,
            conv.created_at,
            conv.updated_at,
            _dump(conv.metadata),
        )
        cur = self.conn.execute(
            "UPDATE conversations SET title = COALESCE(?1, title), model = COALESCE(?2, model),"
            " system_prompt = COALESCE(?3, system_prompt), created_at = COALESCE(?4, created_at),"
            " updated_at = COALESCE(?5, updated_at), metadata = ?6, last_synced_at = ?7, source_deleted_at = NULL"
            " WHERE id = ?8 AND (title IS NOT COALESCE(?1, title) OR model IS NOT COALESCE(?2, model)"
            "  OR system_prompt IS NOT COALESCE(?3, system_prompt) OR created_at IS NOT COALESCE(?4, created_at)"
            "  OR updated_at IS NOT COALESCE(?5, updated_at) OR metadata IS NOT ?6 OR source_deleted_at IS NOT NULL)",
            (*values, now, existing),
        )
        return existing, False, cur.rowcount > 0

    def _add_or_restore(self, conv_id: int, msg: MessageIn, now: int) -> str:
        latest = self.conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? AND key = ? ORDER BY revision DESC LIMIT 1",
            (conv_id, msg.key),
        ).fetchone()
        if latest is None:
            self._insert(conv_id, msg, now, revision=1)
            return "added"
        if latest["content_hash"] == msg.content_hash:
            # The slot came back with the same text: un-supersede instead of duplicating it.
            self.conn.execute(
                "UPDATE messages SET superseded_at = NULL, position = ?, model = ?, created_at = ?,"
                " metadata = ? WHERE id = ?",
                (msg.position, msg.model, msg.created_at, _dump(msg.metadata), latest["id"]),
            )
            return "restored"
        self._insert(conv_id, msg, now, revision=latest["revision"] + 1)
        return "revised"

    def _insert(self, conv_id: int, msg: MessageIn, now: int, *, revision: int) -> None:
        self.conn.execute(
            "INSERT INTO messages (conversation_id, key, revision, position, role, content, thinking, model,"
            " created_at, first_seen_at, content_hash, metadata) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                conv_id,
                msg.key,
                revision,
                msg.position,
                msg.role,
                msg.content,
                msg.thinking,
                msg.model,
                msg.created_at,
                now,
                msg.content_hash,
                _dump(msg.metadata),
            ),
        )

    def _supersede(self, message_id: int, now: int) -> None:
        self.conn.execute("UPDATE messages SET superseded_at = ? WHERE id = ?", (now, message_id))

    @staticmethod
    def _metadata_differs(row: sqlite3.Row, msg: MessageIn) -> bool:
        return (
            row["position"] != msg.position
            or row["model"] != msg.model
            or row["created_at"] != msg.created_at
            or row["metadata"] != _dump(msg.metadata)
        )


@dataclass(frozen=True)
class ConversationSummary:
    conversation: StoredConversation
    message_count: int  # current messages (earlier versions not counted)


@dataclass(frozen=True)
class SyncRun:
    source: str
    started_at: int
    finished_at: int
    summary: dict


def _conversation(row: sqlite3.Row) -> StoredConversation:
    return _conversation_from_dict(dict(row))


def _conversation_from_dict(data: dict) -> StoredConversation:
    data["metadata"] = json.loads(data["metadata"])
    return StoredConversation(**data)


def _message(row: sqlite3.Row) -> StoredMessage:
    data = dict(row)
    data["metadata"] = json.loads(data["metadata"])
    data.pop("content_hash")
    return StoredMessage(**data)
