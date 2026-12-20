"""Architecture parity tests for DraftShardIR, CertifiedVaultIR, and scaling contracts.

Enforces AST, Pydantic `model_fields`, OpenAPI schema, and runtime IR parity across
shard merging, post-merge Zone-3 retention, delta overlay, critic partitioning,
decision scope mapping, and scaling telemetry/diagnostic contracts.
"""

from __future__ import annotations

import ast
import json
from typing import Any, get_args, get_origin

import pytest

from opendv.modeling._critic_partitioner import partition_vault_for_critic
from opendv.modeling._interrupt_policy import _build_ir_scope_maps
from opendv.modeling._sharding_exec import preserve_post_merge_draft
from opendv.models import PartitioningDiagnostics as TopLevelPartitioningDiagnostics
from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
    DraftBusinessRuleSatSpec,
)
from opendv.models.conformance import (
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.diagnostics import (
    AntiPatternJustification,
    ClarificationQuestion,
    CqProofStatus,
    HorizonCriticVerdict,
    IRProverReport,
)
from opendv.models.events import ModelingProgressPayload
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.merkle import DeltaSynthesisPlan
from opendv.models.modeling_preferences import PartitioningDiagnostics
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    GraphAOntology,
    OntologyEnumeration,
)
from opendv.models.vault_ir import (
    BridgeHopSpec,
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftBridgeSpec,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftPitSpec,
    DraftSatelliteSpec,
    DraftShardIR,
    DraftSourceBinding,
    DraftStagingSpec,
    DraftVaultIR,
    LateralUnnestSpec,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    MartViewSpec,
    PhysicalLayoutHints,
    PitBridgeSpec,
    RefTableSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.models.wire_dtos_vault import (
    DeltaSynthesisPlan as WireDeltaSynthesisPlan,
    HorizonCriticVerdict as WireHorizonCriticVerdict,
    ModelingProgressPayload as WireModelingProgressPayload,
)
from opendv.models.wire_dtos_visibility import VaultScorecardResp
from opendv.verifier._l1_delta_overlay import overlay_delta_onto_prior_ir
from opendv.verifier._l1_shard_triage import merge_draft_shards
from tests.architecture.conftest import REPO_ROOT

SRC_OPENDV = REPO_ROOT / "src" / "opendv"
OPENAPI_SPEC_PATH = REPO_ROOT / "schemas" / "v2" / "openapi.json"

CERTIFIED_ENTITY_COLLECTIONS: tuple[str, ...] = (
    "hubs",
    "links",
    "satellites",
    "reference_tables",
    "pit_bridges",
    "business_rule_sats",
    "information_marts",
    "staging_views",
    "bronze_tables",
    "logical_ports",
    "mounted_contracts",
)

CERTIFIED_ALL_LIST_COLLECTIONS: tuple[str, ...] = (
    *CERTIFIED_ENTITY_COLLECTIONS,
    "column_triage",
    "justifications",
)


def _parse_module(rel_path: str) -> ast.Module:
    path = SRC_OPENDV / rel_path
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _find_function_def(tree: ast.Module, func_name: str) -> ast.FunctionDef:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return node
    raise AssertionError(f"Function '{func_name}' not found in module AST")


def _attr_accesses_on(node: ast.AST, obj_names: set[str]) -> set[str]:
    attrs: set[str] = set()
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Attribute)
            and isinstance(sub.value, ast.Name)
            and sub.value.id in obj_names
        ):
            attrs.add(sub.attr)
    return attrs


def _call_keyword_names(node: ast.AST, func_names: set[str]) -> set[str]:
    kw_names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            target: str | None = None
            if isinstance(sub.func, ast.Name):
                target = sub.func.id
            elif isinstance(sub.func, ast.Attribute):
                target = sub.func.attr
            if target in func_names:
                kw_names.update(kw.arg for kw in sub.keywords if kw.arg is not None)
    return kw_names


