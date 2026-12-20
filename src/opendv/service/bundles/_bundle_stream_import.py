"""Bounded-RAM streaming validation and Pass-2 op iteration for decomposable bundle artifacts."""

from __future__ import annotations

import zipfile
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from opendv.models.errors import OpenDVError
from opendv.models.json_hasher import CanonicalizationError
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    ArtifactWriteOp,
)
from opendv.models.sources import SourceProfile
from opendv.service.bundles._bundle_artifacts import (
    build_artifact_write_ops,
    rename_artifact_envelope,
)
from opendv.service.bundles._bundle_schema import (
    _sec_invalid,
    _verify_jcs_digest,
    validate_merkle_artifact_envelope,
)
from opendv.service.bundles._streaming_json_array import iter_json_array_elements
from opendv.service.bundles._streaming_jsonl import (
    DECOMPOSABLE_ARTIFACT_KINDS,
    MAX_JSON_NESTING_DEPTH,
    is_merkle_manifest_dict,
    parse_json_bounded,
)
from opendv.service.bundles.zip_guard import CHUNK_SIZE, MAX_JSON_OBJECT_BYTES


@dataclass(slots=True)
class StreamedDecomposableSummary:
    """Compact metadata accumulated across streaming decomposable artifact group files."""

    artifact_rev_ids: set[str] = field(default_factory=set)
    rev_remap: dict[str, str] = field(default_factory=dict)
    source_profile_blob_shas: set[str] = field(default_factory=set)
    catalog_blob_shas: set[str] = field(default_factory=set)
    active_src_by_table_sha: dict[str, list[str]] = field(default_factory=dict)
    active_src_by_overlap_sha: dict[str, list[str]] = field(default_factory=dict)
    table_fp_map: dict[str, str] = field(default_factory=dict)
    has_merkle_sp: bool = False
    profiles_by_src: dict[str, SourceProfile] = field(default_factory=dict)
    source_ids: set[str] = field(default_factory=set)
    file_flags: dict[str, tuple[bool, bool]] = field(default_factory=dict)


def _validate_single_decomposable_envelope(
    raw_elem: bytes,
    label: str,
    orig_pid: str,
    resolved_pid: str,
    verified_blob_kinds: Mapping[str, str] | None,
) -> tuple[str, ArtifactEnvelope, bool]:
    obj = parse_json_bounded(
        raw_elem,
        max_bytes=MAX_JSON_OBJECT_BYTES,
        max_depth=MAX_JSON_NESTING_DEPTH,
        label=label,
    )
    if not isinstance(obj, dict):
        raise _sec_invalid(f"Invalid ArtifactEnvelope object in '{label}'.")
    art = ArtifactEnvelope.model_validate(obj)
    if art.kind not in DECOMPOSABLE_ARTIFACT_KINDS:
        raise _sec_invalid(
            f"Unexpected non-decomposable kind '{art.kind}' in '{label}'."
        )
    policy = ARTIFACT_KIND_POLICIES[art.kind]
    if policy.export_policy == "never":
        raise _sec_invalid(
            f"Non-exportable artifact kind '{art.kind}' is forbidden in '{label}'."
        )
    if not policy.is_binary and art.payload is None:
        raise _sec_invalid(
            f"Non-binary artifact '{art.revision_id}' in '{label}' missing payload."
        )
    is_merkle = False
    if not policy.is_binary:
        if art.kind in DECOMPOSABLE_ARTIFACT_KINDS and is_merkle_manifest_dict(art.payload):
            is_merkle = True
            validate_merkle_artifact_envelope(art, label, verified_blob_kinds)
        else:
            _verify_jcs_digest(obj.get("payload"), art.content_sha256, label)
            if art.kind == ArtifactKind.CATALOG_DESCRIPTIONS:
                from opendv.models.grounding_ext import CatalogDescriptionBundle

                CatalogDescriptionBundle.model_validate(art.payload)
    orig_rev = art.revision_id
    renamed = rename_artifact_envelope(art, orig_pid, resolved_pid)
    return orig_rev, renamed, is_merkle


