"""Zero-trust .opendv.zip importer with conflict resolution and ImportReadinessReport."""

from __future__ import annotations

import dataclasses
import shutil
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from opendv.models._security_guards import _is_reparse_or_symlink
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import BundleProjectSnapshot, ImportReadinessReport
from opendv.models.project_spi import WaveRecord
from opendv.project._os.locks import locked_file_access
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import utc_now_iso
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.bundles._bundle_artifacts import build_artifact_write_ops
from opendv.service.bundles._bundle_stream_import import (
    StreamedDecomposableSummary,
    iter_decomposable_artifact_ops,
    scan_decomposable_artifact_members,
)
from opendv.service.bundles._bundle_validate import (
    PrevalidatedBundle,
    build_pass2_leaf_validator,
    parse_json,
    prevalidate_bundle_entries,
)
from opendv.service.bundles._importer_helpers import (
    build_sources_and_readiness,
    move_duckdb_target_post_commit,
    rename_duckdb_in_staging,
    resolve_renamed_project_id,
    verify_imported_receipts,
    write_staged_target_manifest,
)
from opendv.service.bundles._streaming_json_array import is_decomposable_artifact_group_member
from opendv.service.bundles._streaming_jsonl import read_non_blob_json_entries
from opendv.service.bundles._streaming_jsonl_verify import iter_verified_blob_rows
from opendv.service.bundles.zip_guard import (
    CHUNK_SIZE,
    MAX_JSON_OBJECT_BYTES,
    MAX_TOTAL_JSON_BYTES,
    build_stop_roots,
    open_verified_archive,
    reject_symlinks_on_path_and_ancestors,
    safe_extract_binary_entries,
)
from opendv.service.settings_svc import _validate_snapshot_governance

ConflictPolicy = Literal["fail", "rename", "replace"]


