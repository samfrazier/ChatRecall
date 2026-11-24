"""Data shapes passed between importers, the archive and search.

Importers turn an app's chat files into ``ConversationIn`` + ``MessageIn`` objects.
All timestamps are Unix milliseconds (ints).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

ROLES = ("user", "assistant", "system", "tool")

# Local incognito mode: a chat whose title starts with 🕶 or contains [incognito] is still saved, but
# left out of every recall tool. The user switches it on and off by renaming the chat in their app.
INCOGNITO_PREFIX = "\U0001f576"  # 🕶 (with or without the emoji variation selector after it)
INCOGNITO_TAG = "[incognito]"
# SQL condition, true for incognito chats; `{t}` is the title column, e.g. "c.title".
INCOGNITO_SQL = (
    "(ltrim(COALESCE({t}, '')) LIKE '"
    + INCOGNITO_PREFIX
    + "%' OR lower(COALESCE({t}, '')) LIKE '%[incognito]%')"
)


def is_incognito(title: str | None) -> bool:
    if not title:
        return False
    return title.lstrip().startswith(INCOGNITO_PREFIX) or INCOGNITO_TAG in title.lower()


@dataclass(frozen=True)
class ConversationIn:
    """One chat as an importer sees it in the source app."""

    source: str  # app name, e.g. "jan" or "lmstudio"
    source_id: str  # the app's own ID for the chat (Jan thread id, LM Studio file id)
    title: str | None = None
    model: str | None = None
    system_prompt: str | None = None
    created_at: int | None = None
    updated_at: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MessageIn:
    """One message as an importer sees it.

    ``key`` identifies the message *slot* within its chat across syncs:
    Jan uses its stable message ``id``; LM Studio (no stable IDs) uses the position.
    If the text in a slot changes, the archive saves a new revision.
    """

    key: str
    position: int  # display order in the source app
    role: str
    content: str
    thinking: str | None = None  # reasoning text, stored apart from the answer
    model: str | None = None
    created_at: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ValueError(f"unknown role {self.role!r}; expected one of {ROLES}")

    @property
    def content_hash(self) -> str:
        """Fingerprint of what the message *says*. Metadata changes don't create revisions."""
        h = hashlib.sha256()
        for part in (self.role, self.content, self.thinking or ""):
            h.update(part.encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()


@dataclass(frozen=True)
class StoredConversation:
    id: int
    source: str
    source_id: str
    title: str | None
    model: str | None
    system_prompt: str | None
    created_at: int | None
    updated_at: int | None
    first_seen_at: int
    last_synced_at: int
    source_deleted_at: int | None
    metadata: dict[str, Any]


@dataclass(frozen=True)
class StoredMessage:
    id: int
    conversation_id: int
    key: str
    revision: int
    position: int
    role: str
    content: str
    thinking: str | None
    model: str | None
    created_at: int | None
    first_seen_at: int
    superseded_at: int | None
    metadata: dict[str, Any]

    @property
    def is_current(self) -> bool:
        return self.superseded_at is None
