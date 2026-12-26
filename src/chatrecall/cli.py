# SPDX-License-Identifier: AGPL-3.0-only
"""The ``chatrecall`` command.

    chatrecall sync                  import new or changed chats from Jan and LM Studio
    chatrecall search WORDS          keyword search across every archived chat
    chatrecall list                  one line per chat
    chatrecall show ID               print one chat
    chatrecall export ID --format md export chats as Markdown, JSON or JSONL
    chatrecall status                where the archive is and what's in it
    chatrecall delete ID             permanently delete one chat from the archive
    chatrecall restore [ID]          let a chat you deleted be saved again (no ID: list them)
    chatrecall context TOPIC         a memory package to paste into any chat (--copy: to the clipboard)
    chatrecall package save NAME     save a memory package (also: list, show, export, approve, delete)
    chatrecall copies on             keep a readable Markdown copy of every chat (off: stop; status)
    chatrecall where                 where your data is saved and where chats are read from
    chatrecall config show           settings and where each value comes from (also: set, unset)
    chatrecall open                  open the data folder in Finder / Explorer / your file manager
    chatrecall mcp                   run as an MCP server (started by a chat app, not by hand)
    chatrecall mcp-config jan        print the entry to add in a chat app's MCP settings

Everything except ``sync`` and ``mcp`` reads only ChatRecall's own database. ``sync`` reads the chat apps'
files and never writes to them. Error messages never include chat text.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

from chatrecall import __version__, _core
from chatrecall.core import SCHEMA_VERSION, Archive, open_database, search
from chatrecall.core import settings as settings_mod
from chatrecall.core.database import DatabaseError
from chatrecall.core.models import StoredConversation, is_incognito
from chatrecall.export import FORMATS, ROLE_NAMES, app_name, conversation_record, filename, render
from chatrecall.importers import apps


class CommandError(Exception):
    """A problem to report to the user in one line (exit code 1)."""


# ---------------------------------------------------------------------------------------------- helpers
def _local(ms: int | None) -> str:
    if ms is None:
        return "-"
    return datetime.fromtimestamp(ms / 1000).astimezone().strftime("%Y-%m-%d %H:%M")


def _short(source_id: str) -> str:
    return source_id[:8]


def _title(conv: StoredConversation) -> str:
    return conv.title or "(untitled)"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _resolved(args: argparse.Namespace) -> settings_mod.Resolved:
    """The values in effect for this command: its options, then CHATRECALL_HOME, the settings file, defaults."""
    cached = getattr(args, "_resolved", None)
    if cached is not None:
        return cached
    try:
        loaded = settings_mod.load(getattr(args, "settings_path", None))
    except settings_mod.SettingsError as e:
        raise CommandError(str(e)) from None
    if loaded.unknown_keys:
        print(
            f"chatrecall: note: the settings file {loaded.path} has settings this version doesn't use"
            f" ({', '.join(loaded.unknown_keys)}); they are kept.",
            file=sys.stderr,
        )
    interval = getattr(args, "interval", None)
    if interval is not None and interval < settings_mod.MIN_INTERVAL:
        raise CommandError("--interval must be at least 1 second.")
    resolved = settings_mod.resolve(
        loaded,
        db=getattr(args, "db", None),
        jan_dir=getattr(args, "jan_dir", None),
        lmstudio_dir=getattr(args, "lmstudio_dir", None),
        interval=interval,
        mirror_deletions=bool(getattr(args, "mirror_deletions", False)),
    )
    args._resolved = resolved
    return resolved


def _db_path(args: argparse.Namespace) -> Path:
    return _resolved(args).db_path


@contextmanager
def _open(args: argparse.Namespace) -> Iterator[Archive]:
    try:
        conn = open_database(_db_path(args))
    except DatabaseError as e:
        raise CommandError(str(e)) from None
    try:
        yield Archive(conn)
    finally:
        conn.close()


def _resolve(archive: Archive, ref: str) -> StoredConversation:
    matches = archive.find_conversations(ref)
    if not matches:
        raise CommandError(f"No chat matches {ref!r}. Run `chatrecall list` to see IDs.")
    if len(matches) > 1:
        options = ", ".join(f"{c.id} ({app_name(c.source)} {_short(c.source_id)})" for c in matches[:10])
        raise CommandError(f"{ref!r} matches {len(matches)} chats: {options}. Use a longer ID.")
    return matches[0]


def _out(text: str = "") -> None:
    print(text)


# ---------------------------------------------------------------------------------------------- commands
def _overrides(args: argparse.Namespace) -> dict[str, Path | None]:
    return _resolved(args).overrides


def cmd_sync(args: argparse.Namespace) -> int:
    only = None if args.app == "all" else args.app
    found = [f for f in apps.locate(_overrides(args)) if only is None or f.app.name == only]
    for f in found:  # an explicit folder that holds no chats is a mistake worth stopping for
        override = _overrides(args).get(f.app.name)
        if override and f.data_dir is None:
            raise CommandError(f"No {f.app.label} chats found in {override}.")
    if not any(f.data_dir for f in found):
        names = " or ".join(f.app.label for f in found)
        options = " or ".join(f"{f.app.option} PATH" for f in found)
        raise CommandError(f"No {names} chats were found. If they're stored elsewhere, pass {options}.")

    with _open(args) as archive:
        for f in found:
            label = f.app.label
            if f.data_dir is None:
                _out(f"{label}: not found on this computer (skipped)")
                continue
            mirror = _resolved(args).mirror_deletions
            report = f.app.sync(archive, f.data_dir, full=args.full, mirror_deletions=mirror)
            s = report.summary()
            _out(f"{label} ({f.data_dir}, found via {f.found_by})")
            _out(
                f"  {_plural(s['checked'], 'chat')} checked: {s['new']} new, {s['changed']} changed, "
                f"{s['unchanged']} unchanged, {s['skipped']} skipped"
            )
            _out(
                f"  Messages: {s['messages_added']} added, {s['messages_revised']} revised, "
                f"{s['messages_restored']} restored, {s['messages_superseded']} no longer in {label} (kept)"
            )
            if s["deleted"]:
                kept = "also deleted from the archive" if mirror else "kept in the archive"
                _out(f"  {_plural(s['deleted'], 'chat')} deleted in {label} ({kept})")
            if s["forgotten"]:
                _out(
                    f"  {_plural(s['forgotten'], 'chat')} you deleted from the archive not saved again (see `restore`)"
                )
            for t in report.chats:
                if t.status == "skipped":
                    _out(f"  Skipped {_short(t.source_id)}: {t.reason}. It will be retried on the next sync.")
            if report.deletion_guard:
                _out(f"  {label}'s chat folder is missing or empty, so no chats were marked as deleted.")
        _refresh_copies(archive, args, verbose=True)
        return 0


def _refresh_copies(archive: Archive, args: argparse.Namespace, *, verbose: bool = False) -> None:
    from chatrecall import copies

    try:
        done = copies.refresh(archive.conn, copies.folder_for(_db_path(args)))
    except OSError as e:
        raise CommandError(f"Couldn't update the readable copies: {e}") from None
    if verbose and (done.written or done.removed):
        _out(f"Readable copies: {done.written} written, {done.removed} removed")
    if verbose and done.failed:
        _out(f"Couldn't remove {done.failed} readable copies of deleted chats; the next sync tries again.")


def cmd_list(args: argparse.Namespace) -> int:
    with _open(args) as archive:
        rows = archive.summaries(source=args.source, deleted_only=args.deleted)
        if args.json:
            _out(
                json.dumps(
                    [
                        {
                            "id": r.conversation.id,
                            "source": r.conversation.source,
                            "source_id": r.conversation.source_id,
                            "title": r.conversation.title,
                            "messages": r.message_count,
                            "updated_at": r.conversation.updated_at,
                            "deleted_in_app": r.conversation.source_deleted_at is not None,
                            "incognito": is_incognito(r.conversation.title),
                        }
                        for r in rows
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if not rows:
            _out(
                "No chats archived yet. Run `chatrecall sync` first."
                if not args.deleted
                else "No deleted chats."
            )
            return 0
        _out(f"{'ID':>4}  {'APP':<9}  {'MSGS':>4}  {'UPDATED':<16}  TITLE")
        for r in rows:
            c = r.conversation
            mark = "  [deleted in app]" if c.source_deleted_at else ""
            mark += "  [incognito: hidden from recall]" if is_incognito(c.title) else ""
            updated = _local(c.updated_at or c.created_at or c.first_seen_at)
            _out(
                f"{c.id:>4}  {app_name(c.source):<9}  {r.message_count:>4}  {updated:<16}  {_title(c)}{mark}"
            )
        return 0


def cmd_search(args: argparse.Namespace) -> int:
    text = " ".join(args.query)
    with _open(args) as archive:
        hits = search(
            archive.conn,
            text,
            source=args.source,
            include_superseded=args.all_revisions,
            include_thinking=args.thinking,
            limit=args.limit,
        )
        if args.json:
            _out(
                json.dumps(
                    [
                        {
                            "conversation_id": h.conversation_id,
                            "source": h.source,
                            "source_id": h.source_id,
                            "title": h.conversation_title,
                            "role": h.role,
                            "position": h.position,
                            "snippet": h.snippet,
                            "score": round(h.score, 4),
                            "current": h.is_current,
                            "created_at": h.created_at,
                        }
                        for h in hits
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if not hits:
            _out("No matches.")
            return 0
        for h in hits:
            old = " · earlier version" if not h.is_current else ""
            shown = h.created_at or h.chat_time
            when = f" · {_local(shown)}" if shown else ""
            _out(
                f"[{h.conversation_id}] {h.conversation_title or '(untitled)'} · {app_name(h.source)}"
                f" · {ROLE_NAMES.get(h.role, h.role)}{when}{old}"
            )
            _out(f"    {' '.join(h.snippet.split())}")
        noun = "match" if len(hits) == 1 else "matches"
        _out(f"\n{len(hits)} {noun}. Use `chatrecall show ID` to read a chat.")
        return 0


def cmd_delete(args: argparse.Namespace) -> int:
    from chatrecall import copies, leftovers, packages, where

    with _open(args) as archive:
        conv = _resolve(archive, args.ref)
        count = len(archive.messages(conv.id, include_superseded=True))
        what = f'chat {conv.id} "{_title(conv)}" ({app_name(conv.source)}, {_plural(count, "message")})'
        if not args.yes:
            if not sys.stdin.isatty():
                raise CommandError("Deleting needs confirmation: run it in a terminal, or add --yes.")
            print(f"Permanently delete {what} from the archive? This can't be undone.")
            # Frazy's chats live only in the archive.
            if conv.source_deleted_at is None and conv.source != "frazy":
                print(
                    f"(It's still in {app_name(conv.source)}. ChatRecall won't save it again unless you restore it.)"
                )
            if input("Type yes to delete: ").strip().lower() != "yes":
                _out("Nothing deleted.")
                return 1
        folder = copies.folder_for(_db_path(args))
        archive.delete_conversation(conv.id, forget=True)
        failed, erased = 0, False
        try:
            _, failed = copies.prune(archive.conn, folder)  # its readable copy goes too, on or off
        finally:
            erased = archive.erase_leftovers()  # always, and last: the copy's row held the title
        _out(f"Deleted {what}.")
        _out(f"It won't be saved again. To allow that: `chatrecall restore {conv.id}`.")
        problems = []
        if failed:
            problems.append("its readable copy couldn't be removed (the next sync tries again)")
        if not erased:
            problems.append(
                "deleted text may still be in the database files, because another program was reading them."
                " Close Jan and LM Studio, then run `chatrecall erase`"
            )
        left = leftovers.find([folder, where.exports_folder(_db_path(args))], conv.source, conv.source_id)
        tracked = {folder / r[0] for r in archive.conn.execute("SELECT path FROM readable_copies")}
        files = [p for p in left.files if p not in tracked]
        if files:
            _out(f"{_plural(len(files), 'file')} still {'holds' if len(files) == 1 else 'hold'} this chat:")
            for p in files:
                _out(f"  {p}")
            remove = args.files
            if not args.yes and not remove:
                with suppress(EOFError):  # Ctrl-D: keep them
                    remove = input("Delete them too? Type yes to delete: ").strip().lower() == "yes"
            if remove:
                for p in files:
                    try:
                        p.unlink()
                    except OSError as e:
                        problems.append(f"{p} couldn't be deleted ({e.strerror or 'error'})")
                _out("Deleted them." if not problems else "Some couldn't be deleted.")
            else:
                _out("They were kept. Delete them yourself if you want the chat gone completely.")
        for p in left.shared:
            _out(f"Kept {p}: it also holds other chats.")
        for p in left.unreadable:
            _out(f"Couldn't check {p}.")
        quoting = [p.name for p in packages.all_packages(archive.conn) if conv.id in p.sources]
        if quoting:
            _out("Saved packages built from this chat may still quote it: " + ", ".join(quoting))
            _out("  (`chatrecall package delete NAME` removes one.)")
        if problems:
            raise CommandError("The chat was deleted, but " + "; and ".join(problems) + ".")
        return 0


def cmd_erase(args: argparse.Namespace) -> int:
    with _open(args) as archive:
        if not archive.erase_leftovers():
            raise CommandError(
                "Another program is reading the archive. Close Jan and LM Studio and try again."
            )
        _out("Deleted text has been erased from the database files.")
        return 0


def cmd_restore(args: argparse.Namespace) -> int:
    with _open(args) as archive:
        if args.id is None:
            rows = archive.forgotten()
            for r in rows:
                _out(
                    f"{r['conversation_id']}  {app_name(r['source'])} chat {_short(r['source_id'])},"
                    f" deleted {_local(r['deleted_at'])}"
                )
            _out("`chatrecall restore ID` lets one be saved again." if rows else "No deleted chats.")
            return 0
        if not archive.restore(args.id):
            raise CommandError(f"No deleted chat had ID {args.id}. Run `chatrecall restore` to see them.")
        _out("The next sync will save it again if its app still has it, under a new ID.")
        return 0


def cmd_show(args: argparse.Namespace) -> int:
    with _open(args) as archive:
        conv = _resolve(archive, args.ref)
        rec = conversation_record(archive, conv, include_revisions=args.revisions)
        if args.json:
            _out(json.dumps(rec, ensure_ascii=False, indent=2))
            return 0
        _out(_title(conv))
        details = [f"{app_name(conv.source)} chat {conv.source_id}", f"ChatRecall ID {conv.id}"]
        if conv.model:
            details.append(conv.model)
        details.append(f"created {_local(conv.created_at)}")
        _out(" · ".join(details))
        if is_incognito(conv.title):
            _out(
                "Local incognito mode: saved here, but hidden from recall (rename it in the app to switch off)"
            )
        if conv.source_deleted_at:
            _out(
                f"Deleted in {app_name(conv.source)} on {_local(conv.source_deleted_at)}; kept in the archive."
            )
        if conv.system_prompt:
            _out(f"System prompt: {conv.system_prompt}")
        messages = archive.messages(conv.id, include_superseded=args.revisions)
        if args.revisions:
            messages.sort(key=lambda m: (m.position, m.key, m.revision))
        for m in messages:
            label = ROLE_NAMES.get(m.role, m.role)
            when = f" · {_local(m.created_at)}" if m.created_at else ""
            old = f" · earlier version, replaced {_local(m.superseded_at)}" if m.superseded_at else ""
            _out(f"\n── {label}{when}{old}")
            if m.thinking:
                _out(f"(thinking) {m.thinking}")
            _out(m.content)
        return 0


def cmd_export(args: argparse.Namespace) -> int:
    if not args.refs and not args.all:
        raise CommandError("Name the chats to export (e.g. `chatrecall export 3 5`) or pass --all.")
    if args.refs and args.all:
        raise CommandError("Pass chat IDs or --all, not both.")
    with _open(args) as archive:
        if args.all:
            convs = [s.conversation for s in archive.summaries(source=args.source)]
        else:
            seen: set[int] = set()
            convs = []
            for ref in args.refs:
                conv = _resolve(archive, ref)
                if conv.id not in seen:
                    seen.add(conv.id)
                    convs.append(conv)
        records = [conversation_record(archive, c, include_revisions=args.revisions) for c in convs]
        now = archive.clock()

        if args.output is None:
            sys.stdout.write(render(records, args.format, exported_at=now))
            return 0

        out = Path(args.output).expanduser()
        if out.is_dir():
            written = []
            for rec in records:
                target = out / filename(rec, args.format)
                if target.exists() and not args.force:
                    raise CommandError(f"{target} already exists. Pass --force to overwrite.")
                target.write_text(render([rec], args.format, exported_at=now), encoding="utf-8", newline="\n")
                written.append(target)
            print(f"Exported {_plural(len(written), 'chat')} to {out}", file=sys.stderr)
            return 0
        if out.exists() and not args.force:
            raise CommandError(f"{out} already exists. Pass --force to overwrite, or give a folder.")
        if not out.parent.is_dir():
            raise CommandError(f"Folder {out.parent} doesn't exist.")
        out.write_text(render(records, args.format, exported_at=now), encoding="utf-8", newline="\n")
        print(f"Exported {_plural(len(records), 'chat')} to {out}", file=sys.stderr)
        return 0


def cmd_status(args: argparse.Namespace) -> int:
    path = _db_path(args)
    if not path.exists():
        _out(f"Archive: {path} (not created yet; run `chatrecall sync`)")
        return 0
    with _open(args) as archive:
        s = archive.stats()
        files = [path, Path(f"{path}-wal"), Path(f"{path}-shm")]
        size_mb = sum(f.stat().st_size for f in files if f.is_file()) / 1e6
        _out(f"Archive: {path} ({size_mb:.1f} MB, schema v{SCHEMA_VERSION})")
        _out(
            f"  {_plural(s['conversations'], 'chat')} ({s['source_deleted_conversations']} deleted in their app), "
            f"{_plural(s['messages'], 'message')}, {_plural(s['superseded_messages'], 'earlier version')}"
        )
        runs = archive.last_sync_runs()
        if not runs:
            _out("  Never synced.")
        for source, run in runs.items():
            changes = run.summary.get("messages_added", 0) + run.summary.get("messages_revised", 0)
            _out(
                f"  Last {app_name(source)} sync: {_local(run.finished_at)} ({_plural(changes, 'new message')})"
            )
        return 0


def _change_item(
    archive: Archive, kind: str, action: str, local_id: int | None, chat_id: int | None, count: int
) -> str:
    """What a change (or a run of them) was about, named as it is here now; the log itself holds no text."""
    if kind == "package":
        from chatrecall import packages

        if local_id is None:
            return "a package" if action == "deleted" else "a package that's since been deleted"
        pkg = packages.get(archive.conn, str(local_id))
        return f"package {pkg.name!r}" if pkg else f"package {local_id}"
    if chat_id is None:
        chat = "a chat" if action == "deleted" else "a chat that's since been deleted"
    else:
        conv = archive.get_conversation_by_id(chat_id)
        chat = f"chat {chat_id} ({_title(conv)})" if conv else f"chat {chat_id}"
    if kind == "chat":
        return chat
    return f"{_plural(count, 'message')} in {chat}"


def cmd_changes(args: argparse.Namespace) -> int:
    with _open(args) as archive:
        rows = archive.changes(args.since)
        if args.json:
            _out(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
            return 0
        _out(f"This device: {archive.device_id()}")
        if not rows:
            _out(
                "No changes since the change log began."
                if args.since == 0
                else f"No changes after {args.since}."
            )
            return 0
        # Consecutive message rows for the same chat and action are one line (a sync adds many messages).
        groups: list[list] = []
        for r in rows:
            key = (r["kind"], r["chat"], r["action"], r["device"])
            if groups and groups[-1][0] == key and r["kind"] == "message":
                groups[-1][1].append(r)
            else:
                groups.append([key, [r]])
        for (kind, _, action, device), group in groups:
            first, last = group[0], group[-1]
            span = f"{first['id']}" if first is last else f"{first['id']}-{last['id']}"
            what = _change_item(archive, kind, action, first["local_id"], first["chat_id"], len(group))
            other = "" if device == archive.device_id() else f" (on device {device[:8]})"
            _out(f"{span:>9}  {_local(first['at'])}  {action} {what}{other}")
        _out(
            f"Newest change: {rows[-1]['id']}. `chatrecall changes --since {rows[-1]['id']}` shows what comes after."
        )
        return 0


def cmd_context(args: argparse.Namespace) -> int:
    from chatrecall import context, where

    topic = " ".join(args.topic).strip()
    with _open(args) as archive:
        pkg = context.build_package(archive.conn, topic, budget=args.budget, app=args.app)
    if pkg.empty:
        raise CommandError(pkg.text)
    if not args.copy:
        _out(pkg.text.rstrip())
        return 0
    try:
        used = where.copy_to_clipboard(pkg.text)
    except OSError as e:
        _out(pkg.text.rstrip())
        raise CommandError(
            f"Couldn't copy to the clipboard ({e}); the package is printed above instead."
        ) from None
    noun = "chat" if len(pkg.chats) == 1 else "chats"
    print(
        f"Copied a memory package for {topic!r} to the clipboard ({used}): about {pkg.tokens} tokens from "
        f"{len(pkg.chats)} {noun}. Paste it into any chat.",
        file=sys.stderr,
    )
    return 0


def _package_line(p) -> str:
    from chatrecall.context import tokens

    status = "yours" if p.origin == "user" else ("model, approved" if p.trusted else "model, NOT CHECKED")
    return f"{p.name}  ({status}; about {tokens(p.body)} tokens; updated {_local(p.updated_at)})"


def cmd_package(args: argparse.Namespace) -> int:
    from chatrecall import context, packages

    with _open(args) as archive:
        conn = archive.conn
        try:
            if args.action == "save":
                name = " ".join(args.name)
                if args.from_file:
                    path = Path(args.from_file).expanduser()
                    try:
                        body, sources = path.read_text(encoding="utf-8"), []
                    except (OSError, UnicodeDecodeError) as e:
                        raise CommandError(f"Couldn't read {path}: {e}") from None
                    topic = args.topic or name
                else:
                    topic = args.topic or name
                    built = context.build_package(conn, topic, budget=args.budget, include_saved=False)
                    if built.empty:
                        raise CommandError(built.text)
                    body, sources = built.text, built.chats
                saved = packages.save_user(conn, name, body, topic=topic, sources=sources, replace=args.force)
                _out(f"Saved {_package_line(saved)}")
                _out(f'It comes first whenever a recall about "{topic}" happens.')
            elif args.action == "list":
                rows = packages.all_packages(conn)
                if args.json:
                    _out(json.dumps([packages.as_dict(p) for p in rows], indent=2))
                elif not rows:
                    _out("No saved packages. Save one with `chatrecall package save NAME`.")
                else:
                    for p in rows:
                        _out(_package_line(p))
                    waiting = sum(1 for p in rows if not p.trusted)
                    if waiting:
                        _out(
                            f"\n{waiting} written by a model and not checked yet: review with `chatrecall package show"
                            " NAME`, then `chatrecall package approve NAME` (or `delete`)."
                        )
            elif args.action == "show":
                p = _get_package(conn, args.name)
                _out(f"{p.name}: {p.label()}")
                if p.topic and not normalize_eq(p.topic, p.name):
                    _out(f"Topic: {p.topic}")
                if p.sources:
                    _out("From chats: " + ", ".join(map(str, p.sources)))
                _out()
                _out(p.body.rstrip())
            elif args.action == "export":
                p = _get_package(conn, args.name)
                text = f"# {p.name}\n\n_{p.label()}_\n\n{p.body.rstrip()}\n"
                if not args.output:
                    _out(text.rstrip())
                    return 0
                out = Path(args.output).expanduser()
                if out.is_dir():
                    out = out / (("-".join(p.key.split()) or "package") + ".md")
                if out.exists() and not args.force:
                    raise CommandError(f"{out} already exists. Use --force to overwrite it.")
                out.write_text(text, encoding="utf-8")
                _out(f"Wrote {out}")
            elif args.action == "approve":
                p = packages.approve(conn, " ".join(args.name))
                _out(f"Approved {_package_line(p)}")
                _out("It now comes first whenever a recall about its topic happens.")
            elif args.action == "delete":
                p = _get_package(conn, args.name)
                if not args.yes:
                    if not sys.stdin.isatty():
                        raise CommandError("Deleting needs confirmation: run it in a terminal, or add --yes.")
                    if (
                        input(f"Permanently delete the package {p.name!r}? Type yes to delete: ")
                        .strip()
                        .lower()
                        != "yes"
                    ):
                        _out("Nothing deleted.")
                        return 1
                packages.delete(conn, p.key)
                _out(f"Deleted the package {p.name!r}.")
        except packages.PackageError as e:
            raise CommandError(str(e)) from None
    return 0


def normalize_eq(a: str, b: str) -> bool:
    from chatrecall.packages import normalize

    return normalize(a) == normalize(b)


def _get_package(conn, name_parts):
    from chatrecall import packages

    ref = " ".join(name_parts)
    p = packages.get(conn, ref)
    if p is None:
        raise CommandError(f"No saved package matches {ref!r}. Run `chatrecall package list` to see them.")
    return p


def cmd_where(args: argparse.Namespace) -> int:
    from chatrecall import where

    path = _db_path(args)
    if path.exists():
        with _open(args) as archive:
            info = where.describe(path, archive.conn, _overrides(args))
    else:
        info = where.describe(path, None, _overrides(args))
    if args.json:
        _out(
            json.dumps(
                {
                    "folder": str(info.folder),
                    "archive": str(info.archive),
                    "archive_bytes": info.archive_bytes,
                    "usage_log": str(info.usage_log) if info.usage_log_bytes is not None else None,
                    "readable_copies": {
                        "on": info.copies_on,
                        "folder": str(info.copies_folder),
                        "files": info.copies_files,
                    },
                    "exports": {"folder": str(info.exports_folder), "files": info.exports_files},
                    "settings_file": str(_resolved(args).settings.path),
                    "apps": [
                        {
                            "app": a.name,
                            "reads_from": str(a.reads_from) if a.reads_from else None,
                            "found_by": a.found_by,
                            "chats": a.chats,
                            "messages": a.messages,
                            "deleted_in_app": a.deleted_in_app,
                            "last_save": a.last_save,
                        }
                        for a in info.apps
                    ],
                },
                indent=2,
            )
        )
        return 0
    _out(where.as_text(info))
    _out(f"  Settings file: {_resolved(args).settings.path} (see `chatrecall config show`)")
    if not path.exists():
        _out("\n(The archive file doesn't exist yet: run `chatrecall sync`.)")
    return 0


def cmd_copies(args: argparse.Namespace) -> int:
    from chatrecall import copies

    folder = copies.folder_for(_db_path(args))
    with _open(args) as archive:
        conn = archive.conn
        try:
            if args.action == "on":
                done = copies.turn_on(conn, folder)
                _out(f"Readable copies are on: {_plural(done.total, 'chat')} in {folder}")
                _out("  One Markdown file per chat, in a folder per app, updated whenever ChatRecall saves")
                _out("  (every 5 seconds while Jan or LM Studio runs it, and on `chatrecall sync`).")
                _out(
                    "  Incognito chats are included: they're your files. The folder is kept out of Spotlight."
                )
                _out("  `chatrecall open` shows the folder; `chatrecall copies off` stops updating them.")
            elif args.action == "off":
                files = copies.count_ours(conn, folder)
                if args.remove and files and not args.yes:
                    if not sys.stdin.isatty():
                        raise CommandError(
                            "Removing the copies needs confirmation: run it in a terminal, or add --yes."
                        )
                    print(
                        f"Delete the {files} readable {'copy' if files == 1 else 'copies'} ChatRecall wrote in {folder}?"
                    )
                    print(
                        "Your archive keeps every chat; only these Markdown files go. Other files are left alone."
                    )
                    if input("Type yes to delete: ").strip().lower() != "yes":
                        _out(
                            "Nothing deleted; copies are still on."
                            if copies.is_on(conn)
                            else "Nothing deleted."
                        )
                        return 1
                removed = copies.turn_off(conn, folder, remove=args.remove)
                if args.remove:
                    _out(f"Readable copies are off, and {_plural(removed, 'file')} removed.")
                else:
                    _out(
                        f"Readable copies are off. The {_plural(files, 'file')} in {folder} stay as they are"
                    )
                    _out("  (no longer updated). `chatrecall copies off --remove` deletes them.")
            else:  # status
                on, files = copies.describe_state(conn, folder)
                _out(f"Readable copies: {'on' if on else 'off'}; {_plural(files, 'file')} in {folder}")
                if not on:
                    _out("  `chatrecall copies on` keeps a Markdown file of every chat there.")
        except OSError as e:
            raise CommandError(f"Couldn't update the readable copies: {e}") from None
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    from chatrecall import where

    folder = _db_path(args).parent
    if not folder.is_dir():
        raise CommandError(f"{folder} doesn't exist yet: run `chatrecall sync` first.")
    try:
        where.open_folder(folder)
    except (OSError, subprocess.CalledProcessError) as e:
        raise CommandError(f"Couldn't open {folder} ({e}). You can open it yourself.") from None
    _out(f"Opened {folder}")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from chatrecall.mcp import server, tools

    enabled = tools.ALL_TOOLS
    if args.tools is not None:
        enabled = tuple(t.strip() for t in args.tools.split(",") if t.strip())
        unknown = [t for t in enabled if t not in tools.KNOWN_TOOLS]
        if unknown:
            raise CommandError(
                f"Unknown tool(s): {', '.join(unknown)}. Available: {', '.join(tools.KNOWN_TOOLS)}"
            )
    r = _resolved(args)
    usage_log = r.db_path.parent / "logs" / "mcp-usage.jsonl" if args.usage_log else None
    try:
        return server.run(
            r.db_path,
            enabled=enabled,
            usage_log_path=usage_log,
            sync=not args.no_sync,
            jan_dir=r.jan_folder,
            lmstudio_dir=r.lmstudio_folder,
            interval=r.interval,
            mirror_deletions=r.mirror_deletions,
            trust_saves=args.trust_saves,
        )
    except DatabaseError as e:
        raise CommandError(str(e)) from None


# Names people type (`config set jan-folder ...`) and the settings file's keys.
CONFIG_KEYS = {
    "data-folder": "data_folder",
    "jan-folder": "jan_folder",
    "lmstudio-folder": "lmstudio_folder",
    "interval": "interval",
    "mirror-deletions": "mirror_deletions",
}
_ON = {"on", "true", "yes", "1"}
_OFF = {"off", "false", "no", "0"}


def _config_key(name: str) -> str:
    key = CONFIG_KEYS.get(name) or (name if name in CONFIG_KEYS.values() else None)
    if key is None:
        raise CommandError(f"Unknown setting {name!r}. Settings: {', '.join(CONFIG_KEYS)}.")
    return key


def _config_value(key: str, raw: str) -> object:
    if key in ("jan_folder", "lmstudio_folder"):
        app = apps.APPS["jan" if key == "jan_folder" else "lmstudio"]
        folder = Path(raw).expanduser().resolve()
        if app.find(folder) is None:
            raise CommandError(f"No {app.label} chats found in {folder}, so it wasn't saved.")
        return folder
    if key == "interval":
        try:
            return settings_mod.parse_interval(raw)
        except (TypeError, ValueError):
            raise CommandError("interval must be a number of seconds, at least 1.") from None
    word = raw.strip().lower()
    if word in _ON | _OFF:
        return word in _ON
    raise CommandError("mirror-deletions must be on or off.")


def _shown(key: str, value: object) -> str:
    if key == "interval":
        return f"{value:g} s"
    if key == "mirror_deletions":
        return "on" if value else "off"
    return str(value)


def cmd_config(args: argparse.Namespace) -> int:
    r = _resolved(args)
    s = r.settings
    if args.action == "show":
        found = {f.app.name: f for f in apps.locate(r.overrides)}
        rows: list[tuple[str, object, str]] = [("data_folder", r.db_path.parent, r.db_from)]
        for key, app in (("jan_folder", "jan"), ("lmstudio_folder", "lmstudio")):
            if s.get(key) is not None and getattr(args, f"{app}_dir", None) is None:
                rows.append((key, s.get(key), "settings file"))
            else:
                f = found[app]
                rows.append((key, f.data_dir, f"found by {f.found_by}" if f.data_dir else "not found"))
        rows.append(("interval", r.interval, r.interval_from))
        rows.append(("mirror_deletions", r.mirror_deletions, r.mirror_from))
        if args.json:
            values = {k: {"value": str(v) if isinstance(v, Path) else v, "from": src} for k, v, src in rows}
            _out(json.dumps({"settings_file": str(s.path), "exists": s.exists, "values": values}, indent=2))
            return 0
        _out(
            f"Settings file: {s.path}"
            + ("" if s.exists else " (not created yet: every value is the default)")
        )
        names = {v: k for k, v in CONFIG_KEYS.items()}
        for key, value, src in rows:
            text = "-" if value is None else _shown(key, value)
            _out(f"  {names[key]:<17} {text}  ({src})")
        _out("Which tools each chat app offers, and --trust-saves, are set in that app's MCP settings.")
        return 0

    key = _config_key(args.key)
    if key == "data_folder":
        if args.action == "set":  # changing the data folder moves the archive there
            return _move_data_folder(args, args.value, yes=False, remove_old=None)
        raise CommandError(
            "The data folder isn't changed by removing the setting: the archive would be left behind. To go back"
            f" to the default folder, move there: `chatrecall move {_core.data_folder_default()}`."
        )
    if args.action == "set":
        setattr(s, key, _config_value(key, args.value))
    elif s.get(key) is None:
        _out(f"{args.key} isn't set in the settings file; nothing to change.")
        return 0
    else:
        setattr(s, key, None)
    try:
        settings_mod.save(s)
    except settings_mod.SettingsError as e:
        raise CommandError(str(e)) from None
    except OSError as e:
        raise CommandError(f"Couldn't write {s.path} ({e.__class__.__name__}).") from None
    if args.action == "set":
        _out(f"Saved {args.key} = {_shown(key, s.get(key))} in {s.path}")
    else:
        _out(f"Removed {args.key} from {s.path}; the default applies again.")
    _out(
        "ChatRecall reads its settings when it starts: restart it in your chat apps (and the service) to use this."
    )
    return 0


# ---------------------------------------------------------------------------------------------- move
_STAGES = {
    "copying archive": "Copying the archive…",
    "copying files": "Copying readable copies, exports and logs…",
    "checking": "Checking the copy against the original…",
    "switching": "Switching over…",
}


def _size(n: int) -> str:
    return f"{n / 1_048_576:.1f} MB"


def _ask_yes(question: str) -> bool:
    with suppress(EOFError):  # Ctrl-D: no
        return input(f"{question} Type yes to go ahead: ").strip().lower() == "yes"
    return False


def _move_data_folder(args: argparse.Namespace, raw: str, *, yes: bool, remove_old: bool | None) -> int:
    r = _resolved(args)
    if r.db_from in ("--db", "CHATRECALL_HOME"):
        how = "--db" if r.db_from == "--db" else "the CHATRECALL_HOME environment variable"
        raise CommandError(
            f"This archive is chosen by {how}, which overrides the settings file, so moving it wouldn't take"
            f" effect. Run the move without {how}."
        )
    current = r.db_path.parent
    target = Path(raw).expanduser()
    if not target.is_absolute():
        target = Path.cwd() / target
    findings = _core.data_folder_check(current, target)
    refusals = [message for level, _, message in findings if level == "refusal"]
    warnings = [message for level, _, message in findings if level == "warning"]
    if refusals:
        raise CommandError("\n".join(refusals) + "\nNothing was moved.")
    for w in warnings:
        _out(f"Warning: {w}")
    if warnings and not yes:
        if not sys.stdin.isatty():
            raise CommandError("Moving there needs confirmation: run it in a terminal, or add --yes.")
        if not _ask_yes("Move there anyway?"):
            _out("Nothing moved.")
            return 1
    _out(f"Moving your data from {current} to {target}.")
    try:
        report = _core.data_folder_move(
            current,
            target,
            r.settings.path,
            accept_warnings=True,
            progress=lambda stage: _out(f"  {_STAGES.get(stage, stage)}"),
        )
    except _core.MoveError as e:
        raise CommandError(str(e)) from None
    except OSError as e:
        raise CommandError(f"The move stopped ({e.__class__.__name__}: {e}).") from None
    r.settings.data_folder = report["data_folder"]  # what was saved, so this run's view matches the file
    r.settings.exists = True
    _out(
        f"Moved {_plural(report['chats'], 'chat')} and {_plural(report['files'], 'file')}"
        f" ({_size(report['bytes'])}) to {report['to']}. Everything was checked against the original."
    )
    _out(f"The settings file ({r.settings.path}) now points there.")
    _out("Restart ChatRecall in your chat apps (and the service) so they use the new folder.")
    if remove_old is None:
        remove_old = (
            not yes
            and sys.stdin.isatty()
            and _ask_yes(f"Remove the old copy in {current}? It still holds all of your chats.")
        )
    if remove_old:
        return _remove_old_copy(current)
    _out(
        f"The old copy is still in {current}. ChatRecall won't use it again. To remove it:"
        f" `chatrecall move --remove-old-copy {current}`."
    )
    return 0


def _remove_old_copy(folder: Path) -> int:
    try:
        files, size = _core.data_folder_remove_moved(folder)
    except _core.MoveError as e:
        raise CommandError(str(e)) from None
    _out(f"Removed the old copy from {folder} ({_plural(files, 'file')}, {_size(size)}).")
    _out(f"{_core.MOVED_FILENAME} stays there, so nothing starts a new archive in the old folder.")
    return 0


def cmd_move(args: argparse.Namespace) -> int:
    if args.remove_old_copy is not None:
        if args.path is not None:
            raise CommandError("Give either a folder to move to, or --remove-old-copy FOLDER, not both.")
        return _remove_old_copy(Path(args.remove_old_copy).expanduser().absolute())
    if args.path is None:
        raise CommandError("Say where to move your data, e.g. `chatrecall move ~/ChatRecall`.")
    return _move_data_folder(args, args.path, yes=args.yes, remove_old=True if args.remove_old else None)


MCP_SERVER_NAME = "chatrecall"


def mcp_server_entry(app: str, db: str | None = None, python: str | None = None) -> dict:
    """The MCP server entry for ``app``'s config, using this Python so it works from a virtualenv."""
    args = ["-m", "chatrecall"]
    if db:
        args += ["--db", str(Path(db).expanduser().resolve())]
    args.append("mcp")
    entry: dict = {"command": python or sys.executable, "args": args, "env": {}}
    if app == "jan":
        entry["active"] = True
    return entry


