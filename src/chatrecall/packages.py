# SPDX-License-Identifier: AGPL-3.0-only
"""Saved memory packages: named, reusable background on a topic, kept in the archive.

The work is done by the Rust core (``crates/core/src/packages.rs``). Two kinds, by who wrote them (agreed
2026-11-20, option B):

* **Yours** (``chatrecall package save``): trusted. ``recall_context`` puts them first for their topic.
* **A model's** (the opt-in ``recall_save`` tool): labeled as unchecked, and used only after the original
  chats until you approve them (``chatrecall package approve``). With ``--trust-saves``, allowing the save
  in the chat app's own approval prompt counts as approving it. A model can't overwrite your packages or
  delete anything, and changing a model package's text needs approving again.
"""

from __future__ import annotations

from typing import Any

from chatrecall import _core
from chatrecall.core.database import Connection

MAX_NAME_CHARS: int = _core.MAX_NAME_CHARS
MODEL_MAX_TOKENS: int = _core.MODEL_MAX_TOKENS  # a model's package text is capped at about this size

# A problem to report in one line (no package text in the message).
PackageError = _core.PackageError
SavedPackage = _core.SavedPackage


def normalize(name: str) -> str:
    """The key a package is stored under: lowercase words, single spaces."""
    return _core.package_normalize(name)


def get(conn: Connection, ref: str) -> SavedPackage | None:
    """By name (any capitalization or spacing) or by number."""
    return _core.package_get(conn, ref)


def all_packages(conn: Connection) -> list[SavedPackage]:
    return _core.package_all(conn)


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
    return _core.package_save_user(conn, name, body, topic=topic, sources=sources, replace=replace, now=now)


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
    return _core.package_save_model(
        conn, name, body, saved_by=saved_by, sources=sources, approved_in_app=approved_in_app, now=now
    )


def approve(conn: Connection, ref: str, *, now: int | None = None) -> SavedPackage:
    return _core.package_approve(conn, ref, now=now)


def delete(conn: Connection, ref: str) -> SavedPackage:
    return _core.package_delete(conn, ref)


def for_topic(conn: Connection, topic: str) -> list[SavedPackage]:
    """Saved packages about ``topic``: every meaningful word of the package's name (or of its topic) is
    in the topic asked about, or the other way round. Trusted ones first, then newest first."""
    return _core.package_for_topic(conn, topic)


def as_dict(pkg: SavedPackage) -> dict[str, Any]:
    return _core.package_as_dict(pkg)
