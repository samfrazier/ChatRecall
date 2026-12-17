"""Type information for ``chatrecall._core``, the Rust core (``crates/``), for editors and type checkers.

Keep in step with ``crates/py/src``: ``tests/test_core_stub.py`` fails when a name, attribute or argument
here doesn't match what the module offers.
"""

from collections.abc import Callable, Iterator, Sequence
from typing import Any

# ---------------------------------------------------------------------------------------------- database (R1)
SCHEMA_VERSION: int
MIGRATIONS: list[str]

class DatabaseError(RuntimeError): ...

class Row:
    def keys(self) -> list[str]: ...
    def __getitem__(self, key: int | str | slice) -> Any: ...
    def __len__(self) -> int: ...
    def __iter__(self) -> Iterator[Any]: ...

class Cursor:
    rowcount: int
    lastrowid: int | None
    description: tuple[tuple[str, None, None, None, None, None, None], ...] | None
    def fetchone(self) -> Row | None: ...
    def fetchmany(self, size: int = 1) -> list[Row]: ...
    def fetchall(self) -> list[Row]: ...
    def close(self) -> None: ...
    def __iter__(self) -> Iterator[Row]: ...
    def __next__(self) -> Row: ...

class Connection:
    path: str
    in_transaction: bool
    total_changes: int
    def execute(self, sql: str, parameters: Sequence[Any] | dict[str, Any] | None = None, /) -> Cursor: ...
    def executescript(self, sql: str) -> None: ...
    def close(self) -> None: ...
    def __enter__(self) -> Connection: ...
    def __exit__(self, exc_type: Any, _v: Any, _tb: Any) -> bool: ...

def open_database(path: str, migrations: list[str] | None = None) -> Connection: ...
def connect(path: str) -> Connection: ...
def migrate(conn: Connection, migrations: list[str] | None = None) -> int: ...
def sqlite_version() -> str: ...

# ---------------------------------------------------------------------------------------------- data types (R2)
ROLES: tuple[str, ...]
INCOGNITO_PREFIX: str
INCOGNITO_TAG: str
INCOGNITO_SQL: str

