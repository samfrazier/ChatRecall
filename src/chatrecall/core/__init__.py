"""Storage core: the SQLite archive, syncing, and keyword search."""

from chatrecall.core.archive import Archive, SyncResult
from chatrecall.core.database import SCHEMA_VERSION, open_database
from chatrecall.core.models import ConversationIn, MessageIn, StoredConversation, StoredMessage
from chatrecall.core.paths import default_database_path, default_home
from chatrecall.core.search import SearchHit, search

__all__ = [
    "SCHEMA_VERSION",
    "Archive",
    "ConversationIn",
    "MessageIn",
    "SearchHit",
    "StoredConversation",
    "StoredMessage",
    "SyncResult",
    "default_database_path",
    "default_home",
    "open_database",
    "search",
]
