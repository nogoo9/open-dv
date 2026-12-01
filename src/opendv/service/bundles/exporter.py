"""Portable .opendv.zip exporter supporting core_project_state and full_demo modes."""

from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import dumps_jcs_bytes
from opendv.models.project import (
    BundleEntryDigest,
    BundleManifest,
    BundleProjectSnapshot,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    LeaseRecord,
    WavePinOp,
)
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.project._os.acl import replace_with_retry
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.bundles._bundle_artifacts import (
    ARTIFACT_BUNDLE_GROUP_FILE,
    ARTIFACT_TO_LEGACY_KIND,
    safe_archive_segment,
)
from opendv.service.bundles.zip_guard import (
    CHUNK_SIZE,
    MAX_BUNDLE_ENTRIES,
    MAX_BUNDLE_UNCOMPRESSED_BYTES,
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
    validate_archive_member,
)
from opendv.sources.clustering import build_table_index_entries

BundleMode = Literal["core_project_state", "full_demo"]

_REV_ARRAY_FILENAMES: dict[str, str] = {
    "evolution_lock": "evolution_locks.json",
    "horizon_assumption": "horizon_assumptions.json",
    "concept_memory": "concept_memory.json",
    "staged_candidate": "staged_candidates.json",
    "ontology_proposal": "ontology_proposals.json",
    "project_glossary": "project_glossary.json",
    "ontology_waiver": "ontology_waivers.json",
    "pinned_glossary": "pinned_glossaries.json",
    "catalog_descriptions": "catalog_descriptions.json",
}


def _json_bytes(obj: Any) -> bytes:
    return dumps_jcs_bytes(obj) + b"\n"


def _jsonl_bytes(rows: list[dict[str, Any]]) -> bytes:
    if not rows:
        return b""
    return b"".join(dumps_jcs_bytes(r) + b"\n" for r in rows)


def _sanitized_source_summary(src: Any) -> Any:
    if src.connector_config is not None:
        clean_cfg = src.connector_config.model_copy(
            update={"secret_refs": list(src.connector_config.secret_refs)}
        )
        return src.model_copy(update={"connector_config": clean_cfg})
    return src


def _legacy_rev_envelope(art: ArtifactEnvelope) -> dict[str, Any]:
    legacy_kind = ARTIFACT_TO_LEGACY_KIND.get(art.kind, str(art.kind))
    return {
        "revision_id": art.revision_id,
        "rev_kind": legacy_kind,
        "rev_key": art.key,
        "parent_rev_id": art.parent_rev_id,
        "content_sha256": art.content_sha256,
        "payload": dict(art.payload or {}),
        "metadata": art.metadata.model_dump(mode="json"),
        "created_at": art.created_at,
    }


def _collect_duckdb_files(
    project_id: str,
    rt_dir: Path,
    *,
    stop_roots: Sequence[Path] = (),
) -> list[tuple[str, Path, int]]:
    duck_dir = rt_dir / "targets" / "duckdb_local"
    if not duck_dir.is_dir():
        return []
    norm_stops = build_stop_roots(stop_roots) if stop_roots else ()
    reject_symlinks_on_path_and_ancestors(rt_dir, stop_roots=norm_stops)
    rt_stops = build_stop_roots([rt_dir])
    reject_symlinks_on_path_and_ancestors(duck_dir, stop_roots=rt_stops)

    collected: list[tuple[str, Path, int]] = []
    primary_db = duck_dir / f"{project_id}.duckdb"
    fallback_db = duck_dir / "demo_vault.duckdb"
    db_file = (
        primary_db
        if primary_db.is_file()
        else (fallback_db if fallback_db.is_file() else None)
    )
    if db_file is not None:
        collected.append((f"targets/duckdb_local/{db_file.name}", db_file, zipfile.ZIP_STORED))
    tm = duck_dir / "target_manifest.json"
    if tm.is_file():
        collected.append(
            ("targets/duckdb_local/target_manifest.json", tm, zipfile.ZIP_DEFLATED)
        )
    return collected


