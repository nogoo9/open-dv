"""Zero-trust .opendv.zip importer with conflict resolution and ImportReadinessReport."""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256
from opendv.models._security_guards import _is_reparse_or_symlink
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import (
    BundleProjectSnapshot,
    ImportReadinessReport,
    ProjectGlossarySpec,
    TargetManifest,
    validate_project_id,
)
from opendv.models.project_spi import ArtifactKind, SourceMutation, WaveRecord
from opendv.models.sources import ConnectorConfigPayload, DocumentMap, SourceStatus
from opendv.project._os.acl import atomic_write_bytes, replace_with_retry
from opendv.project._os.locks import locked_file_access
from opendv.project.core.service import ProjectService
from opendv.project.core.waves import utc_now_iso
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.bundles._bundle_artifacts import (
    build_artifact_write_ops,
    rewrite_target_manifest_for_rename,
    sha256_file,
)
from opendv.service.bundles._bundle_validate import (
    PrevalidatedBundle,
    parse_json,
    prevalidate_bundle_entries,
)
from opendv.service.bundles.zip_guard import (
    build_stop_roots,
    open_verified_archive,
    reject_symlinks_on_path_and_ancestors,
    safe_extract_binary_entries,
    safe_open_no_follow,
    validate_containment,
)
from opendv.service.settings_svc import _validate_snapshot_governance
from opendv.service.workflows._receipt_verification import (
    verify_pack_digest,
    verify_receipt_target_scope,
)

ConflictPolicy = Literal["fail", "rename", "replace"]


def _resolve_renamed_project_id(base_id: str, existing: set[str]) -> str:
    for idx in range(0, 1000):
        suffix = "-copy" if idx == 0 else f"-copy-{idx}"
        prefix = base_id[: 64 - len(suffix)].rstrip("-_") or "proj"
        candidate = f"{prefix}{suffix}"
        if candidate not in existing:
            validate_project_id(candidate)
            return candidate
    raise OpenDVError(
        f"Unable to allocate unique renamed project_id for '{base_id}'.",
        error_code=ErrorCode.PROJECT_ID_CONFLICT,
    )


def _rename_duckdb_in_staging(
    staging_dir: Path,
    orig_pid: str,
    resolved_pid: str,
    *,
    stop_roots: Sequence[Path] = (),
) -> None:
    if orig_pid == resolved_pid:
        return
    duck_dir = staging_dir / "targets" / "duckdb_local"
    if not duck_dir.is_dir():
        return
    orig_db = duck_dir / f"{orig_pid}.duckdb"
    fallback_db = duck_dir / "demo_vault.duckdb"
    new_db = duck_dir / f"{resolved_pid}.duckdb"
    if orig_db.is_file():
        replace_with_retry(orig_db, new_db)
    elif fallback_db.is_file():
        replace_with_retry(fallback_db, new_db)
    tm_path = duck_dir / "target_manifest.json"
    if tm_path.is_file():
        try:
            tm = TargetManifest.model_validate_json(tm_path.read_text(encoding="utf-8"))
        except ValidationError as exc:
            raise OpenDVError(
                f"Invalid target_manifest.json during bundle rename: {exc}",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            ) from exc
        updated_tm = rewrite_target_manifest_for_rename(tm, orig_pid, resolved_pid)
        atomic_write_bytes(
            tm_path,
            (updated_tm.model_dump_json(indent=2) + "\n").encode("utf-8"),
            stop_roots=stop_roots,
        )


def _local_binary_present(
    source_root: Path,
    source_id: str,
    expected_sha256: str | None,
) -> bool:
    src_dir = source_root / "sources" / source_id
    if not src_dir.is_dir():
        return False
    files = [p for p in src_dir.rglob("*") if p.is_file()]
    if not files:
        return False
    if expected_sha256 is None:
        return True
    return any(sha256_file(p) == expected_sha256 for p in files)


