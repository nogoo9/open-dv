"""TDD regression suite for Slice 1.2: Hardened V5 EvolutionLockSpec & Alg A.9a drift guards.

Covers:
(a) Composite Hub BK reordering, per-binding BK reordering, and dropped/soft-nulled Hub BKs -> DV-EVO-003.
(b) Hub key_tier, bkcc_value / bkcc_literal, and bkcc_col mutations -> DV-EVO-003 (even with prior_ir=None).
(c) Self-referential Link (hub_part, hub_part) collapse/expansion, role order swap, and degenerate_keys
    / driving_hub / link_kind / participant BKCC & nullability mutations -> DV-EVO-004 (with prior_ir=None).
(d) ESAT deletion (DV-EVO-002) and ESAT driving_keys, bitemporal applied_dts_col / is_bitemporal,
    sat_kind / parent_name, and MAS child_dependent_keys mutations -> DV-EVO-004 (with prior_ir=None).
(e) DV-EVO-007 type narrowing & DV-EVO-008 nullability tightening caught when prior_ir=None,
    while lossless EVO-04 widenings and nullability relaxations pass cleanly.
(f) Alg A.9a rejecting high-similarity (sim >= 0.85) incompatible-type renames and routing to typed
    CAST(NULL AS ...) + companion EXT satellite (both with and without prior_ir), without cross-table
    prior_col_types collisions or silent Hub BK soft-nulling.
(g) Legacy v2.0 EvolutionLockSpec JSON dict & golden am_core_bundle.core.opendv.zip JCS digest parity.
"""

from __future__ import annotations

import json
import zipfile
from collections.abc import Sequence
from pathlib import Path

import pytest

from opendv.models.evolution_lock import (
    EvolutionLockSpec,
    LockedHubGrainSpec,
    LockedLinkGrainSpec,
    LockedLinkParticipantSpec,
    LockedSatelliteSpec,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.project import EvolutionLockSpec as ReExportedEvolutionLockSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DecimalType,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.verifier import (
    apply_alg_a9a_schema_drift,
    build_evolution_lock_from_certified,
    column_name_similarity,
    run_l1_codemods,
    verify_v5_evolution,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_AM_BUNDLE = REPO_ROOT / "tests" / "golden_v2" / "am_core_bundle.core.opendv.zip"


def _col(
    name: str,
    sql_type: str = "VARCHAR",
    *,
    nullable: bool = False,
    is_pk: bool = False,
    null_ratio: float = 0.0,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=nullable,
        is_pk=is_pk,
        null_ratio=null_ratio,
        distinct_count_est=50,
    )


def _profile(source_id: str, tables: Sequence[tuple[str, str, list[ColumnProfile]]]) -> SourceProfile:
    return SourceProfile(
        source_id=source_id,
        schema_fingerprint=f"fp_{source_id}",
        table_count=len(tables),
        tables=[
            TableProfile(
                table_id=tid,
                table_name=tname,
                row_count_est=100,
                columns=cols,
            )
            for tid, tname, cols in tables
        ],
    )


def _triage(profiles: Sequence[SourceProfile]) -> list[ColumnTriageEntry]:
    return [
        ColumnTriageEntry(
            table_id=tbl.table_id,
            col_name=col.col_name,
            disposition="MODELED",
            target_ref="modeled",
            rationale="",
        )
        for prof in profiles
        for tbl in prof.tables
        for col in tbl.columns
    ]


def test_evolution_lock_reexport_and_rich_spec_population() -> None:
    """EvolutionLockSpec is extracted to models.evolution_lock and re-exported identically in models.project."""
    assert ReExportedEvolutionLockSpec is EvolutionLockSpec

    prof = _profile(
        "oms",
        [
            (
                "oms:orders",
                "orders",
                [
                    _col("tenant_code", is_pk=True),
                    _col("order_no", is_pk=True),
                    _col("amount_usd", "DECIMAL(18,2)", nullable=True, null_ratio=0.1),
                ],
            )
        ],
    )
    draft = DraftVaultIR(
        project_id="lock_spec_check",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="oms:orders",
                        col_name="tenant_code",
                        source_id="oms",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="OMS_CORE",
                    ),
                    BusinessKeyPart(
                        table_id="oms:orders",
                        col_name="order_no",
                        source_id="oms",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="OMS_CORE",
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:orders",
                        col_mappings={"tenant_code": "tenant_code", "order_no": "order_no"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_order_oms",
                sat_kind="STANDARD",
                parent_name="hub_order",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:orders",
                        col_mappings={"amount_usd": "amount_usd"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="amount_usd",
                        logical_type=DecimalType(precision=18, scale=2),
                        nullable=True,
                        is_pii=False,
                    )
                ],
            )
        ],
        column_triage=_triage([prof]),
    )
    _, cert_w1, _ = run_l1_codemods(draft, profiles=[prof])
    locks = build_evolution_lock_from_certified(cert_w1)

    assert isinstance(locks.locked_hub_specs["hub_order"], LockedHubGrainSpec)
    h_spec = locks.locked_hub_specs["hub_order"]
    assert h_spec.canonical_bk_tuple == ("tenant_code", "order_no")
    assert h_spec.binding_bk_tuples["oms:orders"] == ("tenant_code", "order_no")
    assert h_spec.key_tier == "TIER_2_ENTERPRISE_SOR"
    assert h_spec.bkcc_literals["oms:orders"] == "OMS_CORE"

    assert isinstance(locks.locked_sat_specs["sat_order_oms"], LockedSatelliteSpec)
    s_spec = locks.locked_sat_specs["sat_order_oms"]
    assert s_spec.attr_types["amount_usd"] == DecimalType(precision=18, scale=2)
    assert s_spec.attr_nullability["amount_usd"] is True
    assert locks.locked_source_column_types["oms:orders"]["amount_usd"] == DecimalType(
        precision=18, scale=2
    )


