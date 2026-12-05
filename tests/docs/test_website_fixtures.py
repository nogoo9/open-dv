"""Verify offline website JSON fixtures stay synced and apps/opendv-website holds zero Python files."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "website"))

from generate_fixtures import FIXTURES_DIR, WEBSITE_DIR, check_fixtures  # noqa: E402


def test_website_json_fixtures_in_sync() -> None:
    """Checked-in static website fixtures match data/public_am/ and src/opendv/ compilers."""
    assert check_fixtures() == []
    assert (FIXTURES_DIR / "public-am-slice.json").is_file()
    assert (FIXTURES_DIR / "dialect-sql-samples.json").is_file()
    assert (FIXTURES_DIR / "sample-proof-rows.json").is_file()


def test_website_package_has_zero_python_files() -> None:
    """Zero .py files may live anywhere inside apps/opendv-website/."""
    py_files = [
        p.relative_to(WEBSITE_DIR).as_posix()
        for p in WEBSITE_DIR.rglob("*.py")
        if "node_modules" not in p.parts
    ]
    assert py_files == []
