# SPDX-License-Identifier: AGPL-3.0-only
"""Type information for ``chatrecall._core``, the Rust core (``crates/``), for editors and type checkers.

Keep in step with ``crates/py/src``: ``tests/test_core_stub.py`` fails when a name, attribute or argument
here doesn't match what the module offers.
"""

from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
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
def archive_device_id(conn: Connection) -> str: ...
def archive_latest_change(conn: Connection) -> int: ...
def archive_changes(conn: Connection, since: int = 0, limit: int | None = None) -> list[Row]: ...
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

# ---------------------------------------------------------------------------------------------- memory logic (R4)
LOOKUP_TOOLS: tuple[str, ...]
STOPWORDS: frozenset[str]
PACKAGE_HEADER: str
DEFAULT_BUDGET: int
MIN_BUDGET: int
MAX_BUDGET: int
ROLE_LABELS: dict[str, str]
MAX_NAME_CHARS: int
MODEL_MAX_TOKENS: int

class PackageError(Exception): ...

class Ranked:
    hits: list[SearchHit]
    match: str | None
    note: str
    app: str | None
    app_fell_back: bool
    lookups: set[int]
    collapsed: list[int]

class SavedPackage:
    id: int
    name: str
    key: str
    body: str
    topic: str | None
    origin: str
    created_at: int
    updated_at: int
    approved_at: int | None
    sources: list[Any]
    saved_by: Any
    approved_in_app: bool
    trusted: bool
    def label(self) -> str: ...

class Package:
    topic: str
    budget: int
    text: str
    tokens: int
    chats: list[int]
    messages: int
    left_out: list[int]
    lookups_left_out: int
    saved: list[str]
    empty: bool

def rank(
    conn: Connection,
    query: str,
    *,
    limit: int,
    app: str | None = None,
    created_before: int | None = None,
    snippet_words: int = 32,
    originals_only: bool = False,
) -> Ranked: ...
def lookup_chat_ids(conn: Connection, ids: Any = None) -> set[int]: ...
def current_chat_ids(conn: Connection, since: int) -> set[int]: ...
def chat_word_counts(conn: Connection, words: list[str], chat_ids: Any) -> dict[int, int]: ...
def meaningful_words(text: str) -> list[str]: ...
def letter_words(text: str) -> list[str]: ...
def strip_markup(text: str) -> tuple[str, int]: ...
def tokens(text: str) -> int: ...
def package_get(conn: Connection, reference: Any) -> SavedPackage | None: ...
def package_all(conn: Connection) -> list[SavedPackage]: ...
def package_save_user(
    conn: Connection,
    name: str,
    body: str,
    *,
    topic: str | None = None,
    sources: list[Any] | None = None,
    replace: bool = False,
    now: int | None = None,
) -> SavedPackage: ...
def package_save_model(
    conn: Connection,
    name: Any,
    body: Any,
    *,
    saved_by: str | None = None,
    sources: list[Any] | None = None,
    approved_in_app: bool = False,
    now: int | None = None,
) -> tuple[SavedPackage, bool]: ...
def package_approve(conn: Connection, reference: Any, *, now: int | None = None) -> SavedPackage: ...
def package_delete(conn: Connection, reference: Any) -> SavedPackage: ...
def package_for_topic(conn: Connection, topic: str) -> list[SavedPackage]: ...
def package_normalize(name: str) -> str: ...
def package_as_dict(pkg: SavedPackage) -> dict[str, Any]: ...
def build_package(
    conn: Connection,
    topic: str,
    *,
    budget: Any = None,
    app: str | None = None,
    created_before: int | None = None,
    include_saved: bool = True,
) -> Package: ...

# ---------------------------------------------------------------------------------------------- files (R5)
FORMATS: tuple[str, ...]
EXTENSIONS: dict[str, str]
EXPORT_VERSION: int
ROLE_NAMES: dict[str, str]
COPIES_FOLDER_NAME: str
COPIES_SETTING: str
COPIES_FORMAT_VERSION: str
COPIES_MAX_TITLE_CHARS: int

class Refresh:
    written: int
    removed: int
    failed: int
    total: int
    def __init__(self, written: int = 0, removed: int = 0, failed: int = 0, total: int = 0) -> None: ...

def app_name(source: str) -> str: ...
def export_iso(ms: int | None) -> str | None: ...
def export_conversation_record(
    conn: Connection, conv: StoredConversation, *, include_revisions: bool = False
) -> dict[str, Any]: ...
def export_render(records: Any, fmt: str, *, exported_at: int) -> str: ...
def export_filename(rec: dict[str, Any], fmt: str) -> str: ...
def copies_folder_for(db_path: Any) -> str: ...
def copies_is_on(conn: Connection) -> bool: ...
def copies_safe_name(title: str | None, *, limit: int = 80) -> str: ...
def copies_file_name(conv_id: int, title: str | None, when_ms: int | None) -> str: ...
def copies_prune(conn: Connection, folder: Any) -> tuple[int, int]: ...
def copies_refresh(conn: Connection, folder: Any) -> Refresh: ...
def copies_turn_on(conn: Connection, folder: Any) -> Refresh: ...
def copies_turn_off(conn: Connection, folder: Any, *, remove: bool = False) -> int: ...
def copies_count_ours(conn: Connection, folder: Any) -> int: ...
def copies_count_files(folder: Any) -> int: ...

