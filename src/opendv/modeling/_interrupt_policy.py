"""Layer-3 interrupt policy, prompt decision selection, and gate-conflict linking."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from typing import Literal

from opendv.modeling._decision_selection import (
    format_decision_for_prompt,
    select_decisions_for_ir,
    select_decisions_for_ir_with_dropped,
    select_decisions_for_prompt,
    select_decisions_for_prompt_with_dropped,
    select_decisions_for_shard,
    select_decisions_for_shard_with_dropped,
    select_decisions_for_synthesis,
    select_decisions_for_synthesis_with_dropped,
)
from opendv.modeling.models import preserve_v7_waivers
from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences, ProvingRowStorePort
from opendv.models.ontology import GraphAOntology
from opendv.models.policy import CegarPolicy
from opendv.models.vault_ir import DraftVaultIR
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_vault import SemanticCriticVerdict
from opendv.verifier.ports import IRRuntimeProver, VerifierContext, VerifierReport
from opendv.verifier.v2_5_gates import run_v1_to_v6_gates

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def build_dedup_key(
    title: str,
    *,
    risk_category: str | None = None,
    scope_entities: Sequence[str] = (),
    scope_tables: Sequence[str] = (),
    scope_concepts: Sequence[str] = (),
    concept_name: str | None = None,
) -> str:
    """Compute canonical `<risk_category>:<primary_entity>:<slug>` deduplication key."""
    cat = (risk_category or "general").strip().casefold() or "general"
    primary = next(
        (
            s
            for raw in (*scope_entities, *scope_tables, *scope_concepts, concept_name or "")
            if (s := raw.strip())
        ),
        "global",
    )
    slug = _SLUG_RE.sub("_", title.casefold()).strip("_")[:48]
    return f"{cat}:{primary.casefold()}:{slug}"


def question_dedup_key(question: ClarificationQuestion) -> str:
    """Return canonical deduplication key for a ClarificationQuestion."""
    return build_dedup_key(
        question.title,
        risk_category=question.risk_category,
        scope_entities=question.scope_entities,
        scope_tables=question.scope_tables,
        scope_concepts=question.scope_concepts,
        concept_name=question.concept_name,
    )


def deduplicate_clarifications(
    questions: Sequence[ClarificationQuestion],
    *,
    answered_qids: Collection[str] = (),
    answered_dedup_keys: Collection[str] = (),
    active_decisions: Sequence[ProjectModelingDecision] = (),
    max_items: int | None = None,
) -> list[ClarificationQuestion]:
    """Drop resolved/duplicate clarifications by question_id and canonical dedup_key."""
    seen_keys = {k.strip().casefold() for k in answered_dedup_keys if k.strip()}
    seen_keys.update(
        d.dedup_key.strip().casefold()
        for d in active_decisions
        if d.status == "ACTIVE" and d.dedup_key.strip()
    )
    seen_qids = set(answered_qids)
    out: list[ClarificationQuestion] = []
    for q in questions:
        dk = question_dedup_key(q)
        if q.question_id in seen_qids or dk in seen_keys:
            continue
        seen_qids.add(q.question_id)
        seen_keys.add(dk)
        out.append(q)
        if max_items is not None and len(out) >= max_items:
            break
    return out


def is_blocking_interrupts_enabled(
    policy: CegarPolicy,
    prefs: ModelingPreferences,
    interrupts_mode: Literal["auto", "advisory_only"],
) -> bool:
    """Return True only when the active run mode permits HOLD_CHECKPOINTED pauses."""
    if policy == "symbolic_only" or prefs.max_interrupt_rounds <= 0:
        return False
    if interrupts_mode == "advisory_only":
        return False
    return not (policy == "fast" and prefs.clarify_mode == "auto")


def can_hold_for_origin(
    origin: Literal["synthesis_interrupt", "v7_critic_interrupt"],
    *,
    policy: CegarPolicy,
    prefs: ModelingPreferences,
    interrupts_mode: Literal["auto", "advisory_only"],
    synthesis_hold_rounds: int,
    total_hold_rounds: int,
) -> bool:
    """Check policy gating and strict V7 round reservation."""
    if not is_blocking_interrupts_enabled(policy, prefs, interrupts_mode):
        return False
    if total_hold_rounds >= prefs.max_interrupt_rounds:
        return False
    if origin == "synthesis_interrupt" and prefs.max_interrupt_rounds >= 2:
        return synthesis_hold_rounds < prefs.max_interrupt_rounds - 1
    return True


def _build_ir_scope_maps(
    ir: CertifiedVaultIR | DraftVaultIR | None,
    ontology: GraphAOntology | None,
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, str]]:
    ent_tables: dict[str, set[str]] = {}
    ent_concepts: dict[str, set[str]] = {}
    uri_to_name: dict[str, str] = {}
    tbl_to_concepts: dict[str, set[str]] = {}

    def _add(m: dict[str, set[str]], ent: str, vals: Iterable[str]) -> None:
        if k := ent.strip().casefold():
            b = m.setdefault(k, set())
            b.update(s for v in vals if (s := v.strip().casefold()))

    def _inherit(dst: str, refs: Iterable[str]) -> None:
        for r in refs:
            if rk := r.strip().casefold():
                _add(ent_tables, dst, ent_tables.get(rk, ()))
                _add(ent_concepts, dst, ent_concepts.get(rk, ()))

    enum_uri: dict[str, tuple[set[str], str]] = {}
    enum_ref: dict[str, tuple[set[str], str]] = {}
    if ontology is not None:
        for c in ontology.concepts:
            uri_to_name[c.concept_uri] = c.concept_name
            tids = [tb.table_id for tb in c.table_bindings]
            _add(ent_concepts, c.concept_name, (c.concept_name,))
            _add(ent_tables, c.concept_name, tids)
            if slug := _SLUG_RE.sub("_", c.concept_name.strip().lower()).strip("_"):
                _add(ent_concepts, f"hub_{slug}", (c.concept_name,))
                _add(ent_tables, f"hub_{slug}", tids)
            for tb in c.table_bindings:
                _add(tbl_to_concepts, tb.table_id, (c.concept_name,))
        for rel in ontology.relationships:
            rel_cns = [
                uri_to_name[u]
                for u in (rel.source_concept_uri, rel.target_concept_uri)
                if u in uri_to_name
            ]
            _add(ent_concepts, rel.target_link, rel_cns)
            if rel.source_table_id:
                _add(ent_tables, rel.target_link, (rel.source_table_id,))
        for en in ontology.enumerations:
            etids = {tb.table_id for tb in en.source_table_bindings}
            enum_uri[en.enum_uri] = (etids, en.enumeration_name)
            enum_ref[en.target_reference_table.strip().casefold()] = (etids, en.enumeration_name)
            _add(ent_tables, en.target_reference_table, etids)
            _add(ent_concepts, en.target_reference_table, (en.enumeration_name,))

    if ir is not None:
        for h in ir.hubs:
            _add(ent_tables, h.hub_name, (sb.table_id for sb in h.source_bindings))
            _add(ent_tables, h.hub_name, (bk.table_id for bk in h.business_keys))
        for k in ir.links:
            _add(ent_tables, k.link_name, (sb.table_id for sb in k.source_bindings))
            _inherit(k.link_name, (p.hub_name for p in k.participants))
        for s in ir.satellites:
            _add(ent_tables, s.sat_name, (sb.table_id for sb in s.source_bindings))
            src_tid = getattr(s, "source_table_id", "")
            if src_tid:
                _add(ent_tables, s.sat_name, (src_tid,))
            _inherit(s.sat_name, (s.parent_name,))
        if isinstance(ir, CertifiedVaultIR):
            for bt in ir.bronze_tables:
                _add(ent_tables, bt.table_name, (bt.source_table_id,))
            for sv in ir.staging_views:
                _add(ent_tables, sv.view_name, (sv.source_table_id,))
            for rt in ir.reference_tables:
                info = enum_uri.get(rt.enum_uri) or enum_ref.get(rt.ref_name.strip().casefold())
                if info:
                    _add(ent_tables, rt.ref_name, info[0])
                    _add(ent_concepts, rt.ref_name, (info[1],))
        for mc in ir.mounted_contracts:
            if mc.hub_contract is not None and mc.hub_contract.concept_uri in uri_to_name:
                _add(ent_concepts, mc.entity_name, (uri_to_name[mc.hub_contract.concept_uri],))
            for lp in mc.logical_ports:
                _inherit(lp.port_view_name, (lp.entity_name, mc.entity_name))
            if mc.hub_contract is not None:
                for lp in mc.hub_contract.exported_ports:
                    _inherit(lp.port_view_name, (lp.entity_name, mc.entity_name))
        if isinstance(ir, CertifiedVaultIR):
            for lp in ir.logical_ports:
                _inherit(lp.port_view_name, (lp.entity_name,))
            for pb in ir.pit_bridges:
                _inherit(pb.object_name, (pb.root_hub, *pb.target_satellites_or_links))
            for _ in range(2):
                for cbv in ir.business_rule_sats:
                    _inherit(
                        cbv.sat_name,
                        (cbv.parent_name, *(inp.entity_name for inp in cbv.inputs)),
                    )
            for mv in ir.information_marts:
                _inherit(mv.view_name, (mv.root_entity, *mv.joined_entities))
        else:
            for brg in ir.bridges:
                _inherit(brg.bridge_name, (brg.root_hub, *(h.link_name for h in brg.hops)))
            for _ in range(2):
                for dbv in ir.business_rule_sats:
                    _inherit(
                        dbv.sat_name,
                        (dbv.parent_name, *(inp.entity_name for inp in dbv.inputs)),
                    )
        for ent_cf, tids_set in ent_tables.items():
            for tid in tids_set:
                if tbl_cns := tbl_to_concepts.get(tid):
                    ent_concepts.setdefault(ent_cf, set()).update(tbl_cns)
    return ent_tables, ent_concepts, uri_to_name


def attach_conflicting_decision_ids(
    report: VerifierReport,
    ir: CertifiedVaultIR | DraftVaultIR | None,
    *,
    ontology: GraphAOntology | None = None,
    active_decisions: Sequence[ProjectModelingDecision] = (),
) -> int:
    """Tag VerifierDiagnostics with colliding scoped ACTIVE ProjectModelingDecision IDs."""
    scoped = [
        d for d in active_decisions
        if d.status == "ACTIVE" and (d.scope_entities or d.scope_tables or d.scope_concepts)
    ]
    all_diags = [*report.v1_v6_diagnostics, *report.v6b_diagnostics, *report.all_diagnostics]
    if not scoped:
        for diag in all_diags:
            diag.conflicting_decision_ids = []
        return 0

    ent_tables, ent_concepts, uri_to_name = _build_ir_scope_maps(ir, ontology)
    dec_scopes = [
        (
            d.decision_id,
            {x.strip().casefold() for x in d.scope_entities if x.strip()},
            {x.strip().casefold() for x in d.scope_tables if x.strip()},
            {x.strip().casefold() for x in d.scope_concepts if x.strip()},
        )
        for d in scoped
    ]
    seen_diags: set[tuple[str, str, str, str]] = set()
    conflicts = 0
    for diag in all_diags:
        ent_cf = diag.entity_name.strip().casefold()
        d_ents = {ent_cf} if ent_cf else set()
        d_tbls = ent_tables.get(ent_cf, set())
        d_cons = set(ent_concepts.get(ent_cf, set()))
        if diag.concept_uri and diag.concept_uri in uri_to_name:
            d_cons.add(uri_to_name[diag.concept_uri].strip().casefold())
        matched = sorted({
            did for did, se, st, sc in dec_scopes if (d_ents & se) or (d_tbls & st) or (d_cons & sc)
        })
        diag.conflicting_decision_ids = matched
        sig = (diag.gate, diag.rule_id, diag.entity_name, diag.message)
        if matched and sig not in seen_diags:
            seen_diags.add(sig)
            conflicts += 1
    return conflicts


def evaluate_steered_report(
    steered_draft: DraftVaultIR,
    steered_cert: CertifiedVaultIR,
    best_cert: CertifiedVaultIR,
    v7_verdict: SemanticCriticVerdict | None,
    verifier_ctx: VerifierContext,
    *,
    prover: IRRuntimeProver | None,
    active_decisions: Sequence[ProjectModelingDecision] = (),
    proving_row_store: ProvingRowStorePort | None = None,
) -> tuple[DraftVaultIR, CertifiedVaultIR, VerifierReport]:
    """Preserve V7 waivers, run V1-V6b gates, and tag decision conflicts on steered IR."""
    cert = preserve_v7_waivers(steered_cert, best_cert, v7_verdict)
    acc_ids = {j.waiver_id for j in cert.justifications if j.reviewed_by_v7}
    if acc_ids:
        steered_draft = steered_draft.model_copy(
            update={
                "justifications": [
                    j.model_copy(update={"reviewed_by_v7": True})
                    if j.waiver_id in acc_ids
                    else j
                    for j in steered_draft.justifications
                ]
            }
        )
    rep = run_v1_to_v6_gates(
        cert, verifier_ctx, prover=prover, include_v6b=True,
        proving_row_store=proving_row_store,
    )
    attach_conflicting_decision_ids(
        rep, cert, ontology=verifier_ctx.ontology, active_decisions=active_decisions
    )
    return steered_draft, cert, rep


__all__ = [
    "attach_conflicting_decision_ids",
    "build_dedup_key",
    "can_hold_for_origin",
    "deduplicate_clarifications",
    "evaluate_steered_report",
    "format_decision_for_prompt",
    "is_blocking_interrupts_enabled",
    "question_dedup_key",
    "select_decisions_for_ir",
    "select_decisions_for_ir_with_dropped",
    "select_decisions_for_prompt",
    "select_decisions_for_prompt_with_dropped",
    "select_decisions_for_shard",
    "select_decisions_for_shard_with_dropped",
    "select_decisions_for_synthesis",
    "select_decisions_for_synthesis_with_dropped",
]
