"""Verify `docs/ARCHITECTURE.md` stays synchronized with runtime and contract metrics."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import opendv
from opendv.agents.ports import MODEL_TIER_DEFAULTS
from opendv.cli.mcp_stdio import (
    ANALYSIS_MCP_TOOL_NAMES,
    MCP_TOOL_NAMES,
    PARSING_MCP_TOOL_NAMES,
    STATE_MCP_TOOL_NAMES,
)
from opendv.models.errors import ErrorCode
from opendv.models.project_spi import ArtifactKind
from opendv.project.stores._sqlite_ddl import RUNTIME_DDL, RUNTIME_USER_VERSION
from opendv.storage.dialects import SQL_TARGET_IDS

REPO_ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURE_DOC = REPO_ROOT / "docs" / "ARCHITECTURE.md"
MAX_ARCHITECTURE_LINES = 250
_FORMAT_TARGETS = ("dbt", "iceberg", "parquet")


def _parse_system_snapshot(text: str) -> dict[str, str]:
    """Extract key -> value entries from the System Snapshot table in `docs/ARCHITECTURE.md`."""
    snapshot: dict[str, str] = {}
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## 1."):
            in_section = True
            continue
        if in_section and stripped.startswith("## "):
            break
        if not in_section or not stripped.startswith("|"):
            continue
        cells = [cell.strip().strip("`") for cell in stripped.strip("|").split("|")]
        if len(cells) < 2 or not cells[0] or cells[0] == "Metric" or set(cells[0]) <= {":", "-"}:
            continue
        snapshot[cells[0]] = cells[1]
    return snapshot


def _strip_fenced_blocks(text: str) -> str:
    return re.sub(r"```.*?```", "", text, flags=re.DOTALL)


def test_architecture_doc_line_budget() -> None:
    """`docs/ARCHITECTURE.md` must stay concise and under the 250-line ceiling."""
    assert ARCHITECTURE_DOC.is_file(), "Missing docs/ARCHITECTURE.md"
    lines = ARCHITECTURE_DOC.read_text(encoding="utf-8").splitlines()
    assert len(lines) < MAX_ARCHITECTURE_LINES, (
        f"docs/ARCHITECTURE.md has {len(lines)} lines; ceiling is < {MAX_ARCHITECTURE_LINES}"
    )


def test_architecture_system_snapshot_matches_live_contracts() -> None:
    """System Snapshot table metrics in `docs/ARCHITECTURE.md` match live code and contracts."""
    snapshot = _parse_system_snapshot(ARCHITECTURE_DOC.read_text(encoding="utf-8"))

    cli_spec = json.loads((REPO_ROOT / "schemas" / "v2" / "cli-spec.json").read_text("utf-8"))
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text("utf-8"))
    force_include = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]

    expected = {
        "Version": opendv.__version__,
        "CLI Subcommands": str(len(cli_spec["subcommands"])),
        "CLI Top-Level Entries": str(len({cmd["path"][0] for cmd in cli_spec["subcommands"]})),
        "Storage Targets": str(len(SQL_TARGET_IDS) + len(_FORMAT_TARGETS)),
        "ArtifactKinds": str(len(ArtifactKind)),
        "Runtime DB Version": str(RUNTIME_USER_VERSION),
        "Runtime DB Tables": str(
            sum(len(re.findall(r"CREATE TABLE IF NOT EXISTS", ddl)) for ddl in RUNTIME_DDL)
        ),
        "ErrorCodes": str(len(ErrorCode)),
        "Harnesses": str(len(MODEL_TIER_DEFAULTS)),
        "Bundled Public Skills": str(
            len([val for val in force_include.values() if val.startswith("opendv/skills/")])
        ),
    }

    missing = [key for key in expected if key not in snapshot]
    assert not missing, f"System Snapshot table missing keys: {missing}"
    for key, expected_val in expected.items():
        assert snapshot[key] == expected_val, (
            f"docs/ARCHITECTURE.md snapshot '{key}'={snapshot[key]!r} != expected {expected_val!r}"
        )


def test_architecture_doc_relative_markdown_links_resolve() -> None:
    """Every relative Markdown link in `docs/ARCHITECTURE.md` resolves to an existing path."""
    stripped = _strip_fenced_blocks(ARCHITECTURE_DOC.read_text(encoding="utf-8"))
    broken: list[str] = []
    for raw_target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", stripped):
        clean = raw_target.split("#", 1)[0].strip()
        if not clean or clean.startswith(("http://", "https://", "mailto:", "file:")):
            continue
        resolved = (ARCHITECTURE_DOC.parent / clean).resolve()
        if not resolved.exists():
            broken.append(f"{raw_target} -> {resolved}")

    assert not broken, "Broken relative Markdown links in docs/ARCHITECTURE.md:\n" + "\n".join(
        broken
    )


def test_architecture_and_readme_mcp_and_surface_counts_parity() -> None:
    """Verify exact live parity for CLI, MCP (30 project / 53 unique), ErrorCodes, ArtifactKinds, targets."""
    cli_spec = json.loads((REPO_ROOT / "schemas" / "v2" / "cli-spec.json").read_text("utf-8"))
    unique_mcp = (
        set(MCP_TOOL_NAMES)
        | set(ANALYSIS_MCP_TOOL_NAMES)
        | set(STATE_MCP_TOOL_NAMES)
        | set(PARSING_MCP_TOOL_NAMES)
    )
    assert len(cli_spec["subcommands"]) == 118
    assert len({cmd["path"][0] for cmd in cli_spec["subcommands"]}) == 17
    assert len(MCP_TOOL_NAMES) == 30
    assert len(unique_mcp) == 53
    assert len(ErrorCode) == 36
    assert len(ArtifactKind) == 25
    assert len(SQL_TARGET_IDS) + len(_FORMAT_TARGETS) == 11

    arch_text = ARCHITECTURE_DOC.read_text(encoding="utf-8")
    agents_text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "53-tool stdio MCP" in arch_text or "`53` unique tools" in arch_text
    assert "`53` tools" in agents_text and "`118` subcommands across `17` entries" in agents_text
    assert "`53` unique tools" in readme_text and "`30` project" in readme_text
    assert "`118` leaf CLI subcommands across `17` top-level entries" in readme_text