# ---------------------------------------------------------------------------------------------- settings, lock, paths (R6)
APP_DIR_NAME: str
DATABASE_FILENAME: str
SETTINGS_FILENAME: str
SETTINGS_VERSION: int
DEFAULT_INTERVAL: float
MIN_INTERVAL: float
FOLDER_KEYS: tuple[str, ...]
KNOWN_KEYS: tuple[str, ...]
LOCK_FILENAME: str

class SettingsError(Exception): ...

class Settings:
    path: Path
    data_folder: Path | None
    jan_folder: Path | None
    lmstudio_folder: Path | None
    interval: float | None
    mirror_deletions: bool | None
    version: int
    extra: dict[str, Any]
    exists: bool
    def __init__(
        self,
        path: Any,
        data_folder: Any = None,
        jan_folder: Any = None,
        lmstudio_folder: Any = None,
        interval: float | None = None,
        mirror_deletions: bool | None = None,
        version: int = 1,
        extra: dict[str, Any] | None = None,
        exists: bool = False,
    ) -> None: ...
    @property
    def unknown_keys(self) -> list[str]: ...
    @property
    def newer(self) -> bool: ...
    def get(self, key: str) -> Any: ...
    def as_json(self) -> dict[str, Any]: ...

class Resolved:
    db_path: Path
    db_from: str
    jan_folder: Path | None
    lmstudio_folder: Path | None
    interval: float
    interval_from: str
    mirror_deletions: bool
    mirror_from: str
    settings: Settings
    @property
    def overrides(self) -> dict[str, Path | None]: ...

class SaverLock:
    def __init__(self, path: Any) -> None: ...
    @property
    def path(self) -> Path: ...
    @property
    def held(self) -> bool: ...
    def try_acquire(self) -> bool: ...
    def release(self) -> None: ...

def default_home(*, platform: str | None = None, env: Any = None, home: Any = None) -> Path: ...
def settings_path(*, platform: str | None = None, env: Any = None, home: Any = None) -> Path: ...
def settings_load(path: Any = None) -> Settings: ...
def settings_save(settings: Settings) -> None: ...
def parse_interval(value: Any) -> float: ...
def settings_resolve(
    settings: Settings,
    *,
    db: Any = None,
    jan_dir: Any = None,
    lmstudio_dir: Any = None,
    interval: float | None = None,
    mirror_deletions: bool = False,
    env: Any = None,
) -> Resolved: ...
def lock_path(db_path: Any) -> Path: ...

# ---------------------------------------------------------------------------------------------- tools (R7)
TOOLS_ALL: tuple[str, ...]
TOOLS_OPT_IN: tuple[str, ...]
TOOLS_KNOWN: tuple[str, ...]
TOOLS_DEFAULT_MAX_CHARS: int
TOOLS_RECENT_MS: int
TOOLS_LOOKUP_LABEL: str
EXPORTS_FOLDER_NAME: str

class ToolError(Exception): ...

def tool_definitions(
    enabled: Sequence[str], *, trust_saves: bool = False
) -> list[tuple[str, str, str, dict[str, Any], dict[str, Any]]]: ...
def tool_description(name: str, *, enabled: Sequence[str], trust_saves: bool = False) -> str: ...
def tool_schema(name: str) -> dict[str, Any]: ...
def tool_call(
    conn_factory: Callable[[], Connection],
    name: str,
    args: dict[str, Any],
    stats: Any,
    *,
    enabled: Sequence[str],
    now_ms: int,
    max_chars: int = 20000,
    db_path: Any = None,
    client: str | None = None,
    trust_saves: bool = False,
) -> str: ...
def tool_exports_folder(db_path: Any) -> Path: ...

# ---------------------------------------------------------------------------------------------- data folder (Phase 6 E)
IN_USE_FILENAME: str
MOVED_FILENAME: str
DATA_FOLDERS: tuple[str, ...]

class MoveError(Exception): ...

def data_folder_check(current: Any, target: Any) -> list[tuple[str, str, str]]: ...
def data_folder_move(
    current: Any,
    target: Any,
    settings_path: Any,
    *,
    accept_warnings: bool = False,
    progress: Callable[[str], object] | None = None,
) -> dict[str, Any]: ...
def data_folder_remove_moved(folder: Any) -> tuple[int, int]: ...
def data_folder_moved_to(folder: Any) -> tuple[bool, Path | None]: ...
def data_folder_default() -> Path: ...