def cmd_service(args: argparse.Namespace) -> int:
    from chatrecall.mcp import server

    r = _resolved(args)
    try:
        return server.run_service(
            r.db_path,
            jan_dir=r.jan_folder,
            lmstudio_dir=r.lmstudio_folder,
            interval=r.interval,
            mirror_deletions=r.mirror_deletions,
        )
    except DatabaseError as e:
        raise CommandError(str(e)) from None


def cmd_mcp_config(args: argparse.Namespace) -> int:
    entry = mcp_server_entry(args.app, args.db)
    if args.json:
        _out(json.dumps({"mcpServers": {MCP_SERVER_NAME: entry}}, indent=2))
        return 0
    if args.app == "jan":
        _out("Add ChatRecall in Jan: Settings → MCP Servers → + (add server), then fill in:")
        _out()
        _out(f"  Server name: {MCP_SERVER_NAME}")
        _out(f"  Command:     {entry['command']}")
        _out(f"  Arguments:   {' '.join(entry['args'])}")
        _out("  Environment: (none)")
        _out()
        _out("Or, if Jan offers to paste JSON, use:")
    else:
        _out("Add ChatRecall in LM Studio: Program tab → Install → Edit mcp.json, and merge in:")
    _out()
    _out(json.dumps({"mcpServers": {MCP_SERVER_NAME: entry}}, indent=2))
    _out()
    _out("ChatRecall never edits the app's settings itself. The model also needs tool calling turned on.")
    return 0