def _model_copy_update_keys(node: ast.AST) -> set[str]:
    keys: set[str] = set()
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr == "model_copy"
        ):
            for kw in sub.keywords:
                if kw.arg == "update" and isinstance(kw.value, ast.Dict):
                    for k in kw.value.keys:
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            keys.add(k.value)
    return keys


def _mk_mount(entity_name: str = "hub_e000", port_name: str = "vw_port_party_core") -> MountedEntityContractSpec:
    port = LogicalPortContractSpec(
        port_view_name=port_name,
        upstream_project_id="upstream-mdm",
        upstream_wave_number=1,
        entity_name=entity_name,
        parent_hk_col="hk_party",
        exposed_fields=[
            IRField(field_id=1, name="party_code", logical_type="UTF8_STRING", nullable=True, is_pii=False)
        ],
        contract_sha256="a" * 64,
    )
    hub_contract = EnterpriseHubContractSpec(
        hub_name=entity_name,
        concept_uri="urn:c:000",
        glossary_term=GlossaryTermSpec(
            label="Party",
            definition="Enterprise counterparty.",
            kind="entity",
        ),
        contract_epoch=2,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=("pk_id",),
            key_tier="TIER_1_GLOBAL_STANDARD",
        ),
        hash_recipe=HashRecipeSpec(
            target_col="hk_party",
            recipe_kind="HUB_HK",
            source_columns=["pk_id"],
            sort_alphabetically=False,
        ),
        exported_ports=[port],
        owner_project_id="upstream-mdm",
        target_schema_hint="ent_mdm",
    )
    return MountedEntityContractSpec(
        upstream_project_id="upstream-mdm",
        upstream_wave_number=1,
        entity_name=entity_name,
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=2,
        contract_sha256="b" * 64,
        hub_contract=hub_contract,
        logical_ports=[port],
    )