def test_a_composite_hub_bk_reordering_per_binding_swap_and_dropped_bk_soft_null_caught() -> None:
    """(a) Composite Hub BK reordering & dropped/soft-nulled Hub BK caught by DV-EVO-003 without prior_ir."""
    prof_w1 = _profile(
        "oms",
        [
            (
                "oms:orders",
                "orders",
                [
                    _col("z_tenant_id", is_pk=True),
                    _col("m_book_id", is_pk=True),
                    _col("a_order_no", is_pk=True),
                    _col("status_note", nullable=True),
                ],
            ),
            (
                "crm:orders",
                "crm_orders",
                [
                    _col("crm_tenant", is_pk=True),
                    _col("crm_book", is_pk=True),
                    _col("crm_ord", is_pk=True),
                ],
            ),
        ],
    )
    draft_w1 = DraftVaultIR(
        project_id="comp_bk_test",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="oms:orders",
                        col_name="z_tenant_id",
                        canonical_col_name="tenant_bk",
                        source_id="oms",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="OMS",
                    ),
                    BusinessKeyPart(
                        table_id="oms:orders",
                        col_name="m_book_id",
                        canonical_col_name="book_bk",
                        source_id="oms",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="OMS",
                    ),
                    BusinessKeyPart(
                        table_id="oms:orders",
                        col_name="a_order_no",
                        canonical_col_name="order_bk",
                        source_id="oms",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="OMS",
                    ),
                    BusinessKeyPart(
                        table_id="crm:orders",
                        col_name="crm_tenant",
                        canonical_col_name="tenant_bk",
                        source_id="oms",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="CRM",
                    ),
                    BusinessKeyPart(
                        table_id="crm:orders",
                        col_name="crm_book",
                        canonical_col_name="book_bk",
                        source_id="oms",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="CRM",
                    ),
                    BusinessKeyPart(
                        table_id="crm:orders",
                        col_name="crm_ord",
                        canonical_col_name="order_bk",
                        source_id="oms",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="CRM",
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:orders",
                        col_mappings={
                            "z_tenant_id": "z_tenant_id",
                            "m_book_id": "m_book_id",
                            "a_order_no": "a_order_no",
                        },
                    ),
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="crm:orders",
                        col_mappings={
                            "crm_tenant": "crm_tenant",
                            "crm_book": "crm_book",
                            "crm_ord": "crm_ord",
                        },
                    ),
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_order_oms",
                sat_kind="STANDARD",
                parent_name="hub_order",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="oms",
                        table_id="oms:orders",
                        col_mappings={"status_note": "status_note"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="status_note",
                        logical_type="UTF8_STRING",
                        nullable=True,
                        is_pii=False,
                    )
                ],
            )
        ],
        column_triage=_triage([prof_w1]),
    )
    _, cert_w1, _ = run_l1_codemods(draft_w1, profiles=[prof_w1])
    locks_w1 = build_evolution_lock_from_certified(cert_w1)

    assert verify_v5_evolution(cert_w1, locks=locks_w1, prior_ir=None) == []

    # 1. Canonical composite BK order reversed (same column set!) -> DV-EVO-003 with prior_ir=None
    hub0 = cert_w1.hubs[0]
    oms_bks = [bk for bk in hub0.business_keys if bk.table_id == "oms:orders"]
    crm_bks = [bk for bk in hub0.business_keys if bk.table_id == "crm:orders"]
    reordered_canon_ir = cert_w1.model_copy(
        update={
            "hubs": [
                hub0.model_copy(
                    update={"business_keys": [*reversed(oms_bks), *reversed(crm_bks)]}
                )
            ]
        }
    )
    diags_canon = verify_v5_evolution(reordered_canon_ir, locks=locks_w1, prior_ir=None)
    assert any(
        d.rule_id == "DV-EVO-003" and d.severity == "BLOCKER" and d.entity_name == "hub_order"
        for d in diags_canon
    )

    # 2. Secondary binding BK tuple reordered while primary binding keeps canonical order -> DV-EVO-003
    reordered_crm_only_ir = cert_w1.model_copy(
        update={
            "hubs": [
                hub0.model_copy(update={"business_keys": [*oms_bks, *reversed(crm_bks)]})
            ]
        }
    )
    diags_crm = verify_v5_evolution(reordered_crm_only_ir, locks=locks_w1, prior_ir=None)
    assert any(
        d.rule_id == "DV-EVO-003" and d.severity == "BLOCKER" and d.entity_name == "hub_order"
        for d in diags_crm
    )

    # 3. Dropped locked Hub BK column in Wave 2 source profile MUST NOT be silently CAST(NULL AS ...)
    prof_w2_dropped_bk = _profile(
        "oms",
        [
            (
                "oms:orders",
                "orders",
                [
                    _col("z_tenant_id", is_pk=True),
                    _col("m_book_id", is_pk=True),
                    # a_order_no (locked Hub BK!) dropped upstream
                    _col("status_note", nullable=True),
                ],
            ),
            (
                "crm:orders",
                "crm_orders",
                [
                    _col("crm_tenant", is_pk=True),
                    _col("crm_book", is_pk=True),
                    _col("crm_ord", is_pk=True),
                ],
            ),
        ],
    )
    draft_w2 = draft_w1.model_copy(
        update={"wave_number": 2, "column_triage": _triage([prof_w2_dropped_bk])}
    )
    _, z1_ovr = apply_alg_a9a_schema_drift(
        draft_w2, locks_w1, prior_ir=None, profiles=[prof_w2_dropped_bk]
    )
    assert "a_order_no" not in z1_ovr.get("oms:orders", {})

    _, cert_w2_dropped_bk, _ = run_l1_codemods(
        draft_w2, profiles=[prof_w2_dropped_bk], locks=locks_w1, prior_ir=None
    )
    diags_dropped_bk = verify_v5_evolution(cert_w2_dropped_bk, locks=locks_w1, prior_ir=None)
    assert any(
        d.rule_id == "DV-EVO-003" and d.severity == "BLOCKER" and d.entity_name == "hub_order"
        for d in diags_dropped_bk
    )

    # 4. Hand-injected CAST(NULL AS VARCHAR) on locked Hub BK in StagingViewSpec -> DV-EVO-003
    stg_oms = next(s for s in cert_w1.staging_views if s.source_table_id == "oms:orders")
    soft_nulled_stg_ir = cert_w1.model_copy(
        update={
            "staging_views": [
                (
                    s.model_copy(
                        update={
                            "col_lineage_mappings": {
                                **stg_oms.col_lineage_mappings,
                                "a_order_no": "CAST(NULL AS VARCHAR) AS a_order_no",
                            }
                        }
                    )
                    if s.source_table_id == "oms:orders"
                    else s
                )
                for s in cert_w1.staging_views
            ]
        }
    )
    diags_soft_null = verify_v5_evolution(soft_nulled_stg_ir, locks=locks_w1, prior_ir=None)
    assert any(
        d.rule_id == "DV-EVO-003" and d.severity == "BLOCKER" and d.entity_name == "hub_order"
        for d in diags_soft_null
    )


