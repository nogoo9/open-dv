"""Proving-sample cache persistence, HMAC salt management, and auto-invalidation helpers."""

from __future__ import annotations

import os
import secrets
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opendv.models._security_guards import build_stop_roots, validate_containment
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import CatalogDescriptionBundle, SidecarMatchReport
from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.modeling_preferences import ProvingRowStorePort
from opendv.models.project import validate_project_id
from opendv.models.sources import SourceKind, SourceProfile, TableProfile
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.os_platform import atomic_write_text, set_owner_only_permissions
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._source_docs import attach_driver_remediation
from opendv.sources import (
    LocalProvingRowStore,
    build_proving_cache_file,
    compute_salt_digest,
    profile_source_with_metadata,
    profile_source_with_samples,
    tokenize_row_pii,
    validate_source_id_slug,
)
from opendv.sources.sidecar_dict import SidecarInput

_ORIG_PROFILE_SOURCE_WITH_SAMPLES = profile_source_with_samples


def _clean_project_id(project_id: str) -> str:
    try:
        return validate_project_id(project_id)
    except ValueError as exc:
        raise OpenDVError(str(exc), error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT) from exc


def proving_samples_dir(
    store: RuntimeCoordinationStore,
    project_id: str,
) -> Path:
    """Return validated proving_samples/ dir under RuntimeCoordinationStore."""
    clean_pid = _clean_project_id(project_id)
    base_dir = store.runtime_project_dir(clean_pid)
    return validate_containment(base_dir, base_dir / "proving_samples")


def proving_sample_path(
    store: RuntimeCoordinationStore,
    project_id: str,
    source_id: str,
) -> Path:
    """Return validated owner-contained JSON cache path for a source's proving samples."""
    safe_id = validate_source_id_slug(source_id)
    base_dir = proving_samples_dir(store, project_id)
    return validate_containment(base_dir, base_dir / f"{safe_id}.json")


def proving_checkpoints_dir(
    store: RuntimeCoordinationStore,
    project_id: str,
) -> Path:
    """Return validated per-table checkpoint root under proving_samples/."""
    base_dir = proving_samples_dir(store, project_id)
    return validate_containment(base_dir, base_dir / "checkpoints")


def proving_checkpoint_acl_writers(
    checkpoint_dir: Path,
) -> tuple[Callable[[Path, str], None], Callable[[Path], None]]:
    """Return owner-only ACL write and directory permission callbacks for checkpoint_dir."""
    stop_roots = build_stop_roots([checkpoint_dir])

    def _write_text(path: Path, text: str) -> None:
        atomic_write_text(path, text, owner_only=True, stop_roots=stop_roots)

    return _write_text, set_owner_only_permissions


class RuntimeProvingRowStore(LocalProvingRowStore):
    """Layer-4 ACL-hardened ProvingRowStorePort over .runtime/projects/<id>/proving_samples/."""

    def __init__(
        self,
        store: RuntimeCoordinationStore,
        project_id: str,
        *,
        salt_hex: str | None = None,
        expected_limit: int | None = None,
        expected_tables: Mapping[str, TableProfile] | None = None,
    ) -> None:
        pdir = proving_samples_dir(store, project_id)
        stop_roots = build_stop_roots([pdir])
        super().__init__(
            pdir,
            salt_hex=salt_hex,
            expected_limit=expected_limit,
            expected_project_id=project_id,
            expected_tables=expected_tables,
            write_text_fn=lambda path, text: atomic_write_text(
                path, text, owner_only=True, stop_roots=stop_roots
            ),
            ensure_dir_fn=set_owner_only_permissions,
        )