def _mk_populated_certified_ir(num_stars: int = 30) -> tuple[CertifiedVaultIR, GraphAOntology]:
    """Build >80-entity CertifiedVaultIR populating all 11 CertifiedVaultIR collections."""
    hubs: list[CertifiedHubSpec] = []
    links: list[CertifiedLinkSpec] = []
    sats: list[CertifiedSatelliteSpec] = []
    bronzes: list[BronzeTableSpec] = []
    stagings: list[StagingViewSpec] = []
    concepts: list[CanonicalBusinessConcept] = []
    triage: list[ColumnTriageEntry] = []

    for i in range(num_stars):
        tid = f"src:t_{i:03d}"
        hname = f"hub_e{i:03d}"
        sname = f"sat_e{i:03d}"
        bronzes.append(
            BronzeTableSpec(
                table_name=f"bronze_t_{i:03d}",
                source_id="src",
                source_table_id=tid,
                columns=[IRField(field_id=1, name="pk_id", logical_type="UTF8_STRING", nullable=False, is_pii=False)],
            )
        )
        stagings.append(
            StagingViewSpec(
                view_name=f"stg_t_{i:03d}",
                source_id="src",
                source_table_id=tid,
                col_lineage_mappings={"pk_id": "pk_id", "amt": "amt"},
                projected_fields=[IRField(field_id=1, name="pk_id", logical_type="UTF8_STRING", nullable=False, is_pii=False)],
            )
        )
        hubs.append(
            CertifiedHubSpec(
                hub_name=hname,
                concept_uri=f"urn:c:{i:03d}",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tid,
                        col_name="pk_id",
                        source_id="src",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP",
                    )
                ],
                source_bindings=[SourceBindingSpec(source_id="src", table_id=tid, col_mappings={"pk_id": "pk_id"})],
                physical_hints=PhysicalLayoutHints(),
            )
        )
        sats.append(
            CertifiedSatelliteSpec(
                sat_name=sname,
                sat_kind="STANDARD",
                parent_name=hname,
                source_id="src",
                source_table_id=tid,
                source_bindings=[SourceBindingSpec(source_id="src", table_id=tid, col_mappings={"amt": "amt"})],
                physical_hints=PhysicalLayoutHints(),
            )
        )
        if i > 0:
            links.append(
                CertifiedLinkSpec(
                    link_name=f"lnk_e{i - 1:03d}_e{i:03d}",
                    link_kind="STANDARD",
                    participants=[
                        LinkParticipantSpec(
                            hub_name=f"hub_e{i - 1:03d}",
                            role_name="left",
                            fk_col_name="hk_left",
                            source_col_names=["pk_id"],
                        ),
                        LinkParticipantSpec(
                            hub_name=hname,
                            role_name="right",
                            fk_col_name="hk_right",
                            source_col_names=["pk_id"],
                        ),
                    ],
                    source_bindings=[SourceBindingSpec(source_id="src", table_id=tid, col_mappings={"pk_id": "pk_id"})],
                    physical_hints=PhysicalLayoutHints(),
                )
            )
        triage.append(ColumnTriageEntry(table_id=tid, col_name="pk_id", disposition="MODELED", target_ref=hname))
        concepts.append(
            CanonicalBusinessConcept(
                concept_uri=f"urn:c:{i:03d}",
                concept_name=f"Entity{i:03d}",
                description=f"Concept {i:03d}",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[ConceptTableBinding(source_id="src", table_id=tid, col_name="pk_id")],
            )
        )

    bv = BusinessRuleSatSpec(
        sat_name="bv_sat_e000_net",
        parent_name="hub_e000",
        parent_hk_col="hk_e000",
        rule_id="BR-01",
        inputs=[
            BusinessSatInputSpec(alias="h", entity_name="hub_e000", join_kind="ANCHOR"),
            BusinessSatInputSpec(alias="s", entity_name="sat_e000", join_kind="LEFT"),
            BusinessSatInputSpec(alias="p", entity_name="vw_port_party_core", join_kind="LEFT"),
        ],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="net_flag",
                logical_type="UTF8_STRING",
                expr=ColRefExpr(source_alias="s", column_name="amt"),
            )
        ],
    )
    pit = PitBridgeSpec(
        object_name="pit_e000",
        object_kind="PIT",
        root_hub="hub_e000",
        target_satellites_or_links=["sat_e000"],
        grain_cols=["hk_e000", "snap_dts"],
    )
    mart = MartViewSpec(
        view_name="mart_e000_summary",
        root_entity="hub_e000",
        joined_entities=["bv_sat_e000_net", "ref_status"],
        select_exprs={"net_flag": "bv_sat_e000_net.net_flag"},
    )
    ref = RefTableSpec(
        ref_name="ref_status",
        enum_uri="urn:enum:status",
        code_col="code",
        label_col="label",
        codes={"A": "Active"},
    )
    mount = _mk_mount("hub_e000", "vw_port_party_core")
    ir = CertifiedVaultIR(
        project_id="proj-parity",
        ontology_version="1.0",
        wave_number=1,
        bronze_tables=bronzes,
        staging_views=stagings,
        hubs=hubs,
        links=links,
        satellites=sats,
        reference_tables=[ref],
        pit_bridges=[pit],
        business_rule_sats=[bv],
        information_marts=[mart],
        column_triage=triage,
        justifications=[
            AntiPatternJustification(
                waiver_id="W-1",
                rule_id="DV-AP-005",
                entity_name="sat_e000",
                rationale="Approved wide satellite exception for parity test.",
                actor="human",
                reviewed_by_v7=True,
            )
        ],
        mounted_contracts=[mount],
        logical_ports=list(mount.logical_ports),
    )
    ont = GraphAOntology(
        ontology_version="1.0",
        domain_namespace="erp",
        concepts=concepts,
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:enum:status",
                enumeration_name="StatusEnum",
                codes={"A": "Active"},
                description="Status codes.",
                target_reference_table="ref_status",
                source_table_bindings=[ConceptTableBinding(source_id="src", table_id="src:t_000", col_name="pk_id")],
            )
        ],
    )
    return ir, ont


