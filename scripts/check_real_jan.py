# SPDX-License-Identifier: AGPL-3.0-only
"""Check the Jan importer against your real Jan chats, structure only.

    python scripts/check_real_jan.py [--jan-dir PATH]

Syncs your Jan threads into a temporary database (deleted afterwards), then checks that every thread's
message count matches its file, that a second sync and a full re-read add nothing, and that Jan's files
are untouched. Prints only counts and the first 8 characters of each thread ID: no titles or chat text.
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
from chatrecall.importers import jan


def snapshot(threads: Path) -> dict:
    return {
        p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in sorted(threads.rglob("*"))
        if p.is_file()
    }


def expected_counts(threads: Path) -> dict[str, int]:
    """Messages a correct import should hold: lines that are ``ready`` with a known role."""
    out = {}
    for folder in sorted(p for p in threads.iterdir() if p.is_dir() and not p.name.startswith(".")):
        n = 0
        f = folder / "messages.jsonl"
        if f.exists():
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    r = json.loads(line)
                    n += r.get("status", "ready") == "ready" and r.get("role") in ROLES
        out[folder.name] = n
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--jan-dir", help="Jan's data folder, if it isn't found automatically")
    args = parser.parse_args()

    loc = jan.find_data_dir(args.jan_dir)
    if loc is None:
        print("Jan's data folder wasn't found.")
        return 1
    print(f"Jan data found via: {loc.found_by}")
    threads = loc.data_dir / "threads"
    before = snapshot(threads)
    expected = expected_counts(threads)

    with tempfile.TemporaryDirectory() as tmp:
        conn = open_database(Path(tmp) / "check.db")
        try:
            archive = Archive(conn)
            first = jan.sync(archive, loc.data_dir)
            print("sync 1:", first.summary())
            for t in first.threads:
                if t.status == "skipped":
                    print(f"  skipped {t.source_id[:8]}: {t.reason}")
            counts_ok = True
            for source_id, n in expected.items():
                conv = archive.get_conversation("jan", source_id)
                got = len(archive.messages(conv.id)) if conv else None
                counts_ok &= got == n
                print(f"  {source_id[:8]}: file {n}, archive {got}  {'OK' if got == n else 'MISMATCH'}")
            second = jan.sync(archive, loc.data_dir).summary()
            full = jan.sync(archive, loc.data_dir, full=True).summary()
            print("sync 2:", second)
            print("sync 3 (--full):", full)
        finally:
            conn.close()

    untouched = snapshot(threads) == before
    print("Jan files unchanged:", untouched, "" if untouched else "(Jan may have been writing; re-run)")
    passed = counts_ok and second["messages_added"] == 0 and full["messages_added"] == 0 and untouched
    print("RESULT:", "PASS" if passed else "CHECK")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