def create_runtime_proving_row_store(
    store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore | None,
    project_id: str,
    *,
    expected_limit: int | None = None,
    profiles: Sequence[SourceProfile] = (),
    create_salt_if_missing: bool = False,
) -> RuntimeProvingRowStore | None:
    """Construct an ACL-hardened RuntimeProvingRowStore bound to project proving salt."""
    if secret_store is None:
        return None
    if create_salt_if_missing:
        _, salt_hex_val, _ = get_or_create_proving_salt(secret_store, project_id)
    else:
        loaded_salt = secret_store.get_secret(f"PROVING_SALT_{project_id}")
        if not loaded_salt:
            return None
        salt_hex_val = loaded_salt
    expected_tables = {t.table_id: t for prof in profiles for t in prof.tables}
    return RuntimeProvingRowStore(
        store,
        project_id,
        salt_hex=salt_hex_val,
        expected_limit=expected_limit,
        expected_tables=expected_tables or None,
    )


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
    capped_digest_keys_by_table: Mapping[str, Sequence[str]] | None = None,
) -> Path | None:
    """Tokenize rows via HMAC salt and persist proving_samples/<source_id>.json safely."""
    if not rows_by_table and not target_key_digests_by_table and not capped_digest_keys_by_table:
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
        capped_digest_keys_by_table=capped_digest_keys_by_table,
    )
    pdir = proving_samples_dir(store, project_id)
    cache_path = proving_sample_path(store, project_id, source_id)
    resolved_cache = validate_containment(pdir, cache_path)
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
    """Remove cached proving samples (source file, per-table dir, and checkpoints) if present."""
    try:
        safe_id = validate_source_id_slug(source_id)
        pdir = proving_samples_dir(store, project_id)
        cache_path = proving_sample_path(store, project_id, safe_id)
        resolved_cache = validate_containment(pdir, cache_path)
        tables_dir = validate_containment(pdir, pdir / "tables" / safe_id)
        ckpt_dir = validate_containment(pdir, pdir / "checkpoints" / safe_id)
    except OpenDVError:
        return
    if resolved_cache.is_file():
        resolved_cache.unlink(missing_ok=True)
    for sub_dir in (tables_dir, ckpt_dir):
        if sub_dir.is_dir():
            shutil.rmtree(sub_dir, ignore_errors=True)


def load_cached_proving_samples_with_digests(
    store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore | None,
    project_id: str,
    profiles: Sequence[SourceProfile],
    *,
    proving_sample_rows: int,
    real_row_proving: bool,
    capped_keys_out: dict[str, list[str]] | None = None,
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
    row_store = create_runtime_proving_row_store(
        store,
        secret_store,
        project_id,
        expected_limit=proving_sample_rows,
        profiles=profiles,
        create_salt_if_missing=False,
    )
    if row_store is None:
        return {}, {}, {}
    table_ids = [tbl.table_id for prof in profiles for tbl in prof.tables]
    rows_by_table, sample_flags, digests_by_table, loaded_capped = (
        row_store.load_sample_details_for_batch(table_ids)
    )
    if capped_keys_out is not None:
        capped_keys_out.update(loaded_capped)
    return rows_by_table, sample_flags, digests_by_table


def load_cached_proving_samples(
    store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore | None,
    project_id: str,
    profiles: Sequence[SourceProfile],
    *,
    proving_sample_rows: int,
    real_row_proving: bool,
    capped_keys_out: dict[str, list[str]] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bool]]:
    """Load cached proving samples, auto-invalidating mismatched fingerprints or salt digests."""
    rows_by_table, sample_flags, _ = load_cached_proving_samples_with_digests(
        store,
        secret_store,
        project_id,
        profiles,
        proving_sample_rows=proving_sample_rows,
        real_row_proving=real_row_proving,
        capped_keys_out=capped_keys_out,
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
    table_capped_digest_keys: dict[str, list[str]] = field(default_factory=dict)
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
    select_patterns: Sequence[str] = (),
    exclude_patterns: Sequence[str] = (),
    profile_timeout_seconds: int = 30,
    access_token: str | None = None,
    sidecar_paths: Sequence[SidecarInput] = (),
    include_catalog_comments: bool = True,
    proving_row_store: ProvingRowStorePort | None = None,
    checkpoint_dir: Path | None = None,
    checkpoint_write_text_fn: Callable[[Path, str], None] | None = None,
    checkpoint_ensure_dir_fn: Callable[[Path], None] | None = None,
) -> tuple[SourceProfile, ProvingSampleBatch]:
    """Profile structured source with project proving salt and return profile + batch."""
    salt_key, salt_hex, salt_digest = get_or_create_proving_salt(secret_store, project_id)
    try:
        if profile_source_with_samples is not _ORIG_PROFILE_SOURCE_WITH_SAMPLES:
            extra_kw: dict[str, Any] = {}
            if select_patterns:
                extra_kw["select_patterns"] = select_patterns
            if exclude_patterns:
                extra_kw["exclude_patterns"] = exclude_patterns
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
                **extra_kw,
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

        eff_write_fn = checkpoint_write_text_fn
        eff_dir_fn = checkpoint_ensure_dir_fn
        if checkpoint_dir is not None and (eff_write_fn is None or eff_dir_fn is None):
            acl_write_fn, acl_dir_fn = proving_checkpoint_acl_writers(checkpoint_dir)
            eff_write_fn = eff_write_fn or acl_write_fn
            eff_dir_fn = eff_dir_fn or acl_dir_fn

        meta_res = profile_source_with_metadata(
            source_id,
            kind,
            uri_str,
            options=options,
            secret_refs=secret_refs,
            selected_tables=selected_tables,
            select_patterns=select_patterns,
            exclude_patterns=exclude_patterns,
            profile_timeout_seconds=profile_timeout_seconds,
            proving_sample_rows=proving_sample_rows,
            real_row_proving=real_row_proving,
            pii_salt=salt_hex,
            access_token=access_token,
            include_catalog_comments=include_catalog_comments,
            sidecar_paths=sidecar_paths,
            proving_row_store=proving_row_store,
            checkpoint_dir=checkpoint_dir,
            checkpoint_write_text_fn=eff_write_fn,
            checkpoint_ensure_dir_fn=eff_dir_fn,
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
        table_capped_digest_keys=meta_res.table_capped_digest_keys,
        catalog_description_bundle=meta_res.catalog_description_bundle,
        sidecar_report=meta_res.sidecar_report,
        containment_diagnostics=meta_res.containment_diagnostics,
    )


