"""Pure grouping, wide-table splitting, and containment pinning helpers for sharding."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from opendv.modeling.token_utils import compact_json_dumps, count_tokens
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import DraftShardIR, DraftVaultIR
from opendv.verifier.l1_codemods import (
    build_entity_shard_provenance_map,
    validate_frozen_shared_hub_keys,
)

_SHARD_SFX_RE = re.compile(r"(?:_p(?:art)?\d+|_\d{2,8}|_shard\d+)$", re.IGNORECASE)


def _strip_ident(name: str) -> str:
    return name.strip().strip('[]"')


def _build_norm_table_map(t_id: Mapping[str, TableProfile]) -> dict[str, TableProfile]:
    norm: dict[str, TableProfile] = {}
    for t in t_id.values():
        norm.setdefault(_strip_ident(t.table_name).lower(), t)
        norm.setdefault(_strip_ident(t.table_id).lower(), t)
    return norm


def _resolve_table(
    raw_ref: str,
    t_id: Mapping[str, TableProfile],
    t_nm: Mapping[str, TableProfile],
    t_nm_norm: Mapping[str, TableProfile],
) -> TableProfile | None:
    stripped = _strip_ident(raw_ref)
    return (
        t_id.get(raw_ref)
        or t_nm.get(raw_ref)
        or t_id.get(stripped)
        or t_nm.get(stripped)
        or t_nm_norm.get(stripped.lower())
    )


def _est_tok(tables: Sequence[TableProfile]) -> int:
    return count_tokens(
        compact_json_dumps([
            {
                "id": t.table_id,
                "cols": [(c.col_name, c.sql_type, c.pk_ord, c.fk_ref) for c in t.columns],
            }
            for t in tables
        ])
    )


def extract_containment_pins(
    profiles: Sequence[SourceProfile],
    t_id: Mapping[str, TableProfile],
    t_nm: Mapping[str, TableProfile],
) -> dict[str, set[str]]:
    """Collect per-table lowercase containment column names, ignoring LOW_SUPPRESSED edges."""
    t_nm_norm = _build_norm_table_map(t_id)
    pin_by_tbl: dict[str, set[str]] = defaultdict(set)
    for p in profiles:
        for o in p.pk_containment_overlaps:
            if o.confidence_tier == "LOW_SUPPRESSED":
                continue
            for raw_tid, cols in (
                (o.left_table_id, (o.left_col, *o.left_cols)),
                (o.right_table_id, (o.right_col, *o.right_cols)),
            ):
                if (mt := _resolve_table(raw_tid, t_id, t_nm, t_nm_norm)) is not None:
                    for col in cols:
                        if col:
                            pin_by_tbl[mt.table_id].add(col.lower())
                            pin_by_tbl[mt.table_id].add(_strip_ident(col).lower())
    return pin_by_tbl


def _pinned(
    c: ColumnProfile,
    t: TableProfile,
    fk_cols: set[str],
    hubs: set[str],
    tbl_fk: AbstractSet[str] = frozenset(),
) -> bool:
    if c.is_pk or c.pk_ord is not None or c.fk_ref is not None:
        return True
    if t.best_non_surrogate_bk_candidate_col == c.col_name:
        return True
    if any(c.col_name in fd.determinant_cols for fd in t.approx_fd_clusters):
        return True
    low = c.col_name.lower()
    if low in tbl_fk or _strip_ident(low) in tbl_fk:
        return True
    return low in fk_cols or any(low in (s, f"{s}_id", f"{s}_key", f"{s}_code") for s in hubs)


def _split_wide_table(
    tbl: TableProfile,
    *,
    max_cols: int,
    tok_cap: int,
    fk_cols: set[str],
    hubs: set[str],
    tbl_fk: AbstractSet[str] = frozenset(),
) -> list[TableProfile]:
    if len(tbl.columns) <= max_cols and _est_tok([tbl]) <= tok_cap:
        return [tbl]
    pin = [c for c in tbl.columns if _pinned(c, tbl, fk_cols, hubs, tbl_fk)]
    pin_set = {c.col_name for c in pin}
    rest = [c for c in tbl.columns if c.col_name not in pin_set]
    if not rest:
        step = max(1, max_cols)
        return [
            tbl.model_copy(update={"columns": tbl.columns[i : i + step]})
            for i in range(0, len(tbl.columns), step)
        ]
    if len(pin) >= max_cols:
        fd_dets = {d for fd in tbl.approx_fd_clusters for d in fd.determinant_cols}
        pin_sorted = sorted(
            enumerate(pin),
            key=lambda item: (
                0 if (item[1].is_pk or item[1].pk_ord is not None) else (
                    1 if item[1].col_name in fd_dets else 2
                ),
                item[0],
            ),
        )
        pin = [c for _, c in pin_sorted[: max(1, max_cols // 3)]]
        ps = {c.col_name for c in pin}
        rest = [c for c in tbl.columns if c.col_name not in ps]
    if tbl.approx_fd_clusters:
        rest_by_name = {c.col_name: c for c in rest}
        seen_rest: set[str] = set()
        ordered_rest: list[ColumnProfile] = []
        for fd in tbl.approx_fd_clusters:
            for col_name in fd.dependent_cols:
                if col_name in rest_by_name and col_name not in seen_rest:
                    ordered_rest.append(rest_by_name[col_name])
                    seen_rest.add(col_name)
        for col in rest:
            if col.col_name not in seen_rest:
                ordered_rest.append(col)
        rest = ordered_rest
    room = max(1, max_cols - len(pin))
    out: list[TableProfile] = []
    idx = 0
    while idx < len(rest):
        take = room
        cand = tbl.model_copy(update={"columns": [*pin, *rest[idx : idx + take]]})
        while take > 1 and _est_tok([cand]) > tok_cap:
            take = max(1, take // 2)
            cand = tbl.model_copy(update={"columns": [*pin, *rest[idx : idx + take]]})
        out.append(cand)
        idx += take
    return out


def _fallback_groups(
    tables: Sequence[TableProfile],
    overlaps: Sequence[PkContainmentOverlap] = (),
) -> list[tuple[str, list[TableProfile]]]:
    if not tables:
        return []
    if any(t.cluster_id for t in tables):
        by_c: dict[str, list[TableProfile]] = defaultdict(list)
        for t in sorted(tables, key=lambda x: x.table_id):
            by_c[t.cluster_id or "cluster_default"].append(t)
        return sorted(by_c.items())

    by_id = {t.table_id: t for t in tables}
    t_nm = {t.table_name: t for t in tables}
    t_nm_norm = _build_norm_table_map(by_id)
    stems: dict[str, list[str]] = defaultdict(list)
    adj = _build_fk_containment_adjacency(by_id, t_nm, t_nm_norm, overlaps)
    for t in tables:
        stems[_SHARD_SFX_RE.sub("", t.table_name.strip().lower()) or t.table_name.lower()].append(
            t.table_id
        )
    for ids in stems.values():
        for o_id in ids[1:]:
            adj[ids[0]].add(o_id)
            adj[o_id].add(ids[0])
    vis: set[str] = set()
    groups: list[tuple[str, list[TableProfile]]] = []
    for tid in sorted(by_id):
        if tid in vis:
            continue
        stk, comp = [tid], []
        vis.add(tid)
        while stk:
            cur = stk.pop()
            comp.append(by_id[cur])
            for nb in sorted(adj[cur]):
                if nb not in vis:
                    vis.add(nb)
                    stk.append(nb)
        comp.sort(key=lambda x: x.table_id)
        groups.append((f"cluster_{len(groups) + 1:03d}", comp))
    return groups


def _build_fk_containment_adjacency(
    by_id: Mapping[str, TableProfile],
    t_nm: Mapping[str, TableProfile],
    t_nm_norm: Mapping[str, TableProfile],
    overlaps: Sequence[PkContainmentOverlap],
) -> dict[str, set[str]]:
    adj: dict[str, set[str]] = {tid: set() for tid in by_id}
    for t in by_id.values():
        for c in t.columns:
            if c.fk_ref:
                raw_tgt = c.fk_ref.rsplit(".", 2)[-2] if "." in c.fk_ref else c.fk_ref
                tgt = _resolve_table(raw_tgt, by_id, t_nm, t_nm_norm)
                if tgt and tgt.table_id != t.table_id:
                    adj[t.table_id].add(tgt.table_id)
                    adj[tgt.table_id].add(t.table_id)
    for o in overlaps:
        if o.confidence_tier == "LOW_SUPPRESSED":
            continue
        lt = _resolve_table(o.left_table_id, by_id, t_nm, t_nm_norm)
        rt = _resolve_table(o.right_table_id, by_id, t_nm, t_nm_norm)
        if lt and rt and lt.table_id != rt.table_id:
            adj[lt.table_id].add(rt.table_id)
            adj[rt.table_id].add(lt.table_id)
    return adj


def compute_boundary_neighbors_by_shard(
    profiles: Sequence[SourceProfile],
    cluster_tables_by_id: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
    """Compute cross-cluster neighbor table_ids per shard from FKs and PK containment edges."""
    by_id = {t.table_id: t for p in profiles for t in p.tables}
    t_nm = {t.table_name: t for t in by_id.values()}
    t_nm_norm = _build_norm_table_map(by_id)
    overlaps = [o for p in profiles for o in p.pk_containment_overlaps]
    adj = _build_fk_containment_adjacency(by_id, t_nm, t_nm_norm, overlaps)
    return {
        cid: sorted({nb for tid in owned for nb in adj.get(tid, ()) if nb not in owned_set})
        for cid, owned in cluster_tables_by_id.items()
        for owned_set in (set(owned),)
    }


def enforce_frozen_shared_hub_keys(
    merged: DraftVaultIR,
    raw_shards: Sequence[DraftShardIR],
    *,
    prior_draft_ir: DraftVaultIR | None,
    cluster_tables_by_id: Mapping[str, Sequence[str]],
    boundary_neighbors_by_shard: Mapping[str, Sequence[str]],
    telemetry: dict[str, Any] | None = None,
) -> DraftVaultIR:
    """Restore frozen shared-Hub business keys whenever any shard diverges across attempts."""
    if prior_draft_ir is None:
        return merged
    prov = build_entity_shard_provenance_map(
        raw_shards,
        cluster_tables_by_id=cluster_tables_by_id,
        boundary_neighbors_by_shard=boundary_neighbors_by_shard,
    )
    diverged: set[str] = set()
    for shard in raw_shards:
        diverged.update(validate_frozen_shared_hub_keys(prior_draft_ir, shard, prov))
    if not diverged:
        return merged
    prior_hubs = {h.hub_name: h for h in prior_draft_ir.hubs}
    updated_hubs = []
    for hub in merged.hubs:
        prior_h = prior_hubs.get(hub.hub_name)
        if hub.hub_name not in diverged or prior_h is None:
            updated_hubs.append(hub)
            continue
        prior_tbls = {(bk.source_id, bk.table_id) for bk in prior_h.business_keys}
        extra_bks = [
            bk for bk in hub.business_keys if (bk.source_id, bk.table_id) not in prior_tbls
        ]
        updated_hubs.append(
            hub.model_copy(update={"business_keys": [*prior_h.business_keys, *extra_bks]})
        )
    if telemetry is not None:
        telemetry["frozen_shared_hub_restored"] = sorted(diverged)
    return merged.model_copy(update={"hubs": updated_hubs})
