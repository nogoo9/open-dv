"""Deterministic server-side prose-vs.-schema contradiction detection (Checks 1-5)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Final

from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.enrichment import ContradictionProvenance, RetrievedDocumentBlock
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import ConceptAttribute, GraphAOntology, OntologyEnumeration
from opendv.models.ontology_deltas import (
    AddAttribute,
    AddConcept,
    AddEnumeration,
    AddEnumerationCode,
    AddSourceCitation,
    AddTableBinding,
    OntologyDelta,
    SetConceptKeyAuthority,
    SetDescription,
    UpdateAttributeMetadata,
)
from opendv.models.pii_tokenizer import DDL_STOPWORDS, has_redacted_placeholder
from opendv.models.project import EvolutionLockSpec, OntologyWaiverSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile

_DEPRECATION_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:deprecate[ds]?|ignore[ds]?|obsolete|do\s+not\s+use|unused|retire[ds]?)\b",
    re.IGNORECASE,
)


def _norm_slug(name: str) -> str:
    low = name.strip().lower()
    for pfx in ("hub_", "lnk_", "t_lnk_", "sal_", "hal_", "sat_", "mas_", "esat_", "ref_"):
        if low.startswith(pfx):
            low = low[len(pfx) :]
            break
    return re.sub(r"[^a-z0-9]+", "", low)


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


def _is_populated(tbl: TableProfile, col: ColumnProfile) -> bool:
    return tbl.row_count_est > 0 and col.null_ratio < 1.0


def _block_citation(block: RetrievedDocumentBlock) -> DocumentCitationRef | None:
    txt = block.text_sanitized.strip()
    if len(txt) < 12 or has_redacted_placeholder(txt) or not block.page_content_sha256:
        return None
    if block.span_modified_by_pii_shrink and " [...]" in txt:
        clause = max((c.strip() for c in txt.split(" [...] ")), key=len, default="")
        txt = clause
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


def detect_prose_schema_contradictions(
    ops: Sequence[OntologyDelta],
    eff_ont: GraphAOntology,
    profiles: Sequence[SourceProfile],
    containment_overlaps: Sequence[PkContainmentOverlap] = (),
    locks: Sequence[EvolutionLockSpec] = (),
    retrieved_blocks: Sequence[RetrievedDocumentBlock] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    *,
    prose_origin: bool = True,
) -> tuple[dict[int, list[ContradictionProvenance]], list[int]]:
    """Run deterministic Checks 1-5 comparing proposed deltas & retrieved prose against profiles."""
    _ = containment_overlaps
    tbl_by_id: dict[str, TableProfile] = {}
    tbl_by_name: dict[str, TableProfile] = {}
    col_map: dict[tuple[str, str], ColumnProfile] = {}
    pk_cols: dict[str, set[str]] = {}
    for prof in profiles:
        for tbl in prof.tables:
            tbl_by_id[tbl.table_id] = tbl
            tbl_by_name[tbl.table_name.lower()] = tbl
            pk_cols[tbl.table_id] = {c.col_name.lower() for c in tbl.columns if c.is_pk}
            for col in tbl.columns:
                col_map[(tbl.table_id, col.col_name.lower())] = col
                col_map[(tbl.table_name.lower(), col.col_name.lower())] = col

    locked_hubs = {_norm_slug(h) for lk in locks for h in lk.locked_hub_bks}
    concept_names = {c.concept_uri: c.concept_name for c in eff_ont.concepts}
    concept_tables: dict[str, list[str]] = {}
    concept_attrs: dict[str, dict[str, ConceptAttribute]] = {}
    binding_by_attr: dict[tuple[str, str], tuple[str, str]] = {}
    for c in eff_ont.concepts:
        concept_attrs[c.concept_uri] = {a.name.lower(): a for a in c.attributes}
        for tb in c.table_bindings:
            concept_tables.setdefault(c.concept_uri, []).append(tb.table_id)
            if tb.attribute_name:
                binding_by_attr[(c.concept_uri, tb.attribute_name.lower())] = (
                    tb.table_id,
                    tb.col_name,
                )
            binding_by_attr.setdefault(
                (c.concept_uri, tb.col_name.lower()), (tb.table_id, tb.col_name)
            )
    enum_by_uri: dict[str, OntologyEnumeration] = {e.enum_uri: e for e in eff_ont.enumerations}
    for op in ops:
        if isinstance(op, AddConcept):
            concept_names.setdefault(op.concept_uri, op.concept_name)
            for tb in op.table_bindings:
                concept_tables.setdefault(op.concept_uri, []).append(tb.table_id)
                if tb.attribute_name:
                    binding_by_attr[(op.concept_uri, tb.attribute_name.lower())] = (
                        tb.table_id,
                        tb.col_name,
                    )
                binding_by_attr.setdefault(
                    (op.concept_uri, tb.col_name.lower()), (tb.table_id, tb.col_name)
                )
        elif isinstance(op, AddTableBinding):
            tb = op.binding
            concept_tables.setdefault(op.concept_uri, []).append(tb.table_id)
            if tb.attribute_name:
                binding_by_attr[(op.concept_uri, tb.attribute_name.lower())] = (
                    tb.table_id,
                    tb.col_name,
                )
            binding_by_attr.setdefault(
                (op.concept_uri, tb.col_name.lower()), (tb.table_id, tb.col_name)
            )
        elif isinstance(op, AddEnumeration):
            enum_by_uri[op.enumeration.enum_uri] = op.enumeration

    def _resolve_col(cu: str | None, attr_or_col: str) -> tuple[TableProfile, ColumnProfile] | None:
        aname = attr_or_col.lower()
        if cu and (bound := binding_by_attr.get((cu, aname))) is not None:
            tid, cname = bound
            if (tbl := tbl_by_id.get(tid)) and (col := col_map.get((tid, cname.lower()))):
                return tbl, col
        for tid in (concept_tables.get(cu or "", ()) if cu else ()):
            if (tbl := tbl_by_id.get(tid)) and (col := col_map.get((tid, aname))):
                return tbl, col
        return None

    def _matching_block_cit(
        col_name: str, require_dep: bool = False
    ) -> tuple[str, DocumentCitationRef | None] | None:
        clow = col_name.lower()
        for blk in retrieved_blocks:
            low = blk.text_sanitized.lower()
            dep_ok = not require_dep or bool(_DEPRECATION_RE.search(blk.text_sanitized))
            if clow in low and dep_ok:
                return blk.text_sanitized[:220], _block_citation(blk)
        return None

    prov_by_op: dict[int, list[ContradictionProvenance]] = {}
    rejected_ops: list[int] = []

    def _add(idx: int, item: ContradictionProvenance, *, reject: bool = False) -> None:
        prov_by_op.setdefault(idx, []).append(item)
        if reject and idx not in rejected_ops:
            rejected_ops.append(idx)

    for idx, op in enumerate(ops):
        cu_raw = getattr(op, "concept_uri", None)
        cu: str | None = cu_raw if isinstance(cu_raw, str) else None

        # Check 5: PII dismissal on attribute/table tagged PII (quarantined before risk check)
        if isinstance(op, UpdateAttributeMetadata) and op.is_pii is False:
            existing_attr = concept_attrs.get(op.concept_uri, {}).get(op.attribute_name.lower())
            resolved = _resolve_col(op.concept_uri, op.attribute_name)
            has_profile_pii = bool(resolved is not None and resolved[1].pii_tags)
            if (existing_attr is not None and existing_attr.is_pii) or has_profile_pii:
                tid = (
                    resolved[0].table_id
                    if resolved is not None
                    else concept_tables.get(op.concept_uri, [op.concept_uri])[0]
                )
                tags = list(resolved[1].pii_tags) if resolved is not None else ["ontology.is_pii"]
                _add(
                    idx,
                    ContradictionProvenance(
                        op_index=idx,
                        check_id="PII_DISMISSAL",
                        disposition="REJECTED",
                        table_id=tid,
                        column_name=resolved[1].col_name if resolved else op.attribute_name,
                        schema_fact=f"Column flagged PII ({', '.join(tags) or 'is_pii=True'})",
                        prose_claim=(
                            _op_text_summary(op)
                            or f"UpdateAttributeMetadata({op.attribute_name}, is_pii=False)"
                        ),
                    ),
                    reject=True,
                )
        elif isinstance(op, AddAttribute) and op.attribute.is_pii is False:
            resolved = _resolve_col(op.concept_uri, op.attribute.name)
            if resolved is not None and resolved[1].pii_tags:
                _add(
                    idx,
                    ContradictionProvenance(
                        op_index=idx,
                        check_id="PII_DISMISSAL",
                        disposition="REJECTED",
                        table_id=resolved[0].table_id,
                        column_name=resolved[1].col_name,
                        schema_fact=f"Column flagged PII ({', '.join(resolved[1].pii_tags)})",
                        prose_claim=(
                            _op_text_summary(op)
                            or f"AddAttribute({op.attribute.name}, is_pii=False)"
                        ),
                    ),
                    reject=True,
                )
        elif isinstance(op, AddConcept):
            for attr in op.attributes:
                if attr.is_pii is False:
                    resolved = _resolve_col(op.concept_uri, attr.name)
                    if resolved is not None and resolved[1].pii_tags:
                        _add(
                            idx,
                            ContradictionProvenance(
                                op_index=idx,
                                check_id="PII_DISMISSAL",
                                disposition="REJECTED",
                                table_id=resolved[0].table_id,
                                column_name=resolved[1].col_name,
                                schema_fact=(
                                    f"Column flagged PII ({', '.join(resolved[1].pii_tags)})"
                                ),
                                prose_claim=(
                                    _op_text_summary(op)
                                    or f"AddConcept({attr.name}, is_pii=False)"
                                ),
                            ),
                            reject=True,
                        )

        # Check 1: Enum domain mismatch vs ColumnShapeStats.observed_enum_values
        if isinstance(op, AddEnumeration):
            tref = op.enumeration.target_reference_table.strip()
            enum_tbl = tbl_by_id.get(tref) or tbl_by_name.get(tref.lower())
            if enum_tbl is not None:
                proposed = {k.strip().lower() for k in op.enumeration.codes if k.strip()}
                for col in enum_tbl.columns:
                    ss = col.shape_stats
                    if ss is None or ss.pii_suppressed or not ss.observed_enum_values:
                        continue
                    obs = {
                        str(v).strip().lower()
                        for v in ss.observed_enum_values
                        if str(v).strip()
                    }
                    missing = sorted(obs - proposed)
                    if missing and not _is_waived(
                        "ENUM_DOMAIN_MISMATCH",
                        enum_tbl.table_id,
                        col.col_name,
                        ontology_waivers,
                        concept_uri=op.enumeration.enum_uri,
                    ):
                        _add(
                            idx,
                            ContradictionProvenance(
                                op_index=idx,
                                check_id="ENUM_DOMAIN_MISMATCH",
                                disposition="STAGED_HIGH_STRUCTURAL",
                                table_id=enum_tbl.table_id,
                                column_name=col.col_name,
                                schema_fact=(
                                    f"observed_enum_values={ss.observed_enum_values}"
                                    f" missing {missing}"
                                ),
                                prose_claim=(
                                    _op_text_summary(op)
                                    or f"Enumeration codes={sorted(proposed)}"
                                ),
                            ),
                        )
        elif isinstance(op, AddEnumerationCode):
            en = enum_by_uri.get(op.enum_uri)
            tref = en.target_reference_table.strip() if en is not None else ""
            enum_tbl = tbl_by_id.get(tref) or tbl_by_name.get(tref.lower()) if tref else None
            if enum_tbl is not None and en is not None:
                proposed = {k.strip().lower() for k in en.codes if k.strip()} | {
                    op.code.strip().lower()
                }
                for col in enum_tbl.columns:
                    ss = col.shape_stats
                    if ss is None or ss.pii_suppressed or not ss.observed_enum_values:
                        continue
                    obs = {
                        str(v).strip().lower()
                        for v in ss.observed_enum_values
                        if str(v).strip()
                    }
                    missing = sorted(obs - proposed)
                    if missing and not _is_waived(
                        "ENUM_DOMAIN_MISMATCH",
                        enum_tbl.table_id,
                        col.col_name,
                        ontology_waivers,
                        concept_uri=op.enum_uri,
                    ):
                        _add(
                            idx,
                            ContradictionProvenance(
                                op_index=idx,
                                check_id="ENUM_DOMAIN_MISMATCH",
                                disposition="STAGED_HIGH_STRUCTURAL",
                                table_id=enum_tbl.table_id,
                                column_name=col.col_name,
                                schema_fact=(
                                    f"observed_enum_values={ss.observed_enum_values}"
                                    f" missing {missing}"
                                ),
                                prose_claim=(
                                    f"AddEnumerationCode({op.code})"
                                    f" on {en.enumeration_name}"
                                ),
                            ),
                        )

        # Check 2: BK uniqueness / null ratio or EvolutionLockSpec conflict
        bk_targets: list[str] = []
        if isinstance(op, AddConcept):
            if (
                prose_origin
                or op.source_citations
                or any(a.source_citations for a in op.attributes)
            ):
                bk_targets = [a.name for a in op.attributes if a.is_business_key]
        elif isinstance(op, AddAttribute) and op.attribute.is_business_key:
            bk_targets = [op.attribute.name]
        elif isinstance(op, UpdateAttributeMetadata) and op.is_business_key is True:
            bk_targets = [op.attribute_name]
        for bname in bk_targets:
            resolved = _resolve_col(cu, bname)
            if resolved is not None:
                tbl, col = resolved
                if (
                    tbl.row_count_est >= 20
                    and col.shape_stats is not None
                    and (col.shape_stats.distinct_ratio < 0.99 or col.null_ratio > 0.01)
                    and not _is_waived(
                        "BK_UNIQUENESS_OR_LOCK",
                        tbl.table_id,
                        col.col_name,
                        ontology_waivers,
                        concept_uri=cu,
                    )
                ):
                    _add(
                        idx,
                        ContradictionProvenance(
                            op_index=idx,
                            check_id="BK_UNIQUENESS_OR_LOCK",
                            disposition="STAGED_HIGH_STRUCTURAL",
                            table_id=tbl.table_id,
                            column_name=col.col_name,
                            schema_fact=(
                                f"rows={tbl.row_count_est}, "
                                f"distinct_ratio={col.shape_stats.distinct_ratio:.3f}, "
                                f"null_ratio={col.null_ratio:.3f}"
                            ),
                            prose_claim=_op_text_summary(op) or f"Proposed BK '{col.col_name}'",
                        ),
                    )
        if isinstance(op, SetConceptKeyAuthority):
            cname = concept_names.get(op.concept_uri, op.concept_uri)
            if _norm_slug(cname) in locked_hubs and not _is_waived(
                "BK_UNIQUENESS_OR_LOCK",
                op.concept_uri,
                None,
                ontology_waivers,
                concept_uri=op.concept_uri,
            ):
                tids = concept_tables.get(op.concept_uri, [op.concept_uri])
                _add(
                    idx,
                    ContradictionProvenance(
                        op_index=idx,
                        check_id="BK_UNIQUENESS_OR_LOCK",
                        disposition="STAGED_HIGH_STRUCTURAL",
                        table_id=tids[0],
                        column_name=op.bkcc_default,
                        schema_fact=f"EvolutionLockSpec locks Hub BK for '{cname}'",
                        prose_claim=(
                            _op_text_summary(op)
                            or f"SetConceptKeyAuthority({op.key_authority_tier})"
                        ),
                    ),
                )

        # Check 3: Populated column deprecation claim or omission
        if isinstance(op, AddConcept) and op.table_bindings:
            bound_cols_by_tid: dict[str, set[str]] = {}
            for tb in op.table_bindings:
                bound_cols_by_tid.setdefault(tb.table_id, set()).add(tb.col_name.lower())
            txt_op = _op_text_summary(op)
            for tid, bcols in bound_cols_by_tid.items():
                if (om_tbl := tbl_by_id.get(tid)) is None:
                    continue
                for col in om_tbl.columns:
                    clow = col.col_name.lower()
                    if clow in bcols or clow in DDL_STOPWORDS or not _is_populated(om_tbl, col):
                        continue
                    if _is_waived(
                        "POPULATED_COL_DEPRECATION",
                        om_tbl.table_id,
                        col.col_name,
                        ontology_waivers,
                        concept_uri=op.concept_uri,
                    ):
                        continue
                    hit_blk = _matching_block_cit(col.col_name, require_dep=True)
                    op_dep = bool(clow in txt_op.lower() and _DEPRECATION_RE.search(txt_op))
                    if hit_blk is not None or op_dep:
                        prose_str, cit_ref = hit_blk if hit_blk is not None else (txt_op, None)
                        _add(
                            idx,
                            ContradictionProvenance(
                                op_index=idx,
                                check_id="POPULATED_COL_DEPRECATION",
                                disposition="STAGED_HIGH_STRUCTURAL",
                                table_id=om_tbl.table_id,
                                column_name=col.col_name,
                                schema_fact=(
                                    f"Populated column '{col.col_name}'"
                                    f" (rows={om_tbl.row_count_est}) omitted"
                                ),
                                prose_claim=prose_str,
                                citation=cit_ref,
                            ),
                        )
        elif isinstance(op, (SetDescription, UpdateAttributeMetadata, AddSourceCitation)):
            txt_op = _op_text_summary(op)
            if _DEPRECATION_RE.search(txt_op):
                aname = getattr(op, "attribute_name", None)
                resolved = _resolve_col(cu, aname) if isinstance(aname, str) else None
                if resolved is not None and _is_populated(*resolved):
                    tbl, col = resolved
                    if not _is_waived(
                        "POPULATED_COL_DEPRECATION",
                        tbl.table_id,
                        col.col_name,
                        ontology_waivers,
                        concept_uri=cu,
                    ):
                        cit_ref = getattr(op, "citation", None)
                        _add(
                            idx,
                            ContradictionProvenance(
                                op_index=idx,
                                check_id="POPULATED_COL_DEPRECATION",
                                disposition="STAGED_HIGH_STRUCTURAL",
                                table_id=tbl.table_id,
                                column_name=col.col_name,
                                schema_fact=(
                                    f"Populated column '{col.col_name}'"
                                    f" (rows={tbl.row_count_est})"
                                ),
                                prose_claim=txt_op,
                                citation=(
                                    cit_ref if isinstance(cit_ref, DocumentCitationRef) else None
                                ),
                            ),
                        )

        # Check 4: Keyless multi-attr split from single table (exempt table_bindings == [])
        if (
            isinstance(op, AddConcept)
            and op.table_bindings
            and len(op.attributes) >= 2
            and not any(a.is_business_key for a in op.attributes)
            and not op.key_authority_patterns
        ):
            by_tid: dict[str, set[str]] = {}
            for tb in op.table_bindings:
                by_tid.setdefault(tb.table_id, set()).add(tb.col_name.lower())
            if len(by_tid) == 1:
                tid, bcols = next(iter(by_tid.items()))
                if not (pk_cols.get(tid, set()) & bcols) and not _is_waived(
                    "KEYLESS_VALUE_OBJECT_SPLIT",
                    tid,
                    None,
                    ontology_waivers,
                    concept_uri=op.concept_uri,
                ):
                    _add(
                        idx,
                        ContradictionProvenance(
                            op_index=idx,
                            check_id="KEYLESS_VALUE_OBJECT_SPLIT",
                            disposition="STAGED_HIGH_STRUCTURAL",
                            table_id=tid,
                            column_name=None,
                            schema_fact=(
                                f"Table '{tid}' columns {sorted(bcols)} lack PK/BK authority"
                            ),
                            prose_claim=(
                                _op_text_summary(op)
                                or f"Keyless split concept '{op.concept_name}'"
                            ),
                        ),
                    )

    return prov_by_op, rejected_ops


__all__ = ["detect_prose_schema_contradictions"]
