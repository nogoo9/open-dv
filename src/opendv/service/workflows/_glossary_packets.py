"""Cluster-sharded GlossaryBootstrapPacketBundle builder with auto-pruning."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Literal

from opendv.grounding.kernel.pii_core import (
    MASKED_PII_TOKEN,
    detect_pii_in_column_name,
    detect_pii_in_value,
    find_pii_spans,
    has_redacted_placeholder,
    sanitize_untrusted_text,
)
from opendv.grounding.structured._desc_cleaner import (
    compute_boilerplate_stoplist_from_bundles,
    sanitize_description,
    strip_boilerplate_spans,
)
from opendv.grounding.structured.steward_context import _AUDIT_COLS
from opendv.models.enrichment import TableRoleHint
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.grounding_packets import (
    BootstrapShardColumn,
    GlossaryBootstrapPacket,
    GlossaryBootstrapPacketBundle,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.sources.clustering import cluster_tables

_BOOTSTRAP_EXCLUDED_AUDIT_COLS: frozenset[str] = _AUDIT_COLS | frozenset(
    {
        "created_at",
        "updated_at",
        "deleted_at",
        "modified_at",
        "inserted_at",
        "loaded_at",
        "ingested_at",
        "etl_batch_id",
        "row_hash",
        "record_version",
        "is_deleted",
        "is_active",
        "archived_at",
    }
)
_COL_DESC_CAP = 512
_SURROGATE_ID_NAMES: frozenset[str] = frozenset({"id", "row_id", "rec_id", "surrogate_id"})


def _is_audit_or_surrogate_pruned(
    col: ColumnProfile,
    tbl: TableProfile,
    *,
    protected_cols: AbstractSet[str],
) -> bool:
    if col.col_name in protected_cols:
        return False
    low = col.col_name.strip().lower()
    if (
        low in _BOOTSTRAP_EXCLUDED_AUDIT_COLS
        or low.startswith(("etl_", "_etl_"))
        or low.endswith(("_hash_diff", "_hashdiff"))
    ):
        return True
    shape = col.shape_stats
    return bool(
        col.is_pk
        and shape is not None
        and shape.surrogate_kind in ("monotonic_int", "random_uuid_v4")
        and (
            (
                tbl.best_non_surrogate_bk_candidate_col is not None
                and col.col_name != tbl.best_non_surrogate_bk_candidate_col
            )
            or low in _SURROGATE_ID_NAMES
        )
    )


def _select_kept_columns(
    tbl: TableProfile,
    *,
    protected_cols: AbstractSet[str],
) -> list[ColumnProfile]:
    kept = [
        col
        for col in tbl.columns
        if not _is_audit_or_surrogate_pruned(col, tbl, protected_cols=protected_cols)
    ]
    if kept:
        return kept
    pks = [c for c in tbl.columns if c.is_pk]
    if pks:
        return pks[:1]
    return list(tbl.columns[:1])


def _clean_descriptions_by_col(
    table_profiles: Sequence[TableProfile],
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None,
    existing_glossary_labels: AbstractSet[str],
) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    if not catalog_metadata:
        return {}, {}
    bundles = [b for _, b in sorted(catalog_metadata.items())]
    all_t_names = {t.table_name for t in table_profiles}
    stoplist = compute_boilerplate_stoplist_from_bundles(
        bundles,
        table_names=all_t_names,
        active_glossary_labels=existing_glossary_labels,
    )
    tbl_best: dict[str, tuple[int, str]] = {}
    col_best: dict[tuple[str, str], tuple[int, str]] = {}
    for bundle in bundles:
        for entry in bundle.entries:
            prio = 1 if entry.origin == "catalog_comment" else 2
            if entry.column_name is None:
                prev_t = tbl_best.get(entry.table_id)
                if prev_t is None or prio >= prev_t[0]:
                    tbl_best[entry.table_id] = (prio, entry.raw_text)
            else:
                key = (entry.table_id, entry.column_name)
                prev_c = col_best.get(key)
                if prev_c is None or prio >= prev_c[0]:
                    col_best[key] = (prio, entry.raw_text)

    tbl_descs: dict[str, str] = {}
    for tid, (_, raw) in tbl_best.items():
        san = sanitize_description(raw, col_name=None, max_len=1024)
        cln = strip_boilerplate_spans(san, stoplist)
        if cln:
            tbl_descs[tid] = cln

    col_descs: dict[tuple[str, str], str] = {}
    for (tid, cname), (_, raw) in col_best.items():
        san = sanitize_description(raw, col_name=cname, max_len=_COL_DESC_CAP)
        cln = strip_boilerplate_spans(san, stoplist)
        if cln:
            col_descs[(tid, cname)] = cln
    return tbl_descs, col_descs


def _clean_desc_no_placeholder(
    text: str | None,
    *,
    col_name: str | None = None,
    exempt_high_entropy: bool = False,
) -> str | None:
    if text is None:
        return None
    s = str(text).strip()
    if not s or s == MASKED_PII_TOKEN or has_redacted_placeholder(s):
        return None
    if detect_pii_in_value(s, col_name=col_name, exempt_high_entropy=exempt_high_entropy):
        return None
    if find_pii_spans(
        s,
        col_name=col_name,
        exempt_high_entropy=exempt_high_entropy,
        include_redacted_leaks=True,
    ):
        return None
    return s


def _safe_observed_enum_values(col: ColumnProfile) -> list[str]:
    shape = col.shape_stats
    if shape is None:
        return []
    if (
        bool(col.pii_tags)
        or shape.pii_suppressed
        or bool(detect_pii_in_column_name(col.col_name))
    ):
        return []
    raw_vals = shape.observed_enum_values[:30]
    if not raw_vals:
        return []
    cleaned: list[str] = []
    for v in raw_vals:
        sv = _clean_desc_no_placeholder(v, col_name=col.col_name)
        if sv is None:
            return []
        cleaned.append(sv)
    return cleaned


def _resolve_fk_ref_target(
    fk_ref: str,
    known_tids: AbstractSet[str],
    tids_by_name_low: Mapping[str, list[str]],
) -> tuple[list[str], list[str]] | None:
    ref = fk_ref.strip()
    if "(" in ref and ref.endswith(")"):
        tpart, cpart = ref[:-1].split("(", 1)
        cnames = [c.strip() for c in cpart.split(",") if c.strip()]
    elif "." in ref:
        tpart, cpart = ref.rsplit(".", 1)
        cnames = [cpart.strip()] if cpart.strip() else []
    else:
        return None
    tclean = tpart.strip()
    tids = [tclean] if tclean in known_tids else list(tids_by_name_low.get(tclean.lower(), ()))
    return (tids, cnames) if (tids and cnames) else None


def build_bootstrap_packets(
    table_profiles: Sequence[TableProfile],
    *,
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None = None,
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    existing_glossary_labels: AbstractSet[str] = frozenset(),
    existing_glossary_term_ids: Sequence[str] = (),
    mode: Literal["cold_start", "additive_patch"] = "cold_start",
    max_tables_per_shard: int = 40,
    max_cols_per_shard: int = 300,
    doc_excerpts_by_cluster: Mapping[str, Sequence[str]] | None = None,
    table_role_hints_by_table: Mapping[str, TableRoleHint] | None = None,
) -> GlossaryBootstrapPacketBundle:
    """Build deterministic, auto-pruned, cluster-sharded GlossaryBootstrapPacketBundle."""
    if not table_profiles:
        return GlossaryBootstrapPacketBundle(
            packet_bundle_sha256=sha256_jcs({"shards": []}),
            shards=[],
        )

    fallback_clusters: dict[str, str] = {}
    if any(not t.cluster_id for t in table_profiles):
        clustered = cluster_tables(
            list(table_profiles), containment_overlaps=containment_overlaps
        )
        fallback_clusters = dict(clustered.table_to_cluster)

    tbl_descs, col_descs = _clean_descriptions_by_col(
        table_profiles, catalog_metadata, existing_glossary_labels
    )

    known_tids: set[str] = {t.table_id for t in table_profiles}
    tids_by_name_low: dict[str, list[str]] = {}
    for t in table_profiles:
        tids_by_name_low.setdefault(t.table_name.strip().lower(), []).append(t.table_id)

    valid_overlaps = [ov for ov in containment_overlaps if ov.confidence_tier != "LOW_SUPPRESSED"]
    containment_cols_by_tid: dict[str, set[str]] = {}
    targets_by_tid_col: dict[tuple[str, str], list[str]] = {}
    neighbors_by_tid_col: dict[tuple[str, str], set[str]] = {}
    edges_by_tid: dict[str, list[PkContainmentOverlap]] = {}
    for ov in valid_overlaps:
        lcols = ov.left_cols or [ov.left_col]
        rcols = ov.right_cols or [ov.right_col]
        containment_cols_by_tid.setdefault(ov.left_table_id, set()).update(lcols)
        containment_cols_by_tid.setdefault(ov.right_table_id, set()).update(rcols)
        edges_by_tid.setdefault(ov.left_table_id, []).append(ov)
        tgt_label = f"{ov.right_table_id}({','.join(rcols)})"
        out_nb = f"-> {tgt_label}"
        in_nb = f"<- {ov.left_table_id}({','.join(lcols)})"
        for lc in lcols:
            targets_by_tid_col.setdefault((ov.left_table_id, lc), []).append(tgt_label)
            neighbors_by_tid_col.setdefault((ov.left_table_id, lc.strip().lower()), set()).add(
                out_nb
            )
        for rc in rcols:
            neighbors_by_tid_col.setdefault((ov.right_table_id, rc.strip().lower()), set()).add(
                in_nb
            )

    for t in table_profiles:
        for col in t.columns:
            if not col.fk_ref:
                continue
            ref_str = col.fk_ref.strip()
            neighbors_by_tid_col.setdefault((t.table_id, col.col_name.strip().lower()), set()).add(
                f"-> {ref_str}"
            )
            resolved_fk = _resolve_fk_ref_target(ref_str, known_tids, tids_by_name_low)
            if resolved_fk is not None:
                tgt_tids, tgt_cnames = resolved_fk
                in_ref = f"<- {t.table_id}({col.col_name})"
                for tgt_tid in tgt_tids:
                    for tgt_c in tgt_cnames:
                        neighbors_by_tid_col.setdefault(
                            (tgt_tid, tgt_c.strip().lower()), set()
                        ).add(in_ref)

    by_cluster: dict[str, list[tuple[TableProfile, list[ColumnProfile]]]] = {}
    for tbl in sorted(table_profiles, key=lambda t: t.table_id):
        cid = tbl.cluster_id or fallback_clusters.get(tbl.table_id) or "cluster_001"
        protected: set[str] = set(containment_cols_by_tid.get(tbl.table_id, ()))
        for col in tbl.columns:
            if col.fk_ref or col.col_name in existing_glossary_labels:
                protected.add(col.col_name)
        if tbl.best_non_surrogate_bk_candidate_col:
            protected.add(tbl.best_non_surrogate_bk_candidate_col)
        kept = _select_kept_columns(tbl, protected_cols=protected)
        by_cluster.setdefault(cid, []).append((tbl, kept))

    raw_shards: list[
        tuple[
            str,
            str,
            list[BootstrapShardColumn],
            list[dict[str, str]],
            list[PkContainmentOverlap],
        ]
    ] = []

    def _pack_chunk(
        base_cid: str,
        shard_id: str,
        items: list[tuple[TableProfile, list[ColumnProfile]]],
    ) -> None:
        sig_map: dict[str, BootstrapShardColumn] = {}
        sig_cols: dict[str, list[str]] = {}
        summaries: list[dict[str, str]] = []
        chunk_tids: set[str] = set()
        for tbl, cols in items:
            chunk_tids.add(tbl.table_id)
            summary_row: dict[str, str] = {
                "table_id": tbl.table_id,
                "table_name": tbl.table_name,
                "row_count_est": str(tbl.row_count_est),
            }
            if tbl.table_id in tbl_descs:
                summary_row["description"] = tbl_descs[tbl.table_id]
            summaries.append(summary_row)
            for col in cols:
                targets = sorted(set(targets_by_tid_col.get((tbl.table_id, col.col_name), ())))
                cdesc = col_descs.get((tbl.table_id, col.col_name))
                distinct_ratio: float | None = (
                    col.shape_stats.distinct_ratio
                    if col.shape_stats is not None
                    else (
                        round(
                            min(1.0, max(0.0, col.distinct_count_est / float(tbl.row_count_est))),
                            6,
                        )
                        if tbl.row_count_est > 0
                        else None
                    )
                )
                obs_enums = _safe_observed_enum_values(col)
                raw_nbs = neighbors_by_tid_col.get((tbl.table_id, col.col_name.strip().lower()), ())
                fk_neighbors = sorted(
                    {
                        clean_nb
                        for nb in raw_nbs
                        if (
                            clean_nb := _clean_desc_no_placeholder(
                                nb, exempt_high_entropy=True
                            )
                        )
                        is not None
                    }
                )[:8]
                sig_hash = sha256_jcs(
                    {
                        "col_name": col.col_name,
                        "sql_type": col.sql_type,
                        "is_pk": col.is_pk,
                        "nullable": col.nullable,
                        "cleaned_description": cdesc,
                        "containment_targets": targets,
                        "distinct_ratio": distinct_ratio,
                        "observed_enum_values": obs_enums,
                        "fk_neighbors": fk_neighbors,
                    }
                )[:12]
                if sig_hash not in sig_map:
                    sig_cols[sig_hash] = [col.col_name]
                    sig_map[sig_hash] = BootstrapShardColumn(
                        table_id=tbl.table_id,
                        table_name=tbl.table_name,
                        signature_hash=sig_hash,
                        sample_col_names=[col.col_name],
                        sql_type=col.sql_type,
                        nullable=col.nullable,
                        is_pk=col.is_pk,
                        cleaned_description=cdesc,
                        containment_targets=targets,
                        distinct_ratio=distinct_ratio,
                        observed_enum_values=obs_enums,
                        fk_neighbors=fk_neighbors,
                    )
                elif col.col_name not in sig_cols[sig_hash] and len(sig_cols[sig_hash]) < 5:
                    sig_cols[sig_hash].append(col.col_name)
                    sig_map[sig_hash] = sig_map[sig_hash].model_copy(
                        update={"sample_col_names": list(sig_cols[sig_hash])}
                    )

        seen_edges: set[str] = set()
        chunk_edges: list[PkContainmentOverlap] = []
        for tid in sorted(chunk_tids):
            for ov in edges_by_tid.get(tid, ()):
                ek = sha256_jcs(ov.model_dump(mode="json"))
                if ek not in seen_edges:
                    seen_edges.add(ek)
                    chunk_edges.append(ov)
        raw_shards.append((base_cid, shard_id, list(sig_map.values()), summaries, chunk_edges))

    for cid in sorted(by_cluster):
        entries = by_cluster[cid]
        total_cols = sum(len(cols) for _, cols in entries)
        if len(entries) <= max_tables_per_shard and total_cols <= max_cols_per_shard:
            _pack_chunk(cid, cid, entries)
            continue

        sub_idx = 1
        cur_batch: list[tuple[TableProfile, list[ColumnProfile]]] = []
        cur_cols = 0
        for tbl, cols in entries:
            if len(cols) > max_cols_per_shard:
                if cur_batch:
                    _pack_chunk(cid, f"{cid}_s{sub_idx}", cur_batch)
                    sub_idx += 1
                    cur_batch = []
                    cur_cols = 0
                for start in range(0, len(cols), max_cols_per_shard):
                    _pack_chunk(
                        cid,
                        f"{cid}_s{sub_idx}",
                        [(tbl, cols[start : start + max_cols_per_shard])],
                    )
                    sub_idx += 1
                continue
            if cur_batch and (
                len(cur_batch) + 1 > max_tables_per_shard
                or cur_cols + len(cols) > max_cols_per_shard
            ):
                _pack_chunk(cid, f"{cid}_s{sub_idx}", cur_batch)
                sub_idx += 1
                cur_batch = []
                cur_cols = 0
            cur_batch.append((tbl, cols))
            cur_cols += len(cols)
        if cur_batch:
            _pack_chunk(cid, f"{cid}_s{sub_idx}", cur_batch)

    total_shards = len(raw_shards)
    base_ids = sorted(set(existing_glossary_term_ids))
    packets: list[GlossaryBootstrapPacket] = []
    for base_cid, shard_id, sigs, summaries, chunk_edges in raw_shards:
        raw_excerpts = (
            (doc_excerpts_by_cluster or {}).get(shard_id)
            or (doc_excerpts_by_cluster or {}).get(base_cid)
            or ()
        )
        shard_excerpts = [
            sanitized
            for text in list(raw_excerpts)[:4]
            if (sanitized := sanitize_untrusted_text(str(text), max_len=600).strip())
        ]
        hint_map = table_role_hints_by_table or {}
        shard_hints = [
            hint_map[tid]
            for s in summaries
            if (tid := s.get("table_id")) and tid in hint_map
        ]
        body: dict[str, object] = {
            "schema_version": 1,
            "shard_id": shard_id,
            "total_shards": total_shards,
            "mode": mode,
            "base_glossary_term_ids": base_ids,
            "deduplicated_signatures": [s.model_dump(mode="json") for s in sigs],
            "table_summaries": summaries,
            "containment_edges": [e.model_dump(mode="json") for e in chunk_edges],
        }
        if shard_excerpts:
            body["doc_excerpts"] = shard_excerpts
        if shard_hints:
            body["table_role_hints"] = [h.model_dump(mode="json") for h in shard_hints]
        packets.append(
            GlossaryBootstrapPacket(
                packet_sha256=sha256_jcs(body),
                shard_id=shard_id,
                total_shards=total_shards,
                mode=mode,
                base_glossary_term_ids=base_ids,
                deduplicated_signatures=sigs,
                table_summaries=summaries,
                containment_edges=chunk_edges,
                doc_excerpts=shard_excerpts,
                table_role_hints=shard_hints,
            )
        )
    bundle_sha = sha256_jcs([p.model_dump(mode="json") for p in packets])
    return GlossaryBootstrapPacketBundle(packet_bundle_sha256=bundle_sha, shards=packets)


__all__ = ["_BOOTSTRAP_EXCLUDED_AUDIT_COLS", "build_bootstrap_packets"]
