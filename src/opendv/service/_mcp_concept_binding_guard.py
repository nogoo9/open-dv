"""Single-choke-point AddConcept binding backfill, review_flags, and tentative staging helpers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from opendv.service._mcp_tools import BrokerToolContext
    from opendv.service.workflows._grounding_tentative_helpers import TentativeDeltaGroup

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.ontology import ConceptTableBinding, GraphAOntology
from opendv.models.ontology_deltas import AddAttribute, AddConcept, AddTableBinding
from opendv.models.project import ReviewFlagKind, RevisionMetadata, StagedCandidateSpec
from opendv.models.sources import TableProfile
from opendv.service._mcp_ports import load_source_profiles_for_wave, stage_candidate_writes
from opendv.service._mcp_tool_helpers import _check_quote_no_leaks, _slug_key
from opendv.service.workflows._ontology_human_ops import check_attr_description_safe


def _g(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key, None)


def index_op_meta(
    op_obj: Any, uri_to_name: dict[str, str], known_attrs: dict[str, set[str]], *, record_name: bool
) -> None:
    """Index concept names and attributes from staged or incoming ops."""
    ot, cu = _g(op_obj, "op_type"), _g(op_obj, "concept_uri")
    if not cu:
        return
    cu_s = str(cu)
    if ot == "AddConcept":
        if record_name and (cname := _g(op_obj, "concept_name")):
            uri_to_name.setdefault(cu_s, str(cname))
        for a in _g(op_obj, "attributes") or ():
            if an := _g(a, "name"):
                known_attrs.setdefault(cu_s, set()).add(str(an))
    elif (
        ot == "AddAttribute"
        and (attr := _g(op_obj, "attribute")) is not None
        and (an := _g(attr, "name"))
    ):
        known_attrs.setdefault(cu_s, set()).add(str(an))


def validate_op_text_fields(op: Any) -> None:
    """Validate text fields on additive ontology delta ops against redacted placeholder leaks."""
    ot = op.op_type
    if ot == "AddSourceCitation":
        _check_quote_no_leaks(op.citation.verbatim_quote, context=ot)
    elif ot == "AddMcpEvidence":
        _check_quote_no_leaks(op.evidence.masked_excerpt, context=ot)
    elif ot == "SetDescription":
        _check_quote_no_leaks(op.description, context=ot)
    elif ot == "AddConcept":
        _check_quote_no_leaks(op.description, context=ot)
        for c in op.source_citations:
            _check_quote_no_leaks(c.verbatim_quote, context="AddConcept.source_citations")
        for ev in op.mcp_evidence:
            _check_quote_no_leaks(ev.masked_excerpt, context="AddConcept.mcp_evidence")
        for a in op.attributes:
            check_attr_description_safe(a.description, context=f"{ot}.{a.name}")
    elif ot == "AddAttribute":
        check_attr_description_safe(op.attribute.description, context=f"{ot}.{op.attribute.name}")
    elif ot == "UpdateAttributeMetadata":
        check_attr_description_safe(op.description, context=f"{ot}.{op.attribute_name}")


def ensure_table_profiles_by_id(ctx: BrokerToolContext) -> dict[str, tuple[str, TableProfile]]:
    """Lazily populate and return {table_id: (source_id, TableProfile)} on BrokerToolContext."""
    if not ctx.table_profiles_by_id:
        _, profiles = load_source_profiles_for_wave(
            ctx.project_service, ctx.project_id, wave_id=ctx.wave_id
        )
        ctx.table_profiles_by_id = {
            tp.table_id: (prof.source_id, tp) for prof in profiles for tp in prof.tables
        }
    return ctx.table_profiles_by_id


def _norm_col_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _find_col_matches(
    attr_name: str,
    anchor_tids: Sequence[str],
    table_profiles_by_id: Mapping[str, tuple[str, TableProfile]],
) -> list[tuple[str, str, str]]:
    alower = attr_name.lower()
    exact = [
        (sid, tid, cp.col_name)
        for tid in anchor_tids
        if (entry := table_profiles_by_id.get(tid)) is not None
        for sid, tp in [entry]
        for cp in tp.columns
        if cp.col_name.lower() == alower
    ]
    if exact:
        return exact
    norm_a = _norm_col_key(attr_name)
    if not norm_a:
        return []
    return [
        (sid, tid, cp.col_name)
        for tid in anchor_tids
        if (entry := table_profiles_by_id.get(tid)) is not None
        for sid, tp in [entry]
        for cp in tp.columns
        if _norm_col_key(cp.col_name) == norm_a
    ]


def _make_binding_diag(
    *,
    rule_id: str,
    entity_name: str,
    concept_uri: str,
    message: str,
) -> VerifierDiagnostic:
    return VerifierDiagnostic(
        gate="ONT",
        rule_id=rule_id,
        severity="WARN",
        entity_name=entity_name,
        concept_uri=concept_uri,
        message=message,
    )


def enforce_add_concept_bindings(
    op: AddConcept,
    *,
    table_profiles_by_id: Mapping[str, tuple[str, TableProfile]],
    held_table_ids: Sequence[str],
) -> tuple[AddConcept, list[ReviewFlagKind], list[VerifierDiagnostic], dict[str, int]]:
    """Backfill unambiguous physical bindings for inline attributes or stamp review_flags."""
    counts = {
        "llm_backfill_bound_count": 0,
        "llm_ambiguous_attr_count": 0,
        "llm_unmatched_attr_count": 0,
    }
    if (op.source_citations or op.mcp_evidence) and not op.table_bindings:
        return op, [], [], counts
    if not op.attributes:
        return op, [], [], counts

    ref_tids = list(
        dict.fromkeys(
            tb.table_id for tb in op.table_bindings if tb.table_id in table_profiles_by_id
        )
    )
    if ref_tids:
        anchor_tids = ref_tids
    elif len(held_table_ids) == 1 and held_table_ids[0] in table_profiles_by_id:
        anchor_tids = [held_table_ids[0]]
    else:
        held_known = [tid for tid in held_table_ids if tid in table_profiles_by_id]
        anchor_tids = held_known or list(table_profiles_by_id.keys())
        if len(anchor_tids) > 1:
            unique_tids: set[str] = set()
            for attr in op.attributes:
                if any(tb.attribute_name == attr.name for tb in op.table_bindings):
                    continue
                m = _find_col_matches(attr.name, anchor_tids, table_profiles_by_id)
                if len(m) == 1:
                    unique_tids.add(m[0][1])
            if len(unique_tids) == 1:
                anchor_tids = [next(iter(unique_tids))]

    new_bindings = list(op.table_bindings)
    flags: list[ReviewFlagKind] = []
    diags: list[VerifierDiagnostic] = []

    for attr in op.attributes:
        if any(tb.attribute_name == attr.name for tb in new_bindings):
            continue
        alower = attr.name.lower()
        unlinked_idxs = [
            i
            for i, tb in enumerate(new_bindings)
            if tb.attribute_name is None and tb.col_name.lower() == alower
        ]
        if not unlinked_idxs and (norm_a := _norm_col_key(attr.name)):
            unlinked_idxs = [
                i
                for i, tb in enumerate(new_bindings)
                if tb.attribute_name is None and _norm_col_key(tb.col_name) == norm_a
            ]
        if len(unlinked_idxs) == 1:
            idx = unlinked_idxs[0]
            new_bindings[idx] = new_bindings[idx].model_copy(update={"attribute_name": attr.name})
            counts["llm_backfill_bound_count"] += 1
            continue

        matches = _find_col_matches(attr.name, anchor_tids, table_profiles_by_id)
        if len(matches) == 1:
            sid, tid, cname = matches[0]
            new_bindings.append(
                ConceptTableBinding(
                    source_id=sid, table_id=tid, col_name=cname, attribute_name=attr.name
                )
            )
            counts["llm_backfill_bound_count"] += 1
        elif len(matches) > 1:
            if "AMBIGUOUS_TABLE_MATCH" not in flags:
                flags.append("AMBIGUOUS_TABLE_MATCH")
            counts["llm_ambiguous_attr_count"] += 1
            diags.append(
                _make_binding_diag(
                    rule_id="ONT-BIND-AMBIGUOUS",
                    entity_name=op.concept_name,
                    concept_uri=op.concept_uri,
                    message=(
                        f"Inline attribute '{attr.name}' on concept '{op.concept_name}' "
                        "matches multiple or unanchored tables."
                    ),
                )
            )
        else:
            if "UNMATCHED_INLINE_ATTRIBUTE" not in flags:
                flags.append("UNMATCHED_INLINE_ATTRIBUTE")
            counts["llm_unmatched_attr_count"] += 1
            diags.append(
                _make_binding_diag(
                    rule_id="ONT-BIND-UNMATCHED",
                    entity_name=op.concept_name,
                    concept_uri=op.concept_uri,
                    message=(
                        f"Inline attribute '{attr.name}' on concept '{op.concept_name}' "
                        "has no matching physical column."
                    ),
                )
            )
    return op.model_copy(update={"table_bindings": new_bindings}), flags, diags, counts


def build_concept_binding_context(
    base_ont: GraphAOntology | None,
    existing_staged: Sequence[StagedCandidateSpec],
    ops: Sequence[Any],
) -> tuple[dict[str, list[str]], dict[str, set[str]], set[str]]:
    """Index per-concept bound table IDs, bound attribute names, and doc-only concept URIs."""
    concept_tids: dict[str, list[str]] = {}
    bound_attrs: dict[str, set[str]] = {}
    doc_only: set[str] = set()

    def _rec_tb(cu: str, tb: ConceptTableBinding) -> None:
        tids = concept_tids.setdefault(cu, [])
        if tb.table_id and tb.table_id not in tids:
            tids.append(tb.table_id)
        if tb.attribute_name:
            bound_attrs.setdefault(cu, set()).add(tb.attribute_name.lower())
        doc_only.discard(cu)

    if base_ont is not None:
        for c in base_ont.concepts:
            for tb in c.table_bindings:
                _rec_tb(c.concept_uri, tb)
            if (c.source_citations or c.mcp_evidence) and not c.table_bindings:
                doc_only.add(c.concept_uri)

    for cand in existing_staged:
        cu = cand.concept_uri
        for tb in cand.table_bindings:
            _rec_tb(cu, tb)
        for sop in cand.staged_ops:
            if sop.op_type == "AddConcept":
                for tb in sop.table_bindings:
                    _rec_tb(sop.concept_uri, tb)
                if (sop.source_citations or sop.mcp_evidence) and not sop.table_bindings:
                    doc_only.add(sop.concept_uri)
            elif sop.op_type == "AddTableBinding":
                _rec_tb(sop.concept_uri, sop.binding)
            elif sop.op_type in (
                "AddSourceCitation",
                "AddMcpEvidence",
            ) and not concept_tids.get(cu):
                doc_only.add(cu)

    for item in ops:
        op = getattr(item, "op", item)
        if op.op_type == "AddConcept":
            for tb in op.table_bindings:
                _rec_tb(op.concept_uri, tb)
            if (op.source_citations or op.mcp_evidence) and not op.table_bindings:
                doc_only.add(op.concept_uri)
        elif op.op_type == "AddTableBinding":
            _rec_tb(op.concept_uri, op.binding)
        elif op.op_type in ("AddSourceCitation", "AddMcpEvidence") and not concept_tids.get(
            op.concept_uri
        ):
            doc_only.add(op.concept_uri)

    return concept_tids, bound_attrs, doc_only


def enforce_add_attribute_binding(
    op: AddAttribute,
    *,
    table_profiles_by_id: Mapping[str, tuple[str, TableProfile]],
    held_table_ids: Sequence[str],
    concept_table_ids: Mapping[str, Sequence[str]],
    concept_bound_attrs: Mapping[str, set[str]],
    doc_only_concepts: set[str],
    concept_name: str = "",
) -> tuple[AddTableBinding | None, list[ReviewFlagKind], list[VerifierDiagnostic], dict[str, int]]:
    """Backfill an unambiguous AddTableBinding for AddAttribute or emit review_flags."""
    counts = {
        "llm_backfill_bound_count": 0,
        "llm_ambiguous_attr_count": 0,
        "llm_unmatched_attr_count": 0,
    }
    cu = op.concept_uri
    aname = op.attribute.name
    if (
        not table_profiles_by_id
        or cu in doc_only_concepts
        or aname.lower() in concept_bound_attrs.get(cu, set())
    ):
        return None, [], [], counts

    bound_tids = [t for t in concept_table_ids.get(cu, ()) if t in table_profiles_by_id]
    held_tids = [t for t in held_table_ids if t in table_profiles_by_id]
    anchor_tids = bound_tids or held_tids or list(table_profiles_by_id.keys())
    matches = _find_col_matches(aname, anchor_tids, table_profiles_by_id)
    label = concept_name or cu
    if len(matches) == 1:
        sid, tid, cname = matches[0]
        counts["llm_backfill_bound_count"] = 1
        binding_op = AddTableBinding(
            concept_uri=cu,
            binding=ConceptTableBinding(
                source_id=sid, table_id=tid, col_name=cname, attribute_name=aname
            ),
            rationale=f"Auto-backfilled unambiguous column binding for AddAttribute '{aname}'.",
        )
        return binding_op, [], [], counts
    if len(matches) > 1:
        counts["llm_ambiguous_attr_count"] = 1
        return (
            None,
            ["AMBIGUOUS_TABLE_MATCH"],
            [
                _make_binding_diag(
                    rule_id="ONT-BIND-AMBIGUOUS",
                    entity_name=label,
                    concept_uri=cu,
                    message=(
                        f"Attribute '{aname}' on concept '{label}' "
                        "matches multiple or unanchored tables."
                    ),
                )
            ],
            counts,
        )
    counts["llm_unmatched_attr_count"] = 1
    return (
        None,
        ["UNMATCHED_INLINE_ATTRIBUTE"],
        [
            _make_binding_diag(
                rule_id="ONT-BIND-UNMATCHED",
                entity_name=label,
                concept_uri=cu,
                message=(
                    f"Attribute '{aname}' on concept '{label}' has no matching physical column."
                ),
            )
        ],
        counts,
    )


def run_batch_binding_guards(
    ctx: BrokerToolContext,
    prepared: Sequence[tuple[Any, str, Any, list[ReviewFlagKind]]],
    *,
    base_ont: GraphAOntology | None,
    existing_staged: Sequence[StagedCandidateSpec],
    origin: str | None,
    diags_out: list[VerifierDiagnostic],
    counts_out: dict[str, int],
) -> list[tuple[Any, str, Any, list[ReviewFlagKind]]]:
    """Run AddConcept and AddAttribute binding backfill/flagging across a batch."""
    if origin == "grounded_projection":
        return list(prepared)
    has_attr = any(op.op_type == "AddAttribute" for op, _, _, _ in prepared)
    has_concept_attrs = any(
        op.op_type == "AddConcept" and op.attributes for op, _, _, _ in prepared
    )
    if not has_attr and not has_concept_attrs:
        return list(prepared)
    tp_by_id = ensure_table_profiles_by_id(ctx)
    if not tp_by_id:
        return list(prepared)

    c_tids, c_bound, doc_only = (
        build_concept_binding_context(
            base_ont, existing_staged, [op for op, _, _, _ in prepared]
        )
        if has_attr
        else ({}, {}, set())
    )
    out: list[tuple[Any, str, Any, list[ReviewFlagKind]]] = []
    for op, tname, turi, r_flags in prepared:
        if op.op_type == "AddConcept" and op.attributes:
            op, r_flags, c_diags, d_cnt = enforce_add_concept_bindings(
                op, table_profiles_by_id=tp_by_id, held_table_ids=ctx.held_table_ids
            )
            diags_out.extend(c_diags)
            for k, v in d_cnt.items():
                counts_out[k] = counts_out.get(k, 0) + v
            if has_attr and op.table_bindings:
                tids = c_tids.setdefault(op.concept_uri, [])
                for tb in op.table_bindings:
                    if tb.table_id not in tids:
                        tids.append(tb.table_id)
                    if tb.attribute_name:
                        c_bound.setdefault(op.concept_uri, set()).add(tb.attribute_name.lower())
                doc_only.discard(op.concept_uri)
            out.append((op, tname, turi, r_flags))
        elif op.op_type == "AddAttribute":
            b_op, a_flags, a_diags, a_cnt = enforce_add_attribute_binding(
                op,
                table_profiles_by_id=tp_by_id,
                held_table_ids=ctx.held_table_ids,
                concept_table_ids=c_tids,
                concept_bound_attrs=c_bound,
                doc_only_concepts=doc_only,
                concept_name=tname,
            )
            diags_out.extend(a_diags)
            for k, v in a_cnt.items():
                counts_out[k] = counts_out.get(k, 0) + v
            out.append((op, tname, turi, a_flags))
            if b_op is not None:
                out.append((b_op, tname, turi, []))
                tids = c_tids.setdefault(op.concept_uri, [])
                if b_op.binding.table_id not in tids:
                    tids.append(b_op.binding.table_id)
                c_bound.setdefault(op.concept_uri, set()).add(op.attribute.name.lower())
        else:
            out.append((op, tname, turi, r_flags))
    return out


def run_binding_guard_if_needed(
    ctx: BrokerToolContext,
    op: Any,
    *,
    origin: str | None,
    diags_out: list[VerifierDiagnostic],
    counts_out: dict[str, int],
) -> tuple[Any, list[ReviewFlagKind]]:
    """Apply AddConcept binding guard on non-grounded-projection coordinator batches."""
    if origin == "grounded_projection" or op.op_type != "AddConcept" or not op.attributes:
        return op, []
    tp_by_id = ensure_table_profiles_by_id(ctx)
    if not tp_by_id:
        return op, []
    updated_op, flags, diags, delta_counts = enforce_add_concept_bindings(
        op, table_profiles_by_id=tp_by_id, held_table_ids=ctx.held_table_ids
    )
    diags_out.extend(diags)
    for key, val in delta_counts.items():
        counts_out[key] = counts_out.get(key, 0) + val
    return updated_op, flags


def stage_tentative_candidate_groups(
    ctx: BrokerToolContext,
    groups: Sequence[TentativeDeltaGroup],
) -> list[str]:
    """Persist one requires_confirmation=True StagedCandidateSpec per TentativeDeltaGroup."""
    if not groups:
        return []
    ps, pid, rid = ctx.project_service, ctx.project_id, ctx.run_id
    view = ps.get_project_view(pid)
    proj_tag = hashlib.sha256(pid.encode("utf-8")).hexdigest()[:12]
    run_tag = hashlib.sha256(rid.encode("utf-8")).hexdigest()[:6]
    records: list[tuple[str, str, StagedCandidateSpec, RevisionMetadata]] = []
    for grp in groups:
        tm = grp.tentative_match
        cid = f"{_slug_key('CAND', f'tentative-{tm.table_id}-{tm.col_name}')}-{run_tag}"
        tbs = [op.binding for op in grp.ops if op.op_type == "AddTableBinding"]
        spec = StagedCandidateSpec(
            candidate_id=cid,
            concept_name=grp.concept_name,
            concept_uri=grp.concept_uri,
            grounding_path="PATH_B1",
            table_bindings=tbs,
            status="QUARANTINED",
            op_type="AddAttribute",
            run_id=rid,
            staged_ops=list(grp.ops),
            requires_confirmation=True,
            tentative_match=tm,
        )
        meta = RevisionMetadata(actor="system", reason="tentative_r8_projection")
        records.append((f"rev-{proj_tag}-{cid}", cid, spec, meta))
    return stage_candidate_writes(
        ps,
        pid,
        run_id=rid,
        wave_id=ctx.wave_id or view.open_wave_id,
        staged_records=records,
        expected_lease_epoch=ctx.expected_lease_epoch,
    )


__all__ = [
    "build_concept_binding_context",
    "enforce_add_attribute_binding",
    "enforce_add_concept_bindings",
    "ensure_table_profiles_by_id",
    "index_op_meta",
    "run_batch_binding_guards",
    "run_binding_guard_if_needed",
    "stage_tentative_candidate_groups",
    "validate_op_text_fields",
]
