"""Portable canonical v2 .opendv.zip exporter (core_project_state or full_demo)."""

from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from contextlib import closing, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import dumps_jcs_bytes
from opendv.models.project import (
    BundleEntryDigest,
    BundleManifest,
    BundleProjectSnapshot,
    validate_project_id,
)
from opendv.models.project_spi import (
    ARTIFACT_KIND_POLICIES,
    ArtifactEnvelope,
    ArtifactKind,
    LeaseRecord,
    WavePinOp,
)
from opendv.project._os.acl import replace_with_retry
from opendv.project.core.service import ProjectService
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.bundles._bundle_artifacts import ARTIFACT_BUNDLE_GROUP_FILE
from opendv.service.bundles._streaming_jsonl import (
    DECOMPOSABLE_ARTIFACT_KINDS,
    MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
    is_merkle_manifest_dict,
    stream_entity_blobs_to_zip,
)
from opendv.service.bundles.zip_guard import (
    CHUNK_SIZE,
    MAX_BUNDLE_ENTRIES,
    build_stop_roots,
    reject_symlinks_on_path_and_ancestors,
    safe_open_no_follow,
    validate_archive_member,
)

BundleMode = Literal["core_project_state", "full_demo"]


def _json_bytes(obj: Any) -> bytes:
    return dumps_jcs_bytes(obj) + b"\n"


def _check_export_size(total_uncompressed: int, max_uncompressed_bytes: int) -> None:
    if total_uncompressed > max_uncompressed_bytes:
        raise OpenDVError(
            f"Export uncompressed size exceeds {max_uncompressed_bytes} byte limit.",
            error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
        )


def _write_bytes_member(
    zf: zipfile.ZipFile,
    rel_name: str,
    raw_bytes: bytes,
    *,
    seen_norm: set[str],
    manifest_entries: dict[str, BundleEntryDigest],
    total_uncompressed: int,
    max_uncompressed_bytes: int,
) -> int:
    validate_archive_member(zipfile.ZipInfo(rel_name), seen_norm)
    total_uncompressed += len(raw_bytes)
    _check_export_size(total_uncompressed, max_uncompressed_bytes)
    zf.writestr(rel_name, raw_bytes, compress_type=zipfile.ZIP_DEFLATED)
    manifest_entries[rel_name] = BundleEntryDigest(
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
        uncompressed_bytes=len(raw_bytes),
    )
    return total_uncompressed


def _stream_artifact_kind_to_zip(
    project_service: ProjectService,
    project_id: str,
    kind: ArtifactKind,
    group_path: str,
    mode: BundleMode,
    zf: zipfile.ZipFile,
    *,
    seen_norm: set[str],
    manifest_entries: dict[str, BundleEntryDigest],
    total_uncompressed: int,
    max_uncompressed_bytes: int,
    exported_rev_ids: set[str],
    revision_keys: set[str],
    binary_sha_by_src: dict[str, str],
    attachment_streams: list[tuple[str, str]],
) -> int:
    ep = ARTIFACT_KIND_POLICIES[kind].export_policy
    if ep == "never":
        return total_uncompressed
    export_this_kind = mode == "full_demo" or ep == "core_project_state"
    if not export_this_kind and kind != ArtifactKind.SOURCE_ATTACHMENT:
        return total_uncompressed

    is_jsonl = group_path.endswith(".jsonl")
    out_f: IO[bytes] | None = None
    hasher: Any = None
    entry_bytes = 0
    first_item = True
    cursor: str | None = None

    def _emit(chunk: bytes) -> None:
        nonlocal total_uncompressed, entry_bytes
        assert out_f is not None and hasher is not None
        total_uncompressed += len(chunk)
        _check_export_size(total_uncompressed, max_uncompressed_bytes)
        entry_bytes += len(chunk)
        hasher.update(chunk)
        out_f.write(chunk)

    try:
        page_limit = 1 if kind in DECOMPOSABLE_ARTIFACT_KINDS else 200
        while True:
            page = project_service.list_artifacts(
                project_id,
                kind=kind,
                cursor=cursor,
                limit=page_limit,
                include_payload=export_this_kind,
                include_manifest=export_this_kind,
            )
            for art in page.items:
                if kind == ArtifactKind.SOURCE_ATTACHMENT and (
                    art.is_active or art.key not in binary_sha_by_src
                ):
                    binary_sha_by_src[art.key] = art.content_sha256
                if not export_this_kind or not _should_export_artifact(art, mode):
                    continue
                exported_rev_ids.add(art.revision_id)
                revision_keys.add(f"{art.kind}:{art.key}")
                if (
                    mode == "full_demo"
                    and kind == ArtifactKind.SOURCE_ATTACHMENT
                    and art.attachment_ref
                ):
                    attachment_streams.append((art.attachment_ref, art.attachment_ref))
                if out_f is None:
                    info = zipfile.ZipInfo(group_path)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    validate_archive_member(info, seen_norm)
                    out_f = zf.open(info, "w")
                    hasher = hashlib.sha256()
                    if not is_jsonl:
                        _emit(b"[")
                row_bytes = dumps_jcs_bytes(art.model_dump(mode="json"))
                if is_jsonl:
                    _emit(row_bytes + b"\n")
                else:
                    _emit((b"" if first_item else b",") + row_bytes)
                    first_item = False
            if page.next_cursor is None:
                break
            cursor = page.next_cursor
        if out_f is not None:
            if not is_jsonl:
                _emit(b"]\n")
            out_f.close()
            out_f = None
            manifest_entries[group_path] = BundleEntryDigest(
                sha256=hasher.hexdigest(),
                uncompressed_bytes=entry_bytes,
            )
    except Exception:
        if out_f is not None:
            with suppress(OSError, ValueError):
                out_f.close()
        raise
    return total_uncompressed


