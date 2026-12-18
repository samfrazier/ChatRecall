# SPDX-License-Identifier: AGPL-3.0-only
"""ChatRecall's settings file: one small JSON file in a fixed per-OS place.

It records choices every command, MCP server and the service share, so app configs never need ``--db``:

    {"version": 1, "data_folder": null, "jan_folder": null, "lmstudio_folder": null,
     "interval": 5, "mirror_deletions": false}

Missing keys mean "use the default". Each value is decided in this order: the command-line option, then
(for the data folder only) ``CHATRECALL_HOME``, then this file, then the default. Which tools a chat app
offers, and ``--trust-saves``, stay in that app's own config.

The file lives outside the data folder's control: on macOS and Windows it sits in the default data folder,
on Linux in the XDG config folder. A move of the archive (``chatrecall move``) never moves this file.

Safety rules:
- A file that can't be read or holds a wrong value stops ChatRecall with a clear message; it is never
  overwritten or "repaired".
- Keys this version doesn't know are kept when the file is rewritten (a newer ChatRecall may use them).
- A file written by a newer ChatRecall (higher ``version``) is read but never rewritten.
- Writes go to a temporary file that then replaces the original, so a crash can't leave half a file.

The logic lives in the Rust core (``chatrecall._core``); this module is its Python face.
"""

from __future__ import annotations

from chatrecall._core import (
    DEFAULT_INTERVAL,
    FOLDER_KEYS,
    KNOWN_KEYS,
    MIN_INTERVAL,
    SETTINGS_FILENAME,
    SETTINGS_VERSION,
    Resolved,
    Settings,
    SettingsError,
    parse_interval,
    settings_path,
)
from chatrecall._core import settings_load as load
from chatrecall._core import settings_resolve as resolve
from chatrecall._core import settings_save as save

__all__ = [
    "DEFAULT_INTERVAL",
    "FOLDER_KEYS",
    "KNOWN_KEYS",
    "MIN_INTERVAL",
    "SETTINGS_FILENAME",
    "SETTINGS_VERSION",
    "Resolved",
    "Settings",
    "SettingsError",
    "load",
    "parse_interval",
    "resolve",
    "save",
    "settings_path",
]