def _stream_into_zip(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    in_f: IO[bytes],
    total_uncompressed: int,
) -> tuple[BundleEntryDigest, int]:
    hasher = hashlib.sha256()
    entry_bytes = 0
    with zf.open(info, "w") as out_f:
        while chunk := in_f.read(CHUNK_SIZE):
            entry_bytes += len(chunk)
            total_uncompressed += len(chunk)
            if total_uncompressed > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                raise OpenDVError(
                    "Export uncompressed size exceeds 250 MB limit.",
                    error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )
            hasher.update(chunk)
            out_f.write(chunk)
    return (
        BundleEntryDigest(sha256=hasher.hexdigest(), uncompressed_bytes=entry_bytes),
        total_uncompressed,
    )


def _unique_legacy_path(prefix: str, art: ArtifactEnvelope, existing: dict[str, bytes]) -> str:
    base_seg = safe_archive_segment(art.key if art.key != "default" else art.revision_id)
    candidate = f"{prefix}/{base_seg}.json"
    if candidate not in existing:
        return candidate
    rev_seg = safe_archive_segment(art.revision_id)
    return f"{prefix}/{rev_seg}.json"


def export_project_bundle(
    project_service: ProjectService,
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
    output_path: Path,
    *,
    mode: BundleMode = "core_project_state",
    project_dir: Path | None = None,
    created_at: str | None = None,
    stop_roots: Sequence[Path] = (),
) -> tuple[Path, BundleManifest]:
    """Export a project as an archive-safe .opendv.zip bundle (core_project_state or full_demo)."""
    _ = project_dir
    export_lease: LeaseRecord | None = None
    pins: list[WavePinOp] = []
    all_artifacts: list[ArtifactEnvelope] = []

    with project_service.project_lock(project_id):
        view = project_service.get_project_view(project_id)
        for wave in view.waves:
            pins.extend(project_service.list_wave_pins(project_id, wave.wave_id))
        cursor: str | None = None
        while True:
            page = project_service.list_artifacts(
                project_id, cursor=cursor, limit=200, include_payload=True
            )
            all_artifacts.extend(page.items)
            if page.next_cursor is None:
                break
            cursor = page.next_cursor
        if mode == "full_demo":
            export_lease = project_service.claim_job_lease(
                project_id,
                lease_kind="duckdb_export_read",
                target_id="duckdb_local",
                holder_run_id=f"export-{uuid.uuid4().hex[:12]}",
                ttl_seconds=300,
            )

    try:
        sources = [_sanitized_source_summary(s) for s in view.sources]
        exported_artifacts = [
            art
            for art in all_artifacts
            if (
                mode == "full_demo"
                or ARTIFACT_KIND_POLICIES[art.kind].export_policy == "core_project_state"
            )
            and not (
                art.kind == ArtifactKind.PROJECT_GLOSSARY
                and (
                    art.key.startswith(("draft:", "patch:"))
                    or (
                        art.key.startswith("catalog_desc:")
                        and (
                            not art.is_active
                            or (
                                isinstance(art.payload, Mapping)
                                and art.payload.get("_cleared") is True
                            )
                        )
                    )
                )
            )
        ]
        exported_rev_ids = {art.revision_id for art in exported_artifacts}

        # Derive source profiles, document maps, and attachment digests from all_artifacts
        profiles_by_src: dict[str, SourceProfile] = {}
        doc_maps_by_src: dict[str, DocumentMap] = {}
        binary_sha_by_src: dict[str, str] = {}
        for art in all_artifacts:
            if art.kind == ArtifactKind.SOURCE_PROFILE and art.payload is not None and (
                art.is_active or art.key not in profiles_by_src
            ):
                profiles_by_src[art.key] = SourceProfile.model_validate(art.payload)
            elif art.kind == ArtifactKind.DOCUMENT_MAP and art.payload is not None and (
                art.is_active or art.key not in doc_maps_by_src
            ):
                doc_maps_by_src[art.key] = DocumentMap.model_validate(art.payload)
            elif art.kind == ArtifactKind.SOURCE_ATTACHMENT and (
                art.is_active or art.key not in binary_sha_by_src
            ):
                binary_sha_by_src[art.key] = art.content_sha256

        profiles = [profiles_by_src[k].model_dump(mode="json") for k in sorted(profiles_by_src)]
        document_maps = [
            doc_maps_by_src[k].model_dump(mode="json") for k in sorted(doc_maps_by_src)
        ]
        tables_index: list[dict[str, Any]] = []
        for src_id in sorted(profiles_by_src):
            for entry in build_table_index_entries(profiles_by_src[src_id].tables, src_id):
                tables_index.append(entry.model_dump(mode="json"))

        source_digests: dict[str, dict[str, Any]] = {
            src.source_id: {
                "binary_sha256": binary_sha_by_src.get(src.source_id),
                "approved_scan_pages": list(src.approved_scan_pages),
            }
            for src in sources
        }

        memory_entries: dict[str, bytes] = {}
        grouped_artifacts: dict[str, list[dict[str, Any]]] = {}
        vault_waivers: list[dict[str, Any]] = []
        grouped_revs: dict[str, list[dict[str, Any]]] = {k: [] for k in _REV_ARRAY_FILENAMES}
        mcp_receipts: list[dict[str, Any]] = []
        ocr_receipts: list[dict[str, Any]] = []
        grounding_receipts: list[dict[str, Any]] = []
        audit_logs: list[dict[str, Any]] = []
        revision_keys: list[str] = []

        for art in exported_artifacts:
            group_path = ARTIFACT_BUNDLE_GROUP_FILE[art.kind]
            grouped_artifacts.setdefault(group_path, []).append(art.model_dump(mode="json"))

            legacy_kind = ARTIFACT_TO_LEGACY_KIND.get(art.kind, str(art.kind))
            if art.kind == ArtifactKind.ONTOLOGY:
                revision_keys.append(f"{legacy_kind}:{art.key}")
                memory_entries[_unique_legacy_path("versions", art, memory_entries)] = _json_bytes(
                    _legacy_rev_envelope(art)
                )
            elif art.kind == ArtifactKind.VAULT_IR:
                revision_keys.append(f"{legacy_kind}:{art.key}")
                memory_entries[_unique_legacy_path("waves", art, memory_entries)] = _json_bytes(
                    _legacy_rev_envelope(art)
                )
            elif art.kind == ArtifactKind.VAULT_WAIVER:
                revision_keys.append(f"{legacy_kind}:{art.key}")
                vault_waivers.append(_legacy_rev_envelope(art))
            elif art.kind == ArtifactKind.PROJECT_GLOSSARY and art.key.startswith("pinned:"):
                raw_k = art.key.removeprefix("pinned:")
                revision_keys.append(f"pinned_glossary:{raw_k}")
                grouped_revs["pinned_glossary"].append(
                    _legacy_rev_envelope(art) | {"rev_kind": "pinned_glossary", "rev_key": raw_k}
                )
            elif art.kind == ArtifactKind.PROJECT_GLOSSARY and art.key.startswith("catalog_desc:"):
                raw_k = art.key.removeprefix("catalog_desc:")
                revision_keys.append(f"catalog_descriptions:src:{raw_k}")
                grouped_revs["catalog_descriptions"].append(
                    _legacy_rev_envelope(art)
                    | {"rev_kind": "catalog_descriptions", "rev_key": f"src:{raw_k}"}
                )
            elif legacy_kind in grouped_revs:
                revision_keys.append(f"{legacy_kind}:{art.key}")
                grouped_revs[legacy_kind].append(_legacy_rev_envelope(art))
            elif art.kind == ArtifactKind.MCP_RECEIPT and art.payload is not None:
                mcp_receipts.append(dict(art.payload))
            elif art.kind == ArtifactKind.OCR_RECEIPT and art.payload is not None:
                ocr_receipts.append(dict(art.payload))
            elif art.kind == ArtifactKind.GROUNDING_RECEIPT and art.payload is not None:
                grounding_receipts.append(dict(art.payload))
            elif art.kind == ArtifactKind.AUDIT_LOG and art.payload is not None:
                audit_logs.append(dict(art.payload))

        for group_path, rows in grouped_artifacts.items():
            memory_entries[group_path] = (
                _jsonl_bytes(rows) if group_path.endswith(".jsonl") else _json_bytes(rows)
            )

        filtered_pins = [p for p in pins if p.revision_id in exported_rev_ids]
        snapshot = BundleProjectSnapshot(
            project_id=view.project_id,
            domain_namespace=view.domain_namespace,
            active_ontology_rev_id=view.active_ontology_rev_id,
            open_wave_id=view.open_wave_id,
            latest_sealed_wave_id=view.latest_sealed_wave_id,
            active_vault_ir_rev_id=view.active_vault_ir_rev_id,
            settings_snapshot=view.settings_snapshot,
            sources=sources,
            revision_keys=sorted(revision_keys),
        )

        memory_entries["project.json"] = _json_bytes(snapshot.model_dump(mode="json"))
        memory_entries["sources.json"] = _json_bytes(
            [s.model_dump(mode="json") for s in sources]
        )
        memory_entries["waves.json"] = _json_bytes(
            [w.model_dump(mode="json") for w in view.waves]
        )
        memory_entries["wave_pinned_revisions.json"] = _json_bytes(
            [p.model_dump(mode="json") for p in filtered_pins]
        )
        memory_entries["tables_index.json"] = _json_bytes(tables_index)
        memory_entries["profile.json"] = _json_bytes(profiles)
        memory_entries["document_map.json"] = _json_bytes(document_maps)
        memory_entries["source_digests.json"] = _json_bytes(source_digests)
        memory_entries["vault_waivers.json"] = _json_bytes(vault_waivers)
        memory_entries["external_mcp_receipts.jsonl"] = _jsonl_bytes(mcp_receipts)
        memory_entries["ocr_receipts.jsonl"] = _jsonl_bytes(ocr_receipts)
        memory_entries["grounding_receipts.jsonl"] = _jsonl_bytes(grounding_receipts)
        memory_entries["audit.jsonl"] = _jsonl_bytes(audit_logs)

        for r_kind, fname in _REV_ARRAY_FILENAMES.items():
            if grouped_revs[r_kind]:
                memory_entries[fname] = _json_bytes(grouped_revs[r_kind])

        attachment_streams: list[tuple[str, str]] = []
        duckdb_files: list[tuple[str, Path, int]] = []
        rt_dir: Path | None = None
        if mode == "full_demo":
            for art in exported_artifacts:
                if art.kind == ArtifactKind.SOURCE_ATTACHMENT and art.attachment_ref:
                    attachment_streams.append((art.attachment_ref, art.attachment_ref))
            rt_dir = runtime_store.runtime_project_dir(project_id)
            if rt_dir.exists():
                duckdb_files = _collect_duckdb_files(
                    project_id, rt_dir, stop_roots=stop_roots
                )

        total_entries = len(memory_entries) + len(attachment_streams) + len(duckdb_files) + 1
        if total_entries > MAX_BUNDLE_ENTRIES:
            raise OpenDVError(
                f"Export entry count {total_entries} exceeds {MAX_BUNDLE_ENTRIES} limit.",
                error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
            )

        seen_norm: set[str] = set()
        manifest_entries: dict[str, BundleEntryDigest] = {}
        total_uncompressed = 0

        output_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tmp-export-", suffix=".zip", dir=str(output_path.parent)
        )
        os.close(fd)
        tmp_zip = Path(tmp_name)
        rt_stops = build_stop_roots([rt_dir]) if rt_dir is not None else ()

        try:
            with zipfile.ZipFile(tmp_zip, "w") as zf:
                for rel_name in sorted(memory_entries):
                    raw_bytes = memory_entries[rel_name]
                    info = zipfile.ZipInfo(rel_name)
                    validate_archive_member(info, seen_norm)
                    total_uncompressed += len(raw_bytes)
                    if total_uncompressed > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                        raise OpenDVError(
                            "Export uncompressed size exceeds 250 MB limit.",
                            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                        )
                    zf.writestr(rel_name, raw_bytes, compress_type=zipfile.ZIP_DEFLATED)
                    manifest_entries[rel_name] = BundleEntryDigest(
                        sha256=hashlib.sha256(raw_bytes).hexdigest(),
                        uncompressed_bytes=len(raw_bytes),
                    )

                for rel_name, att_ref in sorted(attachment_streams):
                    info = zipfile.ZipInfo(rel_name)
                    info.compress_type = zipfile.ZIP_STORED
                    validate_archive_member(info, seen_norm)
                    with project_service.open_attachment(project_id, att_ref) as in_f:
                        digest_obj, total_uncompressed = _stream_into_zip(
                            zf, info, in_f, total_uncompressed
                        )
                    manifest_entries[rel_name] = digest_obj

                for rel_name, src_path, comp_type in duckdb_files:
                    info = zipfile.ZipInfo(rel_name)
                    info.compress_type = comp_type
                    validate_archive_member(info, seen_norm)
                    try:
                        rfd = safe_open_no_follow(src_path, os.O_RDONLY, stop_roots=rt_stops)
                    except FileNotFoundError as exc:
                        raise OpenDVError(
                            f"Missing source file during export: '{rel_name}'.",
                            error_code=ErrorCode.RESOURCE_NOT_FOUND,
                        ) from exc
                    except OSError as exc:
                        raise OpenDVError(
                            f"Cannot safely read '{rel_name}' during export: {exc}",
                            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
                        ) from exc
                    try:
                        in_raw = os.fdopen(rfd, "rb")
                    except Exception:
                        os.close(rfd)
                        raise
                    with in_raw as in_f:
                        digest_obj, total_uncompressed = _stream_into_zip(
                            zf, info, in_f, total_uncompressed
                        )
                    manifest_entries[rel_name] = digest_obj

                source_os: Literal["posix", "nt"] = "nt" if os.name == "nt" else "posix"
                manifest = BundleManifest(
                    bundle_version="2.0",
                    mode=mode,
                    project_id=project_id,
                    created_at=created_at or datetime.now(tz=UTC).isoformat(),
                    source_os=source_os,
                    entries=manifest_entries,
                )
                manifest_bytes = _json_bytes(manifest.model_dump(mode="json"))
                validate_archive_member(zipfile.ZipInfo("manifest.json"), seen_norm)
                if total_uncompressed + len(manifest_bytes) > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                    raise OpenDVError(
                        "Export uncompressed size exceeds 250 MB limit.",
                        error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                    )
                zf.writestr("manifest.json", manifest_bytes, compress_type=zipfile.ZIP_DEFLATED)

            replace_with_retry(tmp_zip, output_path)
        except Exception:
            if tmp_zip.exists():
                tmp_zip.unlink(missing_ok=True)
            raise
    finally:
        if export_lease is not None:
            with suppress(OpenDVError):
                project_service.release_job_lease(
                    project_id,
                    lease_key=export_lease.lease_key,
                    holder_run_id=export_lease.holder_run_id,
                )

    return output_path, manifest


__all__ = [
    "BundleMode",
    "export_project_bundle",
]