@pytest.mark.architecture
def test_draft_shard_ir_merge_and_post_merge_parity() -> None:
    """DraftShardIR payload fields match DraftVaultIR, merge_draft_shards, overlay helpers & Zone-3 retention."""
    shard_payload_fields = set(DraftShardIR.model_fields) - {"cluster_id"}
    assert shard_payload_fields <= set(DraftVaultIR.model_fields), (
        f"DraftShardIR fields missing from DraftVaultIR: {shard_payload_fields - set(DraftVaultIR.model_fields)}"
    )

    triage_ast = _parse_module("verifier/_l1_shard_triage.py")
    merge_fn = _find_function_def(triage_ast, "merge_draft_shards")
    read_on_shard = _attr_accesses_on(merge_fn, {"shard"})
    passed_to_draft = _call_keyword_names(merge_fn, {"DraftVaultIR"})
    assert shard_payload_fields <= read_on_shard, (
        f"merge_draft_shards does not read DraftShardIR fields: {shard_payload_fields - read_on_shard}"
    )
    assert shard_payload_fields <= passed_to_draft, (
        f"merge_draft_shards does not pass fields to DraftVaultIR: {shard_payload_fields - passed_to_draft}"
    )

    overlay_helpers_ast = _parse_module("verifier/_l1_overlay_helpers.py")
    helper_defs = {
        n.name for n in overlay_helpers_ast.body if isinstance(n, ast.FunctionDef)
    }
    assert {"merge_staging_specs", "merge_mounted_contracts", "collect_mounted_and_ports"} <= helper_defs

    sharding_exec_ast = _parse_module("modeling/_sharding_exec.py")
    preserve_fn = _find_function_def(sharding_exec_ast, "preserve_post_merge_draft")
    read_on_prior = _attr_accesses_on(preserve_fn, {"prior_draft_ir"})
    updated_keys = _model_copy_update_keys(preserve_fn)
    expected_post_merge = {"hubs", "pits", "bridges", "business_rule_sats", "mounted_contracts"}
    assert expected_post_merge <= read_on_prior
    assert expected_post_merge <= updated_keys

    # Runtime check: populate EVERY DraftShardIR payload field and verify non-empty merge + Zone-3 retention.
    mount = _mk_mount("hub_a", "vw_port_a")
    shard = DraftShardIR(
        cluster_id="cluster_001",
        staging_specs=[
            DraftStagingSpec(
                source_id="src",
                table_id="src:t1",
                lateral_unnests=[LateralUnnestSpec(source_col="items", unnest_alias="item")],
            )
        ],
        hubs=[
            DraftHubSpec(
                hub_name="hub_a",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="src:t1",
                        col_name="id",
                        source_id="src",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="ERP",
                    )
                ],
                source_bindings=[DraftSourceBinding(source_id="src", table_id="src:t1", col_mappings={"id": "id"})],
            )
        ],
        links=[
            DraftLinkSpec(
                link_name="lnk_a_a",
                link_kind="HIERARCHICAL",
                participants=[
                    LinkParticipantSpec(hub_name="hub_a", role_name="p", fk_col_name="hk_p", source_col_names=["id"]),
                    LinkParticipantSpec(hub_name="hub_a", role_name="c", fk_col_name="hk_c", source_col_names=["parent_id"]),
                ],
                source_bindings=[DraftSourceBinding(source_id="src", table_id="src:t1", col_mappings={"id": "id"})],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_a",
                sat_kind="STANDARD",
                parent_name="hub_a",
                source_bindings=[DraftSourceBinding(source_id="src", table_id="src:t1", col_mappings={"val": "val"})],
                attributes=[DraftField(name="val", logical_type="UTF8_STRING", nullable=True, is_pii=False)],
            )
        ],
        mounted_contracts=[mount],
        column_triage=[ColumnTriageEntry(table_id="src:t1", col_name="id", disposition="MODELED", target_ref="hub_a")],
        justifications=[
            AntiPatternJustification(
                waiver_id="W-1",
                rule_id="DV-AP-005",
                entity_name="sat_a",
                rationale="Approved test waiver rationale exceeding min length.",
                actor="human",
            )
        ],
        pending_clarifications=[
            ClarificationQuestion(
                question_id="Q-1",
                concept_name="EntityA",
                title="Clarify natural key",
                prompt="Confirm natural key column.",
                sample_rows=["id=1"],
                impact_if_locked="Locks natural key.",
            )
        ],
    )
    merged = merge_draft_shards([shard], project_id="p1", ontology_version="1.0", wave_number=1)
    for field in shard_payload_fields:
        assert getattr(merged, field), f"merge_draft_shards dropped DraftShardIR.{field}"

    prior_draft = merged.model_copy(
        update={
            "pits": [DraftPitSpec(pit_name="pit_a", root_entity="hub_a", target_satellites=["sat_a"])],
            "bridges": [
                DraftBridgeSpec(
                    bridge_name="brg_a",
                    root_hub="hub_a",
                    hops=[BridgeHopSpec(link_name="lnk_a_a")],
                    recursive_hal_link="lnk_a_a",
                    max_recursion_depth=4,
                )
            ],
            "business_rule_sats": [
                DraftBusinessRuleSatSpec(
                    sat_name="bv_sat_a",
                    parent_name="hub_a",
                    rule_id="BR-1",
                    inputs=[BusinessSatInputSpec(alias="h", entity_name="hub_a", join_kind="ANCHOR")],
                    computed_fields=[
                        BusinessComputedFieldSpec(
                            name="c",
                            logical_type="UTF8_STRING",
                            expr=ColRefExpr(source_alias="h", column_name="id"),
                        )
                    ],
                )
            ],
        }
    )
    retained = preserve_post_merge_draft(merged, prior_draft_ir=prior_draft)
    assert [p.pit_name for p in retained.pits] == ["pit_a"]
    assert [b.bridge_name for b in retained.bridges] == ["brg_a"]
    assert [bv.sat_name for bv in retained.business_rule_sats] == ["bv_sat_a"]
    assert [mc.entity_name for mc in retained.mounted_contracts] == ["hub_a"]