def _sanitized_source_summary(src: Any) -> Any:
    if src.connector_config is not None:
        clean_cfg = src.connector_config.model_copy(
            update={"secret_refs": list(src.connector_config.secret_refs)}
        )
        return src.model_copy(update={"connector_config": clean_cfg})
    return src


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

    clean_pid = validate_project_id(project_id)
    collected: list[tuple[str, Path, int]] = []
    db_file = duck_dir / f"{clean_pid}.duckdb"
    if db_file.is_file():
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
    *,
    max_uncompressed_bytes: int = MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
) -> tuple[BundleEntryDigest, int]:
    hasher = hashlib.sha256()
    entry_bytes = 0
    with zf.open(info, "w") as out_f:
        while chunk := in_f.read(CHUNK_SIZE):
            entry_bytes += len(chunk)
            total_uncompressed += len(chunk)
            if total_uncompressed > max_uncompressed_bytes:
                raise OpenDVError(
                    f"Export uncompressed size exceeds {max_uncompressed_bytes} byte limit.",
                    error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                )
            hasher.update(chunk)
            out_f.write(chunk)
    return (
        BundleEntryDigest(sha256=hasher.hexdigest(), uncompressed_bytes=entry_bytes),
        total_uncompressed,
    )


def _should_export_artifact(art: ArtifactEnvelope, mode: BundleMode) -> bool:
    ep = ARTIFACT_KIND_POLICIES[art.kind].export_policy
    if ep == "never":
        return False
    if mode != "full_demo" and ep != "core_project_state":
        return False
    if art.kind == ArtifactKind.CATALOG_DESCRIPTIONS:
        payload = art.payload
        cleared = isinstance(payload, Mapping) and (
            payload.get("_cleared") is True
            or (
                is_merkle_manifest_dict(payload)
                and isinstance(payload.get("header"), Mapping)
                and payload["header"].get("_cleared") is True
            )
        )
        return art.is_active and not cleared
    return True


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
    max_uncompressed_bytes: int = MAX_STREAMED_BUNDLE_UNCOMPRESSED_BYTES,
) -> tuple[Path, BundleManifest]:
    """Export a project as an archive-safe streaming v2 `.opendv.zip` bundle."""
    _ = project_dir
    export_lease: LeaseRecord | None = None
    pins: list[WavePinOp] = []
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".tmp-export-", suffix=".zip", dir=str(output_path.parent)
    )
    os.close(fd)
    tmp_zip = Path(tmp_name)

    try:
        with project_service.project_lock(project_id):
            view = project_service.get_project_view(project_id)
            for wave in view.waves:
                pins.extend(project_service.list_wave_pins(project_id, wave.wave_id))
            if mode == "full_demo":
                export_lease = project_service.claim_job_lease(
                    project_id,
                    lease_kind="duckdb_export_read",
                    target_id="duckdb_local",
                    holder_run_id=f"export-{uuid.uuid4().hex[:12]}",
                    ttl_seconds=300,
                )

            sources = [_sanitized_source_summary(s) for s in view.sources]
            exported_rev_ids: set[str] = set()
            revision_keys: set[str] = set()
            binary_sha_by_src: dict[str, str] = {}
            attachment_streams: list[tuple[str, str]] = []
            seen_norm: set[str] = set()
            manifest_entries: dict[str, BundleEntryDigest] = {}
            total_uncompressed = 0

            zf = zipfile.ZipFile(tmp_zip, "w")
            try:
                for kind, group_path in sorted(
                    ARTIFACT_BUNDLE_GROUP_FILE.items(), key=lambda kv: kv[1]
                ):
                    total_uncompressed = _stream_artifact_kind_to_zip(
                        project_service,
                        project_id,
                        kind,
                        group_path,
                        mode,
                        zf,
                        seen_norm=seen_norm,
                        manifest_entries=manifest_entries,
                        total_uncompressed=total_uncompressed,
                        max_uncompressed_bytes=max_uncompressed_bytes,
                        exported_rev_ids=exported_rev_ids,
                        revision_keys=revision_keys,
                        binary_sha_by_src=binary_sha_by_src,
                        attachment_streams=attachment_streams,
                    )

                source_digests: dict[str, dict[str, Any]] = {
                    src.source_id: {
                        "binary_sha256": binary_sha_by_src.get(src.source_id),
                        "approved_scan_pages": list(src.approved_scan_pages),
                    }
                    for src in sources
                }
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
                meta_entries: tuple[tuple[str, Any], ...] = (
                    ("project.json", snapshot.model_dump(mode="json")),
                    ("source_digests.json", source_digests),
                    ("sources.json", [s.model_dump(mode="json") for s in sources]),
                    (
                        "wave_pinned_revisions.json",
                        [p.model_dump(mode="json") for p in filtered_pins],
                    ),
                    ("waves.json", [w.model_dump(mode="json") for w in view.waves]),
                )
                for rel_name, payload_obj in meta_entries:
                    total_uncompressed = _write_bytes_member(
                        zf,
                        rel_name,
                        _json_bytes(payload_obj),
                        seen_norm=seen_norm,
                        manifest_entries=manifest_entries,
                        total_uncompressed=total_uncompressed,
                        max_uncompressed_bytes=max_uncompressed_bytes,
                    )

                duckdb_files: list[tuple[str, Path, int]] = []
                rt_dir: Path | None = None
                if mode == "full_demo":
                    rt_dir = runtime_store.runtime_project_dir(project_id)
                    if rt_dir.exists():
                        duckdb_files = _collect_duckdb_files(
                            project_id, rt_dir, stop_roots=stop_roots
                        )

                base_entries = (
                    len(manifest_entries) + len(attachment_streams) + len(duckdb_files) + 1
                )
                if base_entries > MAX_BUNDLE_ENTRIES:
                    raise OpenDVError(
                        f"Export entry count {base_entries} exceeds {MAX_BUNDLE_ENTRIES} limit.",
                        error_code=ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED,
                    )

                with closing(
                    project_service.iter_entity_blobs_for_revisions(project_id, exported_rev_ids)
                ) as blob_stream:
                    total_uncompressed = stream_entity_blobs_to_zip(
                        zf,
                        blob_stream,
                        seen_norm=seen_norm,
                        manifest_entries=manifest_entries,
                        total_uncompressed=total_uncompressed,
                        max_uncompressed_bytes=max_uncompressed_bytes,
                        max_entries_remaining=MAX_BUNDLE_ENTRIES - base_entries,
                        validate_member_fn=validate_archive_member,
                        chunk_size=CHUNK_SIZE,
                    )
            except Exception:
                zf.close()
                raise

        rt_stops = build_stop_roots([rt_dir]) if rt_dir is not None else ()
        with zf:
            for rel_name, att_ref in sorted(attachment_streams):
                info = zipfile.ZipInfo(rel_name)
                info.compress_type = zipfile.ZIP_STORED
                validate_archive_member(info, seen_norm)
                with project_service.open_attachment(project_id, att_ref) as in_f:
                    digest_obj, total_uncompressed = _stream_into_zip(
                        zf,
                        info,
                        in_f,
                        total_uncompressed,
                        max_uncompressed_bytes=max_uncompressed_bytes,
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
                        zf,
                        info,
                        in_f,
                        total_uncompressed,
                        max_uncompressed_bytes=max_uncompressed_bytes,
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
            if total_uncompressed + len(manifest_bytes) > max_uncompressed_bytes:
                raise OpenDVError(
                    f"Export uncompressed size exceeds {max_uncompressed_bytes} byte limit.",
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
