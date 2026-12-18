# SPDX-License-Identifier: AGPL-3.0-only
"""Run ChatRecall as an MCP server: wire the tools to the archive, keep the archive up to date while
the chat app is open, and log usage (never content)."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from chatrecall import __version__, copies
from chatrecall.core import Archive, open_database
from chatrecall.core.database import Connection
from chatrecall.core.lock import SaverLock, lock_path
from chatrecall.importers import apps
from chatrecall.mcp import tools
from chatrecall.mcp.protocol import Server, ToolError

log = logging.getLogger("chatrecall.mcp")

DEFAULT_INTERVAL = 5.0  # seconds between checks for new or changed chats


def instructions(enabled: Sequence[str]) -> str:
    text = (
        "ChatRecall gives you the user's saved chat history from their local chat apps (the Jan app and "
        "LM Studio). When the user refers to anything from an earlier conversation, asks about their own "
        "plans or choices as if you should know them, or asks to continue past work, look it up instead "
        "of guessing, saying you can't know, or asking them to repeat it"
    )
    if "recall_search" in enabled:
        text += ": start with recall_search"
    return text + ". Say which chat the information came from."


# The usage log never grows past this; when it does, the oldest half is dropped.
USAGE_LOG_MAX_BYTES = 1_000_000


def app_label(client: dict[str, Any]) -> str | None:
    """A readable name for the app that connected, from its MCP clientInfo."""
    name = str(client.get("name") or "").strip()
    if not name:
        return None
    if "lmstudio" in name.lower().replace(" ", "").replace("-", ""):
        return "LM Studio"  # it reports e.g. "lmstudio-mcp-server-session 1.0.0"
    version = str(client.get("version") or "").strip()
    return f"{name} {version}".strip()


class UsageLog:
    """Appends one JSON line per tool call or connection: names, times and counts only.

    Off unless ChatRecall runs with ``--usage-log`` (``path=None`` logs nothing): even without content,
    its timestamps show when someone uses their chats. Query text and results are never written. Kept
    under ``max_bytes`` by dropping the oldest lines. Safe to share between threads.
    """

    def __init__(self, path: Path | None, *, max_bytes: int = USAGE_LOG_MAX_BYTES) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        if self.path is None:
            return
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(record) + "\n")
                if self.path.stat().st_size > self.max_bytes:
                    self._trim()
        except OSError as e:  # logging must never break a tool call
            log.warning("could not write usage log: %s", e)

    def _trim(self) -> None:
        """Keep the newest half (whole lines), written via a temporary file so a crash can't leave half."""
        data = self.path.read_bytes()
        keep = data[-(self.max_bytes // 2) :]
        keep = keep[keep.find(b"\n") + 1 :] if b"\n" in keep else b""
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(keep)
        os.replace(tmp, self.path)


def build_server(
    conn_factory: Callable[[], Connection],
    *,
    enabled: Sequence[str] = tools.ALL_TOOLS,
    usage_log: UsageLog | None = None,
    clock: Callable[[], float] = time.time,
    now_ms: Callable[[], int] | None = None,
    db_path: Path | None = None,
    app_overrides: dict[str, Any] | None = None,
    trust_saves: bool = False,
) -> Server:
    usage_log = usage_log or UsageLog(None)

    def wrap(name: str, fn: tools.ToolHandler) -> Callable[[dict[str, Any]], str]:
        def handler(args: dict[str, Any]) -> str:
            stats, started, outcome = tools.CallStats(), clock(), "ok"
            try:
                return fn(args, stats)
            except ToolError:
                outcome = "tool_error"
                raise
            except Exception:
                outcome = "internal_error"
                raise
            finally:
                record = {
                    "time": round(started, 3),
                    "tool": name,
                    "ms": round((clock() - started) * 1000, 1),
                    "outcome": outcome,
                    "results": stats.results,
                    "query_chars": stats.query_chars,
                }
                if stats.match:
                    record["match"] = stats.match
                usage_log.write(record)

        return handler

    ctx_args: dict[str, Any] = {
        "conn_factory": conn_factory,
        "enabled": tuple(enabled),
        "db_path": db_path,
        "app_overrides": app_overrides or {},
        "trust_saves": trust_saves,
    }
    if now_ms is not None:
        ctx_args["now_ms"] = now_ms
    ctx = tools.Context(**ctx_args)
    selected = tools.build_tools(ctx, wrap)

    def on_message(method: str, params: dict[str, Any]) -> None:
        """Record connections: which app connected, and with which protocol version. Tool calls are logged
        in more detail by `wrap`; tool-list requests and notifications (Jan sends dozens) aren't logged."""
        if method not in ("initialize", "server/discover"):
            return
        record: dict[str, Any] = {"time": round(clock(), 3), "method": method}
        if method == "initialize":
            client = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            record["client"] = f"{client.get('name', '?')} {client.get('version', '')}".strip()
            record["protocol"] = params.get("protocolVersion")
            ctx.session["client"] = app_label(client)  # for recall_save: "written by a model in Jan 0.8.7"
            # Which MCP features the app supports (names only), e.g. whether it can show the user a
            # question from ChatRecall directly ("elicitation"), for an in-app approval step.
            caps = params.get("capabilities") if isinstance(params.get("capabilities"), dict) else {}
            record["capabilities"] = sorted(
                f"{k}:{','.join(sorted(v))}" if isinstance(v, dict) and v else str(k) for k, v in caps.items()
            )
            ctx.session["capabilities"] = caps
        usage_log.write(record)

    return Server(
        "chatrecall", __version__, selected, instructions=instructions(enabled), on_message=on_message
    )


class Saver(threading.Thread):
    """Keeps the archive up to date in the background while the chat app runs the server.

    Catches up once at start, then checks every ``interval`` seconds. Unchanged chats are skipped by
    their file fingerprints, so a check of hundreds of chats takes milliseconds. Uses its own database
    connection; SQLite's WAL mode lets tool calls read while it writes.

    Several servers (one per chat app) and the service can share the archive, but only the one holding
    the saver lock saves; the others skip saving each round until the holder stops, then take over.
    """

    def __init__(
        self,
        db_path: str | Path,
        jan_dir: str | Path | None = None,
        *,
        lmstudio_dir: str | Path | None = None,
        interval: float = DEFAULT_INTERVAL,
        mirror_deletions: bool = False,
    ) -> None:
        super().__init__(name="chatrecall-saver", daemon=True)
        self.db_path = db_path
        self.overrides = {"jan": jan_dir, "lmstudio": lmstudio_dir}
        self.interval = interval
        self.mirror_deletions = mirror_deletions
        self.stop_event = threading.Event()
        self.rounds = 0  # completed checks, for tests and status
        self.lock = SaverLock(lock_path(db_path))
        self._waiting_reported = False

    def run(self) -> None:
        try:
            conn = open_database(self.db_path)
        except Exception:
            log.exception("automatic saving is off: could not open the archive")
            return
        try:
            archive = Archive(conn)
            missing: set[str] = set()  # apps already reported as not found
            while not self.stop_event.is_set():
                if not self._have_lock():
                    self.rounds += 1
                    self.stop_event.wait(self.interval)
                    continue
                for found in apps.locate(self.overrides):
                    label = found.app.label
                    if found.data_dir is None:
                        if found.app.name not in missing:
                            log.info("%s's chats weren't found; will keep looking", label)
                            missing.add(found.app.name)
                        continue
                    missing.discard(found.app.name)
                    self._sync(archive, found.app, found.data_dir)
                self._refresh_copies(conn)
                self.rounds += 1
                self.stop_event.wait(self.interval)
        finally:
            self.lock.release()
            conn.close()

    def _have_lock(self) -> bool:
        if self.lock.held:
            return True
        try:
            got = self.lock.try_acquire()
        except OSError:
            log.exception("couldn't use the saver lock; will retry")
            return False
        if got:
            if self._waiting_reported:
                log.info("the other ChatRecall stopped saving; this one saves now")
            self._waiting_reported = False
            return True
        if not self._waiting_reported:
            log.info(
                "another ChatRecall is already saving chats; this one answers tools and takes over if it stops"
            )
            self._waiting_reported = True
        return False

    def _sync(self, archive: Archive, app: apps.App, data_dir: Path) -> None:
        try:
            report = app.sync(archive, data_dir, mirror_deletions=self.mirror_deletions, record="changes")
        except Exception:  # never let one bad round stop saving
            log.exception("saving %s chats failed; will retry", app.label)
            return
        s = report.summary()
        if s["new"] or s["changed"] or s["deleted"]:
            log.info(
                "saved %s chats: %d new, %d changed, %d deleted (%d messages added)",
                app.label,
                s["new"],
                s["changed"],
                s["deleted"],
                s["messages_added"],
            )

    def _refresh_copies(self, conn: Connection) -> None:
        """Readable copies, if the user turned them on (`chatrecall copies on`)."""
        try:
            done = copies.refresh(conn, copies.folder_for(Path(self.db_path)))
        except Exception:  # never let the copies stop saving
            log.exception("updating the readable copies failed; will retry")
            return
        if done.written or done.removed:
            log.info("readable copies: %d written, %d removed", done.written, done.removed)

    def stop(self, timeout: float = 10.0) -> None:
        self.stop_event.set()
        self.join(timeout)


def run_service(
    db_path: str | Path,
    *,
    jan_dir: str | Path | None = None,
    lmstudio_dir: str | Path | None = None,
    interval: float = DEFAULT_INTERVAL,
    mirror_deletions: bool = False,
    stop: threading.Event | None = None,
) -> int:
    """Save chats in the background with no chat app involved, until stopped (Ctrl-C, or SIGTERM from the
    OS's service manager). The same saving the MCP server does, without the MCP part."""
    import signal

    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s chatrecall: %(message)s")
    open_database(db_path).close()  # creates or upgrades the archive before the saver opens it
    stop = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
    saver = Saver(
        db_path, jan_dir, lmstudio_dir=lmstudio_dir, interval=interval, mirror_deletions=mirror_deletions
    )
    saver.start()
    log.info("service started (pid %d): saving every %gs", os.getpid(), interval)
    while not stop.wait(1.0):
        if not saver.is_alive():  # it only stops on its own if the archive can't be opened
            log.error("saving stopped unexpectedly")
            return 1
    saver.stop()
    log.info("service stopped")
    return 0


def run(
    db_path: str | Path,
    *,
    enabled: Sequence[str] = tools.ALL_TOOLS,
    usage_log_path: Path | None = None,
    sync: bool = True,
    jan_dir: str | Path | None = None,
    lmstudio_dir: str | Path | None = None,
    interval: float = DEFAULT_INTERVAL,
    mirror_deletions: bool = False,
    trust_saves: bool = False,
) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="chatrecall: %(message)s")
    conn = open_database(db_path)  # also creates the database before the saver opens it
    saver = (
        Saver(
            db_path, jan_dir, lmstudio_dir=lmstudio_dir, interval=interval, mirror_deletions=mirror_deletions
        )
        if sync
        else None
    )
    try:
        server = build_server(
            lambda: conn,
            enabled=enabled,
            usage_log=UsageLog(usage_log_path),
            db_path=Path(db_path),
            app_overrides={"jan": jan_dir, "lmstudio": lmstudio_dir},
            trust_saves=trust_saves,
        )
        if saver is not None:
            saver.start()
        log.info(
            "MCP server ready (tools: %s; automatic saving %s)",
            ", ".join(server.tools) or "none",
            f"every {interval:g}s" if saver else "off",
        )
        server.serve()
    finally:
        if saver is not None:
            saver.stop()
        conn.close()
    return 0
