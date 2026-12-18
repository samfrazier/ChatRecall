# SPDX-License-Identifier: AGPL-3.0-only
"""The project is AGPL-3.0-only: the license text, the package metadata and every source file say so."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG = "SPDX-License-Identifier: AGPL-3.0-only"
SOURCE_DIRS = ("src", "tests", "scripts", "crates")
SKIP_PARTS = {"target", ".venv", "__pycache__", ".pytest_cache"}


def _source_files():
    for top in SOURCE_DIRS:
        for path in (ROOT / top).rglob("*"):
            if path.suffix in {".py", ".pyi", ".rs"} and not SKIP_PARTS & set(path.parts):
                yield path


def test_every_source_file_has_the_license_tag_near_the_top():
    files = list(_source_files())
    assert files, "no source files found"
    missing = [
        str(p.relative_to(ROOT))
        for p in files
        if TAG not in "\n".join(p.read_text(encoding="utf-8").splitlines()[:3])
    ]
    assert not missing, f"add '# {TAG}' (or '// {TAG}' in Rust) as the first line of: {missing}"


def test_license_file_is_the_agpl_and_notice_names_the_version():
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert license_text.lstrip().startswith("GNU AFFERO GENERAL PUBLIC LICENSE")
    assert "Version 3, 19 November 2007" in license_text
    assert "AGPL-3.0-only" in (ROOT / "NOTICE").read_text(encoding="utf-8")


def test_package_metadata_says_agpl():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["license"] == "AGPL-3.0-only"
    assert set(pyproject["project"]["license-files"]) == {"LICENSE", "NOTICE"}
    cargo = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))
    assert cargo["workspace"]["package"]["license"] == "AGPL-3.0-only"
