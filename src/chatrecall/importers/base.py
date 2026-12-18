# SPDX-License-Identifier: AGPL-3.0-only
"""The sync loop every importer shares, so the safety rules are the same for every chat app.

An importer describes *how to find and read* its app's chats (a :class:`ChatSource`); this module
decides *what to do with them*:

* Unchanged chats (same file fingerprint) aren't opened at all.
* A chat that can't be read right now (half-written, unknown format) is skipped with a reason and
  retried next time. A partial picture is never saved.
* Files modified in the last 2 seconds get an empty fingerprint, so they're re-read next time.
* Chats gone from the app stay archived, marked as deleted in the app, unless deletion mirroring is on.
  If the app's whole chat folder is missing or empty, nothing is marked (unplugged drive, reinstall).
* Every run that changed something is recorded in ``sync_runs``.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from chatrecall.core.archive import Archive, ForgottenChat, SyncResult
from chatrecall.core.models import ConversationIn, MessageIn

# Files modified this recently might still be changing within the filesystem's timestamp resolution,
# so their fingerprint isn't trusted: the chat is re-read on the next sync.
RECENT_NS = 2_000_000_000


class ChatUnreadable(Exception):
    """The chat can't be read right now. The message is a short reason with no chat content."""


@dataclass(frozen=True)
class ChatData:
    conversation: ConversationIn
    messages: list[MessageIn]
    fingerprint: str  # taken before reading; the read fails if the files changed meanwhile
    skipped: int = 0  # entries not imported (unfinished, unknown role)


class ChatSource(Protocol):
    """One chat app's files, as seen by the sync loop."""

    name: str  # the archive's `source` value, e.g. "jan"
    location: Path  # the folder the chats were found in (for reports)

    def list_chats(self) -> Sequence[tuple[str, Path]]:
        """(chat ID, path) for every chat. Empty if the chat folder is missing or empty."""

    def fingerprint(self, path: Path) -> str:
        """Sizes and modified times of the chat's files: unchanged fingerprint, unchanged chat."""

    def files(self, path: Path) -> Sequence[Path]:
        """The chat's files, to check whether they were modified very recently."""

    def read(self, chat_id: str, path: Path) -> ChatData:
        """Parse one chat. Raises :class:`ChatUnreadable` instead of returning a partial chat."""


def files_fingerprint(files: Sequence[Path]) -> str:
    parts = []
    for f in files:
        try:
            st = f.stat()
        except FileNotFoundError:
            parts.append(f"{f.name}:-")
        else:
            parts.append(f"{f.name}:{st.st_size}:{st.st_mtime_ns}")
    return "|".join(parts)


def recently_modified(files: Sequence[Path], now_ns: int) -> bool:
    for f in files:
        try:
            if now_ns - f.stat().st_mtime_ns < RECENT_NS:
                return True
        except FileNotFoundError:
            pass
    return False


@dataclass(frozen=True)
class ChatOutcome:
    source_id: str
    status: str  # "new", "changed", "unchanged", "skipped", "deleted" or "forgotten" (the user deleted it)
    result: SyncResult | None = None
    reason: str | None = None  # why it was skipped (never contains chat text)


@dataclass
class SyncReport:
    source: str
    location: Path
    chats: list[ChatOutcome] = field(default_factory=list)
    # True when the chat folder was missing or empty, so no chats were marked deleted (safety guard).
    deletion_guard: bool = False

    @property
    def threads(self) -> list[ChatOutcome]:  # Jan's word for chats; kept for existing callers
        return self.chats

    @property
    def data_dir(self) -> Path:
        return self.location

    def count(self, status: str) -> int:
        return sum(1 for t in self.chats if t.status == status)

    def total(self, attr: str) -> int:
        return sum(getattr(t.result, attr) for t in self.chats if t.result is not None)

    def summary(self) -> dict:
        return {
            "checked": sum(1 for t in self.chats if t.status != "deleted"),
            **{s: self.count(s) for s in ("new", "changed", "unchanged", "skipped", "deleted", "forgotten")},
            **{f"messages_{a}": self.total(a) for a in ("added", "revised", "restored", "superseded")},
        }


def sync_source(
    archive: Archive,
    source: ChatSource,
    *,
    full: bool = False,
    mirror_deletions: bool = False,
    record: str = "always",
) -> SyncReport:
    """Bring the archive up to date with one app's chats. Never writes to the app's files.

    ``full`` re-reads every chat instead of skipping the ones whose files look unchanged.
    ``mirror_deletions`` permanently deletes archived chats that were deleted in the app (default:
    keep them, marked as deleted). ``record`` is ``"always"`` or ``"changes"``: whether to log this
    run in ``sync_runs`` even when nothing changed (the MCP server polls every few seconds).
    """
    started = archive.clock()
    report = SyncReport(source=source.name, location=source.location)
    chats = list(source.list_chats())

    for source_id, path in chats:
        if archive.is_forgotten(source.name, source_id):
            report.chats.append(ChatOutcome(source_id, "forgotten"))
            continue
        fp = source.fingerprint(path)
        known = archive.get_conversation(source.name, source_id)
        if (
            not full
            and known is not None
            and known.source_deleted_at is None
            and archive.sync_fingerprint(source.name, source_id) == fp
        ):
            report.chats.append(ChatOutcome(source_id, "unchanged"))
            continue
        try:
            chat = source.read(source_id, path)
        except ChatUnreadable as e:
            report.chats.append(ChatOutcome(source_id, "skipped", reason=str(e)))
            continue
        try:
            result = archive.sync_conversation(chat.conversation, chat.messages)
        except ForgottenChat:  # deleted while it was being read
            report.chats.append(ChatOutcome(source_id, "forgotten"))
            continue
        status = "new" if result.created else "changed" if result.changed else "unchanged"
        report.chats.append(ChatOutcome(source_id, status, result))
        stored = "" if recently_modified(source.files(path), time.time_ns()) else chat.fingerprint
        archive.set_sync_fingerprint(source.name, source_id, stored)

    present = {source_id for source_id, _ in chats}
    # When mirroring, chats already marked as deleted by earlier syncs go too.
    gone = archive.active_source_ids(source.name, include_deleted=mirror_deletions) - present
    if not chats:
        report.deletion_guard = bool(gone)
    else:
        for source_id in sorted(gone):
            if mirror_deletions:
                conv = archive.get_conversation(source.name, source_id)
                if conv is not None:
                    archive.delete_conversation(conv.id)
            else:
                archive.mark_source_deleted(source.name, source_id)
                archive.clear_sync_fingerprint(source.name, source_id)
            report.chats.append(ChatOutcome(source_id, "deleted"))
        if mirror_deletions and gone:
            archive.erase_leftovers()

    summary = report.summary()
    if record == "always" or any(summary[k] for k in ("new", "changed", "deleted")):
        archive.record_sync_run(source.name, started, archive.clock(), summary)
    return report
