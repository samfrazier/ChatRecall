# SPDX-License-Identifier: AGPL-3.0-only
"""FROZEN REFERENCE (tests only): the Python code before the Rust port (R6), the specification the Rust core
is tested against. Don't change it; only its imports point at the other reference modules.

ChatRecall's settings file: one small JSON file in a fixed per-OS place.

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
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reference.py_paths import APP_DIR_NAME, DATABASE_FILENAME, default_home

SETTINGS_FILENAME = "settings.json"
SETTINGS_VERSION = 1
DEFAULT_INTERVAL = 5.0
MIN_INTERVAL = 1.0

FOLDER_KEYS = ("data_folder", "jan_folder", "lmstudio_folder")
KNOWN_KEYS = (*FOLDER_KEYS, "interval", "mirror_deletions")


class SettingsError(Exception):
    """The settings file can't be used as it is. The message says which file and what to do."""


def settings_path(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Where the settings file lives on this OS. Arguments exist so tests can simulate other OSes."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = home or Path.home()
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_DIR_NAME / SETTINGS_FILENAME
    if platform.startswith("win"):
        base = env.get("LOCALAPPDATA") or env.get("APPDATA")
        return (Path(base) if base else home / "AppData" / "Local") / APP_DIR_NAME / SETTINGS_FILENAME
    base = env.get("XDG_CONFIG_HOME")
    return (Path(base) if base else home / ".config") / APP_DIR_NAME.lower() / SETTINGS_FILENAME


@dataclass
class Settings:
    """What the file says (None: not set). ``extra`` holds keys this version doesn't know, kept as is."""

    path: Path
    data_folder: Path | None = None
    jan_folder: Path | None = None
    lmstudio_folder: Path | None = None
    interval: float | None = None
    mirror_deletions: bool | None = None
    version: int = SETTINGS_VERSION
    extra: dict[str, Any] = field(default_factory=dict)
    exists: bool = False

    @property
    def unknown_keys(self) -> list[str]:
        return sorted(self.extra)

    @property
    def newer(self) -> bool:
        """Written by a newer ChatRecall: readable, but this version won't rewrite it."""
        return self.version > SETTINGS_VERSION

    def get(self, key: str) -> Any:
        return getattr(self, key)

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"version": max(self.version, SETTINGS_VERSION)}
        for key in KNOWN_KEYS:
            value = getattr(self, key)
            if value is not None:
                if isinstance(value, Path):
                    value = str(value)
                elif isinstance(value, float) and value.is_integer():
                    value = int(value)
                out[key] = value
        out.update(self.extra)
        return out


def _problem(path: Path, what: str) -> SettingsError:
    return SettingsError(
        f"The settings file {path} {what}. Fix it, or delete it to go back to the defaults"
        " (ChatRecall never changes a settings file it can't read)."
    )


def _folder(path: Path, key: str, value: Any) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _problem(path, f'has a "{key}" that isn\'t a folder path')
    folder = Path(value).expanduser()
    if not folder.is_absolute():
        raise _problem(path, f'has a "{key}" that isn\'t a full path ({value})')
    return folder


def parse_interval(value: Any) -> float:
    """Seconds between checks for new chats: a number, at least 1. Raises ValueError otherwise."""
    if isinstance(value, bool):
        raise ValueError("not a number")
    number = float(value)  # ValueError / TypeError for words
    if not math.isfinite(number) or number < MIN_INTERVAL:
        raise ValueError(f"must be at least {MIN_INTERVAL:g} second")
    return number


