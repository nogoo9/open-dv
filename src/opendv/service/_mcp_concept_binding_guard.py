"""Single-choke-point AddConcept binding backfill, review_flags, and tentative staging helpers."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from opendv.service._mcp_tools import BrokerToolContext
    from opendv.service.workflows._grounding_tentative_helpers import TentativeDeltaGroup

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.ontology import ConceptTableBinding
from opendv.models.ontology_deltas import AddConcept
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
    elif ot == "AddAttribute" and (attr := _g(op_obj, "attribute")) is not None:
        if an := _g(attr, "name"):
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
        anchor_tids, is_anchored = ref_tids, True
    elif len(held_table_ids) == 1 and held_table_ids[0] in table_profiles_by_id:
        anchor_tids, is_anchored = [held_table_ids[0]], True
    else:
        held_known = [tid for tid in held_table_ids if tid in table_profiles_by_id]
        anchor_tids = held_known or list(table_profiles_by_id.keys())
        is_anchored = False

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
        if len(unlinked_idxs) == 1:
            idx = unlinked_idxs[0]
            new_bindings[idx] = new_bindings[idx].model_copy(update={"attribute_name": attr.name})
            counts["llm_backfill_bound_count"] += 1
            continue

        matches = [
            (sid, tid, cp.col_name)
            for tid in anchor_tids
            if (entry := table_profiles_by_id.get(tid)) is not None
            for sid, tp in [entry]
            for cp in tp.columns
            if cp.col_name.lower() == alower
        ]
        if len(matches) == 1 and (is_anchored or len(anchor_tids) == 1):
            sid, tid, cname = matches[0]
            new_bindings.append(
                ConceptTableBinding(
                    source_id=sid, table_id=tid, col_name=cname, attribute_name=attr.name
                )
            )
            counts["llm_backfill_bound_count"] += 1
        elif len(matches) > 1 or (not is_anchored and len(matches) == 1 and len(anchor_tids) > 1):
            if "AMBIGUOUS_TABLE_MATCH" not in flags:
                flags.append("AMBIGUOUS_TABLE_MATCH")
            counts["llm_ambiguous_attr_count"] += 1
            diags.append(
                VerifierDiagnostic(
                    gate="ONT",
                    rule_id="ONT-BIND-AMBIGUOUS",
                    severity="WARN",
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
                VerifierDiagnostic(
                    gate="ONT",
                    rule_id="ONT-BIND-UNMATCHED",
                    severity="WARN",
                    entity_name=op.concept_name,
                    concept_uri=op.concept_uri,
                    message=(
                        f"Inline attribute '{attr.name}' on concept '{op.concept_name}' "
                        "has no matching physical column."
                    ),
                )
            )
    return op.model_copy(update={"table_bindings": new_bindings}), flags, diags, counts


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
    "enforce_add_concept_bindings",
    "ensure_table_profiles_by_id",
    "index_op_meta",
    "run_binding_guard_if_needed",
    "stage_tentative_candidate_groups",
    "validate_op_text_fields",
]
