# SPDX-License-Identifier: AGPL-3.0-only
"""Memory packages: the most relevant parts of your saved chats on one topic, within a size budget.

The work is done by the Rust core (``crates/core/src/context.rs``). Used by the ``recall_context`` MCP tool
and by ``chatrecall context`` (the copy-and-paste fallback for models that can't call tools). Built with the
same rules as search (``chatrecall.recall``):

* original chats only: lookup chats (retellings by a model) and incognito chats are left out;
* each chat's best part first, then more from the same chats, then other chats;
* a matching message travels with its neighbor, so a question comes with its answer;
* breadth first: every matching chat gets its best part (the user's words whole, a long reply cut to a fair
  share), then the room left goes to more detail, so one chat's long code can't crowd out the others;
* when some chats contain the whole topic, chats sharing only one of its words are left out.

Sizes are in tokens, the units models count text in, estimated as characters ÷ 4 (no tokenizer needed).
"""

from __future__ import annotations

from chatrecall import _core
from chatrecall.core.database import Connection

DEFAULT_BUDGET: int = _core.DEFAULT_BUDGET
MIN_BUDGET: int = _core.MIN_BUDGET
MAX_BUDGET: int = _core.MAX_BUDGET
ROLE_LABELS: dict[str, str] = _core.ROLE_LABELS

Package = _core.Package


def tokens(text: str) -> int:
    """A standard estimate: about 4 characters per token for English text."""
    return _core.tokens(text)


def build_package(
    conn: Connection,
    topic: str,
    *,
    budget: int = DEFAULT_BUDGET,
    app: str | None = None,
    created_before: int | None = None,
    include_saved: bool = True,
) -> Package:
    """Assemble a package for ``topic`` that fits ``budget`` tokens (clamped to MIN..MAX_BUDGET).

    Saved packages about the topic come in too: trusted ones (the user's, or approved) first, then the
    chats, then a model's unchecked packages at the end if there's room, labeled as such.
    """
    return _core.build_package(
        conn, topic, budget=budget, app=app, created_before=created_before, include_saved=include_saved
    )
