"""Declarative Pillars 1-5 deduplication and scale-invariant entity/pillar math."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from opendv.models._project_staging import HorizonAssumptionSpec
from opendv.models.constraints import ConstraintFinding, ConstraintsReport, GovernanceStatus
from opendv.models.diagnostics import (
    AntiPatternJustification,
    ConstraintSeverity,
    VerifierDiagnostic,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import OntologyWaiverSpec
from opendv.models.scoring import DeductionItem, EntityScore, PillarId, PillarScore
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import (
    VERIFIER_RULE_TO_DEFECT_FAMILY,
    DvEntityRole,
    is_diagnostic_waived,
    resolve_dv_entity_role,
)
from opendv.scoring._role_maps import (
    BRK_TO_DEFECT_FAMILIES,
    BRK_TO_VERIFIER_RULES,
    DEFECT_FAMILY_TO_PILLAR,
    DIAG_SEV_TO_CONSTRAINT,
    PILLAR_ORDER,
    PILLAR_OWNED_ROLES,
    PILLAR_WEIGHTS,
    SEVERITY_RANK,
    SEVERITY_WEIGHTS,
    verifier_rule_pillar,
)

__all__ = [
    "PILLAR_ORDER",
    "PILLAR_OWNED_ROLES",
    "PILLAR_WEIGHTS",
    "SEVERITY_WEIGHTS",
    "collect_ir_entities",
    "evaluate_pillars_1_to_5",
    "resolve_diagnostic_governance",
]


@dataclass
class _DeductionAccumulator:
    pillar: PillarId
    entity_name: str
    defect_family: str
    source_engine: Literal["constraints", "verifier"]
    rule_id: str
    severity: ConstraintSeverity
    raw_points: float
    governance_status: GovernanceStatus
    assumption_scope_tag: Literal["entity_scoped", "legacy_brk_scope"] | None
    summary: str
    related_rule_ids: set[str] = field(default_factory=set)

    def merge(self, other: _DeductionAccumulator) -> None:
        self.related_rule_ids.add(other.rule_id)
        self.related_rule_ids.update(other.related_rule_ids)
        if SEVERITY_RANK[other.severity] < SEVERITY_RANK[self.severity]:
            self.severity = other.severity
        if other.raw_points > self.raw_points:
            self.raw_points = other.raw_points
            self.source_engine = other.source_engine
            self.rule_id = other.rule_id
            self.summary = other.summary
        if other.governance_status == "WAIVED" or self.governance_status == "WAIVED":
            self.governance_status = "WAIVED"
            self.assumption_scope_tag = None
        elif other.governance_status == "ACCEPTED" or self.governance_status == "ACCEPTED":
            self.governance_status = "ACCEPTED"
            self.assumption_scope_tag = (
                "entity_scoped"
                if "entity_scoped" in (self.assumption_scope_tag, other.assumption_scope_tag)
                else (self.assumption_scope_tag or other.assumption_scope_tag)
            )


def collect_ir_entities(ir: CertifiedVaultIR) -> dict[str, DvEntityRole]:
    """Map all Zone Z2-Z4 and ref IR entity names to their canonical DvEntityRole."""
    entities: dict[str, DvEntityRole] = {}
    for hub in ir.hubs:
        entities[hub.hub_name] = resolve_dv_entity_role(hub)
    for lnk in ir.links:
        entities[lnk.link_name] = resolve_dv_entity_role(lnk)
    for sat in ir.satellites:
        entities[sat.sat_name] = resolve_dv_entity_role(sat)
    for bv in ir.business_rule_sats:
        entities[bv.sat_name] = resolve_dv_entity_role(bv)
    for pb in ir.pit_bridges:
        entities[pb.object_name] = resolve_dv_entity_role(pb)
    for ref in ir.reference_tables:
        entities[ref.ref_name] = resolve_dv_entity_role(ref)
    for mart in ir.information_marts:
        entities[mart.view_name] = resolve_dv_entity_role(mart)
    return entities


def resolve_diagnostic_governance(
    diag: VerifierDiagnostic,
    *,
    justifications: Sequence[AntiPatternJustification],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
) -> tuple[GovernanceStatus, Literal["entity_scoped", "legacy_brk_scope"] | None]:
    """Return (governance_status, assumption_scope_tag) for a VerifierDiagnostic."""
    if is_diagnostic_waived(
        diag, justifications=justifications, ontology_waivers=ontology_waivers
    ):
        return "WAIVED", None
    if not diag.waivable:
        return "ACTIVE", None
    mapped_df = VERIFIER_RULE_TO_DEFECT_FAMILY.get(diag.rule_id)
    brk_matches = [
        ha
        for ha in horizon_assumptions
        if ha.steward_decision == "ACCEPT"
        and ha.assumption_id != "ha-hq-v8-low-score"
        and (
            diag.rule_id in BRK_TO_VERIFIER_RULES.get(ha.brk_code.strip().upper(), frozenset())
            or (
                mapped_df is not None
                and mapped_df
                in BRK_TO_DEFECT_FAMILIES.get(ha.brk_code.strip().upper(), frozenset())
            )
        )
    ]
    if any(ha.entity_names and diag.entity_name in ha.entity_names for ha in brk_matches):
        return "ACCEPTED", "entity_scoped"
    if any(not ha.entity_names for ha in brk_matches):
        return "ACCEPTED", "legacy_brk_scope"
    return "ACTIVE", None


def _slot_entity_name(
    raw_entity_name: str,
    ir_entities: dict[str, DvEntityRole],
    concept_uri: str | None = None,
) -> str:
    if raw_entity_name in ir_entities:
        return raw_entity_name
    if concept_uri:
        return f"_concept:{concept_uri}"
    return "_vault_global"


def _add_constraint_findings(
    acc: dict[tuple[PillarId, str, str], _DeductionAccumulator],
    findings: Sequence[ConstraintFinding],
    ir_entities: dict[str, DvEntityRole],
) -> None:
    for f in findings:
        if f.kind != "RISK":
            continue
        pillar = DEFECT_FAMILY_TO_PILLAR[f.defect_family]
        slot = _slot_entity_name(f.entity_name, ir_entities, f.concept_uri)
        cand = _DeductionAccumulator(
            pillar=pillar,
            entity_name=slot,
            defect_family=f.defect_family,
            source_engine="constraints",
            rule_id=f.rule_id,
            severity=f.severity,
            raw_points=SEVERITY_WEIGHTS[f.severity],
            governance_status=f.governance_status,
            assumption_scope_tag=f.assumption_scope_tag,
            summary=f.summary,
            related_rule_ids={f.rule_id, *f.related_verifier_rule_ids},
        )
        key = (pillar, slot, f.defect_family)
        if key in acc:
            acc[key].merge(cand)
        else:
            acc[key] = cand


def _add_verifier_diagnostics(
    acc: dict[tuple[PillarId, str, str], _DeductionAccumulator],
    diagnostics: Sequence[VerifierDiagnostic],
    ir_entities: dict[str, DvEntityRole],
    *,
    justifications: Sequence[AntiPatternJustification],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
) -> None:
    for diag in diagnostics:
        if diag.gate == "V6":
            continue
        c_sev = DIAG_SEV_TO_CONSTRAINT[diag.severity]
        mapped_df = VERIFIER_RULE_TO_DEFECT_FAMILY.get(diag.rule_id)
        defect_family = mapped_df if mapped_df is not None else f"VERIFIER:{diag.rule_id}"
        pillar = verifier_rule_pillar(diag.rule_id, diag.gate, defect_family)
        slot = _slot_entity_name(diag.entity_name, ir_entities, diag.concept_uri)
        gov_status, scope_tag = resolve_diagnostic_governance(
            diag,
            justifications=justifications,
            ontology_waivers=ontology_waivers,
            horizon_assumptions=horizon_assumptions,
        )
        cand = _DeductionAccumulator(
            pillar=pillar,
            entity_name=slot,
            defect_family=defect_family,
            source_engine="verifier",
            rule_id=diag.rule_id,
            severity=c_sev,
            raw_points=SEVERITY_WEIGHTS[c_sev],
            governance_status=gov_status,
            assumption_scope_tag=scope_tag,
            summary=diag.message,
            related_rule_ids={diag.rule_id},
        )
        key = (pillar, slot, defect_family)
        if key in acc:
            acc[key].merge(cand)
        else:
            acc[key] = cand


def evaluate_pillars_1_to_5(
    ir: CertifiedVaultIR,
    constraints_report: ConstraintsReport,
    verifier_diagnostics: Sequence[VerifierDiagnostic],
    *,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    horizon_assumptions: Sequence[HorizonAssumptionSpec] = (),
    ignore_waivers: bool = False,
) -> tuple[list[PillarScore], list[EntityScore], list[DeductionItem], dict[str, int]]:
    """Compute deduplicated deductions, Pillars 1-5 scores, and EntityScores."""
    ir_entities = collect_ir_entities(ir)
    merged_justs = [*ir.justifications, *justifications]
    acc: dict[tuple[PillarId, str, str], _DeductionAccumulator] = {}
    _add_constraint_findings(acc, constraints_report.findings, ir_entities)
    _add_verifier_diagnostics(
        acc,
        verifier_diagnostics,
        ir_entities,
        justifications=merged_justs,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
    )

    deductions: list[DeductionItem] = []
    gov_counts = {"waived": 0, "accepted": 0, "legacy_brk_scope": 0}
    for key in sorted(acc):
        item = acc[key]
        is_gov_zero = item.governance_status in ("WAIVED", "ACCEPTED") and not ignore_waivers
        pts_deducted = 0.0 if is_gov_zero else round(item.raw_points, 2)
        if item.governance_status == "WAIVED":
            gov_counts["waived"] += 1
        elif item.governance_status == "ACCEPTED":
            gov_counts["accepted"] += 1
            if item.assumption_scope_tag == "legacy_brk_scope":
                gov_counts["legacy_brk_scope"] += 1
        ded_id = "ded-" + sha256_jcs(
            {
                "pillar": item.pillar,
                "entity_name": item.entity_name,
                "defect_family": item.defect_family,
            }
        )[:12]
        deductions.append(
            DeductionItem(
                deduction_id=ded_id,
                pillar=item.pillar,
                entity_name=item.entity_name,
                defect_family=item.defect_family,
                source_engine=item.source_engine,
                rule_id=item.rule_id,
                severity=item.severity,
                raw_points=round(item.raw_points, 2),
                points_deducted=pts_deducted,
                governance_status=item.governance_status,
                assumption_scope_tag=item.assumption_scope_tag,
                summary=item.summary,
                related_rule_ids=sorted(item.related_rule_ids),
            )
        )

    ded_by_pillar: dict[PillarId, list[DeductionItem]] = {p: [] for p in PILLAR_ORDER}
    ded_by_pe: dict[tuple[PillarId, str], list[DeductionItem]] = {}
    ded_by_entity: dict[str, list[DeductionItem]] = {}
    for d in deductions:
        ded_by_pillar[d.pillar].append(d)
        ded_by_pe.setdefault((d.pillar, d.entity_name), []).append(d)
        ded_by_entity.setdefault(d.entity_name, []).append(d)

    owned_by_p: dict[PillarId, list[str]] = {
        p: [e for e, role in ir_entities.items() if role in PILLAR_OWNED_ROLES[p]]
        for p in PILLAR_ORDER
    }

    pillar_scores: list[PillarScore] = []
    gov_pe: dict[tuple[PillarId, str], float] = {}
    raw_pe: dict[tuple[PillarId, str], float] = {}
    for p in PILLAR_ORDER:
        owned = owned_by_p[p]
        owned_set = set(owned)
        p_deds = ded_by_pillar[p]
        if not owned and not p_deds:
            pillar_scores.append(
                PillarScore(
                    pillar=p,
                    weight=PILLAR_WEIGHTS[p],
                    status="NOT_APPLICABLE",
                    applicable_entities=0,
                    score=None,
                    raw_score_before_waivers=None,
                    deduction_count=0,
                    deductions=[],
                )
            )
            continue
        pe_entities = owned_set | {d.entity_name for d in p_deds if d.entity_name in ir_entities}
        for ename in pe_entities:
            ededs = ded_by_pe.get((p, ename), ())
            gov_pe[(p, ename)] = round(max(0.0, 100.0 - sum(d.points_deducted for d in ededs)), 2)
            raw_pe[(p, ename)] = round(max(0.0, 100.0 - sum(d.raw_points for d in ededs)), 2)
        v_gov = sum(d.points_deducted for d in p_deds if d.entity_name not in owned_set)
        v_raw = sum(d.raw_points for d in p_deds if d.entity_name not in owned_set)
        base_gov = (sum(gov_pe[(p, e)] for e in owned) / len(owned)) if owned else 100.0
        base_raw = (sum(raw_pe[(p, e)] for e in owned) / len(owned)) if owned else 100.0
        p_score = round(max(0.0, base_gov - v_gov), 2)
        p_raw = round(max(0.0, base_raw - v_raw), 2)
        pillar_scores.append(
            PillarScore(
                pillar=p,
                weight=PILLAR_WEIGHTS[p],
                status="SCORED",
                applicable_entities=len(owned),
                score=p_score,
                raw_score_before_waivers=p_raw if p_raw != p_score else None,
                deduction_count=len(p_deds),
                deductions=p_deds,
            )
        )

    entity_scores: list[EntityScore] = []
    for ename, role in ir_entities.items():
        owning = [p for p in PILLAR_ORDER if (p, ename) in gov_pe]
        if owning:
            w_sum = sum(PILLAR_WEIGHTS[p] for p in owning)
            e_score = round(sum(PILLAR_WEIGHTS[p] * gov_pe[(p, ename)] for p in owning) / w_sum, 2)
            e_raw = round(sum(PILLAR_WEIGHTS[p] * raw_pe[(p, ename)] for p in owning) / w_sum, 2)
            p_map = {p: gov_pe[(p, ename)] for p in owning}
        else:
            e_score, e_raw, p_map = 100.0, 100.0, {}
        active_deds = [d for d in ded_by_entity.get(ename, ()) if d.points_deducted > 0.0]
        highest_sev: ConstraintSeverity | None = (
            min(active_deds, key=lambda d: SEVERITY_RANK[d.severity]).severity
            if active_deds
            else None
        )
        entity_scores.append(
            EntityScore(
                entity_name=ename,
                entity_role=role,
                score=e_score,
                raw_score_before_waivers=e_raw if e_raw != e_score else None,
                pillar_scores=p_map,
                active_deduction_count=len(active_deds),
                highest_severity=highest_sev,
            )
        )
    entity_scores.sort(key=lambda es: (es.score, es.entity_name))
    return pillar_scores, entity_scores, deductions, gov_counts
