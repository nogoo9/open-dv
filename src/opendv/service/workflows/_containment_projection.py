"""Multi-key containment grouping, LogicalFkEdge index, and cross-source containment cache."""

from __future__ import annotations

import os
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Literal

from opendv.models.grounding_packets import ContainmentDiagnostics
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.project.spi import RuntimeCoordinationStore
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._discovery_run_ctx import compute_profiles_fp
from opendv.service.workflows._vault_proving import load_cached_proving_samples_with_digests
from opendv.sources.containment import compute_pk_containment_overlaps_with_diagnostics
from opendv.verifier._v6b_ontology_ap import SOURCE_PREFIX_RE

EdgeKind = Literal["foreign_key", "self_table_hierarchy", "composite_fk", "lookup"]

_QUOTE_CHARS = '[]"`'
_PAREN_FK_RE = re.compile(r"^\s*(.+?)\s*\(\s*([^()]+?)\s*\)\s*$")


@dataclass(frozen=True, slots=True)
class LogicalFkEdge:
    """Atomic single- or multi-column logical foreign-key edge for projection."""

    left_cols: tuple[str, ...]
    right_table_id: str
    right_cols: tuple[str, ...]
    target_is_ap12: bool
    edge_kind: EdgeKind
    overlap: PkContainmentOverlap | None = None


@dataclass(frozen=True, slots=True)
class ContainmentIndex:
    """Deterministic per-table LogicalFkEdge index with composite-FK subsumption."""

    edges_by_table: dict[str, tuple[LogicalFkEdge, ...]]
    fk_cols_by_table: dict[str, frozenset[str]]
    table_id_lookup: dict[str, str]


def _strip_ident_quotes(raw: str) -> str:
    parts = [p.strip().strip(_QUOTE_CHARS).strip() for p in raw.strip().split(".")]
    return ".".join(p for p in parts if p)


def _register_table_aliases(
    lookup: dict[str, str],
    key: str,
    target_tid: str,
) -> None:
    clean = key.strip()
    if not clean:
        return
    unquoted = _strip_ident_quotes(clean)
    variants = [
        clean,
        unquoted,
        clean.casefold(),
        unquoted.casefold(),
    ]
    if "." in unquoted:
        unqual = unquoted.rsplit(".", 1)[-1]
        variants.extend([unqual, unqual.casefold()])
    no_src = SOURCE_PREFIX_RE.sub("", unquoted)
    if no_src and no_src != unquoted:
        variants.extend([no_src, no_src.casefold()])
    for v in variants:
        if v:
            lookup.setdefault(v, target_tid)


def _resolve_table_alias(raw_tbl: str, table_id_lookup: Mapping[str, str]) -> str | None:
    clean = raw_tbl.strip()
    if not clean:
        return None
    unquoted = _strip_ident_quotes(clean)
    for cand in (clean, unquoted, clean.casefold(), unquoted.casefold()):
        if cand in table_id_lookup:
            return table_id_lookup[cand]
    if "." in unquoted:
        unqual = unquoted.rsplit(".", 1)[-1]
        for cand in (unqual, unqual.casefold()):
            if cand in table_id_lookup:
                return table_id_lookup[cand]
    return None


def parse_fk_ref(
    fk_ref: str,
    *,
    table_id_lookup: Mapping[str, str],
) -> tuple[str | None, str | None]:
    """Parse 'Table(col)', 'Schema.Table(col)', '[Order Details](OrderID)', or 'Schema.Table.col'."""  # noqa: E501
    raw = fk_ref.strip()
    if not raw:
        return None, None
    paren_m = _PAREN_FK_RE.fullmatch(raw)
    if paren_m is not None:
        tbl_part, col_part = paren_m.group(1), paren_m.group(2)
        rtid = _resolve_table_alias(tbl_part, table_id_lookup)
        col_clean = _strip_ident_quotes(col_part)
        return rtid, (col_clean or None)

    if "." in raw:
        tbl_part, col_part = raw.rsplit(".", 1)
        rtid = _resolve_table_alias(tbl_part, table_id_lookup)
        if rtid is not None:
            return rtid, (_strip_ident_quotes(col_part) or None)
        tbl_head, col_tail = raw.split(".", 1)
        rtid = _resolve_table_alias(tbl_head, table_id_lookup)
        if rtid is not None:
            return rtid, (_strip_ident_quotes(col_tail) or None)
    return _resolve_table_alias(raw, table_id_lookup), None


def _edge_rank_key(edge: LogicalFkEdge) -> tuple[int, bool, str, tuple[str, ...]]:
    return (
        -len(edge.left_cols),
        edge.edge_kind != "composite_fk",
        edge.right_table_id,
        edge.left_cols,
    )


