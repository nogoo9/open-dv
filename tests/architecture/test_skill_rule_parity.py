"""Architecture Gate: Public Agent Skills parity with emitted verifier/prover rules."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from opendv.constraints import get_constraints_spec
from opendv.modeling._skill_refs import (
    PRIMARY_DV2_SKILL,
    PUBLIC_SKILL_NAMES,
    _iter_table_rows,
    _parse_frontmatter_meta,
    _row_matches_rule,
)
from tests.architecture.conftest import REPO_ROOT

_RULE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bDV-(?:AP|STR|COL|EVO|DYN|AST)-\d{3}\b"),
    re.compile(r"\bONT-AP-\d{3}\b"),
    re.compile(r"\bEVAL-AST-\d{2}\b"),
)


def _discover_src_rule_ids() -> set[str]:
    src_root = REPO_ROOT / "src" / "opendv"
    found: set[str] = set()
    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        if rel.startswith("src/opendv/api/static/"):
            continue
        txt = py_file.read_text(encoding="utf-8", errors="ignore")
        for pat in _RULE_PATTERNS:
            found.update(pat.findall(txt))
    return found


@pytest.mark.architecture
def test_antipattern_catalog_covers_all_emitted_src_rules() -> None:
    """Assert every emitted rule ID in `src/opendv/` is documented in antipattern-catalog.md."""
    catalog = (
        REPO_ROOT
        / ".agents"
        / "skills"
        / PRIMARY_DV2_SKILL
        / "references"
        / "antipattern-catalog.md"
    )
    assert catalog.is_file(), f"Missing {catalog}"
    cat_md = catalog.read_text(encoding="utf-8")
    col0_cells = [
        cells[0]
        for cells, _ in _iter_table_rows(cat_md)
        if not cells[0].upper().startswith(("ID", "ISSUE #265"))
    ]

    emitted_rules = sorted(_discover_src_rule_ids())
    assert emitted_rules, "Expected rule IDs in src/opendv/"
    uncovered = [
        rid
        for rid in emitted_rules
        if not any(_row_matches_rule(cell0, rid) for cell0 in col0_cells)
    ]
    assert not uncovered, (
        "Rule IDs present in src/opendv/ missing from antipattern-catalog.md: "
        f"{uncovered}"
    )


@pytest.mark.architecture
def test_public_skills_frontmatter_and_relative_links() -> None:
    """Assert all 8 bundled public skills exist with valid frontmatter and resolved links."""
    assert len(PUBLIC_SKILL_NAMES) == 8
    skills_root = REPO_ROOT / ".agents" / "skills"
    link_re = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)")
    broken_links: list[str] = []
    cross_skill_links: list[str] = []

    for skill_name in PUBLIC_SKILL_NAMES:
        skill_dir = skills_root / skill_name
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.is_file(), f"Missing public skill {skill_md}"
        raw = skill_md.read_text(encoding="utf-8")
        fm_name, fm_desc = _parse_frontmatter_meta(raw)
        assert fm_name == skill_name, f"{skill_md} frontmatter name {fm_name!r} != {skill_name!r}"
        assert len(fm_desc) >= 20, f"{skill_md} frontmatter description too short"

        for md_file in sorted(skill_dir.rglob("*.md")):
            text = md_file.read_text(encoding="utf-8")
            for match in link_re.finditer(text):
                target = match.group(1)
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (md_file.parent / target).resolve()
                if not resolved.exists():
                    broken_links.append(
                        f"{md_file.relative_to(REPO_ROOT).as_posix()} -> {target}"
                    )
                elif resolved.is_relative_to(skills_root) and not resolved.is_relative_to(
                    skill_dir.resolve()
                ):
                    cross_skill_links.append(
                        f"{md_file.relative_to(REPO_ROOT).as_posix()} -> {target}"
                    )

    assert not broken_links, f"Broken markdown links in public skills: {broken_links}"
    assert not cross_skill_links, (
        "Cross-skill relative links break single-skill exports; use plain backtick names: "
        f"{cross_skill_links}"
    )

    constraints_md = (skills_root / "opendv-constraints" / "SKILL.md").read_text(encoding="utf-8")
    spec = get_constraints_spec()
    missing_con = [r["rule_id"] for r in spec.rules if r["rule_id"] not in constraints_md]
    assert not missing_con, f"CON-* rules missing from opendv-constraints/SKILL.md: {missing_con}"

    conformance_md = (skills_root / "opendv-conformance" / "SKILL.md").read_text(encoding="utf-8")
    for rule_id in ("DV-CONF-001", "DV-CONF-002", "DV-CONF-003", "DV-CONF-004"):
        assert rule_id in conformance_md, f"Missing {rule_id} in opendv-conformance/SKILL.md"
