# SPDX-License-Identifier: AGPL-3.0-only
"""Where ChatRecall keeps its own data (never inside a git repo or an app's folder).

Override with the CHATRECALL_HOME environment variable.

The rules live in the Rust core (``chatrecall._core``).
"""

from __future__ import annotations

from pathlib import Path

from chatrecall._core import APP_DIR_NAME, DATABASE_FILENAME, default_home

__all__ = ["APP_DIR_NAME", "DATABASE_FILENAME", "default_database_path", "default_home"]


def default_database_path(**kwargs) -> Path:
    return default_home(**kwargs) / DATABASE_FILENAME
