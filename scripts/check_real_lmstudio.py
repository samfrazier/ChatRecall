# SPDX-License-Identifier: AGPL-3.0-only
"""Check the LM Studio importer against your real LM Studio chats, structure only.

    python scripts/check_real_lmstudio.py [--lmstudio-dir PATH]

Syncs your LM Studio chats into a temporary database (deleted afterwards), then checks that every chat's
message count matches its file, that a second sync and a full re-read add nothing, that no tool result
text was imported, and that LM Studio's files are untouched. Prints only counts and the last 4 digits of
each chat ID: no titles or chat text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

from chatrecall.core import Archive, open_database
from chatrecall.core.models import ROLES
from chatrecall.importers import lmstudio


def snapshot(folder: Path) -> dict:
    return {
        p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def expected(path: Path) -> tuple[int, list[str]]:
    """Messages a correct import should hold, and the tool results it must not contain."""
    data = json.loads(path.read_text(encoding="utf-8"))
    n, results = 0, []
    for m in data.get("messages", []):
        versions = m.get("versions") or [m]
        sel = m.get("currentlySelected", 0)
        v = versions[sel] if isinstance(sel, int) and 0 <= sel < len(versions) else versions[0]
        n += v.get("role") in ROLES
        for step in v.get("steps") or []:
            for item in step.get("content") or []:
                if isinstance(item, dict) and item.get("type") == "toolCallResult":
                    results.append(str(item.get("content", "")))
    return n, results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--lmstudio-dir", help="LM Studio's home or conversations folder")
    args = parser.parse_args()

    loc = lmstudio.find_data_dir(args.lmstudio_dir)
    if loc is None:
        print("LM Studio's conversations folder wasn't found.")
        return 1
    print(f"LM Studio chats found via: {loc.found_by}")
    before = snapshot(loc.data_dir)
    source = lmstudio.LMStudioSource(loc.data_dir)
    chats = source.list_chats()

    with tempfile.TemporaryDirectory() as tmp:
        conn = open_database(Path(tmp) / "check.db")
        try:
            archive = Archive(conn)
            first = lmstudio.sync(archive, loc.data_dir)
            print("sync 1:", first.summary())
            for t in first.chats:
                if t.status == "skipped":
                    print(f"  skipped …{t.source_id[-4:]}: {t.reason}")
            counts_ok, leaked = True, 0
            for chat_id, path in chats:
                n, results = expected(path)
                conv = archive.get_conversation("lmstudio", chat_id)
                stored = archive.messages(conv.id) if conv else []
                got = len(stored) if conv else None
                counts_ok &= got == n
                text = "\n".join(m.content + "\n" + (m.thinking or "") for m in stored)
                leaked += sum(1 for r in results if len(r) > 20 and r in text)
                tools = sum(len(m.metadata.get("tools_used", [])) for m in stored)
                print(
                    f"  …{chat_id[-4:]}: file {n}, archive {got}, tool calls {tools}  {'OK' if got == n else 'MISMATCH'}"
                )
            second = lmstudio.sync(archive, loc.data_dir).summary()
            full = lmstudio.sync(archive, loc.data_dir, full=True).summary()
            print("sync 2:", second)
            print("sync 3 (--full):", full)
            print("tool results imported as text:", leaked)
        finally:
            conn.close()

    untouched = snapshot(loc.data_dir) == before
    print(
        "LM Studio files unchanged:",
        untouched,
        "" if untouched else "(LM Studio may have been writing; re-run)",
    )
    passed = (
        counts_ok
        and second["messages_added"] == 0
        and full["messages_added"] == 0
        and full["messages_revised"] == 0
        and leaked == 0
        and untouched
    )
    print("RESULT:", "PASS" if passed else "CHECK")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