def test_b_hub_bkcc_value_bkcc_col_and_key_tier_mutations_caught_without_prior_ir() -> None:
    """(b) bkcc_value, bkcc_col, and key_tier mutations caught by DV-EVO-003 when prior_ir=None."""
    prof = _profile(
        "cust",
        [
            (
                "cust:accounts",
                "accounts",
                [
                    _col("account_id", is_pk=True),
                    _col("tenant_ns"),
                ],
            )
        ],
    )
    draft_w1 = DraftVaultIR(
        project_id="bkcc_lock_test",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_account",
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(
                        table_id="cust:accounts",
                        col_name="account_id",
                        source_id="cust",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="CUST_PORTAL",
                        bkcc_col="tenant_ns",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="cust",
                        table_id="cust:accounts",
                        col_mappings={"account_id": "account_id"},
                    )
                ],
            )
        ],
        column_triage=_triage([prof]),
    )
    _, cert_w1, _ = run_l1_codemods(draft_w1, profiles=[prof])
    locks_w1 = build_evolution_lock_from_certified(cert_w1)
    hub = cert_w1.hubs[0]
    bk0 = hub.business_keys[0]

    # 1. Mutate bkcc_value -> DV-EVO-003
    mut_bkcc_val = cert_w1.model_copy(
        update={
            "hubs": [
                hub.model_copy(
                    update={"business_keys": [bk0.model_copy(update={"bkcc_value": "NEW_NS"})]}
                )
            ]
        }
    )
    assert any(
        d.rule_id == "DV-EVO-003" and d.entity_name == "hub_account"
        for d in verify_v5_evolution(mut_bkcc_val, locks=locks_w1, prior_ir=None)
    )

    # 2. Mutate bkcc_col -> DV-EVO-003
    mut_bkcc_col = cert_w1.model_copy(
        update={
            "hubs": [
                hub.model_copy(
                    update={"business_keys": [bk0.model_copy(update={"bkcc_col": "other_ns"})]}
                )
            ]
        }
    )
    assert any(
        d.rule_id == "DV-EVO-003" and d.entity_name == "hub_account"
        for d in verify_v5_evolution(mut_bkcc_col, locks=locks_w1, prior_ir=None)
    )

    # 3. Mutate key_tier -> DV-EVO-003
    mut_tier = cert_w1.model_copy(
        update={
            "hubs": [
                hub.model_copy(
                    update={
                        "key_tier": "TIER_2_ENTERPRISE_SOR",
                        "business_keys": [
                            bk0.model_copy(update={"key_tier": "TIER_2_ENTERPRISE_SOR"})
                        ],
                    }
                )
            ]
        }
    )
    assert any(
        d.rule_id == "DV-EVO-003" and d.entity_name == "hub_account"
        for d in verify_v5_evolution(mut_tier, locks=locks_w1, prior_ir=None)
    )

    # 4. Additive EVO-02 new source binding preserving canonical BK & Hub key_tier passes cleanly
    prof_w2 = _profile(
        "billing",
        [(("billing:accts", "accts", [_col("account_id", is_pk=True), _col("billing_ns")]))],
    )
    draft_w2_additive = draft_w1.model_copy(
        update={
            "wave_number": 2,
            "hubs": [
                draft_w1.hubs[0].model_copy(
                    update={
                        "business_keys": [
                            *draft_w1.hubs[0].business_keys,
                            BusinessKeyPart(
                                table_id="billing:accts",
                                col_name="account_id",
                                source_id="billing",
                                key_tier="TIER_3_LOCAL_SCOPED",
                                bkcc_value="BILLING_SYS",
                                bkcc_col="billing_ns",
                            ),
                        ],
                        "source_bindings": [
                            *draft_w1.hubs[0].source_bindings,
                            DraftSourceBinding(
                                source_id="billing",
                                table_id="billing:accts",
                                col_mappings={"account_id": "account_id"},
                            ),
                        ],
                    }
                )
            ],
            "column_triage": _triage([prof, prof_w2]),
        }
    )
    _, cert_w2_add, _ = run_l1_codemods(
        draft_w2_additive, profiles=[prof, prof_w2], locks=locks_w1, prior_ir=None
    )
    assert verify_v5_evolution(cert_w2_add, locks=locks_w1, prior_ir=None) == []


