# SPDX-License-Identifier: AGPL-3.0-only
"""Only one ChatRecall process saves at a time.

Each chat app starts its own MCP server, and the service may run too; all of them can answer tools, but
only the one holding the saver lock reads the apps' chats and writes the archive. The others try again
every round and take over when the holder stops.

The lock is an OS file lock on ``saver.lock`` in the data folder (``flock`` on macOS and Linux, a lock on
the whole file on Windows). The OS releases it when the process ends, even after a crash, so a stale lock file
never blocks saving. The file itself stays and holds nothing.

The lock lives in the Rust core (``chatrecall._core``).
"""

from __future__ import annotations

from chatrecall._core import LOCK_FILENAME, SaverLock, lock_path

__all__ = ["LOCK_FILENAME", "SaverLock", "lock_path"]
