# SPDX-License-Identifier: AGPL-3.0-only
"""FROZEN REFERENCE (tests only): the Python code before the Rust port (R6), the specification the Rust core
is tested against. Don't change it; only its imports point at the other reference modules.

Where ChatRecall keeps its own data (never inside a git repo or an app's folder).

Override with the CHATRECALL_HOME environment variable.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

APP_DIR_NAME = "ChatRecall"
DATABASE_FILENAME = "chatrecall.db"


def default_home(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the per-OS data folder. Arguments exist so tests can simulate other OSes."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = home or Path.home()

    if env.get("CHATRECALL_HOME"):
        return Path(env["CHATRECALL_HOME"]).expanduser()
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_DIR_NAME
    if platform.startswith("win"):
        base = env.get("LOCALAPPDATA") or env.get("APPDATA")
        return (Path(base) if base else home / "AppData" / "Local") / APP_DIR_NAME
    # Linux and other Unix-likes: follow the XDG base directory spec.
    base = env.get("XDG_DATA_HOME")
    return (Path(base) if base else home / ".local" / "share") / APP_DIR_NAME.lower()


def default_database_path(**kwargs) -> Path:
    return default_home(**kwargs) / DATABASE_FILENAME