def test_c_self_referential_link_multiplicity_role_swap_and_degenerate_keys_caught_by_dv_evo_004() -> None:
    """(c) Self-link (hub_part, hub_part) collapse, role swap, & degenerate_keys mutations -> DV-EVO-004."""
    prof = _profile(
        "mfg",
        [
            ("mfg:parts", "parts", [_col("part_no", is_pk=True)]),
            (
                "mfg:bom",
                "bom",
                [
                    _col("assembly_part_no", is_pk=True),
                    _col("component_part_no", is_pk=True),
                    _col("bom_rev_no", is_pk=True),
                    _col("op_step_code", is_pk=True),
                ],
            ),
        ],
    )
    draft_w1 = DraftVaultIR(
        project_id="self_link_test",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_part",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="mfg:parts",
                        col_name="part_no",
                        source_id="mfg",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="PLM",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="mfg",
                        table_id="mfg:parts",
                        col_mappings={"part_no": "part_no"},
                    )
                ],
            )
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_part_bom",
                link_kind="HIERARCHICAL",
                driving_hub="hub_part",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_part",
                        role_name="ASSEMBLY",
                        fk_col_name="hk_part_assembly",
                        source_col_names=["assembly_part_no"],
                        is_nullable=False,
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_part",
                        role_name="COMPONENT",
                        fk_col_name="hk_part_component",
                        source_col_names=["component_part_no"],
                        is_nullable=False,
                    ),
                ],
                degenerate_keys=["bom_rev_no", "op_step_code"],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="mfg",
                        table_id="mfg:bom",
                        col_mappings={
                            "assembly_part_no": "assembly_part_no",
                            "component_part_no": "component_part_no",
                        },
                    )
                ],
            )
        ],
        column_triage=_triage([prof]),
    )
    _, cert_w1, _ = run_l1_codemods(draft_w1, profiles=[prof])
    locks_w1 = build_evolution_lock_from_certified(cert_w1)

    l_spec = locks_w1.locked_link_specs["lnk_part_bom"]
    assert isinstance(l_spec, LockedLinkGrainSpec)
    assert len(l_spec.participants) == 2
    assert all(isinstance(p, LockedLinkParticipantSpec) for p in l_spec.participants)
    assert tuple(p.hub_name for p in l_spec.participants) == ("hub_part", "hub_part")
    assert tuple(p.role_name for p in l_spec.participants) == ("ASSEMBLY", "COMPONENT")
    assert l_spec.degenerate_keys == ("bom_rev_no", "op_step_code")
    assert verify_v5_evolution(cert_w1, locks=locks_w1, prior_ir=None) == []

    lnk = cert_w1.links[0]
    p_asm, p_cmp = lnk.participants

    mutations = [
        # 1. Participant multiplicity collapse: (hub_part, hub_part) -> (hub_part,)
        lnk.model_copy(update={"participants": [p_asm]}),
        # 2. Participant multiplicity expansion: (hub_part, hub_part) -> 3x hub_part
        lnk.model_copy(
            update={
                "participants": [
                    p_asm,
                    p_cmp,
                    LinkParticipantSpec(
                        hub_name="hub_part",
                        role_name="SUBSTITUTE",
                        fk_col_name="hk_part_sub",
                        source_col_names=["component_part_no"],
                        is_nullable=True,
                    ),
                ]
            }
        ),
        # 3. Role order swap: (COMPONENT, ASSEMBLY)
        lnk.model_copy(update={"participants": [p_cmp, p_asm]}),
        # 4. Source column swap across roles
        lnk.model_copy(
            update={
                "participants": [
                    p_asm.model_copy(update={"source_col_names": ["component_part_no"]}),
                    p_cmp.model_copy(update={"source_col_names": ["assembly_part_no"]}),
                ]
            }
        ),
        # 5. Degenerate keys reordered
        lnk.model_copy(update={"degenerate_keys": ["op_step_code", "bom_rev_no"]}),
        # 6. Degenerate key dropped
        lnk.model_copy(update={"degenerate_keys": ["bom_rev_no"]}),
        # 7. driving_hub mutated
        lnk.model_copy(update={"driving_hub": None}),
        # 8. link_kind mutated
        lnk.model_copy(update={"link_kind": "STANDARD"}),
        # 9. Participant BKCC override mutated
        lnk.model_copy(
            update={
                "participants": [p_asm.model_copy(update={"bkcc_value": "ALT_PLM"}), p_cmp]
            }
        ),
        # 10. Participant nullability mutated
        lnk.model_copy(
            update={"participants": [p_asm, p_cmp.model_copy(update={"is_nullable": True})]}
        ),
    ]

    for idx, bad_lnk in enumerate(mutations):
        bad_ir = cert_w1.model_copy(update={"links": [bad_lnk]})
        diags = verify_v5_evolution(bad_ir, locks=locks_w1, prior_ir=None)
        assert any(
            d.rule_id == "DV-EVO-004"
            and d.severity == "BLOCKER"
            and d.entity_name == "lnk_part_bom"
            for d in diags
        ), f"Mutation #{idx + 1} was not caught by DV-EVO-004: {diags}"


