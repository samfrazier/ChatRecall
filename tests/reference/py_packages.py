# SPDX-License-Identifier: AGPL-3.0-only
"""FROZEN REFERENCE (tests only): the Python code before the Rust port (R4), the specification the Rust core
is tested against. Don't change it; only its imports point at the other reference modules.

Saved memory packages: named, reusable background on a topic, kept in the archive.

Two kinds, by who wrote them (agreed 2026-11-20, option B):

* **Yours** (``chatrecall package save``): trusted. ``recall_context`` puts them first for their topic.
* **A model's** (the opt-in ``recall_save`` tool): labeled as unchecked, and used only after the original
  chats until you approve them (``chatrecall package approve``). With ``--trust-saves``, allowing the save
  in the chat app's own approval prompt counts as approving it. A model can't overwrite your packages or
  delete anything, and changing a model package's text needs approving again.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from chatrecall.core.database import Connection, Row
from reference.py_context import tokens
from reference.py_recall import WORD, meaningful_words, strip_markup

MAX_NAME_CHARS = 80
MODEL_MAX_TOKENS = 2_000  # a model's package text is capped at about this size


class PackageError(Exception):
    """A problem to report in one line (no package text in the message)."""


@dataclass(frozen=True)
class SavedPackage:
    id: int
    name: str
    key: str
    body: str
    topic: str | None
    origin: str  # "user" or "model"
    created_at: int
    updated_at: int
    approved_at: int | None
    sources: list[int] = field(default_factory=list)  # chat IDs it was built from, if known
    saved_by: str | None = None  # for model packages: the app that ran the model, e.g. "Jan 0.8.7"
    approved_in_app: bool = False  # approved by allowing the save in the chat app (--trust-saves)

    @property
    def trusted(self) -> bool:
        return self.approved_at is not None

    def label(self) -> str:
        """Who saved it, for headings shown to people and models."""
        when = _date(self.updated_at)
        if self.origin == "user":
            return f"saved by the user on {when}"
        via = f" in {self.saved_by}" if self.saved_by else ""
        if self.trusted and self.approved_in_app:
            return f"written by a model{via} on {when}, allowed by the user in the app when saved"
        if self.trusted:
            return f"written by a model{via} on {when}, approved by the user on {_date(self.approved_at)}"
        return f"written by a model{via} on {when}, not checked by the user"


def _now() -> int:
    return time.time_ns() // 1_000_000


def _date(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d") if ms else "?"


def normalize(name: str) -> str:
    """The key a package is stored under: lowercase words, single spaces."""
    return " ".join(WORD.findall(name.lower()))


def _check_name(name: str) -> tuple[str, str]:
    if not isinstance(name, str) or not name.strip():
        raise PackageError("A package needs a name, e.g. 'garden script'.")
    name = " ".join(name.split())
    if len(name) > MAX_NAME_CHARS:
        raise PackageError(f"Package names can be at most {MAX_NAME_CHARS} characters.")
    key = normalize(name)
    if not key:
        raise PackageError("A package name needs letters or numbers.")
    return name, key


def _row(r: Row) -> SavedPackage:
    meta = json.loads(r["metadata"] or "{}")
    return SavedPackage(
        id=r["id"],
        name=r["title"],
        key=r["key"],
        body=r["body"],
        topic=r["topic"],
        origin=r["origin"],
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        approved_at=r["approved_at"],
        sources=json.loads(r["source_message_ids"] or "[]"),
        saved_by=meta.get("saved_by"),
        approved_in_app=bool(meta.get("approved_in_app")),
    )


def get(conn: Connection, ref: str) -> SavedPackage | None:
    """By name (any capitalization or spacing) or by number."""
    ref = str(ref).strip()
    r = conn.execute("SELECT * FROM memory_items WHERE key = ?", (normalize(ref),)).fetchone()
    if r is None and ref.isdigit():
        r = conn.execute("SELECT * FROM memory_items WHERE id = ?", (int(ref),)).fetchone()
    return _row(r) if r else None


def all_packages(conn: Connection) -> list[SavedPackage]:
    return [_row(r) for r in conn.execute("SELECT * FROM memory_items ORDER BY updated_at DESC, id DESC")]


def save_user(
    conn: Connection,
    name: str,
    body: str,
    *,
    topic: str | None = None,
    sources: list[int] | None = None,
    replace: bool = False,
    now: int | None = None,
) -> SavedPackage:
    """Save (or with ``replace``, overwrite) one of the user's own packages. Trusted from the start."""
    name, key = _check_name(name)
    if not body.strip():
        raise PackageError("The package is empty.")
    now = _now() if now is None else now
    existing = get(conn, key)
    if existing and not replace:
        raise PackageError(f"A package named {existing.name!r} already exists. Use --force to replace it.")
    meta = json.dumps({})
    if existing:
        conn.execute(
            "UPDATE memory_items SET title = ?, body = ?, topic = ?, origin = 'user', approved_at = ?,"
            " updated_at = ?, source_message_ids = ?, metadata = ? WHERE id = ?",
            (name, body, topic, now, now, json.dumps(sources or []), meta, existing.id),
        )
    else:
        conn.execute(
            "INSERT INTO memory_items (title, key, body, topic, origin, approved_at, created_at, updated_at,"
            " source_message_ids, metadata) VALUES (?, ?, ?, ?, 'user', ?, ?, ?, ?, ?)",
            (name, key, body, topic, now, now, now, json.dumps(sources or []), meta),
        )
    return get(conn, key)