def load(path: Path | None = None) -> Settings:
    """Read the settings file. A missing file is not an error: every value is then the default."""
    path = path or settings_path()
    settings = Settings(path=path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return settings
    except (OSError, UnicodeDecodeError) as e:
        raise _problem(path, f"can't be read ({e.__class__.__name__})") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise _problem(path, "isn't valid JSON") from None
    if not isinstance(data, dict):
        raise _problem(path, "should hold a JSON object ({...})")

    settings.exists = True
    version = data.pop("version", SETTINGS_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _problem(path, 'has a "version" that isn\'t a whole number')
    settings.version = version
    for key in FOLDER_KEYS:
        setattr(settings, key, _folder(path, key, data.pop(key, None)))
    if (interval := data.pop("interval", None)) is not None:
        try:
            settings.interval = parse_interval(interval)
        except (TypeError, ValueError):
            raise _problem(
                path, f'has an "interval" that isn\'t a number of seconds, at least {MIN_INTERVAL:g}'
            ) from None
    if (mirror := data.pop("mirror_deletions", None)) is not None:
        if not isinstance(mirror, bool):
            raise _problem(path, 'has a "mirror_deletions" that isn\'t true or false')
        settings.mirror_deletions = mirror
    settings.extra = data
    return settings


def save(settings: Settings) -> None:
    """Write the settings atomically. Refuses a file made by a newer ChatRecall."""
    if settings.newer:
        raise SettingsError(
            f"The settings file {settings.path} was written by a newer version of ChatRecall"
            f" (format {settings.version}); this version won't change it. Update ChatRecall."
        )
    path = settings.path
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(settings.as_json(), indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if os.name != "nt":
            os.chmod(tmp, 0o600)  # only paths, but nobody else needs to read them
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise
    settings.exists = True


# ---------------------------------------------------------------------------------------------- resolving
@dataclass(frozen=True)
class Resolved:
    """The values in effect, each with where it came from (for ``chatrecall config show``)."""

    db_path: Path
    db_from: str  # "--db", "CHATRECALL_HOME", "settings file" or "default"
    jan_folder: Path | None
    lmstudio_folder: Path | None
    interval: float
    interval_from: str
    mirror_deletions: bool
    mirror_from: str
    settings: Settings

    @property
    def overrides(self) -> dict[str, Path | None]:
        """Per-app folder overrides, in the shape ``importers.apps.locate`` takes."""
        return {"jan": self.jan_folder, "lmstudio": self.lmstudio_folder}


def resolve(
    settings: Settings,
    *,
    db: str | Path | None = None,
    jan_dir: str | Path | None = None,
    lmstudio_dir: str | Path | None = None,
    interval: float | None = None,
    mirror_deletions: bool = False,
    env: Mapping[str, str] | None = None,
) -> Resolved:
    """Apply the order: command-line option, CHATRECALL_HOME (data folder only), settings file, default."""
    env = os.environ if env is None else env
    if db:
        db_path, db_from = Path(db).expanduser(), "--db"
    elif env.get("CHATRECALL_HOME"):
        db_path, db_from = Path(env["CHATRECALL_HOME"]).expanduser() / DATABASE_FILENAME, "CHATRECALL_HOME"
    elif settings.data_folder is not None:
        db_path, db_from = settings.data_folder / DATABASE_FILENAME, "settings file"
    else:
        without = {k: v for k, v in env.items() if k != "CHATRECALL_HOME"}
        db_path, db_from = default_home(env=without) / DATABASE_FILENAME, "default"

    def pick(flag: Any, saved: Any, default: Any) -> tuple[Any, str]:
        if flag is not None:
            return flag, "option"
        if saved is not None:
            return saved, "settings file"
        return default, "default"

    jan, _ = pick(jan_dir, settings.jan_folder, None)
    lms, _ = pick(lmstudio_dir, settings.lmstudio_folder, None)
    every, every_from = pick(interval, settings.interval, DEFAULT_INTERVAL)
    # --mirror-deletions can only turn mirroring on; leaving it out means "whatever the settings say".
    mirror, mirror_from = pick(True if mirror_deletions else None, settings.mirror_deletions, False)
    return Resolved(
        db_path=db_path,
        db_from=db_from,
        jan_folder=Path(jan).expanduser() if jan else None,
        lmstudio_folder=Path(lms).expanduser() if lms else None,
        interval=float(every),
        interval_from=every_from,
        mirror_deletions=bool(mirror),
        mirror_from=mirror_from,
        settings=settings,
    )