def import_project_bundle(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    bundle_path: Path,
    *,
    secret_store: Any = None,
    projects_root: Path | None = None,
    conflict: ConflictPolicy = "fail",
    trust_workspace: bool = False,
    stop_roots: Sequence[Path] = (),
) -> ImportReadinessReport:
    """Verify and import an .opendv.zip archive atomically via ProjectService."""
    _ = trust_workspace
    effective_projects_root = (
        projects_root if projects_root is not None else project_service.projects_root
    )
    bundle_stops = build_stop_roots(stop_roots) if stop_roots else ()
    prelock_staging = effective_projects_root / f".staging-import-{uuid.uuid4().hex[:12]}"

    try:
        # 1. Single O_NOFOLLOW handle: Pass-1 verify, metadata validation, and binary staging
        with open_verified_archive(bundle_path, stop_roots=bundle_stops) as (verified, zf):
            decomposable_names = frozenset(
                n for n in verified.json_entry_names if is_decomposable_artifact_group_member(n)
            )
            entries = read_non_blob_json_entries(
                zf,
                verified.json_entry_names,
                max_entry_bytes=MAX_JSON_OBJECT_BYTES,
                max_total_bytes=MAX_TOTAL_JSON_BYTES,
                chunk_size=CHUNK_SIZE,
                skip_names=decomposable_names,
            )
            raw_snapshot = parse_json(entries.get("project.json"), None, "project.json")
            if raw_snapshot is None:
                raise OpenDVError(
                    "Bundle is missing required project.json.",
                    error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                )
            try:
                snapshot = BundleProjectSnapshot.model_validate(raw_snapshot)
            except ValidationError as exc:
                raise OpenDVError(
                    f"Invalid project.json in bundle: {exc}",
                    error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                ) from exc

            orig_pid = snapshot.project_id
            if orig_pid != verified.manifest.project_id:
                raise OpenDVError(
                    "Bundle manifest project_id disagrees with project.json.",
                    error_code=ErrorCode.BUNDLE_HASH_MISMATCH,
                )

            _validate_snapshot_governance(snapshot.settings_snapshot)

            meta_entries = (
                {
                    k: v
                    for k, v in entries.items()
                    if k not in ("waves.json", "wave_pinned_revisions.json")
                }
                if decomposable_names
                else entries
            )
            prevalidated_init = prevalidate_bundle_entries(
                meta_entries,
                orig_pid,
                orig_pid,
                snapshot=snapshot,
                verified_blob_kinds=verified.verified_blob_kinds,
            )
            prevalidated: PrevalidatedBundle | None = prevalidated_init
            target_manifest = prevalidated_init.target_manifest
            del prevalidated_init, meta_entries

            reject_symlinks_on_path_and_ancestors(
                effective_projects_root, stop_roots=bundle_stops
            )
            effective_projects_root.mkdir(parents=True, exist_ok=True)
            proj_stops = build_stop_roots([effective_projects_root])
            if verified.binary_entries or target_manifest is not None:
                prelock_staging.mkdir(parents=True, exist_ok=True)
                if verified.binary_entries:
                    safe_extract_binary_entries(
                        bundle_path,
                        verified.binary_entries,
                        prelock_staging,
                        stop_roots=proj_stops,
                        zf=zf,
                    )
                if target_manifest is not None:
                    write_staged_target_manifest(
                        prelock_staging, target_manifest, proj_stops
                    )

            reg_lock = project_service._locks_dir / "_registry.lock"
            with locked_file_access(
                reg_lock, owner_only=True, stop_roots=project_service._stop_roots
            ):
                existing_ids = {p.project_id for p in project_service.list_projects()}
                if effective_projects_root.is_dir():
                    for item in effective_projects_root.iterdir():
                        if (
                            not item.name.startswith(".")
                            and not _is_reparse_or_symlink(item)
                            and item.is_dir()
                        ):
                            existing_ids.add(item.name)

                resolved_pid = orig_pid
                resolved_conflict: Literal["none", "renamed", "replaced"] = "none"
                if orig_pid in existing_ids:
                    if conflict == "fail":
                        raise OpenDVError(
                            f"Project '{orig_pid}' already exists.",
                            error_code=ErrorCode.PROJECT_ID_CONFLICT,
                        )
                    if conflict == "replace":
                        resolved_conflict = "replaced"
                    else:
                        resolved_pid = resolve_renamed_project_id(orig_pid, existing_ids)
                        resolved_conflict = "renamed"

                with project_service.project_lock(resolved_pid):
                    target_project_dir = effective_projects_root / resolved_pid
                    reject_symlinks_on_path_and_ancestors(target_project_dir, stop_roots=proj_stops)
                    if (
                        target_project_dir.exists() or _is_reparse_or_symlink(target_project_dir)
                    ) and not target_project_dir.is_dir():
                        raise OpenDVError(
                            f"Target path '{target_project_dir.name}' exists as a non-directory.",
                            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                        )

                    stream_summary: StreamedDecomposableSummary | None = None
                    if decomposable_names:
                        stream_summary = scan_decomposable_artifact_members(
                            zf,
                            decomposable_names,
                            orig_pid,
                            resolved_pid,
                            verified_blob_kinds=verified.verified_blob_kinds,
                        )
                        prevalidated = None
                        base_pre = prevalidate_bundle_entries(
                            entries,
                            orig_pid,
                            resolved_pid,
                            snapshot=snapshot,
                            verified_blob_kinds=verified.verified_blob_kinds,
                            extra_rev_ids=frozenset(stream_summary.artifact_rev_ids),
                            extra_rev_remap=stream_summary.rev_remap,
                            extra_source_ids=frozenset(stream_summary.source_ids),
                        )
                        prevalidated = dataclasses.replace(
                            base_pre,
                            profiles_by_src={
                                **stream_summary.profiles_by_src,
                                **base_pre.profiles_by_src,
                            },
                            table_fp_map={
                                **stream_summary.table_fp_map,
                                **base_pre.table_fp_map,
                            },
                            active_src_by_table_sha={
                                **stream_summary.active_src_by_table_sha,
                                **base_pre.active_src_by_table_sha,
                            },
                            active_src_by_overlap_sha={
                                **stream_summary.active_src_by_overlap_sha,
                                **base_pre.active_src_by_overlap_sha,
                            },
                            source_profile_blob_shas=(
                                base_pre.source_profile_blob_shas
                                | stream_summary.source_profile_blob_shas
                            ),
                            catalog_blob_shas=(
                                base_pre.catalog_blob_shas | stream_summary.catalog_blob_shas
                            ),
                            has_merkle_source_profiles=(
                                base_pre.has_merkle_source_profiles
                                or stream_summary.has_merkle_sp
                            ),
                        )
                        if resolved_pid != orig_pid:
                            rename_duckdb_in_staging(
                                prelock_staging, orig_pid, resolved_pid, stop_roots=proj_stops
                            )
                    elif resolved_pid != orig_pid:
                        # Drop the initial PrevalidatedBundle before revalidating under rename
                        prevalidated = None
                        prevalidated = prevalidate_bundle_entries(
                            entries,
                            orig_pid,
                            resolved_pid,
                            snapshot=snapshot,
                            verified_blob_kinds=verified.verified_blob_kinds,
                        )
                        rename_duckdb_in_staging(
                            prelock_staging, orig_pid, resolved_pid, stop_roots=proj_stops
                        )

                    # Free buffered non-blob JSON bytes strictly before Pass-2 SQLite ingestion
                    entries.clear()
                    assert prevalidated is not None
                    s_muts, missing_secret_refs, missing_source_ids, src_sha_map = (
                        build_sources_and_readiness(
                            snapshot, prevalidated, prelock_staging, secret_store
                        )
                    )
                    unverified_receipt_ids = verify_imported_receipts(
                        prevalidated, missing_source_ids, src_sha_map
                    )

                    waves = list(prevalidated.waves)
                    if not waves:
                        now_iso = utc_now_iso()
                        active_ir_rev = prevalidated.merkle_rev_remap.get(
                            snapshot.active_vault_ir_rev_id or "", snapshot.active_vault_ir_rev_id
                        )
                        waves = [
                            WaveRecord(
                                wave_id="wave-1",
                                wave_number=1,
                                status="OPEN",
                                ontology_rev_id=snapshot.active_ontology_rev_id,
                                active_vault_ir_rev_id=active_ir_rev,
                                created_at=now_iso,
                                updated_at=now_iso,
                            )
                        ]
                    open_wave = next((w for w in waves if w.status == "OPEN"), None)
                    latest_sealed = max(
                        (w for w in waves if w.status == "SEALED"),
                        key=lambda w: w.wave_number,
                        default=None,
                    )
                    default_wave_id = (
                        open_wave.wave_id
                        if open_wave is not None
                        else (latest_sealed.wave_id if latest_sealed is not None else "wave-1")
                    )
                    artifact_ops = build_artifact_write_ops(
                        artifact_envelopes=prevalidated.artifact_envelopes,
                        prelock_staging=prelock_staging,
                        default_wave_id=default_wave_id,
                    )
                    on_leaf, finalize_tables_idx = build_pass2_leaf_validator(prevalidated)
                    has_merkle_sp = prevalidated.has_merkle_source_profiles
                    wave_pins = prevalidated.wave_pins
                    blob_stream = (
                        iter_verified_blob_rows(
                            zf,
                            verified.blob_entry_names,
                            verified.verified_blob_kinds,
                            chunk_size=CHUNK_SIZE,
                            on_leaf=on_leaf,
                        )
                        if verified.blob_entry_names
                        else None
                    )
                    artifact_stream = (
                        iter_decomposable_artifact_ops(
                            zf,
                            stream_summary,
                            orig_pid,
                            resolved_pid,
                            prelock_staging=prelock_staging,
                            default_wave_id=default_wave_id,
                        )
                        if stream_summary is not None and stream_summary.file_flags
                        else None
                    )
                    project_service.replace_project(
                        resolved_pid,
                        snapshot.domain_namespace,
                        snapshot.settings_snapshot,
                        waves=waves,
                        pins=wave_pins,
                        sources=s_muts,
                        artifacts=artifact_ops,
                        allow_new=(resolved_conflict != "replaced"),
                        entity_blobs=blob_stream,
                        artifact_stream=artifact_stream,
                        on_source_tables_index=finalize_tables_idx if has_merkle_sp else None,
                    )

                    # 3. Strictly post-commit: move --full-demo DuckDB target into .runtime/
                    move_duckdb_target_post_commit(
                        prelock_staging, runtime_store, resolved_pid, proj_stops
                    )
    finally:
        shutil.rmtree(prelock_staging, ignore_errors=True)

    readiness_flags: list[
        Literal["READY_OFFLINE", "NEEDS_LOCAL_SECRET_BINDING", "METADATA_ONLY_BINARY_ABSENT"]
    ] = ["READY_OFFLINE"]
    if missing_secret_refs:
        readiness_flags.append("NEEDS_LOCAL_SECRET_BINDING")
    if missing_source_ids:
        readiness_flags.append("METADATA_ONLY_BINARY_ABSENT")

    return ImportReadinessReport(
        project_id=resolved_pid,
        resolved_conflict=resolved_conflict,
        readiness_flags=readiness_flags,
        missing_secret_refs=missing_secret_refs,
        missing_source_ids=missing_source_ids,
        unverified_receipt_ids=unverified_receipt_ids,
        audit_claim_notice=(
            "Imported audit logs and external/OCR receipts are producer-asserted claims "
            "protected only by unkeyed bundle SHA-256; verify source digests out-of-band."
        ),
    )


__all__ = [
    "ConflictPolicy",
    "import_project_bundle",
]
