"""Layer-3 bundled skills read and workspace export service."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from opendv.modeling._skill_refs import (
    PRIMARY_DV2_SKILL,
    PUBLIC_SKILL_NAMES,
    extract_skill_topic,
    list_public_skills,
    list_skill_references,
    read_skill_markdown,
    resolve_skill_ref_for_rule,
    resolve_skills_root,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.service.bundles.zip_guard import reject_symlinks_on_path_and_ancestors
from opendv.service.os_platform import atomic_write_text

SkillExportTarget = Literal["agents", "claude", "cursor"]

_TARGET_SUBDIRS: dict[SkillExportTarget, tuple[str, ...]] = {
    "agents": (".agents", "skills"),
    "claude": (".claude", "skills"),
    "cursor": (".cursor", "skills"),
}


def list_bundled_skills() -> list[dict[str, Any]]:
    """List metadata for all 4 bundled public skills."""
    return list_public_skills()


def list_bundled_skill_references(skill_name: str = PRIMARY_DV2_SKILL) -> list[str]:
    """List sorted `references/*.md` filenames for a bundled skill."""
    return list_skill_references(skill_name)


def read_bundled_skill(skill_name: str, *, ref_name: str | None = None) -> tuple[str, str]:
    """Read normalized markdown content and SHA-256 for a bundled skill or reference file."""
    return read_skill_markdown(skill_name, ref_name=ref_name)


def resolve_bundled_skill_topic(
    topic: str, *, max_tokens: int | None = None
) -> tuple[str, str]:
    """Resolve a reference name, scenario letter, or rule ID into focused markdown."""
    return extract_skill_topic(topic, max_tokens=max_tokens)


def resolve_rule_skill_ref(rule_id: str) -> str | None:
    """Resolve canonical bundled skill anchor for a rule ID."""
    return resolve_skill_ref_for_rule(rule_id)


def _collect_skill_files(skill_name: str) -> list[tuple[str, str]]:
    if skill_name not in PUBLIC_SKILL_NAMES:
        raise OpenDVError(
            f"Unknown bundled skill '{skill_name}'. Expected one of: "
            f"{', '.join(PUBLIC_SKILL_NAMES)}.",
            error_code=ErrorCode.RESOURCE_NOT_FOUND,
        )
    skill_md, _ = read_skill_markdown(skill_name)
    files: list[tuple[str, str]] = [("SKILL.md", skill_md)]
    for ref_name in list_skill_references(skill_name):
        ref_md, _ = read_skill_markdown(skill_name, ref_name=ref_name)
        files.append((f"references/{ref_name}", ref_md))
    return files


def export_bundled_skills(
    *,
    dest_dir: Path | str | None = None,
    target: SkillExportTarget = "agents",
    skills: Sequence[str] | None = None,
    force: bool = False,
    cwd: Path | str | None = None,
) -> dict[str, Any]:
    """Export bundled public skills safely into a workspace skills directory."""
    if target not in _TARGET_SUBDIRS:
        raise OpenDVError(
            f"Invalid skills export target '{target}'; expected agents, claude, or cursor.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    selected = list(dict.fromkeys(skills)) if skills else list(PUBLIC_SKILL_NAMES)
    if not selected:
        raise OpenDVError(
            "At least one skill name must be selected.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )

    base_cwd = Path(cwd).resolve() if cwd is not None else Path.cwd().resolve()
    if dest_dir is not None:
        raw_dest = Path(dest_dir)
        out_root = raw_dest if raw_dest.is_absolute() else (base_cwd / raw_dest)
        stop_roots: tuple[Path, ...] = (
            (out_root.parent,) if raw_dest.is_absolute() else (base_cwd,)
        )
    else:
        sub_parts = _TARGET_SUBDIRS[target]
        out_root = base_cwd.joinpath(*sub_parts)
        stop_roots = (base_cwd,)

    reject_symlinks_on_path_and_ancestors(out_root, stop_roots=stop_roots)
    out_root = out_root.resolve()
    resolve_skills_root()

    planned_writes: list[tuple[Path, str]] = []
    for skill_name in selected:
        for rel_file, content in _collect_skill_files(skill_name):
            dst_path = out_root / skill_name / rel_file
            reject_symlinks_on_path_and_ancestors(dst_path, stop_roots=(out_root,))
            planned_writes.append((dst_path, content))

    if not force:
        collisions = [str(p) for p, _ in planned_writes if p.exists()]
        if collisions:
            raise OpenDVError(
                f"Destination skill file(s) already exist (e.g. '{collisions[0]}'). "
                "Pass --force to overwrite.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )

    written: list[str] = []
    for dst_path, content in planned_writes:
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(dst_path, content)
        written.append(str(dst_path))

    return {
        "target": target,
        "destination": str(out_root),
        "exported_skills": selected,
        "files_written": written,
        "file_count": len(written),
    }


__all__ = [
    "PRIMARY_DV2_SKILL",
    "PUBLIC_SKILL_NAMES",
    "SkillExportTarget",
    "export_bundled_skills",
    "list_bundled_skill_references",
    "list_bundled_skills",
    "read_bundled_skill",
    "resolve_bundled_skill_topic",
    "resolve_rule_skill_ref",
]