def test_d_esat_deletion_driving_keys_bitemporal_and_mas_cdk_mutations_caught_without_prior_ir() -> None:
    """(d) ESAT deletion (DV-EVO-002) and driving_keys/applied_dts_col/is_bitemporal/MAS CDK (DV-EVO-004) with prior_ir=None."""
    prof = _profile(
        "hr",
        [
            ("hr:emp", "emp", [_col("emp_id", is_pk=True), _col("line_seq", "INTEGER"), _col("sub_seq", "INTEGER"), _col("phone_num"), _col("applied_dts", "TIMESTAMP"), _col("band_level", "DECIMAL(18,2)", nullable=True)]),
            ("hr:dept", "dept", [_col("dept_id", is_pk=True)]),
            (
                "hr:emp_dept",
                "emp_dept",
                [
                    _col("emp_id", is_pk=True),
                    _col("dept_id", is_pk=True),
                    _col("effective_from", "TIMESTAMP"),
                ],
            ),
        ],
    )
    draft_w1 = DraftVaultIR(
        project_id="sat_grain_locks",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_emp",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="hr:emp",
                        col_name="emp_id",
                        source_id="hr",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="HR",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(source_id="hr", table_id="hr:emp", col_mappings={"emp_id": "emp_id"})
                ],
            ),
            DraftHubSpec(
                hub_name="hub_dept",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="hr:dept",
                        col_name="dept_id",
                        source_id="hr",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="HR",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(source_id="hr", table_id="hr:dept", col_mappings={"dept_id": "dept_id"})
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_emp_dept",
                link_kind="STANDARD",
                driving_hub="hub_emp",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_emp",
                        role_name="EMP",
                        fk_col_name="hk_emp",
                        source_col_names=["emp_id"],
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_dept",
                        role_name="DEPT",
                        fk_col_name="hk_dept",
                        source_col_names=["dept_id"],
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(source_id="hr", table_id="hr:emp_dept", col_mappings={})
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="esat_emp_dept",
                sat_kind="ESAT",
                parent_name="lnk_emp_dept",
                driving_keys=["hk_emp"],
                applied_dts_col="effective_from",
                load_mode="APPEND_WITH_EFFECTIVITY",
                source_bindings=[
                    DraftSourceBinding(source_id="hr", table_id="hr:emp_dept", col_mappings={})
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_emp_comp_bitemp",
                sat_kind="STANDARD",
                parent_name="hub_emp",
                is_bitemporal=True,
                applied_dts_col="applied_dts",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="hr",
                        table_id="hr:emp",
                        col_mappings={"applied_dts": "applied_dts", "band_level": "band_level"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="band_level",
                        logical_type=DecimalType(precision=18, scale=2),
                        nullable=True,
                        is_pii=False,
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="mas_emp_phones",
                sat_kind="MAS",
                parent_name="hub_emp",
                child_dependent_keys=["line_seq", "sub_seq"],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="hr",
                        table_id="hr:emp",
                        col_mappings={
                            "line_seq": "line_seq",
                            "sub_seq": "sub_seq",
                            "phone_num": "phone_num",
                        },
                    )
                ],
                attributes=[
                    DraftField(name="line_seq", logical_type="INT32", nullable=False, is_pii=False),
                    DraftField(name="sub_seq", logical_type="INT32", nullable=False, is_pii=False),
                    DraftField(name="phone_num", logical_type="UTF8_STRING", nullable=True, is_pii=False),
                ],
            ),
        ],
        column_triage=_triage([prof]),
    )
    _, cert_w1, _ = run_l1_codemods(draft_w1, profiles=[prof])
    locks_w1 = build_evolution_lock_from_certified(cert_w1)

    assert "esat_emp_dept" in locks_w1.locked_sat_specs
    assert locks_w1.locked_sat_specs["esat_emp_dept"].sat_kind == "ESAT"
    assert locks_w1.locked_sat_specs["esat_emp_dept"].driving_keys == ("hk_emp",)
    assert verify_v5_evolution(cert_w1, locks=locks_w1, prior_ir=None) == []

    sats_by_name = {s.sat_name: s for s in cert_w1.satellites}

    # 1. ESAT deletion caught by DV-EVO-002 even when prior_ir=None
    ir_no_esat = cert_w1.model_copy(
        update={"satellites": [s for s in cert_w1.satellites if s.sat_name != "esat_emp_dept"]}
    )
    diags_del = verify_v5_evolution(ir_no_esat, locks=locks_w1, prior_ir=None)
    assert any(
        d.rule_id == "DV-EVO-002" and d.severity == "BLOCKER" and d.entity_name == "esat_emp_dept"
        for d in diags_del
    )

    # 2. ESAT driving_keys mutation caught by DV-EVO-004 when prior_ir=None
    ir_bad_dk = cert_w1.model_copy(
        update={
            "satellites": [
                s.model_copy(update={"driving_keys": ["hk_dept"]})
                if s.sat_name == "esat_emp_dept"
                else s
                for s in cert_w1.satellites
            ]
        }
    )
    assert any(
        d.rule_id == "DV-EVO-004" and d.entity_name == "esat_emp_dept"
        for d in verify_v5_evolution(ir_bad_dk, locks=locks_w1, prior_ir=None)
    )

    # 3. Bitemporal is_bitemporal & applied_dts_col mutations caught by DV-EVO-004 when prior_ir=None
    for bitemp_patch in (
        {"is_bitemporal": False},
        {"applied_dts_col": "effective_from"},
        {"applied_dts_col": None},
    ):
        ir_bad_bi = cert_w1.model_copy(
            update={
                "satellites": [
                    sats_by_name["sat_emp_comp_bitemp"].model_copy(update=bitemp_patch)
                    if s.sat_name == "sat_emp_comp_bitemp"
                    else s
                    for s in cert_w1.satellites
                ]
            }
        )
        assert any(
            d.rule_id == "DV-EVO-004" and d.entity_name == "sat_emp_comp_bitemp"
            for d in verify_v5_evolution(ir_bad_bi, locks=locks_w1, prior_ir=None)
        ), f"Bitemporal patch {bitemp_patch} not caught by DV-EVO-004"

    # 4. MAS child_dependent_keys reordering or drop caught by DV-EVO-004 when prior_ir=None
    for bad_cdks in (["sub_seq", "line_seq"], ["line_seq"]):
        ir_bad_mas = cert_w1.model_copy(
            update={
                "satellites": [
                    sats_by_name["mas_emp_phones"].model_copy(
                        update={"child_dependent_keys": bad_cdks}
                    )
                    if s.sat_name == "mas_emp_phones"
                    else s
                    for s in cert_w1.satellites
                ]
            }
        )
        assert any(
            d.rule_id == "DV-EVO-004" and d.entity_name == "mas_emp_phones"
            for d in verify_v5_evolution(ir_bad_mas, locks=locks_w1, prior_ir=None)
        )

    # 5. Re-parenting or sat_kind mutation caught by DV-EVO-004 when prior_ir=None
    ir_reparent = cert_w1.model_copy(
        update={
            "satellites": [
                sats_by_name["sat_emp_comp_bitemp"].model_copy(update={"parent_name": "hub_dept"})
                if s.sat_name == "sat_emp_comp_bitemp"
                else s
                for s in cert_w1.satellites
            ]
        }
    )
    assert any(
        d.rule_id == "DV-EVO-004" and d.entity_name == "sat_emp_comp_bitemp"
        for d in verify_v5_evolution(ir_reparent, locks=locks_w1, prior_ir=None)
    )


