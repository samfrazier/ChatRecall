# SPDX-License-Identifier: AGPL-3.0-only
"""The chat apps ChatRecall reads, in one place: how to find each one and how to sync it."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from chatrecall.core.archive import Archive
from chatrecall.importers import jan, lmstudio
from chatrecall.importers.base import SyncReport


@dataclass(frozen=True)
class App:
    name: str  # the archive's `source` value
    label: str  # how people call it
    option: str  # the command-line override, e.g. "--jan-dir"
    find: Callable[[str | Path | None], object | None]  # returns a location with .data_dir and .found_by
    sync: Callable[..., SyncReport]


# Looked up at call time (not bound here), so tests can substitute a module's functions.
APPS: dict[str, App] = {
    "jan": App("jan", "Jan", "--jan-dir", lambda o: jan.find_data_dir(o), lambda *a, **k: jan.sync(*a, **k)),
    "lmstudio": App(
        "lmstudio",
        "LM Studio",
        "--lmstudio-dir",
        lambda o: lmstudio.find_data_dir(o),
        lambda *a, **k: lmstudio.sync(*a, **k),
    ),
}


@dataclass(frozen=True)
class Found:
    app: App
    data_dir: Path | None  # None: not found
    found_by: str | None


def locate(overrides: Mapping[str, str | Path | None] | None = None) -> list[Found]:
    """Where each app's chats are (or that they weren't found), honouring per-app overrides."""
    overrides = overrides or {}
    out = []
    for app in APPS.values():
        loc = app.find(overrides.get(app.name))
        out.append(Found(app, loc.data_dir, loc.found_by) if loc else Found(app, None, None))
    return out


def sync_all(
    archive: Archive,
    overrides: Mapping[str, str | Path | None] | None = None,
    *,
    only: str | None = None,
    **options,
) -> list[tuple[Found, SyncReport | None]]:
    """Sync every app that's installed (or just ``only``). Apps that aren't found are reported, not synced."""
    results = []
    for found in locate(overrides):
        if only is not None and found.app.name != only:
            continue
        report = found.app.sync(archive, found.data_dir, **options) if found.data_dir else None
        results.append((found, report))
    return results