def save_model(
    conn: Connection,
    name: str,
    body: str,
    *,
    saved_by: str | None = None,
    sources: list[int] | None = None,
    approved_in_app: bool = False,
    now: int | None = None,
) -> tuple[SavedPackage, bool]:
    """Save a package a model wrote. Returns it and whether an earlier model package was updated.

    Never overwrites the user's packages. Every save (new or updated) waits for the user's approval,
    unless ``approved_in_app``: the user runs ChatRecall with ``--trust-saves``, meaning that allowing the
    save in their chat app's approval prompt is their approval.
    """
    name, key = _check_name(name)
    if not isinstance(body, str) or not body.strip():
        raise PackageError("The package text is empty.")
    # Small models put imitated tool calls and made-up citations ("[[recall_search:...]]",
    # "[[cite:...]]") into their text; they mean nothing to a reader, so they're removed.
    body, _ = strip_markup(body)
    if not body:
        raise PackageError(
            "The package text is empty once tool-call markup is removed. Write it as plain text."
        )
    if tokens(body) > MODEL_MAX_TOKENS:
        raise PackageError(
            f"The package text is too long (about {tokens(body)} tokens; at most {MODEL_MAX_TOKENS}). Shorten it."
        )
    now = _now() if now is None else now
    existing = get(conn, key)
    if existing and existing.origin == "user":
        raise PackageError(
            f"The user already has a package named {existing.name!r}, and a model can't change it. Pick another name."
        )
    meta_dict: dict[str, Any] = {"saved_by": saved_by} if saved_by else {}
    if approved_in_app:
        meta_dict["approved_in_app"] = True
    meta = json.dumps(meta_dict)
    approved = now if approved_in_app else None
    if existing:
        conn.execute(
            "UPDATE memory_items SET title = ?, body = ?, approved_at = ?, updated_at = ?,"
            " source_message_ids = ?, metadata = ? WHERE id = ?",
            (name, body, approved, now, json.dumps(sources or []), meta, existing.id),
        )
    else:
        conn.execute(
            "INSERT INTO memory_items (title, key, body, topic, origin, approved_at, created_at, updated_at,"
            " source_message_ids, metadata) VALUES (?, ?, ?, ?, 'model', ?, ?, ?, ?, ?)",
            (name, key, body, name, approved, now, now, json.dumps(sources or []), meta),
        )
    return get(conn, key), existing is not None


def approve(conn: Connection, ref: str, *, now: int | None = None) -> SavedPackage:
    pkg = get(conn, ref)
    if pkg is None:
        raise PackageError(f"No saved package matches {ref!r}. Run `chatrecall package list` to see them.")
    meta = {
        k: v
        for k, v in json.loads(
            conn.execute("SELECT metadata FROM memory_items WHERE id = ?", (pkg.id,)).fetchone()[0] or "{}"
        ).items()
        if k != "approved_in_app"
    }
    conn.execute(
        "UPDATE memory_items SET approved_at = ?, metadata = ? WHERE id = ?",
        (_now() if now is None else now, json.dumps(meta), pkg.id),
    )
    return get(conn, pkg.key)


def delete(conn: Connection, ref: str) -> SavedPackage:
    pkg = get(conn, ref)
    if pkg is None:
        raise PackageError(f"No saved package matches {ref!r}. Run `chatrecall package list` to see them.")
    conn.execute("DELETE FROM memory_items WHERE id = ?", (pkg.id,))
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # with secure_delete, the text is gone from the files
    return pkg


def for_topic(conn: Connection, topic: str) -> list[SavedPackage]:
    """Saved packages about ``topic``: every meaningful word of the package's name (or of its topic) is
    in the topic asked about, or the other way round. Trusted ones first, then newest first."""
    asked = {w.lower() for w in meaningful_words(topic)} or {w.lower() for w in WORD.findall(topic)}
    out = []
    for pkg in all_packages(conn):
        for label in filter(None, (pkg.name, pkg.topic)):
            words = {w.lower() for w in meaningful_words(label)} or {w.lower() for w in WORD.findall(label)}
            if words and asked and (words <= asked or asked <= words):
                out.append(pkg)
                break
    return sorted(out, key=lambda p: (not p.trusted, -p.updated_at))


def as_dict(pkg: SavedPackage) -> dict[str, Any]:
    return {
        "name": pkg.name,
        "topic": pkg.topic,
        "origin": pkg.origin,
        "approved": pkg.trusted,
        "saved_by": pkg.saved_by,
        "created_at": pkg.created_at,
        "updated_at": pkg.updated_at,
        "approved_at": pkg.approved_at,
        "tokens": tokens(pkg.body),
        "sources": pkg.sources,
    }