def test_e_dv_evo_007_type_narrowing_and_dv_evo_008_nullability_tightening_without_prior_ir() -> None:
    """(e) DV-EVO-007 & DV-EVO-008 fire when prior_ir=None; lossless widenings & null relaxation pass."""
    prof = _profile(
        "fin",
        [
            (
                "fin:positions",
                "positions",
                [
                    _col("pos_id", is_pk=True),
                    _col("notional_usd", "DECIMAL(18,4)", nullable=True, null_ratio=0.05),
                    _col("shares_i32", "INTEGER", nullable=False),
                    _col("trade_date", "DATE", nullable=True),
                ],
            )
        ],
    )
    draft_w1 = DraftVaultIR(
        project_id="type_null_locks",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_position",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="fin:positions",
                        col_name="pos_id",
                        source_id="fin",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="IBOR",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="fin", table_id="fin:positions", col_mappings={"pos_id": "pos_id"}
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_position_fin",
                sat_kind="STANDARD",
                parent_name="hub_position",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="fin",
                        table_id="fin:positions",
                        col_mappings={
                            "notional_usd": "notional_usd",
                            "shares_i32": "shares_i32",
                            "trade_date": "trade_date",
                        },
                    )
                ],
                attributes=[
                    DraftField(
                        name="notional_usd",
                        logical_type=DecimalType(precision=18, scale=4),
                        nullable=True,
                        is_pii=False,
                    ),
                    DraftField(
                        name="shares_i32",
                        logical_type="INT32",
                        nullable=False,
                        is_pii=False,
                    ),
                    DraftField(
                        name="trade_date",
                        logical_type="DATE32",
                        nullable=True,
                        is_pii=False,
                    ),
                ],
            )
        ],
        column_triage=_triage([prof]),
    )
    _, cert_w1, _ = run_l1_codemods(draft_w1, profiles=[prof])
    locks_w1 = build_evolution_lock_from_certified(cert_w1)
    sat = cert_w1.satellites[0]

    # 1. Narrow Decimal scale (18,4) -> (18,2) with prior_ir=None -> DV-EVO-007
    ir_narrow_dec = cert_w1.model_copy(
        update={
            "satellites": [
                sat.model_copy(
                    update={
                        "attributes": [
                            DraftField(
                                name="notional_usd",
                                logical_type=DecimalType(precision=18, scale=2),
                                nullable=True,
                                is_pii=False,
                            ),
                            sat.attributes[1],
                            sat.attributes[2],
                        ]
                    }
                )
            ]
        }
    )
    diags_007 = verify_v5_evolution(ir_narrow_dec, locks=locks_w1, prior_ir=None)
    assert any(
        d.rule_id == "DV-EVO-007" and d.severity == "BLOCKER" and d.entity_name == "sat_position_fin"
        for d in diags_007
    )

    # 2. Tighten nullable=True -> False on notional_usd with prior_ir=None -> DV-EVO-008
    ir_tighten_null = cert_w1.model_copy(
        update={
            "satellites": [
                sat.model_copy(
                    update={
                        "attributes": [
                            sat.attributes[0].model_copy(update={"nullable": False}),
                            sat.attributes[1],
                            sat.attributes[2],
                        ]
                    }
                )
            ]
        }
    )
    diags_008 = verify_v5_evolution(ir_tighten_null, locks=locks_w1, prior_ir=None)
    assert any(
        d.rule_id == "DV-EVO-008" and d.severity == "BLOCKER" and d.entity_name == "sat_position_fin"
        for d in diags_008
    )

    # 3. Lossless widenings (DECIMAL(18,4)->DECIMAL(24,6), INT32->INT64, DATE32->TIMESTAMP_UTC_US)
    #    and nullability relaxation (False -> True) pass with prior_ir=None
    ir_valid_widen = cert_w1.model_copy(
        update={
            "satellites": [
                sat.model_copy(
                    update={
                        "attributes": [
                            DraftField(
                                name="notional_usd",
                                logical_type=DecimalType(precision=24, scale=6),
                                nullable=True,
                                is_pii=False,
                            ),
                            DraftField(
                                name="shares_i32",
                                logical_type="INT64",
                                nullable=True,
                                is_pii=False,
                            ),
                            DraftField(
                                name="trade_date",
                                logical_type="TIMESTAMP_UTC_US",
                                nullable=True,
                                is_pii=False,
                            ),
                        ]
                    }
                )
            ]
        }
    )
    assert verify_v5_evolution(ir_valid_widen, locks=locks_w1, prior_ir=None) == []


