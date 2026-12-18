# SPDX-License-Identifier: AGPL-3.0-only
"""Check that a release tag matches the Rust core's version, before (or when) the tag is pushed.

Frazy pins the core by tag, and `cargo tree` there shows the crate's version, so the two must agree:
tag `v0.1.0-alpha.2` needs `version = "0.1.0-alpha.2"` under `[workspace.package]` in Cargo.toml.

    python scripts/check_tag_version.py v0.1.0-alpha.2
"""

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def crate_version() -> str:
    cargo = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))
    return cargo["workspace"]["package"]["version"]


def check(tag: str) -> str | None:
    """None if the tag matches the crate's version, else the problem."""
    version = crate_version()
    if not tag.startswith("v"):
        return f"tag {tag!r} should start with 'v' (e.g. v{version})"
    if tag[1:] != version:
        return f"tag {tag} doesn't match the core's version {version} (Cargo.toml, [workspace.package])"
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    problem = check(argv[0])
    if problem:
        print(problem, file=sys.stderr)
        return 1
    print(f"{argv[0]} matches the core's version")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