def build_containment_index(
    table_profiles: Sequence[TableProfile],
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    *,
    table_id_map: Mapping[str, str] | None = None,
    ap12_table_ids: AbstractSet[str] = frozenset(),
) -> ContainmentIndex:
    """Group declared + containment FKs into composite-subsumed LogicalFkEdge entries."""
    table_id_lookup: dict[str, str] = {}
    pks_by_tid: dict[str, list[ColumnProfile]] = {}

    for tbl in table_profiles:
        _register_table_aliases(table_id_lookup, tbl.table_id, tbl.table_id)
        _register_table_aliases(table_id_lookup, tbl.table_name, tbl.table_id)
        pk_indexed = [
            (c.pk_ord if c.pk_ord is not None else 999, idx, c)
            for idx, c in enumerate(tbl.columns)
            if c.is_pk
        ]
        pk_indexed.sort(key=lambda item: (item[0], item[1]))
        pks_by_tid[tbl.table_id] = [c for _, _, c in pk_indexed]

    if table_id_map:
        for k, v in table_id_map.items():
            _register_table_aliases(table_id_lookup, k, v)

    edges_map: dict[tuple[str, tuple[str, ...], str], LogicalFkEdge] = {}

    for ov in containment_overlaps:
        if ov.confidence_tier == "LOW_SUPPRESSED":
            continue
        ltid = table_id_lookup.get(ov.left_table_id) or ov.left_table_id
        rtid = table_id_lookup.get(ov.right_table_id) or ov.right_table_id
        lcols = tuple(ov.left_cols) if ov.left_cols else (ov.left_col,)
        rcols = tuple(ov.right_cols) if ov.right_cols else (ov.right_col,)
        is_ap12 = rtid in ap12_table_ids
        kind: EdgeKind = ov.edge_kind or ("composite_fk" if len(lcols) >= 2 else "foreign_key")
        if ltid == rtid and len(lcols) == 1:
            kind = "self_table_hierarchy"
        elif is_ap12 and len(lcols) == 1 and kind != "self_table_hierarchy":
            kind = "lookup"
        key = (ltid, lcols, rtid)
        prev = edges_map.get(key)
        if prev is None or (prev.overlap is None or ov.overlap_ratio > prev.overlap.overlap_ratio):
            edges_map[key] = LogicalFkEdge(
                left_cols=lcols,
                right_table_id=rtid,
                right_cols=rcols,
                target_is_ap12=is_ap12,
                edge_kind=kind,
                overlap=ov,
            )

    for tbl in table_profiles:
        ltid = tbl.table_id
        grouped_by_target: dict[str, list[tuple[str, str]]] = {}
        for col in tbl.columns:
            if not col.fk_ref:
                continue
            parsed_rtid, parsed_rcol = parse_fk_ref(col.fk_ref, table_id_lookup=table_id_lookup)
            if parsed_rtid is None:
                continue
            grouped_by_target.setdefault(parsed_rtid, []).append((col.col_name, parsed_rcol or ""))

        for rtid, pairs in grouped_by_target.items():
            r_pks = pks_by_tid.get(rtid, [])
            r_pk_order = {c.col_name.casefold(): i for i, c in enumerate(r_pks)}
            is_ap12 = rtid in ap12_table_ids
            distinct_rcols = {rc.casefold() for _, rc in pairs if rc}
            if len(r_pks) >= 2 and len(pairs) >= 2 and len(distinct_rcols) >= 2:
                # Group columns targeting distinct composite PK slots of rtid in pk_ord order.
                slot_map: dict[str, list[tuple[str, str]]] = {}
                for lc, rc in pairs:
                    slot_map.setdefault(rc.casefold() or lc.casefold(), []).append((lc, rc))
                if all(len(v) == 1 for v in slot_map.values()):
                    ordered_pairs = sorted(
                        pairs,
                        key=lambda p: (r_pk_order.get(p[1].casefold(), 999), p[0]),
                    )
                    lcols = tuple(lc for lc, _ in ordered_pairs)
                    rcols = tuple(rc for _, rc in ordered_pairs if rc)
                    key = (ltid, lcols, rtid)
                    prev = edges_map.get(key)
                    edges_map[key] = LogicalFkEdge(
                        left_cols=lcols,
                        right_table_id=rtid,
                        right_cols=rcols,
                        target_is_ap12=is_ap12,
                        edge_kind="composite_fk",
                        overlap=prev.overlap if prev else None,
                    )
                    continue

            for lc, rc in pairs:
                lcols = (lc,)
                rcols = (rc,) if rc else ()
                kind = (
                    "self_table_hierarchy"
                    if ltid == rtid
                    else ("lookup" if is_ap12 else "foreign_key")
                )
                key = (ltid, lcols, rtid)
                prev = edges_map.get(key)
                edges_map[key] = LogicalFkEdge(
                    left_cols=lcols,
                    right_table_id=rtid,
                    right_cols=rcols or (prev.right_cols if prev else ()),
                    target_is_ap12=is_ap12,
                    edge_kind=kind,
                    overlap=prev.overlap if prev else None,
                )

    composite_edges_by_pair: dict[tuple[str, str], list[LogicalFkEdge]] = {}
    for (ltid, lcols, rtid), edge in edges_map.items():
        if len(lcols) >= 2:
            composite_edges_by_pair.setdefault((ltid, rtid), []).append(edge)

    filtered_edges: dict[str, list[LogicalFkEdge]] = {}
    for (ltid, lcols, rtid), edge in edges_map.items():
        if len(lcols) == 1:
            comp_list = composite_edges_by_pair.get((ltid, rtid), ())
            if any(lcols[0] in ce.left_cols for ce in comp_list):
                continue
        filtered_edges.setdefault(ltid, []).append(edge)

    edges_by_table: dict[str, tuple[LogicalFkEdge, ...]] = {}
    fk_cols_by_table: dict[str, frozenset[str]] = {}
    for tid, edge_list in filtered_edges.items():
        sorted_edges = tuple(sorted(edge_list, key=_edge_rank_key))
        edges_by_table[tid] = sorted_edges
        fk_cols_by_table[tid] = frozenset(col for e in sorted_edges for col in e.left_cols)

    return ContainmentIndex(
        edges_by_table=edges_by_table,
        fk_cols_by_table=fk_cols_by_table,
        table_id_lookup=table_id_lookup,
    )