def scan_decomposable_artifact_members(
    zf: zipfile.ZipFile,
    member_names: Iterable[str],
    orig_pid: str,
    resolved_pid: str,
    *,
    verified_blob_kinds: Mapping[str, str] | None = None,
) -> StreamedDecomposableSummary:
    """Validate decomposable artifact `.json` members one envelope at a time (O(1) RAM)."""
    summary = StreamedDecomposableSummary()
    seen_orig_revs: set[str] = set()
    sp_by_key: dict[str, tuple[bool, str, dict[str, str], dict[str, str]]] = {}
    try:
        for name in sorted(member_names):
            has_inactive = False
            has_active = False
            for raw_elem in iter_json_array_elements(
                zf,
                name,
                max_element_bytes=MAX_JSON_OBJECT_BYTES,
                max_depth=MAX_JSON_NESTING_DEPTH,
                chunk_size=CHUNK_SIZE,
            ):
                orig_rev, art, is_merkle = _validate_single_decomposable_envelope(
                    raw_elem, name, orig_pid, resolved_pid, verified_blob_kinds
                )
                if orig_rev in seen_orig_revs:
                    continue
                seen_orig_revs.add(orig_rev)
                if art.is_active:
                    has_active = True
                else:
                    has_inactive = True
                if art.revision_id != orig_rev:
                    summary.rev_remap[orig_rev] = art.revision_id
                summary.artifact_rev_ids.add(art.revision_id)
                if art.kind == ArtifactKind.SOURCE_PROFILE:
                    summary.source_ids.add(art.key)
                    if is_merkle and art.payload is not None:
                        summary.has_merkle_sp = True
                        sorted_leaves = art.payload.get("sorted_leaves", {})
                        header = art.payload.get("header", {})
                        for m_map in sorted_leaves.values():
                            summary.source_profile_blob_shas.update(m_map.values())
                        prev_sp = sp_by_key.get(art.key)
                        if prev_sp is None or (art.is_active and not prev_sp[0]):
                            sp_by_key[art.key] = (
                                art.is_active,
                                str(header.get("schema_fingerprint", "")),
                                dict(sorted_leaves.get("table_profile", {})),
                                dict(sorted_leaves.get("table_overlap_slice", {})),
                            )
                    elif art.payload is not None and (
                        art.is_active or art.key not in summary.profiles_by_src
                    ):
                        summary.profiles_by_src[art.key] = SourceProfile.model_validate(art.payload)
                elif art.kind == ArtifactKind.CATALOG_DESCRIPTIONS and is_merkle and art.payload:
                    for m_map in art.payload.get("sorted_leaves", {}).values():
                        summary.catalog_blob_shas.update(m_map.values())
            summary.file_flags[name] = (has_inactive, has_active)
        for src_id, (_is_act, fp, tbl_leaves, ov_leaves) in sp_by_key.items():
            for tid, esha in tbl_leaves.items():
                summary.table_fp_map[tid] = fp
                lst = summary.active_src_by_table_sha.setdefault(esha, [])
                if src_id not in lst:
                    lst.append(src_id)
            for _tid, esha in ov_leaves.items():
                ov = summary.active_src_by_overlap_sha.setdefault(esha, [])
                if src_id not in ov:
                    ov.append(src_id)
    except OpenDVError:
        raise
    except (ValidationError, CanonicalizationError) as exc:
        raise _sec_invalid(f"Invalid bundle metadata or artifact payload: {exc}") from exc
    return summary


def iter_decomposable_artifact_ops(
    zf: zipfile.ZipFile,
    summary: StreamedDecomposableSummary,
    orig_pid: str,
    resolved_pid: str,
    *,
    prelock_staging: Path,
    default_wave_id: str | None,
) -> Iterator[ArtifactWriteOp]:
    """Yield renamed `ArtifactWriteOp`s one at a time (inactive heads before active heads)."""
    seen_revs: set[str] = set()
    remap = summary.rev_remap
    for target_active in (False, True):
        for name, (has_inactive, has_active) in sorted(summary.file_flags.items()):
            if (target_active and not has_active) or (not target_active and not has_inactive):
                continue
            for raw_elem in iter_json_array_elements(
                zf,
                name,
                max_element_bytes=MAX_JSON_OBJECT_BYTES,
                max_depth=MAX_JSON_NESTING_DEPTH,
                chunk_size=CHUNK_SIZE,
            ):
                obj = parse_json_bounded(
                    raw_elem,
                    max_bytes=MAX_JSON_OBJECT_BYTES,
                    max_depth=MAX_JSON_NESTING_DEPTH,
                    label=name,
                )
                art = ArtifactEnvelope.model_validate(obj)
                if art.is_active != target_active:
                    continue
                if art.revision_id in seen_revs:
                    continue
                seen_revs.add(art.revision_id)
                renamed = rename_artifact_envelope(art, orig_pid, resolved_pid)
                if renamed.parent_rev_id is not None and renamed.parent_rev_id in remap:
                    renamed = renamed.model_copy(
                        update={"parent_rev_id": remap[renamed.parent_rev_id]}
                    )
                yield from build_artifact_write_ops(
                    artifact_envelopes=[renamed],
                    prelock_staging=prelock_staging,
                    default_wave_id=default_wave_id,
                )


__all__ = [
    "StreamedDecomposableSummary",
    "iter_decomposable_artifact_ops",
    "scan_decomposable_artifact_members",
]
