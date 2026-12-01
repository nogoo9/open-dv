"""Proving-sample cache persistence, HMAC salt management, and auto-invalidation helpers."""

from __future__ import annotations

import os
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import CatalogDescriptionBundle, SidecarMatchReport
from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.modeling_preferences import ProvingSampleCacheFile
from opendv.models.project import validate_project_id
from opendv.models.sources import SourceKind, SourceProfile
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.bundles.zip_guard import reject_symlinks_on_path_and_ancestors
from opendv.service.os_platform import atomic_write_text, set_owner_only_permissions
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._source_docs import attach_driver_remediation
from opendv.sources import (
    build_proving_cache_file,
    compute_salt_digest,
    is_cached_table_valid,
    profile_source_with_metadata,
    profile_source_with_samples,
    tokenize_row_pii,
    validate_source_id_slug,
)
from opendv.sources.sidecar_dict import SidecarInput

_ORIG_PROFILE_SOURCE_WITH_SAMPLES = profile_source_with_samples


def _clean_project_id(project_id: str) -> str:
    try:
        validate_project_id(project_id)
    except ValueError as exc:
        raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc
    return project_id


def proving_samples_dir(
    store: RuntimeCoordinationStore,
    project_id: str,
) -> Path:
    """Return validated proving_samples/ dir under RuntimeCoordinationStore."""
    clean_pid = _clean_project_id(project_id)
    base_dir = store.runtime_project_dir(clean_pid)
    base_real = os.path.realpath(os.fspath(base_dir))
    target_real = os.path.realpath(os.path.join(base_real, "proving_samples"))
    if not target_real.startswith(base_real + os.sep):
        raise OpenDVError(
            f"Proving samples directory escapes runtime root '{base_real}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    return Path(target_real)


def proving_sample_path(
    store: RuntimeCoordinationStore,
    project_id: str,
    source_id: str,
) -> Path:
    """Return validated owner-contained JSON cache path for a source's proving samples."""
    safe_id = validate_source_id_slug(source_id)
    base_dir = proving_samples_dir(store, project_id)
    base_real = os.path.realpath(os.fspath(base_dir))
    target_real = os.path.realpath(os.path.join(base_real, f"{safe_id}.json"))
    if not target_real.startswith(base_real + os.sep):
        raise OpenDVError(
            f"Proving sample path '{target_real}' escapes directory '{base_real}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    return Path(target_real)


def get_or_create_proving_salt(
    secret_store: KeyringSecretStore,
    project_id: str,
) -> tuple[str, str, str]:
    """Return (salt_key_id, salt_hex, salt_digest) for project_id, creating 32-byte hex salt."""
    salt_key = f"PROVING_SALT_{project_id}"
    salt_hex = secret_store.get_secret(salt_key)
    if not salt_hex:
        salt_hex = secrets.token_hex(32)
        secret_store.set_secret(salt_key, salt_hex)
    return salt_key, salt_hex, compute_salt_digest(salt_hex)


def save_proving_sample_cache(
    store: RuntimeCoordinationStore,
    *,
    project_id: str,
    source_id: str,
    profile: SourceProfile,
    rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    sample_flags: Mapping[str, bool],
    proving_sample_rows: int,
    salt_key_id: str,
    salt_hex: str,
    salt_digest: str,
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]] | None = None,
) -> Path | None:
    """Tokenize rows via HMAC salt and persist proving_samples/<source_id>.json safely."""
    if not rows_by_table and not target_key_digests_by_table:
        return None

    tokenized_by_table: dict[str, list[dict[str, Any]]] = {}
    for tbl in profile.tables:
        raw_rows = rows_by_table.get(tbl.table_id)
        if raw_rows is None:
            raw_rows = rows_by_table.get(tbl.table_name)
        if raw_rows is None:
            continue
        pii_cols = {c.col_name for c in tbl.columns if c.pii_tags}
        tokenized_by_table[tbl.table_id] = [
            tokenize_row_pii(row, pii_columns=pii_cols, salt=salt_hex)
            for row in raw_rows
        ]

    cache_file = build_proving_cache_file(
        source_id=source_id,
        project_id=project_id,
        tables=profile.tables,
        rows_by_table=tokenized_by_table,
        sample_flags=sample_flags,
        salt_key_id=salt_key_id,
        salt_digest=salt_digest,
        cached_sample_rows_limit=proving_sample_rows,
        target_key_digests_by_table=target_key_digests_by_table,
    )
    pdir_real = os.path.realpath(os.fspath(proving_samples_dir(store, project_id)))
    cache_path = proving_sample_path(store, project_id, source_id)
    cache_real = os.path.realpath(os.fspath(cache_path))
    if not cache_real.startswith(pdir_real + os.sep):
        raise OpenDVError(
            f"Proving sample path '{cache_real}' escapes directory '{pdir_real}'.",
            error_code=ErrorCode.ARCHIVE_SECURITY_VIOLATION,
        )
    resolved_cache = Path(cache_real)
    resolved_cache.parent.mkdir(parents=True, exist_ok=True)
    set_owner_only_permissions(resolved_cache.parent)
    atomic_write_text(resolved_cache, cache_file.model_dump_json(), owner_only=True)
    set_owner_only_permissions(resolved_cache)
    return resolved_cache


