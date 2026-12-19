"""Layer-2b bundled public skills loader, rule/topic lookup, and repair-turn slicer."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import opendv.modeling.token_utils as tu
from opendv.models.errors import ErrorCode, OpenDVError

PUBLIC_SKILL_NAMES: tuple[str, ...] = (
    "opendv-copilot",
    "data-vault-2-modeling",
    "opendv-modeling",
    "opendv-grounding",
    "opendv-parsing",
    "opendv-constraints",
    "opendv-scoring",
    "opendv-conformance",
)
PRIMARY_DV2_SKILL = "data-vault-2-modeling"
REPAIR_SKILL_MAX_TOKENS = 400

_SAFE_REF_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.md$")
_KNOWN_RULE_RE = re.compile(
    r"^(?:DV-(?:AP|STR|COL|EVO|DYN|AST)-\d{3}|ONT-AP-\d{3}|EVAL-AST-\d{2}|INV-05|ANTI_SILO_VIOLATION)$"
)
_PREFIXED_RULE_RE = re.compile(r"^([A-Z]+-[A-Z]+)-(\d{2,3})$")
_ID_TOKEN_RE = re.compile(
    r"(?:([A-Z]+-[A-Z]+)-(\d{2,3})(?:\.\.(\d{2,3}))?|(?<![A-Z0-9_-])(\d{2,3})(?:\.\.(\d{2,3}))?(?![A-Z0-9_-]))"
)


@lru_cache(maxsize=1)
def resolve_skills_root() -> Path:
    """Locate bundled skills directory (wheel root first, repo `.agents/skills` fallback)."""
    pkg_skills = Path(__file__).resolve().parent.parent / "skills"
    if (pkg_skills / PRIMARY_DV2_SKILL / "SKILL.md").is_file():
        return pkg_skills

    cur = Path(__file__).resolve()
    for parent in cur.parents:
        repo_skills = parent / ".agents" / "skills"
        if (repo_skills / PRIMARY_DV2_SKILL / "SKILL.md").is_file():
            return repo_skills

    raise OpenDVError(
        "Bundled public skills directory not found.",
        error_code=ErrorCode.RESOURCE_NOT_FOUND,
    )


def _validate_skill_name(skill_name: str) -> str:
    norm = skill_name.strip()
    if norm not in PUBLIC_SKILL_NAMES:
        raise OpenDVError(
            f"Unknown bundled skill '{skill_name}'. "
            f"Expected one of: {', '.join(PUBLIC_SKILL_NAMES)}.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    return norm


def _normalize_md(raw: str) -> str:
    return raw.replace("\r\n", "\n").replace("\r", "\n")


def _parse_frontmatter_meta(raw: str) -> tuple[str, str]:
    """Extract `name` and `description` from leading YAML frontmatter using stdlib only."""
    norm = _normalize_md(raw)
    if not norm.startswith("---\n") or "\n---\n" not in norm[4:]:
        return "", ""
    fm_block = norm[4:].split("\n---\n", 1)[0]
    lines = fm_block.splitlines()
    name = ""
    desc_lines: list[str] = []
    in_desc = False
    for line in lines:
        if line.startswith("name:"):
            in_desc = False
            name = line.split(":", 1)[1].strip().strip("'\"")
        elif line.startswith("description:"):
            val = line.split(":", 1)[1].strip()
            if val in (">-", ">", "|", "|-"):
                in_desc = True
                desc_lines = []
            else:
                in_desc = False
                desc_lines = [val.strip("'\"")]
        elif in_desc:
            if line and not line[0].isspace():
                in_desc = False
            elif line.strip():
                desc_lines.append(line.strip())
    return name, " ".join(desc_lines).strip()


def list_skill_references(skill_name: str) -> list[str]:
    """Return sorted reference markdown filenames for a bundled skill."""
    norm = _validate_skill_name(skill_name)
    refs_dir = resolve_skills_root() / norm / "references"
    if not refs_dir.is_dir():
        return []
    return sorted(p.name for p in refs_dir.iterdir() if p.is_file() and p.suffix == ".md")


def read_skill_markdown(skill_name: str, *, ref_name: str | None = None) -> tuple[str, str]:
    """Read `SKILL.md` or a safe `references/<ref_name>` file and its UTF-8 SHA-256."""
    norm = _validate_skill_name(skill_name)
    skill_dir = resolve_skills_root() / norm
    if ref_name is None:
        target = skill_dir / "SKILL.md"
    else:
        if not _SAFE_REF_NAME_RE.fullmatch(ref_name) or ".." in ref_name:
            raise OpenDVError(
                f"Invalid skill reference filename '{ref_name}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        target = skill_dir / "references" / ref_name
    if not target.is_file():
        raise OpenDVError(
            f"Skill document not found: '{norm}/{ref_name or 'SKILL.md'}'.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    text = _normalize_md(target.read_text(encoding="utf-8"))
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return text, sha


def list_public_skills() -> list[dict[str, Any]]:
    """Return metadata summaries for all bundled public skills."""
    items: list[dict[str, Any]] = []
    for s_name in PUBLIC_SKILL_NAMES:
        md, sha = read_skill_markdown(s_name)
        fm_name, fm_desc = _parse_frontmatter_meta(md)
        items.append(
            {
                "name": fm_name or s_name,
                "description": fm_desc,
                "references": list_skill_references(s_name),
                "sha256": sha,
            }
        )
    return items


def resolve_skill_ref_for_rule(rule_id: str) -> str | None:
    """Return canonical bundled skill anchor for a known DV2 rule ID, else None."""
    norm = rule_id.strip().upper()
    if _KNOWN_RULE_RE.fullmatch(norm):
        return f"{PRIMARY_DV2_SKILL}/references/antipattern-catalog.md#{norm}"
    return None


def _row_matches_rule(row_id_cell: str, rule_id: str) -> bool:
    """Match a catalog table ID cell against a concrete rule ID (including `A..B` ranges)."""
    upper_rule = rule_id.strip().upper()
    cleaned = row_id_cell.replace("*", "").replace("`", "").strip().upper()
    exact_re = re.compile(rf"(?<![A-Z0-9_-]){re.escape(upper_rule)}(?![A-Z0-9_-])")
    if exact_re.search(cleaned):
        return True

    m_rule = _PREFIXED_RULE_RE.fullmatch(upper_rule)
    if m_rule is None:
        return False
    target_prefix, target_num = m_rule.group(1), int(m_rule.group(2))

    current_prefix: str | None = None
    for m_tok in _ID_TOKEN_RE.finditer(cleaned):
        if m_tok.group(1) is not None and m_tok.group(2) is not None:
            current_prefix = m_tok.group(1)
            start_n = int(m_tok.group(2))
            end_n = int(m_tok.group(3)) if m_tok.group(3) is not None else start_n
        elif m_tok.group(4) is not None and current_prefix is not None:
            start_n = int(m_tok.group(4))
            end_n = int(m_tok.group(5)) if m_tok.group(5) is not None else start_n
        else:
            continue
        if current_prefix == target_prefix and start_n <= target_num <= end_n:
            return True
    return False


def _iter_table_rows(md_text: str) -> list[tuple[list[str], str]]:
    rows: list[tuple[list[str], str]] = []
    for raw_line in _normalize_md(md_text).splitlines():
        stripped = raw_line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if not cells or all(set(c) <= set(":- ") for c in cells):
            continue
        rows.append((cells, stripped))
    return rows


def _truncate_to_tokens(text: str, max_tokens: int) -> str:
    if max_tokens <= 0:
        return ""
    if tu.count_tokens(text) <= max_tokens:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    for line in lines:
        cand = "\n".join([*kept, line]) if kept else line
        if tu.count_tokens(cand) > max_tokens:
            break
        kept.append(line)
    if kept:
        return "\n".join(kept)
    words = text.split()
    chunk: list[str] = []
    for word in words:
        cand = " ".join([*chunk, word]) if chunk else word
        if tu.count_tokens(cand + "...") > max_tokens:
            break
        chunk.append(word)
    return (" ".join(chunk) + "...") if chunk else ""


def extract_skill_topic(topic: str, *, max_tokens: int | None = None) -> tuple[str, str]:
    """Resolve a reference name, `scenario:a..h`, or rule ID into focused skill markdown."""
    cleaned = topic.strip()
    if not cleaned:
        raise OpenDVError(
            "Skill topic must not be blank.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    low = cleaned.lower()
    if low in ("skill", "skill.md"):
        md, _ = read_skill_markdown(PRIMARY_DV2_SKILL)
        out_md = _truncate_to_tokens(md, max_tokens) if max_tokens is not None else md
        return "SKILL.md", out_md

    refs = list_skill_references(PRIMARY_DV2_SKILL)
    for ref in refs:
        if low in (ref.lower(), ref.removesuffix(".md").lower()):
            md, _ = read_skill_markdown(PRIMARY_DV2_SKILL, ref_name=ref)
            out_md = _truncate_to_tokens(md, max_tokens) if max_tokens is not None else md
            return ref, out_md

    m_scen = re.fullmatch(r"(?:scenario:)?([a-h])", low)
    if m_scen is not None:
        letter = m_scen.group(1)
        scen_md, _ = read_skill_markdown(PRIMARY_DV2_SKILL, ref_name="scenarios-and-options.md")
        matched_rows = [
            raw
            for cells, raw in _iter_table_rows(scen_md)
            if cells[0].replace("*", "").strip().lower().startswith(f"({letter})")
        ]
        if matched_rows:
            hdr = (
                "| Scenario | Trigger Signals | Options & Trade-Offs | Recommended Default | "
                "Steward Question to Ask | Open-DV Hook |"
            )
            sep = "| :--- | :--- | :--- | :--- | :--- | :--- |"
            body = f"### Scenario ({letter})\n\n{hdr}\n{sep}\n" + "\n".join(matched_rows)
            out_md = _truncate_to_tokens(body, max_tokens) if max_tokens is not None else body
            return f"scenario:{letter}", out_md

    upper_rule = cleaned.upper()
    cat_md, _ = read_skill_markdown(PRIMARY_DV2_SKILL, ref_name="antipattern-catalog.md")
    cat_hits = [
        raw
        for cells, raw in _iter_table_rows(cat_md)
        if not cells[0].upper().startswith(("ID", "ISSUE #265"))
        and _row_matches_rule(cells[0], upper_rule)
    ]
    scen_md, _ = read_skill_markdown(PRIMARY_DV2_SKILL, ref_name="scenarios-and-options.md")
    rule_pat = re.compile(rf"(?<![A-Z0-9_-]){re.escape(upper_rule)}(?![A-Z0-9_-])")
    scen_hits = [
        raw
        for cells, raw in _iter_table_rows(scen_md)
        if not cells[0].upper().startswith("SCENARIO") and rule_pat.search(raw.upper())
    ]

    if cat_hits or scen_hits:
        parts = [f"### {upper_rule}"]
        if cat_hits:
            parts.append(
                "| Rule / Gap | Detail | Columns... |\n| :--- | :--- | :--- |\n"
                + "\n".join(cat_hits)
            )
        if scen_hits:
            parts.append(
                "| Scenario | Row |\n| :--- | :--- |\n" + "\n".join(scen_hits)
            )
        body = "\n\n".join(parts)
        out_md = _truncate_to_tokens(body, max_tokens) if max_tokens is not None else body
        return upper_rule, out_md

    raise OpenDVError(
        f"Unknown modeling skill topic '{topic}'.",
        error_code=ErrorCode.RESOURCE_NOT_FOUND,
    )


def build_repair_skill_snippets(
    rule_ids: Sequence[str],
    *,
    max_tokens: int = REPAIR_SKILL_MAX_TOKENS,
) -> list[dict[str, str]]:
    """Build bounded (<= `max_tokens`) per-rule guidance slices for Mode-2 repair turns."""
    if not rule_ids or max_tokens <= 0:
        return []

    cat_md, _ = read_skill_markdown(PRIMARY_DV2_SKILL, ref_name="antipattern-catalog.md")
    table_rows = [
        (cells, raw)
        for cells, raw in _iter_table_rows(cat_md)
        if not cells[0].upper().startswith(("ID", "ISSUE #265"))
    ]

    seen: set[str] = set()
    snippets: list[dict[str, str]] = []
    used_tokens = 0

    for raw_rid in rule_ids:
        rid = raw_rid.strip().upper()
        if not rid or rid in seen:
            continue
        seen.add(rid)
        matched = [
            cells
            for cells, _ in table_rows
            if _row_matches_rule(cells[0], rid)
        ]
        if not matched:
            continue
        cells0 = matched[0]
        compact_guidance = " | ".join(
            c.replace("<br>", "; ").strip() for c in cells0[:5] if c.strip()
        )
        entry: dict[str, str] = {"rule_id": rid, "guidance": compact_guidance}
        if (sref := resolve_skill_ref_for_rule(rid)) is not None:
            entry["skill_ref"] = sref

        entry_cost = tu.count_tokens(tu.compact_json_dumps(entry))
        remaining = max_tokens - used_tokens
        if used_tokens + entry_cost <= max_tokens:
            snippets.append(entry)
            used_tokens += entry_cost
        elif not snippets:
            overhead = tu.count_tokens(
                tu.compact_json_dumps({**entry, "guidance": ""})
            )
            budget = max(8, remaining - overhead - 4)
            entry["guidance"] = _truncate_to_tokens(compact_guidance, budget)
            if entry["guidance"]:
                snippets.append(entry)
            break
        else:
            break

    return snippets


__all__ = [
    "PRIMARY_DV2_SKILL",
    "PUBLIC_SKILL_NAMES",
    "REPAIR_SKILL_MAX_TOKENS",
    "build_repair_skill_snippets",
    "extract_skill_topic",
    "list_public_skills",
    "list_skill_references",
    "read_skill_markdown",
    "resolve_skill_ref_for_rule",
    "resolve_skills_root",
]
