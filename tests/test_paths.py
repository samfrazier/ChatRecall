# SPDX-License-Identifier: AGPL-3.0-only
from pathlib import Path

from chatrecall.core.paths import default_database_path, default_home

HOME = Path("/home/u")


def test_macos():
    assert (
        default_home(platform="darwin", env={}, home=HOME) == HOME / "Library/Application Support/ChatRecall"
    )


def test_windows_uses_localappdata():
    got = default_home(platform="win32", env={"LOCALAPPDATA": r"C:\Users\u\AppData\Local"}, home=HOME)
    assert got == Path(r"C:\Users\u\AppData\Local") / "ChatRecall"


def test_windows_fallback_without_env():
    assert default_home(platform="win32", env={}, home=HOME) == HOME / "AppData/Local/ChatRecall"


def test_linux_xdg():
    assert default_home(platform="linux", env={"XDG_DATA_HOME": "/xdg"}, home=HOME) == Path("/xdg/chatrecall")


def test_linux_default():
    assert default_home(platform="linux", env={}, home=HOME) == HOME / ".local/share/chatrecall"


def test_override_wins_everywhere():
    for platform in ("darwin", "win32", "linux"):
        assert default_home(platform=platform, env={"CHATRECALL_HOME": "/custom"}, home=HOME) == Path(
            "/custom"
        )


def test_database_path():
    assert default_database_path(platform="linux", env={}, home=HOME).name == "chatrecall.db"
