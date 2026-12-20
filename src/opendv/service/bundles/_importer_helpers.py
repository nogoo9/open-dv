"""Bundle import staging, source readiness, and receipt verification helpers (D16 split)."""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256
from opendv.grounding.providers.pack.loader import get_bundled_reference_pack_digests
from opendv.models._security_guards import _is_reparse_or_symlink
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.project import (
    BundleProjectSnapshot,
    TargetManifest,
    validate_project_id,
)
from opendv.models.project_spi import ArtifactKind, SourceMutation
from opendv.models.sources import ConnectorConfigPayload, DocumentMap, SourceProfile, SourceSummary
from opendv.project._os.acl import atomic_write_bytes, replace_with_retry
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.bundles._bundle_artifacts import (
    rewrite_target_manifest_for_rename,
    sha256_file,
)
from opendv.service.bundles._bundle_validate import PrevalidatedBundle
from opendv.service.bundles.zip_guard import (
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
    validate_containment,
)
from opendv.service.workflows._receipt_verification import (
    verify_pack_digest,
    verify_receipt_target_scope,
)
from opendv.sources.clustering import build_table_index_entries


def resolve_renamed_project_id(base_id: str, existing: set[str]) -> str:
    """Allocate a deterministic unique `<base_id>-copy[-N]` project identifier."""
    for idx in range(0, 1000):
        suffix = "-copy" if idx == 0 else f"-copy-{idx}"
        prefix = base_id[: 64 - len(suffix)].rstrip("-_") or "proj"
        candidate = f"{prefix}{suffix}"
        if candidate not in existing:
            return validate_project_id(candidate)
    raise OpenDVError(
        f"Unable to allocate unique renamed project_id for '{base_id}'.",
        error_code=ErrorCode.PROJECT_ID_CONFLICT,
    )


def rename_duckdb_in_staging(
    staging_dir: Path,
    orig_pid: str,
    resolved_pid: str,
    *,
    stop_roots: Sequence[Path] = (),
) -> None:
    """Rename staged DuckDB file and rewrite `target_manifest.json` references."""
    if orig_pid == resolved_pid:
        return
    duck_dir = staging_dir / "targets" / "duckdb_local"
    if not duck_dir.is_dir():
        return
    orig_db, new_db = duck_dir / f"{orig_pid}.duckdb", duck_dir / f"{resolved_pid}.duckdb"
    if orig_db.is_file():
        replace_with_retry(orig_db, new_db)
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
    return expected_sha256 is None or any(sha256_file(p) == expected_sha256 for p in files)


def write_staged_target_manifest(
    staging_dir: Path,
    target_manifest: TargetManifest,
    proj_stops: Sequence[Path],
) -> None:
    """Write validated `target_manifest.json` into prelock staging via O_NOFOLLOW + O_EXCL."""
    tm_dest = staging_dir / "targets" / "duckdb_local" / "target_manifest.json"
    reject_symlinks_on_path_and_ancestors(tm_dest.parent, stop_roots=proj_stops)
    tm_dest.parent.mkdir(parents=True, exist_ok=True)
    validate_containment(staging_dir, tm_dest)
    fd = safe_open_no_follow(
        tm_dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, stop_roots=proj_stops
    )
    try:
        tm_raw = os.fdopen(fd, "wb")
    except Exception:
        os.close(fd)
        raise
    with tm_raw as tm_f:
        tm_f.write((target_manifest.model_dump_json(indent=2) + "\n").encode("utf-8"))
        tm_f.flush()


def _build_tables_index_for_profile(source_id: str, prof: SourceProfile) -> list[dict[str, Any]]:
    """Forward per-table `cluster_id` values and cluster remaining unclustered tables."""
    clustered = [t for t in prof.tables if t.cluster_id]
    unclustered = [t for t in prof.tables if not t.cluster_id]
    entries = []
    if clustered:
        pre_clusters = {t.table_id: t.cluster_id for t in clustered if t.cluster_id}
        entries.extend(
            build_table_index_entries(clustered, source_id, precomputed_clusters=pre_clusters)
        )
    if unclustered:
        entries.extend(
            build_table_index_entries(
                unclustered,
                source_id,
                containment_overlaps=prof.pk_containment_overlaps,
            )
        )
    entries.sort(key=lambda entry: entry.table_name)
    return [entry.model_dump(mode="json") for entry in entries]


