# SPDX-License-Identifier: AGPL-3.0-only
"""Data shapes passed between importers, the archive and search.

They are defined in the Rust core (``crates/core/src/models.rs``, exposed by ``crates/py/src/models.rs``) and
behave like the frozen dataclasses they replaced: same constructor (positional or keyword, same defaults),
read-only attributes, equality and hashing over all fields, and ``metadata`` as a plain dict.

Importers turn an app's chat files into ``ConversationIn`` + ``MessageIn`` objects.
All timestamps are Unix milliseconds (ints).
"""

from __future__ import annotations

from chatrecall import _core

ConversationIn = _core.ConversationIn
MessageIn = _core.MessageIn
StoredConversation = _core.StoredConversation
StoredMessage = _core.StoredMessage

ROLES: tuple[str, ...] = _core.ROLES

# Local incognito mode: a chat whose title starts with 🕶 or contains [incognito] is still saved, but
# left out of every recall tool. The user switches it on and off by renaming the chat in their app.
INCOGNITO_PREFIX: str = _core.INCOGNITO_PREFIX  # 🕶 (with or without the emoji variation selector after it)
INCOGNITO_TAG: str = _core.INCOGNITO_TAG
# SQL condition, true for incognito chats; `{t}` is the title column, e.g. "c.title".
INCOGNITO_SQL: str = _core.INCOGNITO_SQL

is_incognito = _core.is_incognito