def _write_staged_target_manifest(
    staging_dir: Path,
    target_manifest: TargetManifest,
    proj_stops: Sequence[Path],
) -> None:
    tm_dest = staging_dir / "targets" / "duckdb_local" / "target_manifest.json"
    reject_symlinks_on_path_and_ancestors(tm_dest.parent, stop_roots=proj_stops)
    tm_dest.parent.mkdir(parents=True, exist_ok=True)
    validate_containment(staging_dir, tm_dest)
    fd = safe_open_no_follow(
        tm_dest,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
        stop_roots=proj_stops,
    )
    try:
        tm_raw = os.fdopen(fd, "wb")
    except Exception:
        os.close(fd)
        raise
    with tm_raw as tm_f:
        tm_f.write((target_manifest.model_dump_json(indent=2) + "\n").encode("utf-8"))
        tm_f.flush()


def _build_sources_and_readiness(
    snapshot: BundleProjectSnapshot,
    prevalidated: PrevalidatedBundle,
    prelock_staging: Path,
    secret_store: Any,
) -> tuple[
    list[SourceMutation],
    list[str],
    list[str],
    dict[str, str | None],
]:
    sources_by_id = {s.source_id: s for s in prevalidated.sources}
    missing_secret_refs: list[str] = []
    missing_source_ids: list[str] = []
    seen_missing_secrets: set[str] = set()
    source_binary_sha_by_id: dict[str, str | None] = {}
    mutations: list[SourceMutation] = []

    for src in snapshot.sources:
        authored_src = sources_by_id.get(src.source_id, src)
        cfg = (
            authored_src.connector_config
            or src.connector_config
            or ConnectorConfigPayload(
                adapter_id=src.kind,
                display_name=src.kind,
                uri_or_path=src.uri_or_filename,
            )
        )
        src_missing_secrets: list[str] = []
        for s_key in cfg.secret_refs:
            resolved_secret = (
                secret_store.get_secret(
                    s_key, project_precedence=snapshot.settings_snapshot.secret_precedence
                )
                if secret_store is not None
                else None
            )
            if resolved_secret is None:
                src_missing_secrets.append(s_key)
                if s_key not in seen_missing_secrets:
                    seen_missing_secrets.add(s_key)
                    missing_secret_refs.append(s_key)

        digest_meta = prevalidated.source_digests.get(src.source_id)
        binary_sha = digest_meta.binary_sha256 if digest_meta else None
        source_binary_sha_by_id[src.source_id] = binary_sha
        approved_pages = (
            list(digest_meta.approved_scan_pages)
            if (digest_meta and digest_meta.approved_scan_pages)
            else list(authored_src.approved_scan_pages)
        )
        requires_binary = src.kind != "databricks_uc" and (
            binary_sha is not None or src.kind != "domain_note"
        )
        has_binary = (
            _local_binary_present(prelock_staging, src.source_id, binary_sha)
            if requires_binary
            else True
        )

        if src_missing_secrets:
            status: SourceStatus = "NEEDS_LOCAL_SECRET_BINDING"
            if requires_binary and not has_binary:
                missing_source_ids.append(src.source_id)
        elif requires_binary and not has_binary:
            status = "METADATA_ONLY_BINARY_ABSENT"
            missing_source_ids.append(src.source_id)
        else:
            status = "READY_OFFLINE"

        prof = prevalidated.profiles_by_src.get(src.source_id)
        dm = prevalidated.doc_maps_by_id.get(src.source_id)
        t_idx = [
            t.model_dump(mode="json") for t in prevalidated.tables_by_src.get(src.source_id, [])
        ]
        mutations.append(
            SourceMutation(
                action="upsert",
                source_id=src.source_id,
                kind=src.kind,
                uri_or_filename=src.uri_or_filename,
                binary_sha256=binary_sha,
                connector_config=cfg.model_dump(mode="json"),
                status=status,
                table_count=prof.table_count if prof is not None else src.table_count,
                page_count=dm.page_count if dm is not None else (src.page_count or 0),
                tables_index=t_idx,
                approved_scan_pages=approved_pages,
                attached_at=src.attached_at,
            )
        )

    return mutations, missing_secret_refs, missing_source_ids, source_binary_sha_by_id


