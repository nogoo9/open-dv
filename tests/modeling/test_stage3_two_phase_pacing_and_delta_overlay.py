"""Behavioral tests for Zone-3 merge retention, ShardSynthesisCachePort, and Stage-3B."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from opendv.modeling._sharding import preserve_post_merge_draft, run_ship_vault_synthesis
from opendv.modeling._stage3b_z3 import (
    MAX_STAGE3B_ENTITIES_PER_TURN,
    Stage3BDraftPatch,
    Z2EntitySkeleton,
    apply_stage3b_patch,
    build_stage3b_steiner_skeletons,
    merge_stage3b_patches,
    should_run_stage3b,
)
from opendv.modeling.engine import model_vault
from opendv.modeling.models import DVModelingRequest
from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessSatInputSpec,
    ColRefExpr,
    DraftBusinessRuleSatSpec,
    DraftMartViewSpec,
)
from opendv.models.competency import CompetencyQuestionSpec
from opendv.models.conformance import LogicalPortContractSpec, MountedEntityContractSpec
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_preferences import TableCluster
from opendv.models.ontology import CanonicalBusinessConcept, GraphAOntology
from opendv.models.policy import HarnessBudget
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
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
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import IRField
from opendv.project.stores.runtime_sqlite import SqliteRuntimeStore
from opendv.service.workflows._vault_requests import ServiceShardSynthesisCache
from tests.helpers.mock_harness import (
    DeterministicMockHarness,
    MockFaultSpec,
    MockTurnScript,
    ModelingMockHarness,
)


def _mk_table(tid: str, name: str, pk: str = "id") -> TableProfile:
    return TableProfile(
        table_id=tid,
        table_name=name,
        row_count_est=10,
        columns=[
            ColumnProfile(
                col_name=pk,
                sql_type="VARCHAR",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=10,
            ),
            ColumnProfile(
                col_name="val",
                sql_type="VARCHAR",
                nullable=True,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=5,
            ),
        ],
    )


def _mk_hub(name: str, tid: str, col: str = "id", src: str = "s1") -> DraftHubSpec:
    return DraftHubSpec(
        hub_name=name,
        key_tier="TIER_1_GLOBAL_STANDARD",
        business_keys=[
            BusinessKeyPart(
                table_id=tid,
                col_name=col,
                source_id=src,
                key_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_value="GLOBAL",
            )
        ],
        source_bindings=[DraftSourceBinding(source_id=src, table_id=tid, col_mappings={col: col})],
    )


def _mk_ont(*names: str, cqs: list[CompetencyQuestionSpec] | None = None) -> GraphAOntology:
    return GraphAOntology(
        ontology_version="1.0",
        domain_namespace="test_ns",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri=f"urn:c:{n}",
                concept_name=n,
                description=f"Definition of {n} concept.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
            )
            for n in names
        ],
        competency_questions=cqs or [],
    )


def test_preserve_post_merge_draft_retains_pits_bridges_and_bv_sats() -> None:
    """Zone-3 PITs, Bridges, and BusinessRuleSats survive merge when parent refs remain."""
    h_cust = _mk_hub("hub_cust", "t_cust")
    h_ord = _mk_hub("hub_ord", "t_ord")
    lnk = DraftLinkSpec(
        link_name="lnk_cust_ord",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_cust", role_name="c", fk_col_name="hk_cust", source_col_names=["id"]
            ),
            LinkParticipantSpec(
                hub_name="hub_ord", role_name="o", fk_col_name="hk_ord", source_col_names=["id"]
            ),
        ],
    )
    valid_pit = DraftPitSpec(pit_name="pit_cust", root_entity="hub_cust")
    orphan_pit = DraftPitSpec(pit_name="pit_gone", root_entity="hub_gone")
    valid_brg = DraftBridgeSpec(
        bridge_name="brg_cust_ord",
        root_hub="hub_cust",
        hops=[BridgeHopSpec(link_name="lnk_cust_ord")],
    )
    orphan_brg = DraftBridgeSpec(
        bridge_name="brg_gone",
        root_hub="hub_cust",
        hops=[BridgeHopSpec(link_name="lnk_gone")],
    )
    valid_bv = DraftBusinessRuleSatSpec(
        sat_name="bv_sat_cust_tier",
        parent_name="hub_cust",
        rule_id="R1",
        inputs=[BusinessSatInputSpec(alias="h", entity_name="hub_cust", join_kind="ANCHOR")],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="tier",
                logical_type="UTF8_STRING",
                expr=ColRefExpr(source_alias="h", column_name="id"),
            )
        ],
    )
    orphan_bv = DraftBusinessRuleSatSpec(
        sat_name="bv_sat_gone",
        parent_name="hub_gone",
        rule_id="R2",
        inputs=[BusinessSatInputSpec(alias="h", entity_name="hub_gone", join_kind="ANCHOR")],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="tier",
                logical_type="UTF8_STRING",
                expr=ColRefExpr(source_alias="h", column_name="id"),
            )
        ],
    )
    prior = DraftVaultIR(
        project_id="p",
        ontology_version="1.0",
        wave_number=1,
        hubs=[h_cust, h_ord],
        links=[lnk],
        pits=[valid_pit, orphan_pit],
        bridges=[valid_brg, orphan_brg],
        business_rule_sats=[valid_bv, orphan_bv],
    )
    merged = DraftVaultIR(
        project_id="p",
        ontology_version="1.0",
        wave_number=1,
        hubs=[h_cust, h_ord],
        links=[lnk],
    )
    out = preserve_post_merge_draft(merged, prior_draft_ir=prior)
    assert [p.pit_name for p in out.pits] == ["pit_cust"]
    assert [b.bridge_name for b in out.bridges] == ["brg_cust_ord"]
    assert [bv.sat_name for bv in out.business_rule_sats] == ["bv_sat_cust_tier"]


def test_anchor_pre_synthesis_shard_cache_and_full_rebuild_bypass(tmp_path: Path) -> None:
    """Anchor shards run first, freeze BKs, populate SqliteRuntimeStore cache, and obey full_rebuild."""

    async def _run() -> None:
        store = SqliteRuntimeStore(tmp_path / "opendv_home")
        cache = ServiceShardSynthesisCache(store)
        prof = SourceProfile(
            source_id="s1",
            schema_fingerprint="fp1",
            table_count=2,
            tables=[_mk_table("t_anchor", "anchor_tbl", "party_id"), _mk_table("t_leaf", "leaf_tbl", "ord_id")],
        )
        ont = _mk_ont("party", "ord")
        clusters = [
            TableCluster(cluster_id="c_anchor", table_ids=["t_anchor"], is_anchor_hub=True),
            TableCluster(cluster_id="c_leaf", table_ids=["t_leaf"], is_anchor_hub=False),
        ]
        order: list[str] = []
        leaf_prompts: list[str] = []

        def _selector(req: Any) -> MockTurnScript:
            cid = str(req.cluster_id)
            order.append(cid)
            if cid == "c_leaf":
                leaf_prompts.append(req.prompt)
                return MockTurnScript(
                    structured_output=DraftShardIR(
                        cluster_id=cid,
                        hubs=[_mk_hub("hub_ord", "t_leaf", "ord_id")],
                    ),
                    turns_used=1,
                    input_tokens=50,
                    output_tokens=50,
                )
            return MockTurnScript(
                structured_output=DraftShardIR(
                    cluster_id=cid,
                    hubs=[_mk_hub("hub_party", "t_anchor", "party_id")],
                ),
                turns_used=1,
                input_tokens=50,
                output_tokens=50,
            )

        harness = ModelingMockHarness(DeterministicMockHarness(selector=_selector))
        budget = HarnessBudget(max_turns=6, max_tokens=50_000, timeout_seconds=30)
        telemetry1: dict[str, Any] = {}
        draft1, _p1, turns1, _tok1, _s1 = await run_ship_vault_synthesis(
            run_id="r1",
            project_id="proj-1",
            wave_number=1,
            attempt=1,
            ontology=ont,
            profiles=[prof],
            clusters=clusters,
            budget=budget,
            harness=harness,
            shard_cache=cache,
            telemetry=telemetry1,
        )
        assert order == ["c_anchor", "c_leaf"]
        assert "hub_party" in leaf_prompts[0]
        assert telemetry1["anchor_hub_shards_synthesized"] == 1
        assert telemetry1["frozen_anchor_hubs"] == ["hub_party"]
        assert telemetry1["shard_cache_misses"] == 2
        assert turns1 == 2
        assert {h.hub_name for h in draft1.hubs} == {"hub_party", "hub_ord"}

        # Second call hits cache with zero LLM turns.
        order.clear()
        telemetry2: dict[str, Any] = {}
        draft2, _p2, turns2, _tok2, _s2 = await run_ship_vault_synthesis(
            run_id="r2",
            project_id="proj-1",
            wave_number=1,
            attempt=1,
            ontology=ont,
            profiles=[prof],
            clusters=clusters,
            budget=budget,
            harness=harness,
            shard_cache=cache,
            telemetry=telemetry2,
        )
        assert order == []
        assert turns2 == 0
        assert telemetry2["shard_cache_hits"] == 2
        assert {h.hub_name for h in draft2.hubs} == {"hub_party", "hub_ord"}

        # full_rebuild=True bypasses the cache.
        order.clear()
        telemetry3: dict[str, Any] = {}
        await run_ship_vault_synthesis(
            run_id="r3",
            project_id="proj-1",
            wave_number=1,
            attempt=1,
            ontology=ont,
            profiles=[prof],
            clusters=clusters,
            budget=budget,
            harness=harness,
            shard_cache=cache,
            full_rebuild=True,
            telemetry=telemetry3,
        )
        assert order == ["c_anchor", "c_leaf"]
        assert telemetry3["shard_cache_misses"] == 2
        store.close()

    asyncio.run(_run())


def test_fault_isolated_shard_retry_attaches_problem_details_context() -> None:
    """Failed shard surfaces (cluster_id, attempt, provider_name, reason) on ProblemDetails."""

    async def _run() -> None:
        prof = SourceProfile(
            source_id="s1",
            schema_fingerprint="fp1",
            table_count=2,
            tables=[_mk_table("t1", "tbl1"), _mk_table("t2", "tbl2")],
        )
        harness = ModelingMockHarness(
            DeterministicMockHarness(
                provider="agy",
                fault=MockFaultSpec(
                    raise_error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                    raise_message="simulated shard boom",
                ),
            )
        )
        with pytest.raises(OpenDVError) as exc_info:
            await run_ship_vault_synthesis(
                run_id="r-fail",
                project_id="proj-f",
                wave_number=1,
                attempt=2,
                ontology=_mk_ont("a", "b"),
                profiles=[prof],
                clusters=[("c1", ["t1"]), ("c2", ["t2"])],
                budget=HarnessBudget(max_turns=3, max_tokens=20_000, timeout_seconds=30),
                harness=harness,
            )
        prob = exc_info.value.to_problem_details()
        assert prob.context is not None
        assert prob.context["cluster_id"] in ("c1", "c2")
        assert prob.context["attempt"] == 2
        assert prob.context["provider_name"] == "agy"
        assert prob.context["reason"] == "shard_synthesis_failed"

    asyncio.run(_run())


def test_stage3b_steiner_skeletons_compactness_dedup_and_skip_policy() -> None:
    """K=3 Steiner skeletons stay <= 40 entities, ~20x smaller than DraftVaultIR, and dedup."""
    hubs = [_mk_hub(f"hub_e{i:02d}", f"t_{i:02d}") for i in range(60)]
    links = [
        DraftLinkSpec(
            link_name=f"lnk_e{i:02d}_e{i+1:02d}",
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(
                    hub_name=f"hub_e{i:02d}",
                    role_name="a",
                    fk_col_name=f"hk_e{i:02d}",
                    source_col_names=["id"],
                ),
                LinkParticipantSpec(
                    hub_name=f"hub_e{i+1:02d}",
                    role_name="b",
                    fk_col_name=f"hk_e{i+1:02d}",
                    source_col_names=["id"],
                ),
            ],
        )
        for i in range(59)
    ]
    sats = [
        DraftSatelliteSpec(
            sat_name=f"sat_e{i:02d}",
            sat_kind="STANDARD",
            parent_name=f"hub_e{i:02d}",
            attributes=[
                DraftField(name="val", logical_type="UTF8_STRING", nullable=True, is_pii=False)
            ],
        )
        for i in range(60)
    ]
    bulk_triage = [
        ColumnTriageEntry(
            table_id=f"t_{i:02d}",
            col_name=f"col_{c:02d}",
            disposition="MODELED",
            rationale="Standard modeled attribute carried from source catalog profile.",
        )
        for i in range(60)
        for c in range(25)
    ]
    mount = MountedEntityContractSpec(
        upstream_project_id="up-core",
        upstream_wave_number=1,
        entity_name="hub_e00",
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=1,
        contract_sha256="f" * 64,
        logical_ports=[
            LogicalPortContractSpec(
                port_view_name="vw_port_e00",
                upstream_project_id="up-core",
                upstream_wave_number=1,
                entity_name="hub_e00",
                parent_hk_col="hk_e00",
                exposed_fields=[
                    IRField(field_id=1, name="hk_e00", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False)
                ],
                contract_sha256="f" * 64,
            )
        ],
    )
    cq = CompetencyQuestionSpec(
        cq_id="CQ-1",
        question_text="Which e00 records link across neighbors?",
        anchor_concept_uri="urn:c:e00",
    )
    draft = DraftVaultIR(
        project_id="p",
        ontology_version="1.0",
        wave_number=1,
        hubs=hubs,
        links=links,
        satellites=sats,
        mounted_contracts=[mount],
        column_triage=bulk_triage,
    )
    skeletons = build_stage3b_steiner_skeletons(
        draft,
        ontology=_mk_ont("e00", cqs=[cq]),
        competency_questions=[cq],
        mounted_contracts=[mount],
    )
    assert skeletons
    for skel in skeletons:
        assert isinstance(skel, Z2EntitySkeleton)
        total_ents = len(skel.hubs) + len(skel.links) + len(skel.sat_names)
        assert total_ents <= MAX_STAGE3B_ENTITIES_PER_TURN
        assert len(skel.model_dump_json()) * 20 < len(draft.model_dump_json())
    assert "CQ-1" in skeletons[0].cq_ids
    assert "hub_e00" in skeletons[0].hubs

    # Entity-name deduplication across Stage-3B patches.
    p1 = Stage3BDraftPatch(pits=[DraftPitSpec(pit_name="pit_a", root_entity="hub_e00")])
    p2 = Stage3BDraftPatch(pits=[DraftPitSpec(pit_name="pit_a", root_entity="hub_e01")])
    merged = merge_stage3b_patches([p1, p2])
    assert len(merged.pits) == 1
    assert merged.pits[0].root_entity == "hub_e00"

    # Skip unsharded local run <= 40 tables and <= 150 columns with no mounted contracts.
    assert (
        should_run_stage3b(
            stage3a_sharded=False,
            table_count=5,
            column_count=20,
            competency_questions=[cq],
        )
        is False
    )
    assert (
        should_run_stage3b(
            stage3a_sharded=False,
            table_count=5,
            column_count=20,
            mounted_contracts=[mount],
        )
        is True
    )
    assert (
        should_run_stage3b(
            stage3a_sharded=True,
            table_count=50,
            column_count=500,
            competency_questions=[cq],
        )
        is True
    )


def test_model_vault_skips_stage3b_unsharded_and_invokes_with_mounted_contracts() -> None:
    """model_vault skips Stage-3B on small unsharded runs, invokes it when mounted_contracts exist."""

    async def _run() -> None:
        prof = SourceProfile(
            source_id="s1",
            schema_fingerprint="fp1",
            table_count=1,
            tables=[_mk_table("t1", "tbl1", "cust_id")],
        )
        cq = CompetencyQuestionSpec(
            cq_id="CQ-LOCAL",
            question_text="What customers exist in local domain?",
            anchor_concept_uri="urn:c:cust",
        )
        ont = _mk_ont("cust", cqs=[cq])
        base_draft = DraftVaultIR(
            project_id="p-local",
            ontology_version="1.0",
            wave_number=1,
            hubs=[_mk_hub("hub_cust", "t1", "cust_id")],
            column_triage=[
                ColumnTriageEntry(table_id="t1", col_name="cust_id", disposition="MODELED"),
                ColumnTriageEntry(
                    table_id="t1",
                    col_name="val",
                    disposition="OMITTED_INTENTIONALLY",
                    rationale="Excluded dummy field for unit test run.",
                ),
            ],
        )
        seen_schemas: list[str] = []

        def _selector(req: Any) -> MockTurnScript:
            schema_name = req.output_schema.__name__ if req.output_schema else ""
            seen_schemas.append(schema_name)
            if schema_name == "Stage3BDraftPatch":
                return MockTurnScript(
                    structured_output=Stage3BDraftPatch(
                        pits=[DraftPitSpec(pit_name="pit_cust", root_entity="hub_cust")],
                        information_marts=[
                            DraftMartViewSpec(
                                mart_name="information_mart.vw_cust_kpi",
                                root_entity="hub_cust",
                                select_exprs={"hk_cust": "hub_cust.hk_cust"},
                            )
                        ],
                    ),
                    turns_used=1,
                    input_tokens=30,
                    output_tokens=20,
                )
            return MockTurnScript(
                structured_output=base_draft,
                turns_used=1,
                input_tokens=40,
                output_tokens=30,
            )

        harness = ModelingMockHarness(DeterministicMockHarness(selector=_selector))
        res_skip = await model_vault(
            DVModelingRequest(
                run_id="r-skip",
                project_id="p-local",
                ontology=ont,
                profiles=[prof],
                policy="symbolic_only",
                harness=harness,
                competency_questions=[cq],
            )
        )
        assert "Stage3BDraftPatch" not in seen_schemas
        assert not res_skip.telemetry.get("stage3b_invoked")

        # Adding mounted_contracts triggers Stage-3B even for a single local table.
        seen_schemas.clear()
        mount = MountedEntityContractSpec(
            upstream_project_id="up-core",
            upstream_wave_number=1,
            entity_name="hub_cust",
            mount_role="EXTERNAL_READ_ONLY",
            contract_epoch=1,
            contract_sha256="c" * 64,
        )
        res_mount = await model_vault(
            DVModelingRequest(
                run_id="r-mount",
                project_id="p-local",
                ontology=ont,
                profiles=[prof],
                policy="symbolic_only",
                harness=harness,
                mounted_contracts=[mount],
            )
        )
        assert "Stage3BDraftPatch" in seen_schemas
        assert res_mount.telemetry.get("stage3b_invoked") is True
        assert res_mount.draft_ir is not None
        assert [p.pit_name for p in res_mount.draft_ir.pits] == ["pit_cust"]
        assert res_mount.certified_ir is not None
        mart_by_name = {m.view_name: m for m in res_mount.certified_ir.information_marts}
        assert "information_mart.vw_cust_kpi" in mart_by_name
        assert mart_by_name["information_mart.vw_cust_kpi"].zone_id == "Z4"
        assert [c.field_id for c in mart_by_name["information_mart.vw_cust_kpi"].columns] == [1]

    asyncio.run(_run())


def test_anchor_clusters_chunk_at_40_and_partial_failure_caches_siblings(tmp_path: Path) -> None:
    """45 anchor clusters execute in chunks of 40 + 5, and partial failures cache sibling shards."""

    async def _run() -> None:
        tables = [_mk_table(f"t_{i:02d}", f"tbl_{i:02d}", f"k_{i:02d}") for i in range(45)]
        prof = SourceProfile(
            source_id="s1", schema_fingerprint="fp-45", table_count=45, tables=tables
        )
        ont = _mk_ont(*(f"e{i:02d}" for i in range(45)))
        clusters = [
            TableCluster(
                cluster_id=f"c_{i:02d}", table_ids=[f"t_{i:02d}"], is_anchor_hub=True
            )
            for i in range(45)
        ]
        seen_order: list[str] = []
        chunk2_prompts: list[str] = []

        def _selector(req: Any) -> MockTurnScript:
            cid = str(req.cluster_id)
            seen_order.append(cid)
            idx = int(cid.split("_")[1])
            if idx >= 40:
                chunk2_prompts.append(req.prompt)
            return MockTurnScript(
                structured_output=DraftShardIR(
                    cluster_id=cid,
                    hubs=[_mk_hub(f"hub_e{idx:02d}", f"t_{idx:02d}", f"k_{idx:02d}")],
                ),
                turns_used=1,
                input_tokens=10,
                output_tokens=10,
            )

        harness = ModelingMockHarness(DeterministicMockHarness(selector=_selector))
        telemetry: dict[str, Any] = {}
        await run_ship_vault_synthesis(
            run_id="r-45",
            project_id="proj-45",
            wave_number=1,
            attempt=1,
            ontology=ont,
            profiles=[prof],
            clusters=clusters,
            budget=HarnessBudget(max_turns=3, max_tokens=50_000, timeout_seconds=30),
            harness=harness,
            telemetry=telemetry,
        )
        assert len(seen_order) == 45
        assert telemetry["anchor_hub_batch_count"] == 2
        assert telemetry["anchor_hub_shards_synthesized"] == 45
        assert len(chunk2_prompts) == 5
        assert "hub_e00" in chunk2_prompts[0]

        # Partial shard failure still persists succeeded sibling shards into shard cache.
        store = SqliteRuntimeStore(tmp_path / "partial_cache_home")
        cache = ServiceShardSynthesisCache(store)
        p2 = SourceProfile(
            source_id="s1",
            schema_fingerprint="fp-2",
            table_count=2,
            tables=[_mk_table("t1", "tbl1", "k1"), _mk_table("t2", "tbl2", "k2")],
        )
        call_counts = {"c1": 0, "c2": 0}

        def _partial_sel(req: Any) -> MockTurnScript:
            cid = str(req.cluster_id)
            call_counts[cid] += 1
            if cid == "c2":
                raise RuntimeError("boom on c2")
            return MockTurnScript(
                structured_output=DraftShardIR(
                    cluster_id=cid, hubs=[_mk_hub("hub_e00", "t1", "k1")]
                ),
                turns_used=1,
                input_tokens=10,
                output_tokens=10,
            )

        p_harness = ModelingMockHarness(DeterministicMockHarness(selector=_partial_sel))
        with pytest.raises(OpenDVError) as exc_info:
            await run_ship_vault_synthesis(
                run_id="r-partial-1",
                project_id="proj-partial",
                wave_number=1,
                attempt=1,
                ontology=_mk_ont("e00", "e01"),
                profiles=[p2],
                clusters=[("c1", ["t1"]), ("c2", ["t2"])],
                budget=HarnessBudget(max_turns=3, max_tokens=20_000, timeout_seconds=30),
                harness=p_harness,
                shard_cache=cache,
            )
        prob = exc_info.value.to_problem_details()
        assert prob.context is not None
        assert prob.context["cluster_id"] == "c2"
        assert prob.context["reason"] == "RuntimeError"

        # Retry succeeds while hitting cache for sibling c1 (never re-invoked).
        def _ok_sel(req: Any) -> MockTurnScript:
            cid = str(req.cluster_id)
            call_counts[cid] += 1
            return MockTurnScript(
                structured_output=DraftShardIR(
                    cluster_id=cid, hubs=[_mk_hub("hub_e01", "t2", "k2")]
                ),
                turns_used=1,
                input_tokens=10,
                output_tokens=10,
            )

        ok_harness = ModelingMockHarness(DeterministicMockHarness(selector=_ok_sel))
        t_retry: dict[str, Any] = {}
        draft_ok, _p, _t, _tok, _src = await run_ship_vault_synthesis(
            run_id="r-partial-2",
            project_id="proj-partial",
            wave_number=1,
            attempt=2,
            ontology=_mk_ont("e00", "e01"),
            profiles=[p2],
            clusters=[("c1", ["t1"]), ("c2", ["t2"])],
            budget=HarnessBudget(max_turns=3, max_tokens=20_000, timeout_seconds=30),
            harness=ok_harness,
            shard_cache=cache,
            telemetry=t_retry,
        )
        assert call_counts["c1"] == 1
        assert t_retry["shard_cache_hits"] == 1
        assert {h.hub_name for h in draft_ok.hubs} == {"hub_e00", "hub_e01"}
        store.close()

    asyncio.run(_run())


def test_stage3b_triggers_on_multibatch_sharding_and_zero_raw_table_consumer() -> None:
    """len(batches)>1 triggers Stage 3B (<=40 tables), and 0-table consumer skips Stage 3A."""

    async def _run() -> None:
        # 2 tables across 2 clusters (<=40 tables, <=150 cols) -> sharded=True -> Stage 3B runs.
        prof = SourceProfile(
            source_id="s1",
            schema_fingerprint="fp-2c",
            table_count=2,
            tables=[_mk_table("t1", "tbl1", "c_id"), _mk_table("t2", "tbl2", "o_id")],
        )
        cq = CompetencyQuestionSpec(
            cq_id="CQ-MB",
            question_text="How do c and o relate?",
            anchor_concept_uri="urn:c:c",
        )
        ont = _mk_ont("c", "o", cqs=[cq])
        seen: list[str] = []

        def _sel(req: Any) -> MockTurnScript:
            sn = req.output_schema.__name__ if req.output_schema else ""
            seen.append(sn)
            if sn == "DraftShardIR":
                cid = str(req.cluster_id)
                tid, col, hn = ("t1", "c_id", "hub_c") if cid == "c1" else ("t2", "o_id", "hub_o")
                return MockTurnScript(
                    structured_output=DraftShardIR(
                        cluster_id=cid, hubs=[_mk_hub(hn, tid, col)]
                    ),
                    turns_used=1,
                    input_tokens=10,
                    output_tokens=10,
                )
            return MockTurnScript(
                structured_output=Stage3BDraftPatch(
                    pits=[DraftPitSpec(pit_name="pit_c", root_entity="hub_c")]
                ),
                turns_used=1,
                input_tokens=10,
                output_tokens=10,
            )

        harness = ModelingMockHarness(DeterministicMockHarness(selector=_sel))
        res_mb = await model_vault(
            DVModelingRequest(
                run_id="r-mb",
                project_id="p-mb",
                ontology=ont,
                profiles=[prof],
                clusters=[("c1", ["t1"]), ("c2", ["t2"])],
                policy="symbolic_only",
                harness=harness,
                competency_questions=[cq],
            )
        )
        assert res_mb.telemetry["sharded"] is True
        assert res_mb.telemetry.get("stage3b_invoked") is True
        assert "Stage3BDraftPatch" in seen

        # 0-raw-table Zone-3 consumer skips Stage-3A LLM and executes Stage-3B directly.
        seen.clear()
        mount = MountedEntityContractSpec(
            upstream_project_id="up-core",
            upstream_wave_number=1,
            entity_name="hub_c",
            mount_role="EXTERNAL_READ_ONLY",
            contract_epoch=1,
            contract_sha256="d" * 64,
        )
        res_zero = await model_vault(
            DVModelingRequest(
                run_id="r-zero",
                project_id="p-zero",
                ontology=ont,
                profiles=[],
                policy="symbolic_only",
                harness=harness,
                mounted_contracts=[mount],
                has_zone3_consumer=True,
                competency_questions=[cq],
            )
        )
        assert res_zero.telemetry.get("stage3a_skipped_zero_tables") is True
        assert res_zero.telemetry.get("stage3b_invoked") is True
        assert seen == ["Stage3BDraftPatch"]

    asyncio.run(_run())


def test_stage3b_steiner_pits_bridges_bv_marts_and_patches() -> None:
    """Exercise Stage-3B Steiner skeleton seeding across PIT/Bridge/BV/CertIR and patch merge."""
    from opendv.models.business_vault import BusinessRuleSatSpec
    from opendv.models.diagnostics import AntiPatternJustification
    from opendv.models.ontology import OntologyRelationship
    from opendv.models.vault_ir_certified import CertifiedVaultIR, PitBridgeSpec

    empty_draft = DraftVaultIR(project_id="p-empty", ontology_version="1.0", wave_number=1)
    assert build_stage3b_steiner_skeletons(empty_draft) == []

    h_a = _mk_hub("hub_a", "s1:a")
    h_b = _mk_hub("hub_b", "s1:b")
    lnk = DraftLinkSpec(
        link_name="lnk_ab",
        link_kind="STANDARD",
        relationship_uri="urn:rel:ab",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_a", role_name="a", fk_col_name="hk_a", source_col_names=["id"]
            ),
            LinkParticipantSpec(
                hub_name="hub_b", role_name="b", fk_col_name="hk_b", source_col_names=["id"]
            ),
        ],
    )
    hal = DraftLinkSpec(
        link_name="hal_a_hier",
        link_kind="HIERARCHICAL",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_a", role_name="p", fk_col_name="hk_a_p", source_col_names=["id"]
            ),
            LinkParticipantSpec(
                hub_name="hub_a", role_name="c", fk_col_name="hk_a_c", source_col_names=["id"]
            ),
        ],
    )
    pit = DraftPitSpec(pit_name="pit_a", root_entity="hub_a", target_satellites=["sat_a"])
    brg = DraftBridgeSpec(
        bridge_name="brg_ab",
        root_hub="hub_a",
        hops=[BridgeHopSpec(link_name="hal_a_hier")],
        recursive_hal_link="hal_a_hier",
        max_recursion_depth=4,
    )
    bv = DraftBusinessRuleSatSpec(
        sat_name="bv_sat_a",
        parent_name="hub_a",
        rule_id="r1",
        inputs=[BusinessSatInputSpec(alias="ha", entity_name="hub_a", join_kind="ANCHOR")],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="f1",
                logical_type="UTF8_STRING",
                expr=ColRefExpr(source_alias="ha", column_name="id"),
            )
        ],
    )
    draft = DraftVaultIR(
        project_id="p-3b",
        ontology_version="1.0",
        wave_number=1,
        hubs=[h_a, h_b],
        links=[lnk, hal],
        pits=[pit],
        bridges=[brg],
        business_rule_sats=[bv],
    )
    assert (
        build_stage3b_steiner_skeletons(
            DraftVaultIR(project_id="p-3b", ontology_version="1.0", wave_number=1, hubs=[h_a])
        )
        == []
    )
    assert build_stage3b_steiner_skeletons(draft)

    ont = _mk_ont("a", "b").model_copy(
        update={
            "relationships": [
                OntologyRelationship(
                    relationship_uri="urn:rel:ab",
                    relationship_name="a_b",
                    source_concept_uri="urn:c:a",
                    target_concept_uri="urn:c:b",
                    cardinality="MANY_TO_ONE",
                    target_link="lnk_ab",
                    grain_semantics="One b per a.",
                    description="Relationship between a and b.",
                )
            ]
        }
    )
    cq = CompetencyQuestionSpec(
        cq_id="CQ-REL-1",
        question_text="Check a-b link",
        anchor_concept_uri="urn:c:a",
        required_relationship_uris=["urn:rel:ab"],
    )
    cert_ir = CertifiedVaultIR(
        project_id="p-3b",
        ontology_version="1.0",
        wave_number=1,
        pit_bridges=[
            PitBridgeSpec(
                object_name="pit_cert_a",
                object_kind="PIT",
                root_hub="hub_a",
                target_satellites_or_links=["hub_b"],
                grain_cols=["hk_a", "snapshot_dts"],
            )
        ],
        business_rule_sats=[
            BusinessRuleSatSpec(
                sat_name=bv.sat_name,
                parent_name=bv.parent_name,
                parent_hk_col="hk_a",
                rule_id=bv.rule_id,
                inputs=bv.inputs,
                computed_fields=bv.computed_fields,
            )
        ],
    )
    skels = build_stage3b_steiner_skeletons(
        draft,
        certified_ir=cert_ir,
        ontology=ont,
        competency_questions=[cq],
        hop_limit=1,
        max_entities_per_turn=3,
    )
    assert skels

    mart = DraftMartViewSpec(mart_name="mart_ab", root_entity="hub_a")
    just = AntiPatternJustification(
        waiver_id="w1",
        rule_id="DV-AP-001",
        entity_name="hub_a",
        rationale="Reviewed justification for unit coverage.",
        actor="agent",
    )
    merged = merge_stage3b_patches(
        [
            Stage3BDraftPatch(
                pits=[pit],
                bridges=[brg],
                business_rule_sats=[bv],
                links=[lnk],
                information_marts=[mart],
                justifications=[just],
            )
        ]
    )
    updated, out_marts = apply_stage3b_patch(draft, merged)
    assert [m.mart_name for m in out_marts] == ["mart_ab"]
    assert updated.justifications and updated.pits and updated.bridges
