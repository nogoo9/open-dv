"""Deterministic remediation clustering ranked descending by recoverable points."""

from __future__ import annotations

from collections.abc import Sequence

from opendv.models.constraints import ConstraintFinding
from opendv.models.json_hasher import sha256_jcs
from opendv.models.scoring import DeductionItem, RemediationCluster
from opendv.models.vault_ir_certified import CertifiedVaultIR


def _build_root_target_index(ir: CertifiedVaultIR) -> dict[str, str]:
    roots: dict[str, str] = {}
    for hub in ir.hubs:
        roots[hub.hub_name] = hub.hub_name
    for lnk in ir.links:
        roots[lnk.link_name] = lnk.link_name
    for sat in ir.satellites:
        roots[sat.sat_name] = sat.source_table_id or sat.parent_name
    for bv in ir.business_rule_sats:
        roots[bv.sat_name] = bv.parent_name
    for pb in ir.pit_bridges:
        roots[pb.object_name] = pb.root_hub
    for ref in ir.reference_tables:
        roots[ref.ref_name] = ref.ref_name
    for mart in ir.information_marts:
        roots[mart.view_name] = mart.root_entity
    return roots


def build_remediation_clusters(
    ir: CertifiedVaultIR,
    deductions: Sequence[DeductionItem],
    findings: Sequence[ConstraintFinding] = (),
) -> list[RemediationCluster]:
    """Group active deductions by (defect_family, root_target) sorted by recoverable points."""
    root_by_entity = _build_root_target_index(ir)
    action_by_key: dict[tuple[str, str], str] = {}
    for f in findings:
        if f.kind == "RISK":
            action_by_key.setdefault((f.defect_family, f.entity_name), f.recommended_action)

    grouped: dict[tuple[str, str], list[DeductionItem]] = {}
    for ded in deductions:
        if ded.points_deducted <= 0.0:
            continue
        root_target = root_by_entity.get(ded.entity_name, ded.entity_name)
        grouped.setdefault((ded.defect_family, root_target), []).append(ded)

    clusters: list[RemediationCluster] = []
    for (defect_family, root_target), items in grouped.items():
        entities = sorted({it.entity_name for it in items})
        recoverable = round(sum(it.points_deducted for it in items), 2)
        action = next(
            (
                action_by_key[(defect_family, ename)]
                for ename in entities
                if (defect_family, ename) in action_by_key
            ),
            items[0].summary,
        )
        cluster_id = (
            "rem-"
            + sha256_jcs({"defect_family": defect_family, "root_target": root_target})[:12]
        )
        clusters.append(
            RemediationCluster(
                cluster_id=cluster_id,
                defect_family=defect_family,
                root_target=root_target,
                affected_entities=entities,
                recoverable_points=recoverable,
                recommended_action=action,
            )
        )

    clusters.sort(
        key=lambda c: (-c.recoverable_points, c.defect_family, c.root_target, c.cluster_id)
    )
    return clusters
