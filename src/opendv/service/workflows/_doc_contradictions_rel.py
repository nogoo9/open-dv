"""Contradiction Check 6 (RELATIONSHIP_CONTAINMENT_MISMATCH) & shared contradiction helpers."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.enrichment import ContradictionProvenance, RetrievedDocumentBlock
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology_deltas import AddRelationship, OntologyDelta
from opendv.models.pii_tokenizer import has_redacted_placeholder
from opendv.models.project import OntologyWaiverSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import DecimalType, map_sql_to_portable_type

_NON_INT_SHAPES = frozenset({
    "UUID", "CODE_UPPER", "EMAIL", "ISO_DATE", "ISO_TIMESTAMP", "FREE_TEXT", "BOOLEAN", "DECIMAL",
})


def _is_waived(
    check_id: str,
    table_id: str,
    col_name: str | None,
    waivers: Sequence[OntologyWaiverSpec],
    *,
    concept_uri: str | None = None,
) -> bool:
    targets = {table_id.lower()}
    if concept_uri:
        targets.add(concept_uri.strip().lower())
    if col_name:
        targets.update({col_name.lower(), f"{table_id}.{col_name}".lower()})
    for w in waivers:
        if (
            w.rule_id in (check_id, "PROSE_SCHEMA_CONTRADICTION")
            and w.concept_uri.strip().lower() in targets
        ):
            return True
    return False


def _block_citation(block: RetrievedDocumentBlock) -> DocumentCitationRef | None:
    txt = block.text_sanitized.strip()
    if len(txt) < 12 or has_redacted_placeholder(txt) or not block.page_content_sha256:
        return None
    if block.span_modified_by_pii_shrink and " [...]" in txt:
        txt = max((c.strip() for c in txt.split(" [...] ")), key=len, default="")
    if len(txt) < 12:
        return None
    return DocumentCitationRef(
        doc_id=block.doc_id,
        page_number=block.page_number,
        verbatim_quote=txt[:220],
        occurrence=1,
        content_sha256=block.page_content_sha256,
    )


def _op_text_summary(op: Any) -> str:
    parts: list[str] = []
    for fld in ("rationale", "description"):
        val = getattr(op, fld, None)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    for cit in getattr(op, "source_citations", ()) or ():
        parts.append(cit.verbatim_quote)
    single_cit = getattr(op, "citation", None)
    if single_cit is not None:
        parts.append(single_cit.verbatim_quote)
    return " | ".join(parts)[:240]


def _val_count(tbl: TableProfile, col: ColumnProfile) -> int:
    if col.shape_stats is not None and col.shape_stats.profiled_non_null_count > 0:
        return col.shape_stats.profiled_non_null_count
    return max(col.distinct_count_est, round(tbl.row_count_est * (1.0 - col.null_ratio)))


def _family(col: ColumnProfile) -> str:
    p = map_sql_to_portable_type(col.sql_type)
    if p in ("INT32", "INT64") or isinstance(p, DecimalType):
        return "NUMERIC"
    return "BINARY" if p == "FIXED_BINARY_32" else "STRING"


def _observed_set(col: ColumnProfile) -> set[str] | None:
    if col.pii_tags:
        return None
    st = col.shape_stats
    if st is not None and not st.pii_suppressed and st.observed_enum_values:
        evs = {v.strip() for v in st.observed_enum_values if v is not None and v.strip()}
        if evs and (col.distinct_count_est <= 0 or len(evs) >= col.distinct_count_est):
            return evs
    if col.top_value_frequencies and len(col.top_value_frequencies) == col.distinct_count_est > 0:
        tvals = {
            f.value.strip()
            for f in col.top_value_frequencies
            if f.value is not None and f.value.strip()
        }
        return tvals or None
    return None


def _maybe_zero_padded_bridge(str_col: ColumnProfile, num_col: ColumnProfile) -> bool:
    if str_col.format_shape in _NON_INT_SHAPES:
        return False
    st = str_col.shape_stats
    if st is not None:
        if st.structural_patterns.get("uuid_v4", 0.0) >= 0.50 or (
            st.structural_patterns.get("email", 0.0) >= 0.50
        ):
            return False
        raw = [v.strip() for v in st.observed_enum_values if v is not None and v.strip()]
    else:
        raw = []
    if not raw and str_col.top_value_frequencies:
        raw = [
            f.value.strip() for f in str_col.top_value_frequencies if f.value and f.value.strip()
        ]
    if raw:
        if any(not (v.isascii() and v.isdigit()) for v in raw):
            return False
        nst = num_col.shape_stats
        if nst is not None and nst.numeric_min is not None and nst.numeric_max is not None:
            nums = [int(v) for v in raw]
            if max(nums) < nst.numeric_min or min(nums) > nst.numeric_max:
                return False
        return any(len(v) > 1 and v[0] == "0" for v in raw) or str_col.format_shape == "INT_SEQ"
    return str_col.format_shape == "INT_SEQ"


def _resolve_target(
    concept_uri: str,
    target_names: Sequence[str],
    tbl_by_id: Mapping[str, TableProfile],
    col_map: Mapping[tuple[str, str], ColumnProfile],
    concept_tables: Mapping[str, Sequence[str]],
) -> tuple[TableProfile, list[ColumnProfile]] | None:
    cand_ids = concept_tables.get(concept_uri, ())
    for tid in cand_ids:
        tbl = tbl_by_id.get(tid)
        if tbl is None:
            continue
        if target_names:
            cols = [col_map.get((tbl.table_id, c.lower())) for c in target_names]
            if all(c is not None for c in cols):
                return tbl, [c for c in cols if c is not None]
        else:
            pks = sorted(
                (c for c in tbl.columns if c.is_pk),
                key=lambda c: (c.pk_ord or 999, c.col_name),
            )
            if pks:
                return tbl, pks
            bks = [c for c in tbl.columns if c.surrogate_score >= 0.75]
            if bks:
                return tbl, bks[:1]
    return None


def _overlap_matches(
    ov: PkContainmentOverlap,
    src_tid: str,
    src_names: Sequence[str],
    tgt_tid: str,
    tgt_names: Sequence[str],
) -> bool:
    if ov.left_table_id != src_tid or ov.right_table_id != tgt_tid:
        return False
    ov_l = [c.lower() for c in (ov.left_cols or [ov.left_col])]
    ov_r = [c.lower() for c in (ov.right_cols or [ov.right_col])]
    return ov_l == [c.lower() for c in src_names] and ov_r == [c.lower() for c in tgt_names]


def _disjoint_reason(
    src_tbl: TableProfile,
    src_cols: Sequence[ColumnProfile],
    tgt_tbl: TableProfile,
    tgt_cols: Sequence[ColumnProfile],
    matching_ovs: Sequence[PkContainmentOverlap],
) -> str | None:
    if any(
        _val_count(src_tbl, sc) < 10 or _val_count(tgt_tbl, tc) < 10
        for sc, tc in zip(src_cols, tgt_cols, strict=True)
    ):
        return None
    if any(
        ov.confidence_tier in ("HIGH", "MEDIUM") and ov.overlap_ratio >= 0.05
        for ov in matching_ovs
    ):
        return None
    for ov in matching_ovs:
        if "type_family_mismatch" in ov.suppression_reasons or (
            ov.overlap_ratio < 0.05 and ov.right_is_complete is not False
        ):
            return (
                f"Containment overlap {src_tbl.table_id} -> {tgt_tbl.table_id} "
                f"ratio={ov.overlap_ratio:.4f}, reasons={ov.suppression_reasons}"
            )
    for sc, tc in zip(src_cols, tgt_cols, strict=True):
        sf, tf = _family(sc), _family(tc)
        if sf != tf:
            if {sf, tf} == {"STRING", "NUMERIC"}:
                str_c, num_c = (sc, tc) if sf == "STRING" else (tc, sc)
                if _maybe_zero_padded_bridge(str_c, num_c):
                    continue
            return (
                f"Type family mismatch: {src_tbl.table_id}.{sc.col_name} ({sf}, {sc.sql_type}) "
                f"vs {tgt_tbl.table_id}.{tc.col_name} ({tf}, {tc.sql_type})"
            )
        ss, ts = sc.shape_stats, tc.shape_stats
        if (
            ss is not None
            and ts is not None
            and ss.numeric_min is not None
            and ss.numeric_max is not None
            and ts.numeric_min is not None
            and ts.numeric_max is not None
            and (ss.numeric_max < ts.numeric_min or ts.numeric_max < ss.numeric_min)
        ):
            return (
                f"Disjoint numeric ranges: {src_tbl.table_id}.{sc.col_name} "
                f"[{ss.numeric_min}..{ss.numeric_max}] vs {tgt_tbl.table_id}.{tc.col_name} "
                f"[{ts.numeric_min}..{ts.numeric_max}]"
            )
        s_set, t_set = _observed_set(sc), _observed_set(tc)
        if s_set and t_set and (len(s_set & t_set) / len(s_set)) < 0.05:
            return (
                f"Disjoint value domains: {src_tbl.table_id}.{sc.col_name} vs "
                f"{tgt_tbl.table_id}.{tc.col_name} overlap < 0.05"
            )
        if ss is not None and ts is not None:
            su = ss.structural_patterns.get("uuid_v4", 0.0)
            tu = ts.structural_patterns.get("uuid_v4", 0.0)
            if (su >= 0.90 and tu == 0.0 and ts.length_max is not None and ts.length_max < 32) or (
                tu >= 0.90 and su == 0.0 and ss.length_max is not None and ss.length_max < 32
            ):
                return (
                    f"Structural UUID domain mismatch: {src_tbl.table_id}.{sc.col_name} "
                    f"vs {tgt_tbl.table_id}.{tc.col_name}"
                )
    return None


def check_relationship_containment_contradictions(
    ops: Sequence[OntologyDelta],
    *,
    profiles: Sequence[SourceProfile],
    containment_overlaps: Sequence[PkContainmentOverlap],
    tbl_by_id: Mapping[str, TableProfile],
    tbl_by_name: Mapping[str, TableProfile],
    col_map: Mapping[tuple[str, str], ColumnProfile],
    concept_tables: Mapping[str, Sequence[str]],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    prose_origin: bool,
) -> list[tuple[int, ContradictionProvenance]]:
    """Run Check 6 (RELATIONSHIP_CONTAINMENT_MISMATCH) on prose-cited AddRelationship ops."""
    merged_ovs = list(containment_overlaps) + [
        ov for p in profiles for ov in p.pk_containment_overlaps
    ]
    out: list[tuple[int, ContradictionProvenance]] = []

    for idx, op in enumerate(ops):
        if not isinstance(op, AddRelationship):
            continue
        rel = op.relationship
        if not (prose_origin or bool(rel.source_citations)) or rel.is_planned_deferral:
            continue

        src_names = list(rel.source_col_names) or (
            [rel.source_col_name] if rel.source_col_name else []
        )
        if not src_names:
            continue
        src_tbl: TableProfile | None = None
        if rel.source_table_id:
            src_tbl = tbl_by_id.get(rel.source_table_id) or tbl_by_name.get(
                rel.source_table_id.lower()
            )
        if src_tbl is None:
            for tid in concept_tables.get(rel.source_concept_uri, ()):
                cand = tbl_by_id.get(tid)
                if cand and all((cand.table_id, c.lower()) in col_map for c in src_names):
                    src_tbl = cand
                    break
        if src_tbl is None:
            continue
        src_cols_opt = [col_map.get((src_tbl.table_id, c.lower())) for c in src_names]
        if any(c is None for c in src_cols_opt):
            continue
        src_cols = [c for c in src_cols_opt if c is not None]
        col_label = ",".join(c.col_name for c in src_cols)

        if _is_waived(
            "RELATIONSHIP_CONTAINMENT_MISMATCH",
            src_tbl.table_id,
            col_label,
            ontology_waivers,
            concept_uri=rel.relationship_uri,
        ) or _is_waived(
            "RELATIONSHIP_CONTAINMENT_MISMATCH",
            src_tbl.table_id,
            col_label,
            ontology_waivers,
            concept_uri=rel.source_concept_uri,
        ):
            continue

        tgt_names = list(rel.target_col_names) or (
            [rel.target_col_name] if rel.target_col_name else []
        )
        tgt_res = _resolve_target(
            rel.target_concept_uri, tgt_names, tbl_by_id, col_map, concept_tables
        )
        cit = rel.source_citations[0] if rel.source_citations else None
        prose = (
            _op_text_summary(op)
            or _op_text_summary(rel)
            or f"Relationship '{rel.relationship_name}'"
        )

        if tgt_res is not None:
            tgt_tbl, tgt_cols = tgt_res
            if len(src_cols) == len(tgt_cols):
                m_ovs = [
                    ov
                    for ov in merged_ovs
                    if _overlap_matches(
                        ov,
                        src_tbl.table_id,
                        [c.col_name for c in src_cols],
                        tgt_tbl.table_id,
                        [c.col_name for c in tgt_cols],
                    )
                ]
                if reason := _disjoint_reason(src_tbl, src_cols, tgt_tbl, tgt_cols, m_ovs):
                    out.append((
                        idx,
                        ContradictionProvenance(
                            op_index=idx,
                            check_id="RELATIONSHIP_CONTAINMENT_MISMATCH",
                            disposition="STAGED_HIGH_STRUCTURAL",
                            table_id=src_tbl.table_id,
                            column_name=col_label,
                            schema_fact=reason,
                            prose_claim=prose,
                            citation=cit,
                        ),
                    ))
                    continue

        if rel.cardinality == "ONE_TO_ONE" and src_tbl.row_count_est >= 20:
            if len(src_cols) == 1:
                sc = src_cols[0]
                if _val_count(src_tbl, sc) >= 10 or sc.null_ratio < 0.95:
                    den = max(1.0, src_tbl.row_count_est * (1.0 - sc.null_ratio))
                    dr = (
                        sc.shape_stats.distinct_ratio
                        if sc.shape_stats is not None
                        else sc.distinct_count_est / den
                    )
                    if dr < 0.50:
                        out.append((
                            idx,
                            ContradictionProvenance(
                                op_index=idx,
                                check_id="RELATIONSHIP_CONTAINMENT_MISMATCH",
                                disposition="STAGED_HIGH_STRUCTURAL",
                                table_id=src_tbl.table_id,
                                column_name=col_label,
                                schema_fact=(
                                    f"ONE_TO_ONE violated: {src_tbl.table_id}.{col_label} "
                                    f"distinct_ratio={dr:.4f} < 0.50 ({src_tbl.row_count_est} rows)"
                                ),
                                prose_claim=prose,
                                citation=cit,
                            ),
                        ))
            else:
                upper_dr = min(
                    1.0,
                    math.prod(max(1, c.distinct_count_est) for c in src_cols)
                    / float(src_tbl.row_count_est),
                )
                if upper_dr < 0.50:
                    out.append((
                        idx,
                        ContradictionProvenance(
                            op_index=idx,
                            check_id="RELATIONSHIP_CONTAINMENT_MISMATCH",
                            disposition="STAGED_HIGH_STRUCTURAL",
                            table_id=src_tbl.table_id,
                            column_name=col_label,
                            schema_fact=(
                                f"ONE_TO_ONE violated: composite {src_tbl.table_id}.({col_label}) "
                                f"upper_distinct_ratio={upper_dr:.4f} < 0.50"
                            ),
                            prose_claim=prose,
                            citation=cit,
                        ),
                    ))

    return out


__all__ = [
    "_block_citation",
    "_is_waived",
    "_op_text_summary",
    "check_relationship_containment_contradictions",
]
