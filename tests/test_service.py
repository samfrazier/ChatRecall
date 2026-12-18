# SPDX-License-Identifier: AGPL-3.0-only
"""`chatrecall service run`: background saving with no chat app, stopped by the OS's service manager."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import chatrecall
from chatrecall.core import Archive, open_database
from chatrecall.mcp.server import run_service

JAN_FIXTURES = Path(__file__).parent / "fixtures" / "jan" / "data"


def chats(db: Path) -> int:
    if not db.exists():
        return 0
    c = open_database(db)
    try:
        return Archive(c).stats()["conversations"]
    finally:
        c.close()


def wait_for(predicate, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def test_saves_until_stopped(tmp_path):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(JAN_FIXTURES, data)
    db, stop = tmp_path / "d" / "chatrecall.db", threading.Event()
    result = []
    t = threading.Thread(target=lambda: result.append(run_service(db, jan_dir=data, interval=0.1, stop=stop)))
    t.start()
    try:
        assert wait_for(lambda: chats(db) == 4)
        src = next(p for p in (data / "threads").iterdir() if p.is_dir())
        shutil.copytree(src, data / "threads" / "new-thread-0001")  # a new chat while no app runs
        assert wait_for(lambda: chats(db) == 5)
    finally:
        stop.set()
        t.join(10)
    assert result == [0] and not t.is_alive()


@pytest.mark.skipif(
    sys.platform.startswith("win"), reason="SIGTERM is how launchd and systemd stop a service"
)
def test_stops_cleanly_on_sigterm(tmp_path):
    data = tmp_path / "Jan" / "data"
    shutil.copytree(JAN_FIXTURES, data)
    db = tmp_path / "d" / "chatrecall.db"
    cmd = [sys.executable, "-m", "chatrecall", "--db", str(db), "service", "run", "--jan-dir", str(data)]
    # CI runs the tests without installing the package (pytest puts src/ on the path), so the child process
    # needs the same path to find it.
    src = str(Path(chatrecall.__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [src, os.environ.get("PYTHONPATH")]))}
    proc = subprocess.Popen(
        [*cmd, "--interval", "1"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env
    )
    try:
        if not wait_for(lambda: chats(db) == 4 or proc.poll() is not None) or proc.poll() is not None:
            proc.kill()
            out, err = proc.communicate(timeout=15)
            pytest.fail(f"the service didn't save the chats (exit code {proc.returncode}):\n{err}")
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0
    assert "service stopped" in err and out == ""
    assert not Path(f"{db}-wal").exists() or Path(f"{db}-wal").stat().st_size == 0  # closed cleanly