def _bundled_glossary_digests(prevalidated: PrevalidatedBundle) -> frozenset[str]:
    """Collect active SHA-256 digests of bundled project glossaries (legacy and v2 forms)."""
    digests: set[str] = set()
    for _rid, rk, _rkey, _parent, payload_obj, _meta in prevalidated.validated_revs:
        if (
            rk == "project_glossary"
            and isinstance(payload_obj, ProjectGlossarySpec)
            and payload_obj.active
            and payload_obj.sha256.strip()
        ):
            digests.add(payload_obj.sha256.strip().lower())
    for env in prevalidated.artifact_envelopes:
        if (
            env.kind == ArtifactKind.PROJECT_GLOSSARY
            and env.key == "default"
            and env.payload is not None
        ):
            spec = ProjectGlossarySpec.model_validate(env.payload)
            if spec.active and spec.sha256.strip():
                digests.add(spec.sha256.strip().lower())
    return frozenset(digests)


def _verify_imported_receipts(
    prevalidated: PrevalidatedBundle,
    missing_source_ids: list[str],
    source_binary_sha_by_id: dict[str, str | None],
) -> list[str]:
    unverified_receipt_ids: list[str] = []
    for mcp_rec in prevalidated.mcp_receipts:
        unverified_receipt_ids.append(mcp_rec.receipt_id)

    missing_set = set(missing_source_ids)
    for ocr_rec in prevalidated.ocr_receipts:
        dm = prevalidated.doc_maps_by_id.get(ocr_rec.doc_id)
        page_match = (
            dm is not None
            and any(
                p.page_number == ocr_rec.page_number
                and p.canonical_text_sha256 == ocr_rec.content_sha256
                for p in dm.pages
            )
        )
        bin_match = (
            ocr_rec.source_binary_sha256 is None
            or ocr_rec.source_binary_sha256 == source_binary_sha_by_id.get(ocr_rec.doc_id)
        )
        explicit_revs = prevalidated.explicit_dm_revs_by_doc.get(ocr_rec.doc_id)
        dm_rev_match = (
            ocr_rec.document_map_rev_id is None
            or not explicit_revs
            or ocr_rec.document_map_rev_id in explicit_revs
        )
        if ocr_rec.doc_id in missing_set or not page_match or not bin_match or not dm_rev_match:
            unverified_receipt_ids.append(ocr_rec.receipt_id)

    if prevalidated.grounding_receipts:
        bundled_sha = get_bundled_fibo_pack_sha256()
        table_fp_map = {
            t.table_id: prof.schema_fingerprint
            for prof in prevalidated.profiles_by_src.values()
            for t in prof.tables
        }
        glossary_digests = _bundled_glossary_digests(prevalidated)
        doc_maps_by_id: dict[str, DocumentMap] = dict(prevalidated.doc_maps_by_id)
        absent_doc_ids: set[str] = set(missing_set)
        for src in prevalidated.sources:
            dm_src = prevalidated.doc_maps_by_id.get(src.source_id)
            if dm_src is not None:
                doc_maps_by_id[src.source_id] = dm_src
                doc_maps_by_id[dm_src.doc_id] = dm_src
                if src.source_id in missing_set:
                    absent_doc_ids.add(dm_src.doc_id)
        for g_rec in prevalidated.grounding_receipts:
            digest_ok = verify_pack_digest(
                g_rec,
                expected_fibo_sha256=bundled_sha,
                allowed_glossary_digests=glossary_digests,
            )
            scope_ok = verify_receipt_target_scope(
                g_rec,
                None,
                table_fp_map=table_fp_map,
                doc_maps_by_id=doc_maps_by_id,
                absent_doc_ids=absent_doc_ids,
            )
            if g_rec.knowledge_source_kind == "pinned_glossary" or not (
                digest_ok and scope_ok
            ):
                unverified_receipt_ids.append(g_rec.receipt_id)

    return unverified_receipt_ids