def logical_fks_for_table(
    index: ContainmentIndex | None,
    table_id: str,
) -> tuple[LogicalFkEdge, ...]:
    """Return ordered LogicalFkEdge tuple for table_id, or empty tuple."""
    if index is None:
        return ()
    return index.edges_by_table.get(table_id, ())


_CACHE_LOCK = threading.Lock()
_MAX_PROJECT_CONTAINMENT_CACHE_ENTRIES = 32
_PROJECT_CONTAINMENT_CACHE: OrderedDict[
    tuple[str, str],
    tuple[str, tuple[PkContainmentOverlap, ...], ContainmentDiagnostics],
] = OrderedDict()


def _cache_key(runtime_store: RuntimeCoordinationStore, project_id: str) -> tuple[str, str]:
    return (os.path.realpath(os.fspath(runtime_store.runtime_project_dir(project_id))), project_id)


def get_or_compute_project_containment(
    runtime_store: RuntimeCoordinationStore,
    secret_store: KeyringSecretStore | None,
    project_id: str,
    profiles: Sequence[SourceProfile],
    *,
    proving_sample_rows: int = 200,
    real_row_proving: bool = True,
) -> tuple[list[PkContainmentOverlap], ContainmentDiagnostics]:
    """Compute project-wide cross-source containment overlaps and diagnostics with fp caching."""
    if not profiles:
        return [], ContainmentDiagnostics()
    profiles_list = list(profiles)
    fp = compute_profiles_fp(profiles_list)
    key = _cache_key(runtime_store, project_id)
    with _CACHE_LOCK:
        cached = _PROJECT_CONTAINMENT_CACHE.get(key)
        if cached is not None and cached[0] == fp:
            _PROJECT_CONTAINMENT_CACHE.move_to_end(key)
            return list(cached[1]), cached[2]

    rows_by_table, sample_flags, digests_by_table = load_cached_proving_samples_with_digests(
        runtime_store,
        secret_store,
        project_id,
        profiles_list,
        proving_sample_rows=proving_sample_rows,
        real_row_proving=real_row_proving,
    )
    salt_hex = (
        secret_store.get_secret(f"PROVING_SALT_{project_id}")
        if secret_store is not None
        else None
    )
    overlaps, diagnostics = compute_pk_containment_overlaps_with_diagnostics(
        profiles_list,
        rows_by_table,
        table_sample_flags=sample_flags,
        target_key_digests_by_table=digests_by_table or None,
        digest_salt=salt_hex,
    )
    with _CACHE_LOCK:
        _PROJECT_CONTAINMENT_CACHE[key] = (fp, tuple(overlaps), diagnostics)
        _PROJECT_CONTAINMENT_CACHE.move_to_end(key)
        while len(_PROJECT_CONTAINMENT_CACHE) > _MAX_PROJECT_CONTAINMENT_CACHE_ENTRIES:
            _PROJECT_CONTAINMENT_CACHE.popitem(last=False)
    return overlaps, diagnostics


def invalidate_project_containment_cache(
    runtime_store: RuntimeCoordinationStore,
    project_id: str,
) -> None:
    """Evict cached cross-source containment results for (runtime_project_dir, project_id)."""
    key = _cache_key(runtime_store, project_id)
    with _CACHE_LOCK:
        _PROJECT_CONTAINMENT_CACHE.pop(key, None)


__all__ = [
    "ContainmentIndex",
    "EdgeKind",
    "LogicalFkEdge",
    "build_containment_index",
    "get_or_compute_project_containment",
    "invalidate_project_containment_cache",
    "logical_fks_for_table",
    "parse_fk_ref",
]