def delete_proving_sample_cache(
    store: RuntimeCoordinationStore,
    project_id: str,
    source_id: str,
) -> None:
    """Remove cached proving samples for source_id if present."""
    try:
        pdir_real = os.path.realpath(os.fspath(proving_samples_dir(store, project_id)))
        cache_path = proving_sample_path(store, project_id, source_id)
    except OpenDVError:
        return
    cache_real = os.path.realpath(os.fspath(cache_path))
    if cache_real.startswith(pdir_real + os.sep) and os.path.isfile(cache_real):
        Path(cache_real).unlink(missing_ok=True)


def load_cached_proving_samples_with_digests(
    store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore | None,
    project_id: str,
    profiles: Sequence[SourceProfile],
    *,
    proving_sample_rows: int,
    real_row_proving: bool,
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, bool],
    dict[str, dict[str, list[int]]],
]:
    """Load cached proving samples and local target_key_digests, invalidating mismatches."""
    if not real_row_proving or not profiles:
        return {}, {}, {}
    pdir = proving_samples_dir(store, project_id)
    pdir_real = os.path.realpath(os.fspath(pdir))
    if not os.path.isdir(pdir_real) or secret_store is None:
        return {}, {}, {}
    salt_hex = secret_store.get_secret(f"PROVING_SALT_{project_id}")
    if not salt_hex:
        return {}, {}, {}
    expected_digest = compute_salt_digest(salt_hex)

    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    sample_flags: dict[str, bool] = {}
    digests_by_table: dict[str, dict[str, list[int]]] = {}
    for prof in profiles:
        try:
            cache_path = proving_sample_path(store, project_id, prof.source_id)
        except OpenDVError:
            continue
        cache_real = os.path.realpath(os.fspath(cache_path))
        if not cache_real.startswith(pdir_real + os.sep):
            continue
        if not os.path.isfile(cache_real):
            continue
        try:
            reject_symlinks_on_path_and_ancestors(Path(cache_real), stop_roots=(pdir,))
            with open(cache_real, encoding="utf-8") as fh:
                cache_obj = ProvingSampleCacheFile.model_validate_json(fh.read())
        except (OSError, ValidationError, ValueError, OpenDVError):
            continue
        if (
            cache_obj.project_id != project_id
            or cache_obj.source_id != prof.source_id
            or cache_obj.salt_digest != expected_digest
        ):
            continue
        for tbl in prof.tables:
            cached_tbl = cache_obj.tables.get(tbl.table_id)
            if cached_tbl is None:
                continue
            if not is_cached_table_valid(
                cached_tbl,
                tbl,
                expected_salt_digest=expected_digest,
                expected_limit=proving_sample_rows,
            ):
                continue
            rows_by_table[tbl.table_id] = [dict(r) for r in cached_tbl.rows]
            sample_flags[tbl.table_id] = cached_tbl.is_complete_table
            if cached_tbl.target_key_digests:
                digests_by_table[tbl.table_id] = {
                    k: list(v) for k, v in cached_tbl.target_key_digests.items()
                }

    return rows_by_table, sample_flags, digests_by_table


def load_cached_proving_samples(
    store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore | None,
    project_id: str,
    profiles: Sequence[SourceProfile],
    *,
    proving_sample_rows: int,
    real_row_proving: bool,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bool]]:
    """Load cached proving samples, auto-invalidating mismatched fingerprints or salt digests."""
    rows_by_table, sample_flags, _ = load_cached_proving_samples_with_digests(
        store,
        secret_store,
        project_id,
        profiles,
        proving_sample_rows=proving_sample_rows,
        real_row_proving=real_row_proving,
    )
    return rows_by_table, sample_flags