class ConversationIn:
    source: str
    source_id: str
    title: str | None
    model: str | None
    system_prompt: str | None
    created_at: int | None
    updated_at: int | None
    metadata: dict[str, Any]
    def __init__(
        self,
        source: str,
        source_id: str,
        title: str | None = None,
        model: str | None = None,
        system_prompt: str | None = None,
        created_at: int | None = None,
        updated_at: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

class MessageIn:
    key: str
    position: int
    role: str
    content: str
    thinking: str | None
    model: str | None
    created_at: int | None
    metadata: dict[str, Any]
    content_hash: str
    def __init__(
        self,
        key: str,
        position: int,
        role: str,
        content: str,
        thinking: str | None = None,
        model: str | None = None,
        created_at: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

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
    def __init__(
        self,
        id: int,
        source: str,
        source_id: str,
        title: str | None,
        model: str | None,
        system_prompt: str | None,
        created_at: int | None,
        updated_at: int | None,
        first_seen_at: int,
        last_synced_at: int,
        source_deleted_at: int | None,
        metadata: dict[str, Any],
    ) -> None: ...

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
    is_current: bool
    def __init__(
        self,
        id: int,
        conversation_id: int,
        key: str,
        revision: int,
        position: int,
        role: str,
        content: str,
        thinking: str | None,
        model: str | None,
        created_at: int | None,
        first_seen_at: int,
        superseded_at: int | None,
        metadata: dict[str, Any],
    ) -> None: ...

class SyncResult:
    conversation_id: int
    created: bool
    added: int
    revised: int
    restored: int
    updated: int
    superseded: int
    unchanged: int
    details_changed: bool
    changed: bool
    def __init__(
        self,
        conversation_id: int,
        created: bool,
        added: int = 0,
        revised: int = 0,
        restored: int = 0,
        updated: int = 0,
        superseded: int = 0,
        unchanged: int = 0,
        details_changed: bool = False,
    ) -> None: ...

class ConversationSummary:
    conversation: StoredConversation
    message_count: int
    def __init__(self, conversation: StoredConversation, message_count: int) -> None: ...

class SyncRun:
    source: str
    started_at: int
    finished_at: int
    summary: dict[str, Any]
    def __init__(self, source: str, started_at: int, finished_at: int, summary: dict[str, Any]) -> None: ...

class SearchHit:
    message_id: int
    conversation_id: int
    source: str
    source_id: str
    conversation_title: str | None
    key: str
    revision: int
    position: int
    role: str
    snippet: str
    score: float
    is_current: bool
    created_at: int | None
    chat_time: int | None
    def __init__(
        self,
        message_id: int,
        conversation_id: int,
        source: str,
        source_id: str,
        conversation_title: str | None,
        key: str,
        revision: int,
        position: int,
        role: str,
        snippet: str,
        score: float,
        is_current: bool,
        created_at: int | None,
        chat_time: int | None = None,
    ) -> None: ...

def is_incognito(title: str | None, /) -> bool: ...
def json_dumps(value: Any) -> str: ...
def json_loads(text: str) -> Any: ...
def content_hash(role: str, content: str, thinking: str | None) -> str: ...

# ---------------------------------------------------------------------------------------------- archive (R2)
class ForgottenChat(Exception): ...

_Clock = Callable[[], int]

def archive_sync_conversation(
    conn: Connection, conv: ConversationIn, messages: Sequence[MessageIn], clock: _Clock
) -> SyncResult: ...
def archive_mark_source_deleted(conn: Connection, source: str, source_id: str, clock: _Clock) -> bool: ...
def archive_delete_conversation(
    conn: Connection, conversation_id: int, forget: bool, clock: _Clock
) -> bool: ...
def archive_is_forgotten(conn: Connection, source: str, source_id: str) -> bool: ...
def archive_forgotten(conn: Connection) -> list[Row]: ...
def archive_restore(conn: Connection, conversation_id: int) -> bool: ...
def archive_erase_leftovers(conn: Connection) -> bool: ...
def archive_get_conversation(conn: Connection, source: str, source_id: str) -> StoredConversation | None: ...
def archive_get_conversation_by_id(conn: Connection, conversation_id: int) -> StoredConversation | None: ...
def archive_list_conversations(conn: Connection, source: str | None = None) -> list[StoredConversation]: ...
def archive_messages(
    conn: Connection, conversation_id: int, include_superseded: bool
) -> list[StoredMessage]: ...
def archive_history(conn: Connection, conversation_id: int, key: str) -> list[StoredMessage]: ...
def archive_stats(conn: Connection) -> dict[str, int]: ...
def archive_summaries(
    conn: Connection, source: str | None = None, deleted_only: bool = False
) -> list[ConversationSummary]: ...
def archive_find_conversations(conn: Connection, reference: str) -> list[StoredConversation]: ...
def archive_active_source_ids(conn: Connection, source: str, include_deleted: bool) -> set[str]: ...
def archive_sync_fingerprint(conn: Connection, source: str, source_id: str) -> str | None: ...
def archive_set_sync_fingerprint(
    conn: Connection, source: str, source_id: str, fingerprint: str, clock: _Clock
) -> None: ...
def archive_clear_sync_fingerprint(conn: Connection, source: str, source_id: str) -> None: ...
def archive_record_sync_run(
    conn: Connection, source: str, started_at: int, finished_at: int, summary: dict[str, Any]
) -> None: ...
def archive_last_sync_runs(conn: Connection) -> dict[str, SyncRun]: ...

# ---------------------------------------------------------------------------------------------- search (R3)
def build_match_query(text: str, *, any_words: bool = False) -> str | None: ...
def words(text: str) -> list[str]: ...
def search(
    conn: Connection,
    text: str,
    *,
    source: str | None = None,
    conversation_id: int | None = None,
    include_superseded: bool = False,
    include_thinking: bool = False,
    any_words: bool = False,
    snippet_words: int = 16,
    marks: tuple[str, str] = ("[", "]"),
    created_before: int | None = None,
    exclude_incognito: bool = False,
    limit: int = 20,
) -> list[SearchHit]: ...
