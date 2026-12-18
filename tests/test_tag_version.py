# SPDX-License-Identifier: AGPL-3.0-only
"""scripts/check_tag_version.py: a release tag must match the Rust core's version."""

import importlib.util
import re
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_tag_version.py"
spec = importlib.util.spec_from_file_location("check_tag_version", SCRIPT)
check_tag_version = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_tag_version)


def test_the_crate_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?", check_tag_version.crate_version())


def test_a_matching_tag_passes_and_others_are_refused():
    version = check_tag_version.crate_version()
    assert check_tag_version.check(f"v{version}") is None
    assert "doesn't match" in check_tag_version.check("v0.0.0")
    assert "start with 'v'" in check_tag_version.check(version)
    assert check_tag_version.main([f"v{version}"]) == 0
    assert check_tag_version.main(["v0.0.0"]) == 1
    assert check_tag_version.main([]) == 2
