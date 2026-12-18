# SPDX-License-Identifier: AGPL-3.0-only
"""Storage core: the SQLite archive, syncing, and keyword search."""

from chatrecall.core.archive import Archive, ConversationSummary, SyncResult, SyncRun
from chatrecall.core.database import SCHEMA_VERSION, open_database
from chatrecall.core.models import ConversationIn, MessageIn, StoredConversation, StoredMessage, is_incognito
from chatrecall.core.paths import default_database_path, default_home
from chatrecall.core.search import SearchHit, search

__all__ = [
    "SCHEMA_VERSION",
    "Archive",
    "ConversationSummary",
    "ConversationIn",
    "MessageIn",
    "SearchHit",
    "StoredConversation",
    "StoredMessage",
    "SyncResult",
    "SyncRun",
    "default_database_path",
    "default_home",
    "is_incognito",
    "open_database",
    "search",
]
