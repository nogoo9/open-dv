"""Verify structural Python, TypeScript Workbench, CHANGELOG, and documentation version parity.

Note: `apps/opendv-website/package.json` is intentionally excluded because website-only
updates deploy via `.github/workflows/pages.yml` and do not require a platform version bump.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import opendv
from opendv.cli.export_contracts import CLI_SPEC_VERSION

REPO_ROOT = Path(__file__).resolve().parents[2]
PEP440_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$")
README_VERSION_RE = re.compile(r"\(`(\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?)`\)\s*$")
CHANGELOG_UNRELEASED_RE = re.compile(r"^## \[Unreleased\]\s*$", re.MULTILINE)
CHANGELOG_NEXT_SECTION_RE = re.compile(r"^## \[", re.MULTILINE)
CHANGELOG_BULLET_RE = re.compile(r"^\s*-\s+\S+", re.MULTILINE)


def _read_pyproject_version() -> str:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    py_version = pyproject["project"]["version"]
    assert PEP440_VERSION_RE.fullmatch(py_version), f"Invalid PEP-440 version: {py_version!r}"
    return py_version


def test_release_version_parity_across_repo() -> None:
    """pyproject.toml, opendv.__version__, CLI_SPEC_VERSION, web/package.json, and README.md match."""
    py_version = _read_pyproject_version()

    assert opendv.__version__ == py_version
    assert py_version == CLI_SPEC_VERSION

    web_pkg = json.loads((REPO_ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    assert web_pkg["version"] == py_version

    readme_first_line = (REPO_ROOT / "README.md").read_text(encoding="utf-8").splitlines()[0]
    match = README_VERSION_RE.search(readme_first_line)
    assert match is not None, f"README.md:1 missing trailing (`X.Y.Z`) version: {readme_first_line!r}"
    assert match.group(1) == py_version


def test_changelog_tracks_current_release_version() -> None:
    """CHANGELOG.md exists, includes `## [Unreleased]`, and documents the active release version."""
    py_version = _read_pyproject_version()
    changelog_path = REPO_ROOT / "CHANGELOG.md"
    assert changelog_path.is_file(), "Root CHANGELOG.md is missing."

    changelog_text = changelog_path.read_text(encoding="utf-8")
    assert CHANGELOG_UNRELEASED_RE.search(changelog_text) is not None, (
        "CHANGELOG.md must include an `## [Unreleased]` heading."
    )

    release_heading_re = re.compile(
        rf"^## \[{re.escape(py_version)}\](?:\s+-\s+\d{{4}}-\d{{2}}-\d{{2}})?\s*$",
        re.MULTILINE,
    )
    match = release_heading_re.search(changelog_text)
    assert match is not None, (
        f"CHANGELOG.md missing release heading for active version [{py_version}]."
    )

    next_heading = CHANGELOG_NEXT_SECTION_RE.search(changelog_text, match.end())
    section_body = (
        changelog_text[match.end() : next_heading.start()]
        if next_heading is not None
        else changelog_text[match.end() :]
    )
    assert CHANGELOG_BULLET_RE.search(section_body) is not None, (
        f"CHANGELOG.md section [{py_version}] must contain at least one bullet entry."
    )