def build_sources_and_readiness(
    snapshot: BundleProjectSnapshot,
    prevalidated: PrevalidatedBundle,
    prelock_staging: Path,
    secret_store: Any,
) -> tuple[list[SourceMutation], list[str], list[str], dict[str, str | None]]:
    """Construct SourceMutation rows plus missing secret and binary readiness lists."""
    sources_by_id = {s.source_id: s for s in prevalidated.sources}
    missing_secret_refs: list[str] = []
    missing_source_ids: list[str] = []
    seen_missing_secrets: set[str] = set()
    source_binary_sha_by_id: dict[str, str | None] = {}
    mutations: list[SourceMutation] = []

    for src in snapshot.sources:
        authored_src: SourceSummary = sources_by_id.get(src.source_id, src)
        cfg = (
            authored_src.connector_config
            or src.connector_config
            or ConnectorConfigPayload(
                adapter_id=src.kind, display_name=src.kind, uri_or_path=src.uri_or_filename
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
            status = "NEEDS_LOCAL_SECRET_BINDING"
            if requires_binary and not has_binary:
                missing_source_ids.append(src.source_id)
        elif requires_binary and not has_binary:
            status = "METADATA_ONLY_BINARY_ABSENT"
            missing_source_ids.append(src.source_id)
        else:
            status = "READY_OFFLINE"

        prof = prevalidated.profiles_by_src.get(src.source_id)
        dm = prevalidated.doc_maps_by_id.get(src.source_id)
        t_idx = _build_tables_index_for_profile(src.source_id, prof) if prof is not None else []
        tbl_count = prof.table_count if prof is not None else src.table_count
        mutations.append(
            SourceMutation(
                action="upsert",
                source_id=src.source_id,
                kind=src.kind,
                uri_or_filename=src.uri_or_filename,
                binary_sha256=binary_sha,
                connector_config=cfg.model_dump(mode="json"),
                status=status,
                table_count=tbl_count,
                page_count=dm.page_count if dm is not None else (src.page_count or 0),
                tables_index=t_idx,
                approved_scan_pages=approved_pages,
                attached_at=src.attached_at,
            )
        )

    return mutations, missing_secret_refs, missing_source_ids, source_binary_sha_by_id


def _bundled_glossary_digests(prevalidated: PrevalidatedBundle) -> frozenset[str]:
    digests: set[str] = set()
    for env in prevalidated.artifact_envelopes:
        if env.kind == ArtifactKind.PROJECT_GLOSSARY and env.payload is not None:
            pin = PinnedGlossaryRevision.model_validate(env.payload)
            if pin.active and pin.glossary_sha256.strip():
                digests.add(pin.glossary_sha256.strip().lower())
    return frozenset(digests)


def verify_imported_receipts(
    prevalidated: PrevalidatedBundle,
    missing_source_ids: list[str],
    source_binary_sha_by_id: dict[str, str | None],
) -> list[str]:
    """Identify imported MCP, OCR, and grounding receipts that cannot be verified locally."""
    unverified_receipt_ids: list[str] = [rec.receipt_id for rec in prevalidated.mcp_receipts]
    missing_set = set(missing_source_ids)

    for ocr_rec in prevalidated.ocr_receipts:
        dm = prevalidated.doc_maps_by_id.get(ocr_rec.doc_id)
        page_match = dm is not None and any(
            p.page_number == ocr_rec.page_number
            and p.canonical_text_sha256 == ocr_rec.content_sha256
            for p in dm.pages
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
        bundled_ref_digests = get_bundled_reference_pack_digests()
        table_fp_map = dict(prevalidated.table_fp_map)
        for prof in prevalidated.profiles_by_src.values():
            for t in prof.tables:
                table_fp_map.setdefault(t.table_id, prof.schema_fingerprint)
        glossary_digests = _bundled_glossary_digests(prevalidated)
        doc_maps_by_id: dict[str, DocumentMap] = dict(prevalidated.doc_maps_by_id)
        absent_doc_ids = set(missing_set)
        for src in prevalidated.sources:
            if (dm_src := prevalidated.doc_maps_by_id.get(src.source_id)) is not None:
                doc_maps_by_id[src.source_id] = doc_maps_by_id[dm_src.doc_id] = dm_src
                if src.source_id in missing_set:
                    absent_doc_ids.add(dm_src.doc_id)
        for g_rec in prevalidated.grounding_receipts:
            digest_ok = verify_pack_digest(
                g_rec,
                expected_fibo_sha256=bundled_sha,
                allowed_glossary_digests=glossary_digests,
                allowed_reference_pack_digests=bundled_ref_digests,
            )
            scope_ok = verify_receipt_target_scope(
                g_rec,
                None,
                table_fp_map=table_fp_map,
                doc_maps_by_id=doc_maps_by_id,
                absent_doc_ids=absent_doc_ids,
            )
            if g_rec.knowledge_source_kind == "pinned_glossary" or not (digest_ok and scope_ok):
                unverified_receipt_ids.append(g_rec.receipt_id)

    return unverified_receipt_ids


def move_duckdb_target_post_commit(
    prelock_staging: Path,
    runtime_store: RuntimeCoordinationStore,
    resolved_pid: str,
    proj_stops: Sequence[Path],
) -> None:
    """Move staged `--full-demo` DuckDB target into `.runtime/` strictly after DB commit."""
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


__all__ = [
    "build_sources_and_readiness",
    "move_duckdb_target_post_commit",
    "rename_duckdb_in_staging",
    "resolve_renamed_project_id",
    "verify_imported_receipts",
    "write_staged_target_manifest",
]