@dataclass(frozen=True)
class ProvingSampleBatch:
    """In-memory proving sample batch ready to persist after lock checks."""

    project_id: str
    source_id: str
    profile: SourceProfile
    rows_by_table: dict[str, list[dict[str, Any]]]
    sample_flags: dict[str, bool]
    proving_sample_rows: int
    salt_key_id: str
    salt_hex: str
    salt_digest: str
    table_target_key_digests: dict[str, dict[str, list[int]]] = field(default_factory=dict)
    catalog_description_bundle: CatalogDescriptionBundle | None = None
    sidecar_report: SidecarMatchReport | None = None
    containment_diagnostics: ContainmentDiagnostics | None = None


def profile_structured_with_proving(
    secret_store: KeyringSecretStore,
    project_id: str,
    source_id: str,
    kind: SourceKind,
    uri_str: str,
    *,
    proving_sample_rows: int,
    real_row_proving: bool,
    options: Mapping[str, Any] | None = None,
    secret_refs: Sequence[str] = (),
    selected_tables: Sequence[str] | None = None,
    profile_timeout_seconds: int = 30,
    access_token: str | None = None,
    sidecar_paths: Sequence[SidecarInput] = (),
    include_catalog_comments: bool = False,
) -> tuple[SourceProfile, ProvingSampleBatch]:
    """Profile structured source with project proving salt and return profile + batch."""
    salt_key, salt_hex, salt_digest = get_or_create_proving_salt(secret_store, project_id)
    try:
        if profile_source_with_samples is not _ORIG_PROFILE_SOURCE_WITH_SAMPLES:
            profile, rows_by_table, sample_flags = profile_source_with_samples(
                source_id,
                kind,
                uri_str,
                options=options,
                secret_refs=secret_refs,
                selected_tables=selected_tables,
                profile_timeout_seconds=profile_timeout_seconds,
                proving_sample_rows=proving_sample_rows,
                real_row_proving=real_row_proving,
                pii_salt=salt_hex,
                access_token=access_token,
            )
            return profile, ProvingSampleBatch(
                project_id=project_id,
                source_id=source_id,
                profile=profile,
                rows_by_table=rows_by_table,
                sample_flags=sample_flags,
                proving_sample_rows=proving_sample_rows,
                salt_key_id=salt_key,
                salt_hex=salt_hex,
                salt_digest=salt_digest,
            )

        meta_res = profile_source_with_metadata(
            source_id,
            kind,
            uri_str,
            options=options,
            secret_refs=secret_refs,
            selected_tables=selected_tables,
            profile_timeout_seconds=profile_timeout_seconds,
            proving_sample_rows=proving_sample_rows,
            real_row_proving=real_row_proving,
            pii_salt=salt_hex,
            access_token=access_token,
            include_catalog_comments=include_catalog_comments,
            sidecar_paths=sidecar_paths,
        )
    except OpenDVError as exc:
        raise attach_driver_remediation(exc) from exc
    return meta_res.profile, ProvingSampleBatch(
        project_id=project_id,
        source_id=source_id,
        profile=meta_res.profile,
        rows_by_table=meta_res.rows_by_table,
        sample_flags=meta_res.sample_flags,
        proving_sample_rows=proving_sample_rows,
        salt_key_id=salt_key,
        salt_hex=salt_hex,
        salt_digest=salt_digest,
        table_target_key_digests=meta_res.table_target_key_digests,
        catalog_description_bundle=meta_res.catalog_description_bundle,
        sidecar_report=meta_res.sidecar_report,
        containment_diagnostics=meta_res.containment_diagnostics,
    )


def sync_proving_sample_cache(
    store: RuntimeCoordinationStore,
    batch: ProvingSampleBatch,
) -> None:
    """Persist proving sample cache when rows exist, or clear stale cache if empty."""
    if batch.rows_by_table or batch.table_target_key_digests:
        save_proving_sample_cache(
            store,
            project_id=batch.project_id,
            source_id=batch.source_id,
            profile=batch.profile,
            rows_by_table=batch.rows_by_table,
            sample_flags=batch.sample_flags,
            proving_sample_rows=batch.proving_sample_rows,
            salt_key_id=batch.salt_key_id,
            salt_hex=batch.salt_hex,
            salt_digest=batch.salt_digest,
            target_key_digests_by_table=batch.table_target_key_digests or None,
        )
    else:
        delete_proving_sample_cache(store, batch.project_id, batch.source_id)


__all__ = [
    "ProvingSampleBatch",
    "delete_proving_sample_cache",
    "get_or_create_proving_salt",
    "load_cached_proving_samples",
    "load_cached_proving_samples_with_digests",
    "profile_structured_with_proving",
    "proving_sample_path",
    "proving_samples_dir",
    "save_proving_sample_cache",
    "sync_proving_sample_cache",
]
