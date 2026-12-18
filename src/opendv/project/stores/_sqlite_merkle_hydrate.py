"""Fail-closed reassembly helpers for Merkle JCS artifact storage."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.json_hasher import CanonicalizationError, loads_jcs
from opendv.models.merkle import MerkleArtifactManifest, MerkleEntityKind
from opendv.models.project_spi import ArtifactKind

_VAULT_IR_LIST_SPECS: Final[tuple[tuple[str, MerkleEntityKind, str], ...]] = (
    ("bronze_tables", "bronze_table", "table_name"),
    ("staging_views", "staging_view", "view_name"),
    ("hubs", "hub", "hub_name"),
    ("links", "link", "link_name"),
    ("satellites", "satellite", "sat_name"),
    ("reference_tables", "ref_table", "ref_name"),
    ("pit_bridges", "pit_bridge", "object_name"),
    ("business_rule_sats", "business_rule_sat", "sat_name"),
    ("information_marts", "mart_view", "view_name"),
)

_KIND_ALLOWED_LEAVES: Final[dict[ArtifactKind, frozenset[str]]] = {
    ArtifactKind.VAULT_IR: frozenset(
        {ek for _, ek, _ in _VAULT_IR_LIST_SPECS} | {"column_triage_slice"}
    ),
    ArtifactKind.SOURCE_PROFILE: frozenset({"table_profile", "table_overlap_slice"}),
    ArtifactKind.ONTOLOGY: frozenset({"concept_binding_slice"}),
    ArtifactKind.CATALOG_DESCRIPTIONS: frozenset({"catalog_description_slice"}),
    ArtifactKind.EVOLUTION_LOCK: frozenset(
        {"evolution_column_slice", "evolution_sat_slice", "evolution_alias_slice"}
    ),
}

ORDER_KEY: Final[str] = "_merkle_order"
LOGICAL_SHA_KEY: Final[str] = "logical_content_sha256"
MANIFEST_SHA_KEY: Final[str] = "manifest_sha256"
_EVO_EMPTY_COLS: Final[str] = "__evo_empty_cols__"
_EVO_EMPTY_TYPES: Final[str] = "__evo_empty_types__"


def corrupt_error(detail: str, *, revision_id: str | None = None) -> OpenDVError:
    """Construct a fail-closed SQLITE_CORRUPT OpenDVError."""
    ctx: dict[str, str | int | bool | None] = {"reason": "SQLITE_CORRUPT"}
    if revision_id is not None:
        ctx["revision_id"] = revision_id
    return OpenDVError(detail, error_code=ErrorCode.INTERNAL_SERVER_ERROR, context=ctx)


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _require_field(obj: dict[str, Any], key: str, expected_type: type[Any], rev_id: str) -> Any:
    if key not in obj or not isinstance(obj[key], expected_type):
        raise corrupt_error(f"Leaf missing valid field '{key}'.", revision_id=rev_id)
    return obj[key]


def _unwrap_catalog_slice(slice_obj: dict[str, Any], *, revision_id: str) -> list[dict[str, Any]]:
    col_descs = slice_obj.get("column_descriptions")
    if not isinstance(col_descs, dict):
        raise corrupt_error("Invalid catalog_description_slice structure.", revision_id=revision_id)
    try:
        ordered = sorted(col_descs.items(), key=lambda kv: int(kv[0].split(":", 1)[0]))
        out: list[dict[str, Any]] = []
        for _, raw_entry in ordered:
            if not isinstance(raw_entry, str):
                raise corrupt_error(
                    "Catalog slice entry is not a string.", revision_id=revision_id
                )
            parsed = loads_jcs(raw_entry)
            if not isinstance(parsed, dict):
                raise corrupt_error(
                    "Catalog slice entry is not an object.", revision_id=revision_id
                )
            out.append(parsed)
        return out
    except (CanonicalizationError, ValueError, TypeError) as exc:
        raise corrupt_error(
            f"Catalog description slice decode failed: {exc}", revision_id=revision_id
        ) from exc


def _require_bucket(
    manifest: MerkleArtifactManifest,
    fetched: Mapping[MerkleEntityKind, dict[str, dict[str, Any]]],
    ekind: MerkleEntityKind,
    *,
    revision_id: str,
) -> dict[str, dict[str, Any]] | None:
    if ekind not in manifest.sorted_leaves:
        return None
    bucket = fetched.get(ekind)
    if bucket is None or set(bucket) != set(manifest.sorted_leaves[ekind]):
        raise corrupt_error(
            f"Missing or incomplete leaf bucket '{ekind}'.", revision_id=revision_id
        )
    return bucket


def _restore_keyed_list(
    bucket: dict[str, dict[str, Any]],
    order_raw: Any,
    field: str,
    *,
    revision_id: str,
) -> list[dict[str, Any]]:
    sorted_keys = sorted(bucket)
    if order_raw is None:
        return [bucket[k] for k in sorted_keys]
    if not isinstance(order_raw, list) or len(order_raw) != len(sorted_keys):
        raise corrupt_error(f"Corrupt _merkle_order for '{field}'.", revision_id=revision_id)
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    for idx in order_raw:
        if not _is_int(idx) or idx < 0 or idx >= len(sorted_keys) or idx in seen:
            raise corrupt_error(f"Invalid order index in '{field}'.", revision_id=revision_id)
        seen.add(idx)
        out.append(bucket[sorted_keys[idx]])
    return out


def _unbucket_rle(
    bucket: dict[str, dict[str, Any]],
    unwrap: Callable[[dict[str, Any]], list[dict[str, Any]]],
    rle_raw: Any,
    field: str,
    *,
    revision_id: str,
) -> list[dict[str, Any]]:
    sorted_tids = sorted(bucket)
    if rle_raw is None:
        return [item for tid in sorted_tids for item in unwrap(bucket[tid])]
    if not isinstance(rle_raw, list):
        raise corrupt_error(f"Corrupt RLE _merkle_order for '{field}'.", revision_id=revision_id)
    iters = {tid: iter(unwrap(bucket[tid])) for tid in sorted_tids}
    out: list[dict[str, Any]] = []
    for pair in rle_raw:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not _is_int(pair[0])
            or not _is_int(pair[1])
            or pair[0] < 0
            or pair[0] >= len(sorted_tids)
            or pair[1] < 1
        ):
            raise corrupt_error(f"Invalid RLE entry in '{field}'.", revision_id=revision_id)
        it = iters[sorted_tids[pair[0]]]
        for _ in range(pair[1]):
            try:
                out.append(next(it))
            except StopIteration as exc:
                raise corrupt_error(
                    f"Exhausted slice entries in '{field}'.", revision_id=revision_id
                ) from exc
    for tid, it in iters.items():
        if next(it, None) is not None:
            raise corrupt_error(
                f"Unconsumed slice entries for '{tid}' in '{field}'.", revision_id=revision_id
            )
    return out


def _reassemble_evolution_lock(
    manifest: MerkleArtifactManifest,
    fetched: Mapping[MerkleEntityKind, dict[str, dict[str, Any]]],
    result: dict[str, Any],
    order_map: dict[str, Any],
    revision_id: str,
) -> None:
    col_b = _require_bucket(manifest, fetched, "evolution_column_slice", revision_id=revision_id)
    if col_b is not None:
        sorted_tids = sorted(col_b)

        def _idx_set(key: str) -> set[str]:
            raw_idxs = order_map.get(key)
            if raw_idxs is None:
                return set()
            if not isinstance(raw_idxs, list) or any(
                not _is_int(i) or i < 0 or i >= len(sorted_tids) for i in raw_idxs
            ):
                raise corrupt_error(f"Corrupt index list '{key}'.", revision_id=revision_id)
            return {sorted_tids[i] for i in raw_idxs}

        empty_cols = _idx_set(_EVO_EMPTY_COLS)
        empty_types = _idx_set(_EVO_EMPTY_TYPES)
        lsc_out: dict[str, Any] = {}
        lsct_out: dict[str, Any] = {}
        hwm_out: dict[str, int] = {}
        for tid in sorted_tids:
            slc = col_b[tid]
            cols = _require_field(slc, "locked_columns", list, revision_id)
            types = _require_field(slc, "locked_types", dict, revision_id)
            hwms = _require_field(slc, "iceberg_high_water_marks", dict, revision_id)
            if cols or tid in empty_cols:
                lsc_out[tid] = cols
            if types or tid in empty_types:
                lsct_out[tid] = types
            hwm_out.update(hwms)
        for k, val in (
            ("locked_source_columns", lsc_out),
            ("locked_source_column_types", lsct_out),
            ("iceberg_high_water_marks", hwm_out),
        ):
            if val:
                result[k] = val
    sat_b = _require_bucket(manifest, fetched, "evolution_sat_slice", revision_id=revision_id)
    if sat_b is not None:
        result["locked_sat_specs"] = {
            k: _require_field(sat_b[k], "locked_sat_spec", dict, revision_id)
            for k in sorted(sat_b)
        }
    alias_b = _require_bucket(manifest, fetched, "evolution_alias_slice", revision_id=revision_id)
    if alias_b is not None:
        result["physical_aliases"] = {
            k: _require_field(alias_b[k], "physical_alias", str, revision_id)
            for k in sorted(alias_b)
        }


def reassemble_payload_from_leaves(
    manifest: MerkleArtifactManifest,
    fetched: Mapping[MerkleEntityKind, dict[str, dict[str, Any]]],
    *,
    revision_id: str,
) -> dict[str, Any]:
    """Reconstruct the full artifact dict fail-closed from manifest header and leaf dicts."""
    result = dict(manifest.header)
    result.pop(LOGICAL_SHA_KEY, None)
    result.pop(MANIFEST_SHA_KEY, None)
    order_raw = result.pop(ORDER_KEY, None)
    if order_raw is not None and not isinstance(order_raw, dict):
        raise corrupt_error("Corrupt _merkle_order container.", revision_id=revision_id)
    order_map: dict[str, Any] = order_raw if isinstance(order_raw, dict) else {}
    kind = manifest.artifact_kind
    extra_kinds = set(manifest.sorted_leaves) - _KIND_ALLOWED_LEAVES.get(kind, frozenset())
    if extra_kinds:
        raise corrupt_error(
            f"Unexpected leaf kind(s) {sorted(extra_kinds)} for '{kind}'.",
            revision_id=revision_id,
        )

    if kind == ArtifactKind.VAULT_IR:
        for field, ekind, _ in _VAULT_IR_LIST_SPECS:
            bucket = _require_bucket(manifest, fetched, ekind, revision_id=revision_id)
            if bucket is not None:
                result[field] = _restore_keyed_list(
                    bucket, order_map.get(field), field, revision_id=revision_id
                )
        triage_b = _require_bucket(
            manifest, fetched, "column_triage_slice", revision_id=revision_id
        )
        if triage_b is not None:
            result["column_triage"] = _unbucket_rle(
                triage_b,
                lambda s: _require_field(s, "entries", list, revision_id),
                order_map.get("column_triage"),
                "column_triage",
                revision_id=revision_id,
            )
    elif kind == ArtifactKind.SOURCE_PROFILE:
        tbl_b = _require_bucket(manifest, fetched, "table_profile", revision_id=revision_id)
        if tbl_b is not None:
            result["tables"] = _restore_keyed_list(
                tbl_b, order_map.get("tables"), "tables", revision_id=revision_id
            )
        ov_b = _require_bucket(manifest, fetched, "table_overlap_slice", revision_id=revision_id)
        if ov_b is not None:
            result["pk_containment_overlaps"] = _unbucket_rle(
                ov_b,
                lambda s: _require_field(s, "overlaps", list, revision_id),
                order_map.get("pk_containment_overlaps"),
                "pk_containment_overlaps",
                revision_id=revision_id,
            )
    elif kind == ArtifactKind.ONTOLOGY:
        cb_b = _require_bucket(manifest, fetched, "concept_binding_slice", revision_id=revision_id)
        if cb_b is not None:
            concepts = result.get("concepts")
            if not isinstance(concepts, list):
                raise corrupt_error(
                    "Ontology manifest missing concepts list.", revision_id=revision_id
                )
            result["concepts"] = [
                {
                    **c,
                    "table_bindings": _require_field(
                        cb_b[str(c["concept_uri"])], "bindings", list, revision_id
                    ),
                }
                if isinstance(c, dict) and str(c.get("concept_uri")) in cb_b
                else c
                for c in concepts
            ]
    elif kind == ArtifactKind.CATALOG_DESCRIPTIONS:
        cd_b = _require_bucket(
            manifest, fetched, "catalog_description_slice", revision_id=revision_id
        )
        if cd_b is not None:
            result["entries"] = _unbucket_rle(
                cd_b,
                lambda s: _unwrap_catalog_slice(s, revision_id=revision_id),
                order_map.get("entries"),
                "entries",
                revision_id=revision_id,
            )
    elif kind == ArtifactKind.EVOLUTION_LOCK:
        _reassemble_evolution_lock(manifest, fetched, result, order_map, revision_id)
    return result


__all__ = [
    "LOGICAL_SHA_KEY",
    "MANIFEST_SHA_KEY",
    "ORDER_KEY",
    "_EVO_EMPTY_COLS",
    "_EVO_EMPTY_TYPES",
    "_VAULT_IR_LIST_SPECS",
    "corrupt_error",
    "reassemble_payload_from_leaves",
]