@pytest.mark.parametrize("use_prior_ir", [True, False])
def test_f_alg_a9a_rejects_incompatible_type_rename_and_isolates_table_types(
    use_prior_ir: bool,
) -> None:
    """(f) Alg A.9a rejects sim >= 0.85 incompatible-type rename -> typed CAST(NULL) + EXT sat."""
    # Confirm similarity is strictly >= 0.85 (4 shared tokens / 4.5 avg = 0.8889)
    old_amt_col = "net_trade_amount_usd"
    new_note_col = "net_trade_amount_usd_note"
    assert column_name_similarity(old_amt_col, new_note_col) >= 0.85

    prof_w1 = _profile(
        "erp",
        [
            (
                "erp:settlements",
                "settlements",
                [
                    _col("settlement_id", is_pk=True),
                    _col(old_amt_col, "DECIMAL(18,2)", nullable=True),
                    _col("shared_metric", "DECIMAL(18,4)", nullable=True),
                ],
            ),
            (
                "erp:audit_logs",
                "audit_logs",
                [
                    _col("log_id", is_pk=True),
                    # Same column name on a different table with INT32 type!
                    _col("shared_metric", "INTEGER", nullable=True),
                ],
            ),
        ],
    )
    draft_w1 = DraftVaultIR(
        project_id="a9a_type_guard",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_settlement",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="erp:settlements",
                        col_name="settlement_id",
                        source_id="erp",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id="erp:settlements",
                        col_mappings={"settlement_id": "settlement_id"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_audit_log",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="erp:audit_logs",
                        col_name="log_id",
                        source_id="erp",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id="erp:audit_logs",
                        col_mappings={"log_id": "log_id"},
                    )
                ],
            ),
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_settlement_erp",
                sat_kind="STANDARD",
                parent_name="hub_settlement",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id="erp:settlements",
                        col_mappings={
                            old_amt_col: old_amt_col,
                            "shared_metric": "shared_metric",
                        },
                    )
                ],
                attributes=[
                    DraftField(
                        name=old_amt_col,
                        logical_type=DecimalType(precision=18, scale=2),
                        nullable=True,
                        is_pii=False,
                    ),
                    DraftField(
                        name="shared_metric",
                        logical_type=DecimalType(precision=18, scale=4),
                        nullable=True,
                        is_pii=False,
                    ),
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_audit_log_erp",
                sat_kind="STANDARD",
                parent_name="hub_audit_log",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id="erp:audit_logs",
                        col_mappings={"shared_metric": "shared_metric"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="shared_metric",
                        logical_type="INT32",
                        nullable=True,
                        is_pii=False,
                    )
                ],
            ),
        ],
        column_triage=_triage([prof_w1]),
    )
    _, cert_w1, _ = run_l1_codemods(draft_w1, profiles=[prof_w1])
    locks_w1 = build_evolution_lock_from_certified(cert_w1)

    # Wave 2: old_amt_col (DECIMAL(18,2)) dropped, new_note_col (VARCHAR, sim=0.8889) added;
    # shared_metric dropped on BOTH tables to verify table-scoped CAST(NULL AS ...) types!
    prof_w2 = _profile(
        "erp",
        [
            (
                "erp:settlements",
                "settlements",
                [
                    _col("settlement_id", is_pk=True),
                    _col(new_note_col, "VARCHAR", nullable=True),
                ],
            ),
            (
                "erp:audit_logs",
                "audit_logs",
                [
                    _col("log_id", is_pk=True),
                ],
            ),
        ],
    )
    draft_w2 = DraftVaultIR(
        project_id="a9a_type_guard",
        ontology_version="1.0.0",
        wave_number=2,
        hubs=draft_w1.hubs,
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_settlement_erp",
                sat_kind="STANDARD",
                parent_name="hub_settlement",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id="erp:settlements",
                        col_mappings={new_note_col: new_note_col},
                    )
                ],
                attributes=[
                    DraftField(
                        name=new_note_col,
                        logical_type="UTF8_STRING",
                        nullable=True,
                        is_pii=False,
                    )
                ],
            ),
            DraftSatelliteSpec(
                sat_name="sat_audit_log_erp",
                sat_kind="STANDARD",
                parent_name="hub_audit_log",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="erp",
                        table_id="erp:audit_logs",
                        col_mappings={},
                    )
                ],
                attributes=[],
            ),
        ],
        column_triage=_triage([prof_w2]),
    )

    prior_arg = cert_w1 if use_prior_ir else None
    _, cert_w2, _ = run_l1_codemods(
        draft_w2, profiles=[prof_w2], locks=locks_w1, prior_ir=prior_arg
    )

    stg_settle = next(s for s in cert_w2.staging_views if s.source_table_id == "erp:settlements")
    stg_logs = next(s for s in cert_w2.staging_views if s.source_table_id == "erp:audit_logs")

    # Incompatible VARCHAR column MUST NOT alias into DECIMAL(18,2) old_amt_col
    assert stg_settle.col_lineage_mappings[old_amt_col] == (
        f"CAST(NULL AS DECIMAL(18,2)) AS {old_amt_col}"
    )
    # Table-scoped types preserved without cross-table collision
    assert stg_settle.col_lineage_mappings["shared_metric"] == (
        "CAST(NULL AS DECIMAL(18,4)) AS shared_metric"
    )
    assert stg_logs.col_lineage_mappings["shared_metric"] == (
        "CAST(NULL AS INTEGER) AS shared_metric"
    )

    # Base satellite preserves locked DECIMAL attributes; new VARCHAR column routed to EXT v2
    base_sat = next(s for s in cert_w2.satellites if s.sat_name == "sat_settlement_erp")
    base_types = {a.name: a.logical_type for a in base_sat.attributes}
    assert base_types == {
        old_amt_col: DecimalType(precision=18, scale=2),
        "shared_metric": DecimalType(precision=18, scale=4),
    }

    ext_sat = next(s for s in cert_w2.satellites if s.sat_name == "sat_settlement_erp_ext_v2")
    assert ext_sat.sat_kind == "EXT"
    assert ext_sat.extends_sat_name == "sat_settlement_erp"
    assert ext_sat.companion_epoch == 2
    assert [(a.name, a.logical_type) for a in ext_sat.attributes] == [
        (new_note_col, "UTF8_STRING")
    ]
    assert verify_v5_evolution(cert_w2, locks=locks_w1, prior_ir=prior_arg) == []

    # Also verify zero cross-table leakage when table A lacks type info while table B has INT32
    sparse_lock = EvolutionLockSpec(
        wave_number=1,
        locked_source_columns={"erp:settlements": ["mystery_col"]},
        locked_source_column_types={"erp:audit_logs": {"mystery_col": "INT32"}},
    )
    _, sparse_ovr = apply_alg_a9a_schema_drift(
        draft_w2, sparse_lock, prior_ir=None, profiles=[prof_w2]
    )
    assert sparse_ovr["erp:settlements"]["mystery_col"] == "CAST(NULL AS VARCHAR) AS mystery_col"