@pytest.mark.architecture
def test_certified_vault_ir_collections_overlay_partition_and_scope_parity() -> None:
    """All CertifiedVaultIR collections reflect across delta overlay, critic partitioning, and scope maps."""
    expected_collections = set(CERTIFIED_ALL_LIST_COLLECTIONS)
    assert set(CERTIFIED_ENTITY_COLLECTIONS) <= set(CertifiedVaultIR.model_fields)
    # Catch any newly added list[...] collection on CertifiedVaultIR that is not covered here.
    actual_list_fields = {
        name
        for name, f in CertifiedVaultIR.model_fields.items()
        if get_origin(f.annotation) is list
    }
    assert actual_list_fields == expected_collections, (
        f"CertifiedVaultIR list collections drifted: {actual_list_fields ^ expected_collections}"
    )

    # 1. _l1_delta_overlay.overlay_delta_onto_prior_ir (+ collect_mounted_and_ports) AST parity
    overlay_ast = _parse_module("verifier/_l1_delta_overlay.py")
    overlay_fn = _find_function_def(overlay_ast, "overlay_delta_onto_prior_ir")
    overlay_helpers_ast = _parse_module("verifier/_l1_overlay_helpers.py")
    collect_fn = _find_function_def(overlay_helpers_ast, "collect_mounted_and_ports")
    overlay_reads = _attr_accesses_on(overlay_fn, {"prior_ir", "cert_delta"}) | _attr_accesses_on(
        collect_fn, {"prior_ir"}
    )
    overlay_passed = _call_keyword_names(overlay_fn, {"CertifiedVaultIR"})
    assert expected_collections <= overlay_reads, (
        f"overlay_delta_onto_prior_ir missing reads: {expected_collections - overlay_reads}"
    )
    assert expected_collections <= overlay_passed, (
        f"overlay_delta_onto_prior_ir missing CertifiedVaultIR kwargs: {expected_collections - overlay_passed}"
    )

    # 2. _critic_partitioner.partition_vault_for_critic -> _v8_partitioner.build_scoped_partition_ir AST parity
    cp_ast = _parse_module("modeling/_critic_partitioner.py")
    cp_fn = _find_function_def(cp_ast, "partition_vault_for_critic")
    assert any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "build_scoped_partition_ir"
        for n in ast.walk(cp_fn)
    )
    v8p_ast = _parse_module("modeling/_v8_partitioner.py")
    scoped_fn = _find_function_def(v8p_ast, "build_scoped_partition_ir")
    scoped_reads = _attr_accesses_on(scoped_fn, {"ir"}) | _attr_accesses_on(cp_fn, {"ir"})
    scoped_updates = _model_copy_update_keys(scoped_fn)
    assert expected_collections <= scoped_reads, (
        f"build_scoped_partition_ir missing reads on ir: {expected_collections - scoped_reads}"
    )
    assert expected_collections <= scoped_updates, (
        f"build_scoped_partition_ir missing model_copy keys: {expected_collections - scoped_updates}"
    )

    # 3. _interrupt_policy._build_ir_scope_maps AST parity across all 11 entity collections
    ip_ast = _parse_module("modeling/_interrupt_policy.py")
    scope_fn = _find_function_def(ip_ast, "_build_ir_scope_maps")
    scope_reads = _attr_accesses_on(scope_fn, {"ir"})
    missing_scope = set(CERTIFIED_ENTITY_COLLECTIONS) - scope_reads
    assert not missing_scope, f"_build_ir_scope_maps misses CertifiedVaultIR collections: {missing_scope}"

    # 4. Runtime verification across overlay, critic partitioning (>80 entities), and scope maps.
    prior_ir, ont = _mk_populated_certified_ir(30)
    delta_ir = CertifiedVaultIR(
        project_id=prior_ir.project_id,
        ontology_version=prior_ir.ontology_version,
        wave_number=2,
        bronze_tables=[prior_ir.bronze_tables[1]],
        staging_views=[prior_ir.staging_views[1]],
        hubs=[prior_ir.hubs[1]],
        links=[prior_ir.links[0]],
        satellites=[prior_ir.satellites[1]],
        column_triage=[prior_ir.column_triage[1]],
    )
    overlaid, plan = overlay_delta_onto_prior_ir(
        delta_ir, prior_ir, dirty_table_ids=["src:t_001"]
    )
    assert len(overlaid.hubs) == 30
    assert len(overlaid.links) == 29
    assert len(overlaid.satellites) == 30
    assert len(overlaid.bronze_tables) == 30
    assert len(overlaid.staging_views) == 30
    assert [r.ref_name for r in overlaid.reference_tables] == ["ref_status"]
    assert [p.object_name for p in overlaid.pit_bridges] == ["pit_e000"]
    assert [b.sat_name for b in overlaid.business_rule_sats] == ["bv_sat_e000_net"]
    assert [m.view_name for m in overlaid.information_marts] == ["mart_e000_summary"]
    assert [lp.port_view_name for lp in overlaid.logical_ports] == ["vw_port_party_core"]
    assert [mc.entity_name for mc in overlaid.mounted_contracts] == ["hub_e000"]
    assert [t.col_name for t in overlaid.column_triage]
    assert [j.entity_name for j in overlaid.justifications]
    assert "hub_e000" in plan.carried_forward_entity_names

    parts = partition_vault_for_critic(prior_ir)
    assert len(parts) >= 2
    p0 = next(p for p in parts if "hub_e000" in p.owned_entity_names)
    for col_name in CERTIFIED_ENTITY_COLLECTIONS:
        assert getattr(p0.scoped_ir, col_name), f"partition_vault_for_critic dropped {col_name}"

    ent_tables, ent_concepts, _ = _build_ir_scope_maps(prior_ir, ont)
    for expected_ent in (
        "hub_e000",
        "lnk_e000_e001",
        "sat_e000",
        "bronze_t_000",
        "stg_t_000",
        "ref_status",
        "pit_e000",
        "bv_sat_e000_net",
        "mart_e000_summary",
        "vw_port_party_core",
    ):
        assert ent_tables.get(expected_ent), f"_build_ir_scope_maps missing tables for {expected_ent}"
        assert ent_concepts.get(expected_ent), f"_build_ir_scope_maps missing concepts for {expected_ent}"

    # External-only mounted Hub (no local Hub) propagates concepts through vw_port_* to bv_sat_* and mart_*.
    ext_mount = _mk_mount("hub_ext_party", "vw_port_ext_party")
    ext_port = ext_mount.logical_ports[0]
    ext_bv = BusinessRuleSatSpec(
        sat_name="bv_sat_ext_risk",
        zone_id="Z3",
        parent_name="hub_unmapped",
        parent_hk_col="hk_unmapped",
        rule_id="RULE-EXT",
        inputs=[
            BusinessSatInputSpec(entity_name="hub_unmapped", alias="h", join_kind="ANCHOR"),
            BusinessSatInputSpec(entity_name="vw_port_ext_party", alias="p", join_kind="LEFT"),
        ],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="ext_score",
                logical_type="INT64",
                expr=ColRefExpr(source_alias="p", column_name="party_code"),
            )
        ],
    )
    ext_mart = MartViewSpec(
        view_name="mart_ext_summary",
        zone_id="Z4",
        view_kind="CURRENT",
        root_entity="hub_unmapped",
        joined_entities=["vw_port_ext_party"],
        select_exprs={"party_code": "vw_port_ext_party.party_code"},
    )
    ext_cert = CertifiedVaultIR(
        project_id="p-ext",
        ontology_version="1.0",
        wave_number=1,
        business_rule_sats=[ext_bv],
        information_marts=[ext_mart],
        mounted_contracts=[ext_mount],
        logical_ports=[ext_port],
    )
    _, ext_concepts, _ = _build_ir_scope_maps(ext_cert, ont)
    assert "entity000" in ext_concepts.get("bv_sat_ext_risk", set())
    assert "entity000" in ext_concepts.get("mart_ext_summary", set())

    from opendv.modeling._decision_selection import select_decisions_for_shard_with_dropped
    from opendv.models.modeling_decisions import ProjectModelingDecision
    from opendv.models.sources import TableProfile

    ext_draft = DraftVaultIR(
        project_id="p-ext",
        ontology_version="1.0",
        wave_number=1,
        mounted_contracts=[ext_mount],
    )
    _, ext_draft_concepts, _ = _build_ir_scope_maps(ext_draft, ont)
    assert "entity000" in ext_draft_concepts.get("hub_ext_party", set())
    assert "entity000" in ext_draft_concepts.get("vw_port_ext_party", set())

    port_dec = ProjectModelingDecision(
        decision_id="dec-ext-port",
        status="ACTIVE",
        origin="manual_steward",
        dedup_key="mount:vw_port_ext_party:keep",
        title="Retain mounted port attribute",
        custom_direction="Always project ext_code through vw_port_ext_party.",
        scope_entities=["vw_port_ext_party"],
        created_at="2026-12-18T00:00:00Z",
        updated_at="2026-12-18T00:00:00Z",
    )
    unrelated_dec = ProjectModelingDecision(
        decision_id="dec-unrelated",
        status="ACTIVE",
        origin="manual_steward",
        dedup_key="mount:other_entity:keep",
        title="Unrelated entity rule",
        custom_direction="Ignore.",
        scope_entities=["hub_unrelated"],
        created_at="2026-12-18T00:00:00Z",
        updated_at="2026-12-18T00:00:00Z",
    )
    selected, _, _, dropped = select_decisions_for_shard_with_dropped(
        [port_dec, unrelated_dec],
        profiles=[],
        ontology=ont,
        cluster_tables=[TableProfile(table_id="src:t_000", table_name="t_000", row_count_est=1, columns=[])],
        prior_draft_ir=ext_draft,
    )
    assert [d.decision_id for d in selected] == ["dec-ext-port"]
    assert dropped == []