# ---------------------------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chatrecall",
        description="Your local LLM chats, saved automatically and recallable from any app.",
    )
    parser.add_argument("--version", action="version", version=f"chatrecall {__version__}")
    parser.add_argument(
        "--db",
        metavar="PATH",
        help="archive database to use (default: the settings file's data folder, else the per-OS one)",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("sync", help="import new or changed chats from Jan and LM Studio")
    p.add_argument(
        "--app", choices=("all", *apps.APPS), default="all", help="which app to sync (default: all found)"
    )
    p.add_argument("--jan-dir", metavar="PATH", help="Jan's data folder, if it isn't found automatically")
    p.add_argument(
        "--lmstudio-dir",
        metavar="PATH",
        help="LM Studio's home or conversations folder, if not found automatically",
    )
    p.add_argument("--full", action="store_true", help="re-read every chat, even ones that look unchanged")
    p.add_argument(
        "--mirror-deletions",
        action="store_true",
        help="permanently delete archived chats that were deleted in their app (default: the settings file, else keep them)",
    )
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("search", help="keyword search across all archived chats")
    p.add_argument("query", nargs="+", help='words to find; use "quotes" for an exact phrase')
    p.add_argument("--source", metavar="APP", help="only this app (frazy, jan, lmstudio)")
    p.add_argument("--limit", type=int, default=20, help="maximum results (default 20)")
    p.add_argument("--all-revisions", action="store_true", help="also search earlier versions of messages")
    p.add_argument("--thinking", action="store_true", help="also search the model's reasoning text")
    p.add_argument("--json", action="store_true", help="output JSON")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("list", help="list archived chats")
    p.add_argument("--source", metavar="APP", help="only this app (frazy, jan, lmstudio)")
    p.add_argument("--deleted", action="store_true", help="only chats deleted in their app")
    p.add_argument("--json", action="store_true", help="output JSON")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="print one chat")
    p.add_argument("ref", metavar="ID", help="ChatRecall ID (from `list`) or the start of the app's chat ID")
    p.add_argument("--revisions", action="store_true", help="include earlier versions of edited messages")
    p.add_argument("--json", action="store_true", help="output JSON")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("export", help="export chats as Markdown, JSON or JSONL")
    p.add_argument(
        "refs", nargs="*", metavar="ID", help="chats to export (ChatRecall ID or app chat ID prefix)"
    )
    p.add_argument("--all", action="store_true", help="export every chat")
    p.add_argument("--source", metavar="APP", help="with --all: only this app")
    p.add_argument("--format", "-f", choices=FORMATS, default="md", help="md (default), json or jsonl")
    p.add_argument("--output", "-o", metavar="PATH", help="file, or existing folder for one file per chat")
    p.add_argument("--revisions", action="store_true", help="include earlier versions of edited messages")
    p.add_argument("--force", action="store_true", help="overwrite existing files")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("changes", help="what was added, edited or deleted, in order (the change log)")
    p.add_argument("--since", type=int, default=0, metavar="N", help="only changes after number N")
    p.add_argument("--json", action="store_true", help="output JSON")
    p.set_defaults(func=cmd_changes)

    p = sub.add_parser("status", help="show where the archive is and what's in it")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser(
        "context",
        help="a memory package on a topic, to paste into any chat",
        description="Gather the most relevant parts of your saved chats on one topic, within a size budget, "
        "to paste into a chat (useful with models that can't use ChatRecall's tools). Like the recall tools, "
        "it leaves out lookup chats and chats in local incognito mode.",
    )
    p.add_argument("topic", nargs="+", help="the project or topic, as a few keywords")
    p.add_argument(
        "--budget",
        type=int,
        default=2000,
        metavar="TOKENS",
        help="maximum size in tokens (default 2000; 300 to 8000)",
    )
    p.add_argument("--app", choices=("frazy", "jan", "lmstudio"), help="only chats from this app")
    p.add_argument("--copy", action="store_true", help="put it on the clipboard instead of printing it")
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("package", help="saved memory packages: save, list, show, export, approve, delete")
    pkg_sub = p.add_subparsers(dest="action", required=True, metavar="ACTION")
    q = pkg_sub.add_parser(
        "save", help="build a package from your chats (or a file) and save it under a name"
    )
    q.add_argument("name", nargs="+", help="the package's name, e.g. garden script")
    q.add_argument("--topic", help="what to gather from your chats (default: the name)")
    q.add_argument(
        "--budget", type=int, default=2000, metavar="TOKENS", help="size when built from chats (2000)"
    )
    q.add_argument("--from-file", metavar="PATH", help="save this text or Markdown file instead")
    q.add_argument("--force", action="store_true", help="replace a package with the same name")
    q = pkg_sub.add_parser("list", help="list saved packages")
    q.add_argument("--json", action="store_true", help="output JSON")
    q = pkg_sub.add_parser("show", help="print one package")
    q.add_argument("name", nargs="+")
    q = pkg_sub.add_parser("export", help="write a package as a Markdown file")
    q.add_argument("name", nargs="+")
    q.add_argument("--output", "-o", metavar="PATH", help="file, or existing folder (default: print it)")
    q.add_argument("--force", action="store_true", help="overwrite an existing file")
    q = pkg_sub.add_parser("approve", help="approve a package a model saved, so recall puts it first")
    q.add_argument("name", nargs="+")
    q = pkg_sub.add_parser("delete", help="permanently delete a package")
    q.add_argument("name", nargs="+")
    q.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    p.set_defaults(func=cmd_package)

    p = sub.add_parser("where", help="where your data is saved and where chats are read from")
    p.add_argument("--jan-dir", metavar="PATH", help="Jan's data folder, if it isn't found automatically")
    p.add_argument("--lmstudio-dir", metavar="PATH", help="LM Studio's home or conversations folder")
    p.add_argument("--json", action="store_true", help="output JSON")
    p.set_defaults(func=cmd_where)

    p = sub.add_parser("copies", help="readable copies: a Markdown file of every chat, kept up to date")
    p.add_argument("action", choices=("on", "off", "status"), nargs="?", default="status")
    p.add_argument("--remove", action="store_true", help="with off: delete the copies ChatRecall wrote")
    p.add_argument("--yes", action="store_true", help="with off --remove: don't ask for confirmation")
    p.set_defaults(func=cmd_copies)

    p = sub.add_parser("open", help="open the data folder in Finder / Explorer / your file manager")
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("mcp", help="run as an MCP server over stdio (started by a chat app)")
    p.add_argument(
        "--tools",
        metavar="NAMES",
        help="comma-separated tools to offer (default: the five read-only ones; name recall_save to allow saving)",
    )
    p.add_argument(
        "--usage-log",
        action="store_true",
        help="keep a usage log for troubleshooting: tool names, times and counts only, never what was"
        " searched or found (off by default; capped at about 1 MB)",
    )
    p.add_argument(
        "--trust-saves",
        action="store_true",
        help="with recall_save: allowing a save in the chat app's approval prompt counts as approving it"
        " (don't combine with the app's 'always allow' if you want to review each save)",
    )
    # Before 0.1 the log was on by default and this turned it off; still accepted, now does nothing.
    p.add_argument("--no-usage-log", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--no-sync", action="store_true", help="don't save new chats automatically; only answer")
    p.add_argument(
        "--interval",
        type=float,
        metavar="SECONDS",
        help="how often to check for new chats (default: the settings file, else 5)",
    )
    p.add_argument("--jan-dir", metavar="PATH", help="Jan's data folder, if it isn't found automatically")
    p.add_argument(
        "--lmstudio-dir",
        metavar="PATH",
        help="LM Studio's home or conversations folder, if not found automatically",
    )
    p.add_argument(
        "--mirror-deletions",
        action="store_true",
        help="permanently delete archived chats that were deleted in their app (default: the settings file, else keep them)",
    )
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser(
        "service", help="save chats in the background, with no chat app running (Phase 6, trial)"
    )
    svc = p.add_subparsers(dest="action", required=True, metavar="ACTION")
    q = svc.add_parser("run", help="run in the foreground until stopped (what the OS service manager starts)")
    q.add_argument(
        "--interval", type=float, metavar="SECONDS", help="how often to check (default: settings, else 5)"
    )
    q.add_argument("--jan-dir", metavar="PATH", help="Jan's data folder, if it isn't found automatically")
    q.add_argument("--lmstudio-dir", metavar="PATH", help="LM Studio's home or conversations folder")
    q.add_argument("--mirror-deletions", action="store_true", help="delete chats deleted in their app")
    p.set_defaults(func=cmd_service)

    p = sub.add_parser("config", help="show or change ChatRecall's settings (show, set, unset)")
    cfg = p.add_subparsers(dest="action", required=True, metavar="ACTION")
    q = cfg.add_parser("show", help="each setting, its value and where the value comes from")
    q.add_argument("--json", action="store_true", help="output JSON")
    q = cfg.add_parser("set", help="save a setting: " + ", ".join(CONFIG_KEYS))
    q.add_argument("key", metavar="SETTING")
    q.add_argument("value", metavar="VALUE")
    q = cfg.add_parser("unset", help="remove a setting, so its default applies again")
    q.add_argument("key", metavar="SETTING")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("move", help="move your data (archive, copies, exports) to another folder, safely")
    p.add_argument("path", nargs="?", metavar="FOLDER", help="the new data folder")
    p.add_argument(
        "--yes", action="store_true", help="don't ask: go ahead despite warnings, keep the old copy"
    )
    p.add_argument("--remove-old", action="store_true", help="remove the old copy once the move is done")
    p.add_argument(
        "--remove-old-copy", metavar="OLD_FOLDER", help="later: remove the copy a move left in OLD_FOLDER"
    )
    p.set_defaults(func=cmd_move)

    p = sub.add_parser("delete", help="permanently delete one chat from the archive")
    p.add_argument("ref", metavar="ID", help="ChatRecall ID (from `list`) or the start of the app's chat ID")
    p.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    p.add_argument("--files", action="store_true", help="also delete exported files that hold only this chat")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("erase", help="finish erasing deleted text, if a delete said it couldn't")
    p.set_defaults(func=cmd_erase)

    p = sub.add_parser("restore", help="let a chat you deleted be saved again (no ID: list them)")
    p.add_argument("id", type=int, nargs="?", metavar="ID", help="the ChatRecall ID it had")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("mcp-config", help="print the entry to add in a chat app's MCP settings")
    p.add_argument("app", choices=("jan", "lmstudio"), help="which app")
    p.add_argument("--json", action="store_true", help="print only the JSON")
    p.set_defaults(func=cmd_mcp_config)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Never crash on characters the terminal can't display (e.g. older Windows consoles).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with suppress(ValueError, OSError):
                stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except CommandError as e:
        print(f"chatrecall: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
