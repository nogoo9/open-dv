"""Gate 2 V1b forward ontology alignment drop/leak/tier fault-injection evaluator."""

from __future__ import annotations

from collections.abc import Sequence

from opendv.models.diagnostics import VerifierDiagnostic
from opendv.models.eval_matrix import ForwardAlignmentMetrics
from opendv.models.ontology import GraphAOntology
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR, IRField
from opendv.verifier import run_v1_to_v6_gates
from opendv.verifier.ports import VerifierContext, VerifierReport


def _v1b_diags(report: VerifierReport) -> list[VerifierDiagnostic]:
    v1b_rules = {
        "DV-STR-018",
        "DV-STR-019",
        "DV-STR-020",
        "DV-STR-021",
        "DV-STR-022",
        "DV-STR-023",
    }
    seen: set[int] = set()
    out: list[VerifierDiagnostic] = []
    for d in (*report.v1_v6_diagnostics, *report.all_diagnostics):
        if id(d) not in seen and d.rule_id in v1b_rules and d.severity != "ADVISORY":
            seen.add(id(d))
            out.append(d)
    return out


def _make_trap_pii_leak(ir: CertifiedVaultIR, ontology: GraphAOntology) -> CertifiedVaultIR:
    pii_cols = {
        a.name.casefold()
        for c in ontology.concepts
        for a in c.attributes
        if a.is_pii or a.pii_category
    }
    new_sats = []
    leaked: IRField | None = None
    for sat in ir.satellites:
        if sat.sat_kind == "PII":
            cols = [
                f.model_copy(update={"is_pii": False, "classification_tag": None})
                for f in sat.columns
            ]
            if leaked is None:
                leaked = next((f for f in cols if f.name.casefold() in pii_cols), None)
            new_sats.append(sat.model_copy(update={"sat_kind": "STANDARD", "columns": cols}))
        else:
            new_sats.append(sat)

    new_marts = list(ir.information_marts)
    if leaked is not None and new_marts:
        m0 = new_marts[0]
        fid = max((f.field_id for f in m0.columns), default=0) + 1
        leak_ir = IRField(
            field_id=fid,
            name=leaked.name,
            logical_type=leaked.logical_type,
            nullable=True,
            is_pii=False,
        )
        new_marts[0] = m0.model_copy(
            update={
                "columns": [*m0.columns, leak_ir],
                "select_exprs": {**m0.select_exprs, leaked.name: f"s.{leaked.name}"},
            }
        )
    return ir.model_copy(update={"satellites": new_sats, "information_marts": new_marts})


def _make_trap_tier_downgrade(
    ir: CertifiedVaultIR, ontology: GraphAOntology
) -> CertifiedVaultIR:
    target = next(
        (c for c in ontology.concepts if c.key_authority_tier == "TIER_1_GLOBAL_STANDARD"),
        next(c for c in ontology.concepts if c.bkcc_default),
    )
    t_bks = {tb.col_name.casefold() for tb in target.table_bindings}
    new_hubs: list[CertifiedHubSpec] = []
    for h in ir.hubs:
        if h.concept_uri == target.concept_uri or any(
            bk.col_name.casefold() in t_bks for bk in h.business_keys
        ):
            bad_bks = [
                bk.model_copy(
                    update={"key_tier": "TIER_3_LOCAL_SCOPED", "bkcc_value": "BROKEN_LOCAL"}
                )
                for bk in h.business_keys
            ]
            new_hubs.append(
                h.model_copy(
                    update={"key_tier": "TIER_3_LOCAL_SCOPED", "business_keys": bad_bks}
                )
            )
        else:
            new_hubs.append(h)
    return ir.model_copy(update={"hubs": new_hubs})


def evaluate_forward_alignment_gate(
    ir: CertifiedVaultIR,
    ontology: GraphAOntology,
    profiles: Sequence[SourceProfile],
) -> ForwardAlignmentMetrics:
    """Verify Gate V1b cleanly passes gold IR and catches all 5 DV-STR-018..022 faults."""
    ctx = VerifierContext(profiles=list(profiles), ontology=ontology)
    gold_report = run_v1_to_v6_gates(ir, ctx=ctx, include_v6b=False)
    gold_err = sum(1 for d in _v1b_diags(gold_report) if d.severity in ("ERROR", "BLOCKER"))

    sal_hubs = {
        p.hub_name
        for k in ir.links
        if k.link_kind == "SAME_AS"
        for p in k.participants
    }
    v_hub = next(
        (
            h.hub_name
            for h in ir.hubs
            if not h.is_planned_concept and h.concept_uri and h.hub_name not in sal_hubs
        ),
        next(h.hub_name for h in ir.hubs if not h.is_planned_concept),
    )
    v_lnk = next(
        k.link_name
        for k in ir.links
        if k.link_kind != "SAME_AS" and not k.link_name.startswith("sal_")
    )
    mutations: dict[str, CertifiedVaultIR] = {
        "DV-STR-018": ir.model_copy(update={"hubs": [h for h in ir.hubs if h.hub_name != v_hub]}),
        "DV-STR-019": ir.model_copy(update={"links": [k for k in ir.links if k.link_name != v_lnk]}),
        "DV-STR-020": ir.model_copy(update={"reference_tables": []}),
        "DV-STR-021": _make_trap_pii_leak(ir, ontology),
        "DV-STR-022": _make_trap_tier_downgrade(ir, ontology),
    }
    caught_by_trap: dict[str, list[str]] = {}
    for rule_id, mut_ir in mutations.items():
        rep = run_v1_to_v6_gates(mut_ir, ctx=ctx, include_v6b=False)
        hits = sorted({d.rule_id for d in _v1b_diags(rep)})
        if rule_id in hits:
            caught_by_trap[rule_id] = hits

    n_inj = len(mutations)
    n_caught = len(caught_by_trap)
    return ForwardAlignmentMetrics(
        gold_v1b_error_count=gold_err,
        gold_compliance_rate=1.0 if gold_err == 0 else 0.0,
        injected_fault_count=n_inj,
        caught_fault_count=n_caught,
        fault_recall=round(n_caught / n_inj, 6),
        caught_rule_ids_by_trap=caught_by_trap,
    )