@pytest.mark.architecture
def test_scaling_contract_dtos_and_cq_proof_statuses_parity() -> None:
    """Contract DTO identity, OpenAPI schema fields, producers, and CqProofStatus stay in lockstep."""
    assert WireHorizonCriticVerdict is HorizonCriticVerdict
    assert WireModelingProgressPayload is ModelingProgressPayload
    assert WireDeltaSynthesisPlan is DeltaSynthesisPlan
    assert TopLevelPartitioningDiagnostics is PartitioningDiagnostics

    openapi = json.loads(OPENAPI_SPEC_PATH.read_text(encoding="utf-8"))
    schemas: dict[str, Any] = openapi["components"]["schemas"]
    for model_cls in (
        HorizonCriticVerdict,
        ModelingProgressPayload,
        DeltaSynthesisPlan,
        VaultScorecardResp,
    ):
        schema_props = set(schemas[model_cls.__name__]["properties"].keys())
        model_props = set(model_cls.model_fields.keys())
        assert schema_props == model_props, (
            f"OpenAPI schema drift for {model_cls.__name__}: {schema_props ^ model_props}"
        )

    # Producer AST parity for HorizonCriticVerdict, ModelingProgressPayload, PartitioningDiagnostics
    v8p_ast = _parse_module("modeling/_v8_partitioner.py")
    reduce_fn = _find_function_def(v8p_ast, "reduce_v8_verdicts")
    assert set(HorizonCriticVerdict.model_fields) <= _call_keyword_names(
        reduce_fn, {"HorizonCriticVerdict"}
    )

    prog_ast = _parse_module("modeling/_modeling_progress.py")
    emit_fn = _find_function_def(prog_ast, "emit_modeling_progress")
    assert set(ModelingProgressPayload.model_fields) <= _call_keyword_names(
        emit_fn, {"ModelingProgressPayload"}
    )

    clust_ast = _parse_module("sources/clustering.py")
    clust_fn = _find_function_def(clust_ast, "cluster_tables")
    assert set(PartitioningDiagnostics.model_fields) <= _call_keyword_names(
        clust_fn, {"PartitioningDiagnostics"}
    )

    # IRProverReport.cq_proof_statuses & CqProofStatus parity with scorecard projection
    assert "cq_proof_statuses" in IRProverReport.model_fields
    cq_statuses = set(get_args(CqProofStatus))
    assert cq_statuses == {
        "PASSED",
        "FAILED",
        "CARRIED_FORWARD_CLEAN",
        "DEFERRED_TO_ESTATE_SQL_PACK",
    }
    sc_ast = _parse_module("service/workflows/_visibility_scorecard.py")
    sc_fn = _find_function_def(sc_ast, "_compute_proof_scope_summary")
    assert "cq_proof_statuses" in _attr_accesses_on(sc_fn, {"prover_rep"})
    lit_strings = {
        n.value for n in ast.walk(sc_fn) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }
    assert {"PASSED", "CARRIED_FORWARD_CLEAN", "DEFERRED_TO_ESTATE_SQL_PACK"} <= lit_strings
    assert {
        "proof_scope",
        "proved_cq_count",
        "carried_forward_cq_count",
        "deferred_estate_cq_count",
        "cq_coverage_counts",
    } <= set(VaultScorecardResp.model_fields)
