# SPDX-License-Identifier: AGPL-3.0-only
"""FROZEN REFERENCE (tests only): the Python code before the Rust port (R6), the specification the Rust core
is tested against. Don't change it; only its imports point at the other reference modules.

Only one ChatRecall process saves at a time.

Each chat app starts its own MCP server, and the service may run too; all of them can answer tools, but
only the one holding the saver lock reads the apps' chats and writes the archive. The others try again
every round and take over when the holder stops.

The lock is an OS file lock on ``saver.lock`` in the data folder (``flock`` on macOS and Linux, a byte
lock on Windows). The OS releases it when the process ends, even after a crash, so a stale lock file
never blocks saving. The file itself stays and holds nothing.
"""

from __future__ import annotations

import os
from contextlib import suppress
from pathlib import Path

LOCK_FILENAME = "saver.lock"
_WINDOWS_OFFSET = 1 << 30  # lock a byte far past the end, so the file stays readable


def lock_path(db_path: str | Path) -> Path:
    return Path(db_path).parent / LOCK_FILENAME


class SaverLock:
    """A non-blocking, per-process lock. ``try_acquire`` never waits."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def try_acquire(self) -> bool:
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows CI
                import msvcrt

                os.lseek(fd, _WINDOWS_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        with suppress(OSError):
            if os.name == "nt":  # pragma: no cover - exercised on Windows CI
                import msvcrt

                os.lseek(fd, _WINDOWS_OFFSET, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