def _move_duckdb_target_post_commit(
    prelock_staging: Path,
    runtime_store: RuntimeCoordinationStore,
    resolved_pid: str,
    proj_stops: Sequence[Path],
) -> None:
    duck_staging = prelock_staging / "targets" / "duckdb_local"
    if not duck_staging.is_dir():
        return
    rt_dir = runtime_store.runtime_project_dir(resolved_pid)
    rt_home = getattr(runtime_store, "opendv_home", None)
    rt_stops = build_stop_roots([Path(rt_home), *proj_stops]) if rt_home else proj_stops
    reject_symlinks_on_path_and_ancestors(rt_dir, stop_roots=rt_stops)
    rt_targets = rt_dir / "targets"
    rt_targets.mkdir(parents=True, exist_ok=True)
    rt_duck_dest = rt_targets / "duckdb_local"
    if rt_duck_dest.exists() or _is_reparse_or_symlink(rt_duck_dest):
        if _is_reparse_or_symlink(rt_duck_dest) or not rt_duck_dest.is_dir():
            raise OpenDVError(
                f"Runtime target path '{rt_duck_dest.name}' is a symlink or non-directory.",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            )
        shutil.rmtree(rt_duck_dest)
    replace_with_retry(duck_staging, rt_duck_dest)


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
        projects_root if projects_root is not None else project_service._projects_root
    )
    bundle_stops = build_stop_roots(stop_roots) if stop_roots else ()
    prelock_staging = effective_projects_root / f".staging-import-{uuid.uuid4().hex[:12]}"

    try:
        # 1. Pre-lock open, validation, and binary/DuckDB staging
        with open_verified_archive(bundle_path, stop_roots=bundle_stops) as (verified, zf):
            entries = verified.json_entries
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

            prevalidated = prevalidate_bundle_entries(
                entries, orig_pid, orig_pid, snapshot=snapshot
            )

            reject_symlinks_on_path_and_ancestors(
                effective_projects_root, stop_roots=bundle_stops
            )
            effective_projects_root.mkdir(parents=True, exist_ok=True)
            proj_stops = build_stop_roots([effective_projects_root])

            needs_staging = (
                bool(verified.binary_entries) or prevalidated.target_manifest is not None
            )
            if needs_staging:
                prelock_staging.mkdir(parents=True, exist_ok=True)
                if verified.binary_entries:
                    safe_extract_binary_entries(
                        bundle_path,
                        verified.binary_entries,
                        prelock_staging,
                        stop_roots=proj_stops,
                        zf=zf,
                    )
                if prevalidated.target_manifest is not None:
                    _write_staged_target_manifest(
                        prelock_staging, prevalidated.target_manifest, proj_stops
                    )

        # 2. Acquire _registry.lock -> <resolved_pid>.lock and atomically replace/create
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
                    resolved_pid = _resolve_renamed_project_id(orig_pid, existing_ids)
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

                if resolved_pid != orig_pid:
                    prevalidated = prevalidate_bundle_entries(
                        entries, orig_pid, resolved_pid, snapshot=snapshot
                    )
                    _rename_duckdb_in_staging(
                        prelock_staging, orig_pid, resolved_pid, stop_roots=proj_stops
                    )

                (
                    source_mutations,
                    missing_secret_refs,
                    missing_source_ids,
                    source_binary_sha_by_id,
                ) = _build_sources_and_readiness(
                    snapshot, prevalidated, prelock_staging, secret_store
                )
                unverified_receipt_ids = _verify_imported_receipts(
                    prevalidated, missing_source_ids, source_binary_sha_by_id
                )

                waves = list(prevalidated.waves)
                if not waves:
                    now_iso = utc_now_iso()
                    waves = [
                        WaveRecord(
                            wave_id="wave-1",
                            wave_number=1,
                            status="OPEN",
                            ontology_rev_id=snapshot.active_ontology_rev_id,
                            active_vault_ir_rev_id=snapshot.active_vault_ir_rev_id,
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
                    snapshot=snapshot,
                    artifact_envelopes=prevalidated.artifact_envelopes,
                    validated_revs=prevalidated.validated_revs,
                    recomputed_rev_hashes=prevalidated.recomputed_rev_hashes,
                    profiles_by_src=prevalidated.profiles_by_src,
                    doc_maps_by_id=prevalidated.doc_maps_by_id,
                    mcp_receipts=prevalidated.mcp_receipts,
                    ocr_receipts=prevalidated.ocr_receipts,
                    grounding_receipts=prevalidated.grounding_receipts,
                    audit_records=prevalidated.audit_records,
                    prelock_staging=prelock_staging,
                    default_wave_id=default_wave_id,
                )

                project_service.replace_project(
                    resolved_pid,
                    snapshot.domain_namespace,
                    snapshot.settings_snapshot,
                    waves=waves,
                    pins=prevalidated.wave_pins,
                    sources=source_mutations,
                    artifacts=artifact_ops,
                    allow_new=(resolved_conflict != "replaced"),
                )

                # 3. Strictly post-commit: move --full-demo DuckDB target into .runtime/
                _move_duckdb_target_post_commit(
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