def test_g_legacy_v2_evolution_lock_json_and_golden_bundle_jcs_hydration_parity() -> None:
    """(g) Legacy 8-field EvolutionLockSpec JSON & golden am_core_bundle.core.opendv.zip hydrate cleanly."""
    from tests.helpers.archive_builder import hydrate_bundle_artifact_payloads

    assert GOLDEN_AM_BUNDLE.is_file(), f"Missing golden v2 bundle: {GOLDEN_AM_BUNDLE}"
    with zipfile.ZipFile(GOLDEN_AM_BUNDLE, "r") as zf:
        lock_envelopes = hydrate_bundle_artifact_payloads(zf, "artifacts/evolution_locks.json")
        ir_envelopes = hydrate_bundle_artifact_payloads(zf, "artifacts/vault_ir.json")

    assert len(lock_envelopes) >= 1
    lock_env = lock_envelopes[0]
    raw_lock_payload = lock_env["payload"]
    # JCS digest of the legacy 8-key payload matches the signed envelope sha256
    assert sha256_jcs(raw_lock_payload) == lock_env["content_sha256"]

    # Hydrating the full golden lock AND a stripped legacy 8-field JSON payload both succeed
    golden_lock = EvolutionLockSpec.model_validate(raw_lock_payload)
    legacy_payload = {
        k: v
        for k, v in raw_lock_payload.items()
        if k
        not in {
            "locked_hub_specs",
            "locked_link_specs",
            "locked_sat_specs",
            "locked_source_column_types",
        }
    }
    legacy_lock = EvolutionLockSpec.model_validate(legacy_payload)
    assert legacy_lock.wave_number == 1
    assert legacy_lock.locked_hub_bks["hub_issuer"] == ["cik"]
    assert legacy_lock.locked_links["lnk_holding_filer"] == ["hub_filer", "hub_holding"]
    assert legacy_lock.locked_hub_specs == {}
    assert legacy_lock.locked_link_specs == {}
    assert legacy_lock.locked_sat_specs == {}
    assert legacy_lock.locked_source_column_types == {}

    golden_ir = CertifiedVaultIR.model_validate(ir_envelopes[0]["payload"])
    assert verify_v5_evolution(golden_ir, locks=golden_lock, prior_ir=None) == []
    assert verify_v5_evolution(golden_ir, locks=legacy_lock, prior_ir=None) == []

    # Legacy fallback still enforces DV-EVO-002, DV-EVO-003, and DV-EVO-004 when locked_*_specs == {}
    del_hub_ir = golden_ir.model_copy(
        update={"hubs": [h for h in golden_ir.hubs if h.hub_name != "hub_issuer"]}
    )
    assert any(
        d.rule_id == "DV-EVO-002" and d.entity_name == "hub_issuer"
        for d in verify_v5_evolution(del_hub_ir, locks=legacy_lock, prior_ir=None)
    )

    mut_hub_ir = golden_ir.model_copy(
        update={
            "hubs": [
                (
                    h.model_copy(
                        update={
                            "business_keys": [
                                h.business_keys[0].model_copy(update={"col_name": "mutated_cik"})
                            ]
                        }
                    )
                    if h.hub_name == "hub_issuer"
                    else h
                )
                for h in golden_ir.hubs
            ]
        }
    )
    assert any(
        d.rule_id == "DV-EVO-003" and d.entity_name == "hub_issuer"
        for d in verify_v5_evolution(mut_hub_ir, locks=legacy_lock, prior_ir=None)
    )

    lnk0 = next(lk for lk in golden_ir.links if lk.link_name == "lnk_holding_filer")
    mut_lnk_ir = golden_ir.model_copy(
        update={
            "links": [
                (
                    lnk0.model_copy(
                        update={
                            "participants": [
                                lnk0.participants[0].model_copy(update={"hub_name": "hub_issuer"}),
                                lnk0.participants[1],
                            ]
                        }
                    )
                    if lk.link_name == "lnk_holding_filer"
                    else lk
                )
                for lk in golden_ir.links
            ]
        }
    )
    assert any(
        d.rule_id == "DV-EVO-004" and d.entity_name == "lnk_holding_filer"
        for d in verify_v5_evolution(mut_lnk_ir, locks=legacy_lock, prior_ir=None)
    )