def sync_proving_sample_cache(
    store: RuntimeCoordinationStore,
    batch: ProvingSampleBatch,
    *,
    proving_row_store: RuntimeProvingRowStore | None = None,
) -> None:
    """Persist proving sample cache when rows exist, or clear stale cache if empty."""
    rows_to_save: dict[str, list[dict[str, Any]]] = dict(batch.rows_by_table)
    flags_to_save: dict[str, bool] = dict(batch.sample_flags)
    if (
        not rows_to_save
        and proving_row_store is not None
        and batch.profile.tables
    ):
        if len(batch.profile.tables) <= 100:
            rows_to_save, flags_to_save, _, _ = proving_row_store.load_sample_details_for_batch(
                [t.table_id for t in batch.profile.tables]
            )
        else:
            # Large sources stay sharded in proving_samples/tables/ to keep RSS < 1 GiB.
            return
    if (
        rows_to_save
        or batch.table_target_key_digests
        or batch.table_capped_digest_keys
    ):
        save_proving_sample_cache(
            store,
            project_id=batch.project_id,
            source_id=batch.source_id,
            profile=batch.profile,
            rows_by_table=rows_to_save,
            sample_flags=flags_to_save,
            proving_sample_rows=batch.proving_sample_rows,
            salt_key_id=batch.salt_key_id,
            salt_hex=batch.salt_hex,
            salt_digest=batch.salt_digest,
            target_key_digests_by_table=batch.table_target_key_digests or None,
            capped_digest_keys_by_table=batch.table_capped_digest_keys or None,
        )
    else:
        delete_proving_sample_cache(store, batch.project_id, batch.source_id)


__all__ = [
    "ProvingSampleBatch",
    "RuntimeProvingRowStore",
    "create_runtime_proving_row_store",
    "delete_proving_sample_cache",
    "get_or_create_proving_salt",
    "load_cached_proving_samples",
    "load_cached_proving_samples_with_digests",
    "profile_structured_with_proving",
    "proving_checkpoint_acl_writers",
    "proving_checkpoints_dir",
    "proving_sample_path",
    "proving_samples_dir",
    "save_proving_sample_cache",
    "sync_proving_sample_cache",
]
