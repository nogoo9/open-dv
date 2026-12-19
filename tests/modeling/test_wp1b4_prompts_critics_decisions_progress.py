"""Behavioral tests for WP-1B.4 (Items 26, 27, 28, 29): prefix prompts, parallel V7/V8, decisions, progress."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from opendv.modeling._critic_partitioner import (
    execute_v7_critic,
    partition_vault_for_critic,
    V7ExecSpec,
)
from opendv.modeling._interrupt_policy import (
    _build_ir_scope_maps,
    attach_conflicting_decision_ids,
    select_decisions_for_ir,
    select_decisions_for_ir_with_dropped,
    select_decisions_for_prompt,
    select_decisions_for_prompt_with_dropped,
    select_decisions_for_shard,
    select_decisions_for_shard_with_dropped,
    select_decisions_for_synthesis,
    select_decisions_for_synthesis_with_dropped,
)
from opendv.modeling._modeling_progress import emit_modeling_progress
from opendv.modeling._prompt_helpers import _compact_ir
from opendv.modeling._sharding import run_ship_vault_synthesis
from opendv.modeling._stage3b_z3 import Stage3BDraftPatch
from opendv.modeling._v8_partitioner import reduce_v8_verdicts
from opendv.modeling.critics import run_v8_horizon_critic
from opendv.modeling.engine import model_vault
from opendv.modeling.models import DVModelingRequest, WaveEvolutionInput
from opendv.modeling.prompts import build_ship_vault_prompt
from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
)
from opendv.models.conformance import (
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.diagnostics import (
    HorizonCriticVerdict,
    HorizonOptionSpec,
    HorizonQuestion,
    PromotedConstraintFinding,
    VerifierDiagnostic,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import ModelingProgressPayload, RunStreamEvent
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.merkle import DeltaSynthesisPlan
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences, PkContainmentOverlap
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.policy import HarnessBudget
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftShardIR,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import (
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
)
from opendv.models.wire_dtos_vault import (
    DeltaSynthesisPlan as WireDeltaPlan,
    HorizonCriticVerdict as WireHorizonVerdict,
    ModelingProgressPayload as WireProgressPayload,
    SemanticCriticSubscores,
    SemanticCriticVerdict,
)
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.service.workflows._run_adapters import (
    ServiceControlSignalReader,
    ServiceRunCheckpointStore,
    ServiceRunEventSink,
)
from opendv.service.workflows._run_event_sink import ServiceRunEventSink as DirectSink
from opendv.storage import DuckDbProverAdapter
from opendv.verifier.ports import VerifierReport
from tests.helpers import (
    DeterministicMockHarness,
    InMemoryRunEventSink,
    ModelingMockHarness,
    extract_prompt_json,
)


def _col(name: str, *, is_pk: bool = False, fk_ref: str | None = None) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type="VARCHAR",
        nullable=not is_pk,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        fk_ref=fk_ref,
        null_ratio=0.0,
        distinct_count_est=10,
    )


def _tbl(tid: str, name: str, cols: list[ColumnProfile]) -> TableProfile:
    return TableProfile(table_id=tid, table_name=name, row_count_est=10, columns=cols)


def _mount_spec(entity_name: str = "hub_party") -> MountedEntityContractSpec:
    port = LogicalPortContractSpec(
        port_view_name="vw_port_party_core",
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
        concept_uri="urn:ent:party",
        glossary_term=GlossaryTermSpec(
            label="Party",
            definition="Enterprise counterparty.",
            kind="entity",
        ),
        contract_epoch=2,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=("party_id",),
            key_tier="TIER_1_GLOBAL_STANDARD",
        ),
        hash_recipe=HashRecipeSpec(
            target_col="hk_party",
            recipe_kind="HUB_HK",
            source_columns=["party_id"],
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


def _decision(
    did: str,
    *,
    entities: list[str] = (),
    tables: list[str] = (),
    concepts: list[str] = (),
    updated_at: str = "2026-01-01T00:00:00Z",
    created_at: str = "2026-01-01T00:00:00Z",
    direction: str = "Preserve canonical natural key.",
) -> ProjectModelingDecision:
    return ProjectModelingDecision(
        decision_id=did,
        status="ACTIVE",
        origin="manual_steward",
        risk_category="business_key",
        dedup_key=f"bk:key:{did}",
        title=f"Decision {did}",
        custom_direction=direction,
        scope_entities=list(entities),
        scope_tables=list(tables),
        scope_concepts=list(concepts),
        created_at=created_at,
        updated_at=updated_at,
    )


def _build_large_ir(num_hubs: int = 30) -> tuple[CertifiedVaultIR, list[SourceProfile], GraphAOntology]:
    """Build >80 core-entity IR (hub + link + sat per star) with Z3/Z4 closures and mounts."""
    tables: list[TableProfile] = []
    hubs: list[CertifiedHubSpec] = []
    links: list[CertifiedLinkSpec] = []
    sats: list[CertifiedSatelliteSpec] = []
    concepts: list[CanonicalBusinessConcept] = []
    for i in range(num_hubs):
        tid = f"src:t_{i:03d}"
        tables.append(_tbl(tid, f"t_{i:03d}", [_col("pk_id", is_pk=True), _col("amt")]))
        hname = f"hub_e{i:03d}"
        is_planned = i >= num_hubs - 3
        hubs.append(
            CertifiedHubSpec(
                hub_name=hname,
                key_tier="TIER_2_ENTERPRISE_SOR",
                is_planned_concept=is_planned,
                business_keys=[
                    BusinessKeyPart(
                        table_id=tid,
                        col_name="pk_id",
                        source_id="src",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="src", table_id=tid, col_mappings={"pk_id": "pk_id"}
                    )
                ],
                physical_hints=None if is_planned else PhysicalLayoutHints(),
            )
        )
        sats.append(
            CertifiedSatelliteSpec(
                sat_name=f"sat_e{i:03d}",
                sat_kind="MAS" if is_planned else "STANDARD",
                parent_name=hname,
                source_id="src",
                source_table_id=tid,
                is_bitemporal=is_planned,
                child_dependent_keys=["pk_id"] if is_planned else [],
                source_bindings=[
                    SourceBindingSpec(source_id="src", table_id=tid, col_mappings={"amt": "amt"})
                ],
                attributes=[
                    DraftField(
                        name="amt",
                        logical_type="UTF8_STRING" if is_planned else "INT32",
                        nullable=True,
                        is_pii=False,
                    )
                ],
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
                    source_bindings=[
                        SourceBindingSpec(
                            source_id="src", table_id=tid, col_mappings={"pk_id": "pk_id"}
                        )
                    ],
                    physical_hints=PhysicalLayoutHints(),
                )
            )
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
            BusinessSatInputSpec(alias="s_cross", entity_name="sat_e029", join_kind="LEFT"),
            BusinessSatInputSpec(alias="p_ext", entity_name="vw_port_party_core", join_kind="LEFT"),
        ],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="net_flag",
                logical_type="UTF8_STRING",
                expr=ColRefExpr(source_alias="s_cross", column_name="amt"),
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
        joined_entities=["bv_sat_e000_net", "ref_status", "lnk_e000_e001"],
        select_exprs={"net_flag": "bv_sat_e000_net.net_flag"},
    )
    ref = RefTableSpec(
        ref_name="ref_status",
        enum_uri="urn:enum:status",
        code_col="code",
        label_col="label",
        codes={"A": "Active"},
    )
    mount = _mount_spec("hub_e000")
    ir = CertifiedVaultIR(
        project_id="proj-large",
        ontology_version="1.0",
        wave_number=1,
        hubs=hubs,
        links=links,
        satellites=sats,
        pit_bridges=[pit],
        business_rule_sats=[bv],
        information_marts=[mart],
        reference_tables=[ref],
        mounted_contracts=[mount],
        logical_ports=list(mount.logical_ports),
    )
    profs = [SourceProfile(source_id="src", schema_fingerprint="fp-large", table_count=len(tables), tables=tables)]
    ont = GraphAOntology(ontology_version="1.0", domain_namespace="erp", concepts=concepts)
    return ir, profs, ont


# ---------------------------------------------------------------------------
# Item 26 Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_item26_prefix_stability_ranked_hubs_mounts_and_compact_ir_bv_sats() -> None:
    """Leading non-JSON prefix yields >=40% shard stability, <=64 ranked hubs, and compact bv_sats."""
    concepts = []
    tables = []
    for i in range(80):
        tid = f"src:tbl_{i:03d}"
        fk = (
            "src:tbl_075.pk_id"
            if i in (70, 71, 72)
            else ("dbo.tbl_074.pk_id" if i in (68, 69) else None)
        )
        tables.append(_tbl(tid, f"tbl_{i:03d}", [_col("pk_id", is_pk=True), _col("ref_id", fk_ref=fk)]))
        concepts.append(
            CanonicalBusinessConcept(
                concept_uri=f"urn:c:{i:03d}",
                concept_name=f"Concept{i:03d}",
                description=f"Desc {i}",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[ConceptTableBinding(source_id="src", table_id=tid, col_name="pk_id")],
            )
        )
    rels = [
        OntologyRelationship(
            relationship_uri=f"urn:r:{k}",
            relationship_name=f"rel_{k}",
            source_concept_uri="urn:c:075",
            target_concept_uri=f"urn:c:{k:03d}",
            cardinality="MANY_TO_ONE",
            target_link=f"lnk_{k}",
            grain_semantics="fk",
            description="fk",
        )
        for k in range(5)
    ]
    ovs = [
        PkContainmentOverlap(
            left_source_id="src",
            left_table_id="src:tbl_010",
            left_col="ref_id",
            right_source_id="src",
            right_table_id="src:tbl_075",
            right_col="pk_id",
            overlap_ratio=0.95,
            compared_hashes=10,
            confidence_tier="HIGH",
        )
    ]
    prof = SourceProfile(
        source_id="src",
        schema_fingerprint="fp-80",
        table_count=len(tables),
        tables=tables,
        pk_containment_overlaps=ovs,
    )
    ont = GraphAOntology(ontology_version="1.0", domain_namespace="erp", concepts=concepts, relationships=rels)
    pre_hubs = [f"hub_concept{i:03d}" for i in range(80)]
    mount = _mount_spec("hub_party")

    p1 = build_ship_vault_prompt(
        project_id="p-prefix",
        wave_number=1,
        ontology=ont,
        profiles=[prof],
        locks=None,
        prior_report=None,
        hints=[],
        hold_answers=None,
        preallocated_hubs=pre_hubs,
        cluster_id="cluster_001",
        cluster_tables=[tables[0], tables[1]],
        mounted_contracts=[mount],
    )
    p2 = build_ship_vault_prompt(
        project_id="p-prefix",
        wave_number=1,
        ontology=ont,
        profiles=[prof],
        locks=None,
        prior_report=None,
        hints=[],
        hold_answers=None,
        preallocated_hubs=pre_hubs,
        cluster_id="cluster_002",
        cluster_tables=[tables[2], tables[3]],
        mounted_contracts=[mount],
    )
    assert not p1.lstrip().startswith("{")
    assert "hub_party" in p1.split("\n{", 1)[0]
    assert "vw_port_party_core" in p1.split("\n{", 1)[0]

    b1, b2 = p1.encode("utf-8"), p2.encode("utf-8")
    prefix_len = 0
    while prefix_len < min(len(b1), len(b2)) and b1[prefix_len] == b2[prefix_len]:
        prefix_len += 1
    assert prefix_len / len(b1) >= 0.40
    assert prefix_len / len(b2) >= 0.40

    j1 = extract_prompt_json(p1)
    assert "modeling_guide" not in j1
    ranked = j1["preallocated_hubs"]
    assert len(ranked) == 64
    # Direct cluster grounding (tbl_000, tbl_001) comes first; next highest fk_degree (hub_concept075, then schema-qualified dbo.tbl_074 -> hub_concept074)
    assert set(ranked[:2]) == {"hub_concept000", "hub_concept001"}
    assert ranked[2] == "hub_concept075"
    assert ranked[3] == "hub_concept074"

    # Verify _sharding passes mounted_contracts & keeps SKILL.md in system_instructions
    seen_reqs: list[Any] = []

    def _shard_resp(req: Any) -> DraftShardIR:
        seen_reqs.append(req)
        cid = req.cluster_id or "cluster_001"
        t_obj = tables[0] if cid == "cluster_001" else tables[2]
        return DraftShardIR(
            cluster_id=cid,
            hubs=[
                DraftHubSpec(
                    hub_name="hub_shared",
                    key_tier="TIER_2_ENTERPRISE_SOR",
                    business_keys=[
                        BusinessKeyPart(
                            table_id=t_obj.table_id,
                            col_name="pk_id",
                            source_id="src",
                            key_tier="TIER_2_ENTERPRISE_SOR",
                            bkcc_value="ERP",
                        )
                    ],
                    source_bindings=[
                        DraftSourceBinding(
                            source_id="src",
                            table_id=t_obj.table_id,
                            col_mappings={"pk_id": "pk_id"},
                        )
                    ],
                )
            ],
        )

    harness = ModelingMockHarness(
        DeterministicMockHarness(
            provider="claude",
            model_id="claude-opus-4-6",
            selector=_shard_resp,
        )
    )
    await run_ship_vault_synthesis(
        run_id="run-shard-prefix",
        project_id="p-prefix",
        wave_number=1,
        attempt=1,
        ontology=ont,
        profiles=[SourceProfile(source_id="src", schema_fingerprint="fp-2", table_count=2, tables=[tables[0], tables[2]])],
        clusters=[("cluster_001", [tables[0].table_id]), ("cluster_002", [tables[2].table_id])],
        budget=HarnessBudget(max_turns=6, max_tokens=100_000, timeout_seconds=60),
        harness=harness,
        mounted_contracts=[mount],
    )
    assert len(seen_reqs) == 2
    assert all(
        (r.system_instructions and "ship-vault" in r.system_instructions.lower())
        or len(r.system_instructions) > 100
        for r in seen_reqs
    )
    assert all("hub_party" in r.prompt.split("\n{", 1)[0] for r in seen_reqs)

    # End-to-end model_vault sharded run enforces >= 40% static leading-prefix byte overlap across shards
    mv_prompts: list[str] = []

    def _mv_shard_resp(req: Any) -> Any:
        if req.output_schema is Stage3BDraftPatch:
            return Stage3BDraftPatch()
        mv_prompts.append(req.prompt)
        return _shard_resp(req)

    mv_harness = ModelingMockHarness(
        DeterministicMockHarness(
            provider="claude",
            model_id="claude-opus-4-6",
            selector=_mv_shard_resp,
        )
    )
    mv_res = await model_vault(
        DVModelingRequest(
            run_id="run-mv-shard-prefix",
            project_id="p-prefix",
            ontology=ont,
            profiles=[
                SourceProfile(
                    source_id="src",
                    schema_fingerprint="fp-2-mv",
                    table_count=2,
                    tables=[tables[0], tables[2]],
                )
            ],
            clusters=[("cluster_001", [tables[0].table_id]), ("cluster_002", [tables[2].table_id])],
            policy="symbolic_only",
            harness=mv_harness,
            mounted_contracts=[mount],
        )
    )
    assert mv_res.telemetry.get("sharded") is True
    assert len(mv_prompts) == 2
    mb0, mb1 = mv_prompts[0].encode("utf-8"), mv_prompts[1].encode("utf-8")
    mv_pref = 0
    while mv_pref < min(len(mb0), len(mb1)) and mb0[mv_pref] == mb1[mv_pref]:
        mv_pref += 1
    assert mv_pref / len(mb0) >= 0.40
    assert mv_pref / len(mb1) >= 0.40

    # _compact_ir includes business_rule_sats
    ir, _, _ = _build_large_ir(4)
    compact = _compact_ir(ir)
    assert len(compact["business_rule_sats"]) == 1
    assert compact["business_rule_sats"][0]["sat_name"] == "bv_sat_e000_net"


# ---------------------------------------------------------------------------
# Item 27 Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_item27_partition_closure_parallel_v7_v8_reduction_and_fail_closed() -> None:
    """Transitive Z2/Z3/Z4 closure, parallel V7/V8, lattice/dedup/coverage reduction, and fail-closed."""
    assert WireHorizonVerdict is HorizonCriticVerdict
    assert WireProgressPayload is ModelingProgressPayload
    assert WireDeltaPlan is DeltaSynthesisPlan

    ir, profs, ont = _build_large_ir(30)  # 30 hubs + 29 links + 30 sats = 89 core entities (> 80)
    parts = partition_vault_for_critic(ir)
    assert len(parts) >= 2
    p_e000 = next(p for p in parts if "hub_e000" in p.owned_entity_names)
    assert p_e000.compaction_applied is True
    assert [b.sat_name for b in p_e000.scoped_ir.business_rule_sats] == ["bv_sat_e000_net"]
    assert [pb.object_name for pb in p_e000.scoped_ir.pit_bridges] == ["pit_e000"]
    assert [m.view_name for m in p_e000.scoped_ir.information_marts] == ["mart_e000_summary"]
    assert [r.ref_name for r in p_e000.scoped_ir.reference_tables] == ["ref_status"]
    assert [lp.port_view_name for lp in p_e000.scoped_ir.logical_ports] == ["vw_port_party_core"]
    assert [mc.entity_name for mc in p_e000.scoped_ir.mounted_contracts] == ["hub_e000"]
    # Transitive Z2 pull-in: sat_e029 referenced by bv_sat_e000_net even though owned by later partition
    assert "sat_e029" in {s.sat_name for s in p_e000.scoped_ir.satellites}
    assert "hub_e029" in p_e000.boundary_hub_names

    # V8 filter mode drops planned-only empty fragility stars and tracks star counts
    v8_parts = partition_vault_for_critic(ir, profiles=profs, ontology=ont, v8_fragility_filter=True)
    assert len(v8_parts) >= 1
    assert all(p.compaction_applied is True for p in v8_parts)
    assert all(p.total_fragility_stars >= 1 for p in v8_parts)
    assert all(p.audited_fragility_stars == p.total_fragility_stars for p in v8_parts)

    # Parallel V7 execution & fail-closed propagation
    report = VerifierReport(
        passed=False,
        v6b_diagnostics=[
            VerifierDiagnostic(
                gate="V6b", rule_id="DV-AP-005", severity="WARN",
                entity_name="sat_e000", message="wide sat",
            )
        ],
        all_diagnostics=[],
        v6b_fail_count=1,
    )
    v7_port = ModelingMockHarness(
        DeterministicMockHarness(
            provider="claude",
            model_id="claude-opus-4-6",
            selector=lambda _req: SemanticCriticVerdict(
                score=95,
                findings=["ok"],
                subscores=SemanticCriticSubscores(
                    entity_grain_fidelity=95,
                    relationship_role_semantics=95,
                    temporal_bitemporal_rigor=95,
                    privacy_governance_isolation=95,
                    analytical_survivorship_readiness=95,
                ),
            ),
        )
    )
    cfg = V7ExecSpec(
        run_id="run-v7-par",
        ontology=ont,
        policy="balanced",
        budget=HarnessBudget(max_turns=10, max_tokens=200_000, timeout_seconds=120),
        harness=v7_port,
        paired=False,
        tier="FRONTIER_CRITIC",
        override=None,
        sys_inst="critic",
        guide="guide",
        ovr={},
        prefs=ModelingPreferences(),
        hints=None,
        loader=None,
        frag=None,
        assumptions=(),
        prior_v8=None,
        sink=None,
        decs=(),
        dedup_keys=(),
        telemetry={},
        turns_offset=0,
        tokens_offset=0,
    )
    v7_verdict, v7_res = await execute_v7_critic(ir, report, profs, cfg)
    assert v7_verdict.audited_cluster_count == len(parts)
    assert v7_res.turns_used == len(parts)

    def _v7_fail(req: Any) -> SemanticCriticVerdict:
        if req.cluster_id == parts[-1].cluster_id:
            raise OpenDVError("partition failed", error_code=ErrorCode.AGENT_EXECUTION_FAILED)
        return SemanticCriticVerdict(score=95)

    with pytest.raises(OpenDVError) as exc_v7:
        await execute_v7_critic(
            ir,
            report,
            profs,
            V7ExecSpec(
                **{
                    **cfg.__dict__,
                    "harness": ModelingMockHarness(
                        DeterministicMockHarness(
                            provider="claude",
                            model_id="claude-opus-4-6",
                            selector=_v7_fail,
                        )
                    ),
                }
            ),
        )
    assert exc_v7.value.error_code == ErrorCode.AGENT_EXECUTION_FAILED

    # Parallel V8 execution & deterministic reduction (lattice + dedup + coverage + compaction)
    def _v8_resp(req: Any) -> HorizonCriticVerdict:
        is_first = req.cluster_id == v8_parts[0].cluster_id
        return HorizonCriticVerdict(
            score=78 if is_first else 92,
            classification="HUMAN_REVIEW_REQUIRED" if is_first else "REASONABLY_STABLE",
            bucket_b_questions=[
                HorizonQuestion(
                    question_id="hq-dup" if is_first else "hq-dup-2",
                    brk_code="BRK-01",
                    title="Shared BK Risk",
                    prompt="Confirm BK?",
                    options=[
                        HorizonOptionSpec(
                            option_id="accept", label="Accept", description="ok", implications="none"
                        )
                    ],
                    impact_summary="low",
                    entity_names=["hub_e000"],
                )
            ],
            promoted_constraints=[
                PromotedConstraintFinding(
                    finding_id="f-1",
                    title="Anchor constraint",
                    entity_name="hub_e000",
                    blast_radius="ADDITIVE_MITIGABLE",
                    severity="LOW",
                    brk_code="BRK-01",
                    anchor_kind="ontology_concept",
                    concept_uri="urn:c:000",
                    rationale="Shared finding deduplicated across partitions.",
                )
            ],
        )

    v8_port = ModelingMockHarness(
        DeterministicMockHarness(
            provider="claude",
            model_id="claude-opus-4-6",
            selector=_v8_resp,
        )
    )
    v8_v, v8_res = await run_v8_horizon_critic(
        run_id="run-v8-par",
        ir=ir,
        profiles=profs,
        locks=None,
        horizon_assumptions=(),
        policy="balanced",
        budget=HarnessBudget(max_turns=10, max_tokens=200_000, timeout_seconds=120),
        harness=v8_port,
        ontology=ont,
    )
    assert v8_v.classification == "HUMAN_REVIEW_REQUIRED"
    assert v8_v.score == 78
    assert v8_v.compaction_applied is True
    assert v8_v.entity_coverage_ratio == 1.0
    assert len(v8_v.bucket_b_questions) == 1
    assert len(v8_v.promoted_constraints) == 1
    assert v8_res.turns_used == len(v8_parts)

    # Weighted coverage ratio when only first partition audited out of >=2
    partial = reduce_v8_verdicts(ir, v8_parts, [(v8_parts[0], v8_v)])
    expected_cov = v8_parts[0].audited_fragility_stars / sum(p.total_fragility_stars for p in v8_parts)
    assert partial.entity_coverage_ratio == pytest.approx(expected_cov)

    # Fail-closed propagation on V8 partition exception
    def _v8_fail(req: Any) -> HorizonCriticVerdict:
        if req.cluster_id == v8_parts[-1].cluster_id:
            raise RuntimeError("boom")
        return HorizonCriticVerdict(score=95, classification="REASONABLY_STABLE")

    with pytest.raises(OpenDVError) as exc_v8:
        await run_v8_horizon_critic(
            run_id="run-v8-fail",
            ir=ir,
            profiles=profs,
            locks=None,
            horizon_assumptions=(),
            policy="balanced",
            budget=HarnessBudget(max_turns=10, max_tokens=200_000, timeout_seconds=120),
            harness=ModelingMockHarness(
                DeterministicMockHarness(
                    provider="claude",
                    model_id="claude-opus-4-6",
                    selector=_v8_fail,
                )
            ),
            ontology=ont,
        )
    assert exc_v8.value.error_code == ErrorCode.AGENT_EXECUTION_FAILED


# ---------------------------------------------------------------------------
# Item 28 Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_item28_scoped_decision_ranking_bv_scope_maps_and_progress_payloads() -> None:
    """Entity>table>concept>global ranking, bv_sat scope maps, 3/4-tuple APIs, and progress payload."""
    ir, profs, ont = _build_large_ir(30)
    ent_tables, ent_concepts, _ = _build_ir_scope_maps(ir, ont)
    assert "src:t_000" in ent_tables["bv_sat_e000_net"]
    assert "src:t_029" in ent_tables["bv_sat_e000_net"]
    assert "entity000" in ent_concepts["bv_sat_e000_net"]
    assert "entity029" in ent_concepts["bv_sat_e000_net"]

    dec_bv = _decision("dec-bv", entities=["bv_sat_e000_net"])
    rep = VerifierReport(
        passed=False,
        v6b_diagnostics=[
            VerifierDiagnostic(
                gate="V6b", rule_id="DV-AP-005", severity="WARN",
                entity_name="bv_sat_e000_net", message="conflict",
            )
        ],
        all_diagnostics=[],
        v6b_fail_count=1,
    )
    assert attach_conflicting_decision_ids(rep, ir, ontology=ont, active_decisions=[dec_bv]) == 1
    assert rep.v6b_diagnostics[0].conflicting_decision_ids == ["dec-bv"]

    # Specificity rank: entity=3 > table=2 > concept=1 > global=0, then updated_at desc, decision_id asc
    d_global = _decision("dec-01-global", updated_at="2026-06-01T00:00:00Z")
    d_concept = _decision("dec-02-concept", concepts=["Entity000"], updated_at="2026-05-01T00:00:00Z")
    d_table = _decision("dec-03-table", tables=["src:t_000"], updated_at="2026-04-01T00:00:00Z")
    d_entity_old = _decision("dec-04-ent-b", entities=["hub_e000"], updated_at="2026-03-01T00:00:00Z")
    d_entity_tie = _decision("dec-04-ent-a", entities=["hub_e000"], updated_at="2026-03-01T00:00:00Z")
    d_multi = _decision(
        "dec-05-multi",
        entities=["hub_e000"],
        tables=["src:t_000"],
        concepts=["Entity000"],
        updated_at="2026-03-02T00:00:00Z",
    )

    sel, _, drop_cnt = select_decisions_for_prompt([d_global, d_concept, d_table, d_entity_old, d_entity_tie, d_multi])
    assert drop_cnt == 0
    assert [d.decision_id for d in sel] == [
        "dec-05-multi",
        "dec-04-ent-a",
        "dec-04-ent-b",
        "dec-03-table",
        "dec-02-concept",
        "dec-01-global",
    ]

    # Overflow dropped_ids across prompt / shard / synthesis / ir companions
    long_dir = "Preserve strict natural key lineage across enterprise waves " * 8
    overflow_decs = [
        _decision(f"dec-g-{i:02d}", updated_at=f"2026-01-{i + 1:02d}T00:00:00Z", direction=long_dir)
        for i in range(25)
    ] + [_decision("dec-e-top", entities=["hub_e000"], updated_at="2025-01-01T00:00:00Z", direction=long_dir)]
    s3, u3, d3 = select_decisions_for_prompt(overflow_decs)
    s4, u4, d4, drop_ids = select_decisions_for_prompt_with_dropped(overflow_decs)
    assert (s3, u3, d3) == (s4, u4, d4)
    assert s4[0].decision_id == "dec-e-top"
    assert len(drop_ids) == d4 and d4 > 0
    assert "dec-g-00" in drop_ids

    sh3 = select_decisions_for_shard(overflow_decs, profiles=profs, ontology=ont)
    sh4 = select_decisions_for_shard_with_dropped(overflow_decs, profiles=profs, ontology=ont)
    sy3 = select_decisions_for_synthesis(overflow_decs, profiles=profs, ontology=ont)
    sy4 = select_decisions_for_synthesis_with_dropped(overflow_decs, profiles=profs, ontology=ont)
    ir3 = select_decisions_for_ir(overflow_decs, ir, ont, profs)
    ir4 = select_decisions_for_ir_with_dropped(overflow_decs, ir, ont, profs)
    assert sh3 == sh4[:3] == sy3 == sy4[:3]
    assert ir3 == ir4[:3] and len(ir4[3]) == ir4[2]

    # End-to-end model_vault emits dropped_decision_ids & delta_synthesis_plan in ModelingProgressPayload
    t0 = profs[0].tables[0]
    p_single = SourceProfile(source_id="src", schema_fingerprint="fp1", table_count=1, tables=[t0])
    ont_single = GraphAOntology(
        ontology_version="1.0",
        domain_namespace="erp",
        concepts=[ont.concepts[0]],
    )
    draft_single = DraftVaultIR(
        project_id="proj-dec-prog",
        ontology_version="1.0",
        wave_number=2,
        hubs=[
            DraftHubSpec(
                hub_name="hub_e000",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id=t0.table_id,
                        col_name="pk_id",
                        source_id="src",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src", table_id=t0.table_id, col_mappings={"pk_id": "pk_id"}
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_e000",
                sat_kind="STANDARD",
                parent_name="hub_e000",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src", table_id=t0.table_id, col_mappings={"amt": "amt"}
                    )
                ],
                attributes=[DraftField(name="amt", logical_type="UTF8_STRING", nullable=True, is_pii=False)],
            )
        ],
        column_triage=[
            ColumnTriageEntry(table_id=t0.table_id, col_name="pk_id", disposition="MODELED", target_ref="hub_e000"),
            ColumnTriageEntry(table_id=t0.table_id, col_name="amt", disposition="MODELED", target_ref="sat_e000"),
        ],
    )
    sink = InMemoryRunEventSink()
    prior_ir = ir.model_copy(
        update={
            "project_id": "proj-dec-prog",
            "hubs": [ir.hubs[0]],
            "links": [],
            "satellites": [ir.satellites[0]],
            "pit_bridges": [],
            "business_rule_sats": [],
            "information_marts": [],
            "reference_tables": [],
            "mounted_contracts": [],
            "logical_ports": [],
        }
    )
    res = await model_vault(
        DVModelingRequest(
            run_id="run-item28-prog",
            project_id="proj-dec-prog",
            ontology=ont_single,
            profiles=[p_single],
            policy="fast",
            wave=WaveEvolutionInput(prior_certified_ir=prior_ir),
            dirty_table_ids=[t0.table_id],
            active_modeling_decisions=overflow_decs,
            harness=DeterministicMockHarness(scripts_by_agent={"ship-vault": [draft_single]}),
            prover=DuckDbProverAdapter(),
            event_sink=sink,
        )
    )
    assert res.status == "CERTIFIED_FAST"
    prog_payloads = [
        ModelingProgressPayload.model_validate(ev.payload)
        for ev in sink.events
        if ev.event_type == "STAGE_UPDATE" and "item_kind" in ev.payload
    ]
    assert any(p.dropped_decision_ids for p in prog_payloads)
    assert any(
        p.delta_synthesis_plan is not None and p.delta_synthesis_plan.dirty_table_ids == [t0.table_id]
        for p in prog_payloads
    )


# ---------------------------------------------------------------------------
# Item 29 Tests
# ---------------------------------------------------------------------------


def test_item29_uncapped_milestones_shard_coalescing_and_run_adapters_split(tmp_path: Path) -> None:
    """Milestones emit uncapped past 250 frames, shard/delta frames coalesce, and adapters re-export."""
    assert ServiceRunEventSink is DirectSink
    assert ServiceControlSignalReader is not None
    assert ServiceRunCheckpointStore is not None

    store = SqliteRuntimeStore(tmp_path / "rt")
    pid = "proj-item29"
    sink = ServiceRunEventSink(store, pid)
    rid = "run-uncapped"
    seq_ref = [0]

    # 1. Emit > 260 milestone STAGE_UPDATE transitions: every single milestone must persist uncapped
    for idx in range(1, 265):
        ok = emit_modeling_progress(
            sink,
            rid,
            phase="gates",
            stage_id="S6-04",
            attempt=1,
            max_attempts=3,
            item_kind="gate",
            item_label=f"Milestone {idx}",
            completed=1,
            total=1,
            seq_ref=seq_ref,
        )
        assert ok is True
    assert sink.can_emit_progress(rid) is True
    assert sink.can_emit_progress(rid, is_milestone=True) is True

    sink.emit(
        RunStreamEvent(
            seq=1,
            run_id=rid,
            ts="2026-01-01T00:00:00Z",
            event_type="RUN_COMPLETED",
            step="step6",
            payload={"status": "CERTIFIED"},
        )
    )
    events = store.tail_run_events(pid, rid, since_seq=0).events
    assert len(events) == 265
    assert events[-1].event_type == "RUN_COMPLETED"

    # 2. High-volume shard progress (total=100) coalesces on 10-shard cadence + preserves final shard
    rid_shard = "run-shard-coalesce"
    shard_flags = [
        emit_modeling_progress(
            sink,
            rid_shard,
            phase="synthesis",
            stage_id="S6-02",
            attempt=1,
            max_attempts=1,
            item_kind="shard",
            item_label=f"cluster_{i:03d}",
            completed=i,
            total=100,
            seq_ref=[0],
        )
        for i in range(1, 101)
    ]
    assert shard_flags[0] is True
    assert shard_flags[-1] is True
    assert sum(shard_flags) == 11  # 1, 11, 21, ..., 91, 100
    # Attempt isolation & completed < prev[0] reset for shard coalescing state
    assert emit_modeling_progress(
        sink, rid_shard, phase="synthesis", stage_id="S6-02", attempt=2, max_attempts=2,
        item_kind="shard", item_label="cluster_015", completed=15, total=100, seq_ref=[0],
    ) is True
    assert emit_modeling_progress(
        sink, rid_shard, phase="synthesis", stage_id="S6-02", attempt=1, max_attempts=2,
        item_kind="shard", item_label="cluster_002", completed=2, total=100, seq_ref=[0],
    ) is True

    # 3. Low-volume shard progress (total=5 <= 20) emits all 5 frames
    rid_low = "run-shard-low"
    low_flags = [
        emit_modeling_progress(
            sink,
            rid_low,
            phase="synthesis",
            stage_id="S6-02",
            attempt=1,
            max_attempts=1,
            item_kind="shard",
            item_label=f"cluster_{i:03d}",
            completed=i,
            total=5,
            seq_ref=[0],
        )
        for i in range(1, 6)
    ]
    assert low_flags == [True] * 5

    # 4. High-frequency THOUGHT_DELTA coalescing after >20 events while milestones remain uncapped
    rid_delta = "run-delta-coalesce"
    for i in range(1, 46):
        sink.emit(
            RunStreamEvent(
                seq=i,
                run_id=rid_delta,
                ts="2026-01-01T00:00:00Z",
                event_type="THOUGHT_DELTA",
                step="step6",
                payload={"delta": f"t{i}"},
            )
        )
    delta_events = store.tail_run_events(pid, rid_delta, since_seq=0).events
    # First 20 pass unthrottled, then 21..45 coalesce on stride 10 -> 30 and 40 -> 22 events total
    assert len(delta_events) == 22
