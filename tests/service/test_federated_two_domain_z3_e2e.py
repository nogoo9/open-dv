"""End-to-end 2-domain + Zone-3 consumer federation tests (CUJ 3 + CUJ 4, WP-1C.7)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from opendv.modeling._stage3b_z3 import Stage3BDraftPatch
from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessSatInputSpec,
    ColRefExpr,
    DraftBusinessRuleSatSpec,
    DraftMartViewSpec,
)
from opendv.models.conformance import (
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    PublishedDomainContract,
    WitnessVectorSpec,
)
from opendv.models.diagnostics import ClarificationQuestion, VerifierDiagnostic
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.ir_kernel import execute_hash_recipe
from opendv.models.json_hasher import dumps_jcs_bytes
from opendv.models.ontology import ConceptAttribute, ConceptTableBinding
from opendv.models.ontology_deltas import AddConcept
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftPitSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import HashRecipeSpec, IRField
from opendv.models.wire_dtos_discovery import (
    OntologyCommitReq,
    ProjectInitReq,
    RunStateResp,
    SourceAttachReq,
)
from opendv.models.wire_dtos_vault import (
    SemanticCriticVerdict,
    StorageTargetReq,
    VaultBuildReq,
)
from opendv.service.app_service import OpenDVService
from opendv.service.guided_translator import GuidedUxTranslator, contains_forbidden_jargon
from opendv.service.workflows._conformance_registry_io import (
    compute_contract_sha256,
    sign_logical_port,
)
from opendv.storage import ALL_TARGET_IDS, SQL_TARGET_IDS
from opendv.storage._readonly_sql_guard import validate_readonly_query_pack
from opendv.storage.dialects import get_dialect_profile
from opendv.storage.query_log_miner import mine_sql_query_logs
from tests.helpers import DeterministicMockHarness, InMemoryKeyringBackend, MockTurnScript

_URI_INST = "https://spec.edmcouncil.org/fibo/ontology/SEC/Instrument"
_URI_ISSUER = "https://spec.edmcouncil.org/fibo/ontology/FND/Issuer"
_URI_BOND = "https://spec.edmcouncil.org/fibo/ontology/SEC/LocalBond"


def _f(fid: int, name: str, ltype: Any, *, nullable: bool = False) -> IRField:
    return IRField(field_id=fid, name=name, logical_type=ltype, nullable=nullable, is_pii=False)


def _seed_sqlite(path: Path, ddl: str, inserts: list[str]) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(ddl)
        for sql in inserts:
            conn.execute(sql)
        conn.commit()
    finally:
        conn.close()


def _signed_published_contract(
    *,
    project_id: str,
    wave_number: int,
    epoch: int,
    hub_contracts: list[EnterpriseHubContractSpec],
    ports: list[LogicalPortContractSpec],
) -> PublishedDomainContract:
    signed_ports = [sign_logical_port(p) for p in ports]
    unsigned = PublishedDomainContract(
        project_id=project_id,
        wave_number=wave_number,
        contract_epoch=epoch,
        hub_contracts=hub_contracts,
        logical_ports=signed_ports,
        contract_sha256="0" * 64,
    )
    return unsigned.model_copy(
        update={"contract_sha256": compute_contract_sha256(unsigned.model_dump(mode="json"))}
    )


def _triage(table_id: str, col: str, ref: str) -> ColumnTriageEntry:
    return ColumnTriageEntry(table_id=table_id, col_name=col, disposition="MODELED", target_ref=ref)


def _build_equities_draft(source_id: str, table_id: str) -> DraftVaultIR:
    triage = [
        _triage(table_id, "isin", "hub_instrument.isin"),
        _triage(table_id, "mic", "hub_instrument.mic"),
        _triage(table_id, "ticker", "sat_eq_instrument.ticker"),
        _triage(table_id, "lot_size", "sat_eq_instrument.lot_size"),
    ]
    return DraftVaultIR(
        project_id="equities",
        ontology_version="0.0.0",
        wave_number=1,
        column_triage=triage,
        hubs=[
            DraftHubSpec(
                hub_name="hub_instrument",
                concept_uri=_URI_INST,
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        source_id=source_id,
                        table_id=table_id,
                        col_name="isin",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    ),
                    BusinessKeyPart(
                        source_id=source_id,
                        table_id=table_id,
                        col_name="mic",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"isin": "isin", "mic": "mic"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_eq_instrument",
                sat_kind="STANDARD",
                parent_name="hub_instrument",
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"ticker": "ticker", "lot_size": "lot_size"},
                    )
                ],
                attributes=[
                    DraftField(
                        name="ticker", logical_type="UTF8_STRING", nullable=True, is_pii=False
                    ),
                    DraftField(name="lot_size", logical_type="INT64", nullable=True, is_pii=False),
                ],
            )
        ],
    )


def _build_fixed_income_draft(
    source_id: str,
    table_id: str,
    mounts: list[Any],
) -> DraftVaultIR:
    triage = [
        _triage(table_id, "bond_id", "hub_fixedincome_bond.bond_id"),
        _triage(table_id, "isin", "hub_instrument.isin"),
        _triage(table_id, "mic", "hub_instrument.mic"),
        _triage(table_id, "issuer_lei", "hub_issuer.issuer_lei"),
        _triage(table_id, "coupon_bps", "sat_fi_bond.coupon_bps"),
    ]
    return DraftVaultIR(
        project_id="fixed_income",
        ontology_version="0.0.0",
        wave_number=1,
        column_triage=triage,
        mounted_contracts=mounts,
        hubs=[
            DraftHubSpec(
                hub_name="hub_instrument",
                concept_uri=_URI_INST,
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        source_id=source_id,
                        table_id=table_id,
                        col_name="isin",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    ),
                    BusinessKeyPart(
                        source_id=source_id,
                        table_id=table_id,
                        col_name="mic",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"isin": "isin", "mic": "mic"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_fixedincome_bond",
                concept_uri=_URI_BOND,
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(
                        source_id=source_id,
                        table_id=table_id,
                        col_name="bond_id",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="FI",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"bond_id": "bond_id"},
                    )
                ],
            ),
            DraftHubSpec(
                hub_name="hub_issuer",
                concept_uri=_URI_ISSUER,
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        source_id=source_id,
                        table_id=table_id,
                        col_name="issuer_lei",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="FI",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"issuer_lei": "issuer_lei"},
                    )
                ],
            ),
        ],
        links=[
            DraftLinkSpec(
                link_name="sal_instrument_bond",
                link_kind="SAME_AS",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_instrument",
                        role_name="enterprise_inst",
                        source_col_names=["isin", "mic"],
                        fk_col_name="hk_instrument",
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_fixedincome_bond",
                        role_name="local_bond",
                        source_col_names=["bond_id"],
                        fk_col_name="hk_fixedincome_bond",
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"isin": "isin", "mic": "mic", "bond_id": "bond_id"},
                    )
                ],
            ),
            DraftLinkSpec(
                link_name="lnk_bond_issuer",
                link_kind="STANDARD",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_fixedincome_bond",
                        role_name="bond",
                        source_col_names=["bond_id"],
                        fk_col_name="hk_fixedincome_bond",
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_issuer",
                        role_name="issuer",
                        source_col_names=["issuer_lei"],
                        fk_col_name="hk_issuer",
                    ),
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"bond_id": "bond_id", "issuer_lei": "issuer_lei"},
                    )
                ],
            ),
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_fi_bond",
                sat_kind="STANDARD",
                parent_name="hub_fixedincome_bond",
                source_bindings=[
                    DraftSourceBinding(
                        source_id=source_id,
                        table_id=table_id,
                        col_mappings={"coupon_bps": "coupon_bps"},
                    )
                ],
                attributes=[
                    DraftField(name="coupon_bps", logical_type="INT64", nullable=True, is_pii=False)
                ],
            )
        ],
    )


def _build_z3_patch() -> Stage3BDraftPatch:
    return Stage3BDraftPatch(
        pits=[
            DraftPitSpec(
                pit_name="pit_instrument_snap",
                root_entity="hub_instrument",
                target_satellites=["vw_port_equities_instrument"],
            )
        ],
        business_rule_sats=[
            DraftBusinessRuleSatSpec(
                sat_name="bv_sat_issuer_exposure",
                parent_name="hub_instrument",
                rule_id="EXP_001",
                inputs=[
                    BusinessSatInputSpec(
                        alias="h", entity_name="hub_instrument", join_kind="ANCHOR"
                    ),
                    BusinessSatInputSpec(
                        alias="p", entity_name="vw_port_equities_instrument", join_kind="LEFT"
                    ),
                ],
                computed_fields=[
                    BusinessComputedFieldSpec(
                        name="port_ticker",
                        logical_type="UTF8_STRING",
                        nullable=True,
                        expr=ColRefExpr(source_alias="p", column_name="ticker"),
                    )
                ],
            )
        ],
        information_marts=[
            DraftMartViewSpec(
                mart_name="vw_risk_exposure",
                zone_id="Z4",
                root_entity="hub_instrument",
                joined_entities=["vw_port_equities_instrument"],
                select_exprs={
                    "hk_instrument": "hub_instrument.hk_instrument",
                    "ticker": "vw_port_equities_instrument.ticker",
                },
            )
        ],
    )


@pytest.mark.asyncio
async def test_federated_two_domain_and_z3_consumer_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CUJ 3 + CUJ 4 E2E: Equities + FixedIncome -> Conformance Registry -> AssetRisk Z3 + 11 targets."""
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))

    eq_db = ws / "equities.sqlite"
    _seed_sqlite(
        eq_db,
        "CREATE TABLE eq_instruments (isin TEXT PRIMARY KEY, mic TEXT, ticker TEXT, lot_size INT)",
        ["INSERT INTO eq_instruments VALUES ('US0378331005', 'XNAS', 'AAPL', 100)"],
    )
    fi_db = ws / "fixed_income.sqlite"
    _seed_sqlite(
        fi_db,
        "CREATE TABLE fi_bonds (bond_id TEXT PRIMARY KEY, isin TEXT, mic TEXT, issuer_lei TEXT, coupon_bps INT)",
        ["INSERT INTO fi_bonds VALUES ('BOND-1', 'US0378331005', 'XNAS', 'LEI-APPLE', 425)"],
    )

    drafts_by_proj: dict[str, DraftVaultIR] = {}
    z3_calls: list[tuple[str, str]] = []

    def _select_turn(req: Any) -> MockTurnScript:
        schema_name = req.output_schema.__name__ if req.output_schema else ""
        if req.agent_id == "dv-semantic-critic":
            return MockTurnScript(
                structured_output=SemanticCriticVerdict(
                    score=96, findings=[], accepted_waiver_ids=[]
                )
            )
        if req.agent_id == "dv-horizon-critic":
            return MockTurnScript(
                structured_output={
                    "score": 94,
                    "classification": "REASONABLY_STABLE",
                    "absorbed_natively": [],
                    "bucket_a_ops": [],
                    "bucket_b_questions": [],
                    "bucket_c_watchlist": [],
                }
            )
        if schema_name == "Stage3BDraftPatch":
            z3_calls.append((req.metadata.get("stage", ""), schema_name))
            if "fixed_income" in req.prompt:
                return MockTurnScript(structured_output=Stage3BDraftPatch())
            return MockTurnScript(structured_output=_build_z3_patch())
        pid = "fixed_income" if "fixed_income" in req.prompt else "equities"
        z3_calls.append(("stage3a", schema_name))
        return MockTurnScript(structured_output=drafts_by_proj[pid])

    svc = OpenDVService(
        ws,
        state_dir=state_dir,
        keyring_backend=InMemoryKeyringBackend(),
        harness=DeterministicMockHarness(selector=_select_turn),
    )
    try:
        # 1. Registry init + path-traversal & LOOPBACK_ORIGIN_FORBIDDEN negative checks.
        reg_dir = ws / "conformance_registry"
        svc.init_conformance_registry(reg_dir)
        with pytest.raises(OpenDVError) as exc_esc:
            svc.init_conformance_registry(outside / "escaped_reg")
        assert exc_esc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        with pytest.raises(OpenDVError) as exc_rem:
            svc.init_conformance_registry(reg_dir, is_remote_request=True)
        assert exc_rem.value.error_code == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN

        # 2. Equities domain builds/seals hub_instrument, proposes to registry, exports .opendv.zip.
        svc.init_project(ProjectInitReq(project_id="equities", domain_namespace="equities"))
        eq_src = svc.attach_source(
            "equities", SourceAttachReq(kind="sqlite", uri_or_filename="equities.sqlite")
        )
        eq_tbl = svc.list_tables_index("equities")[0]
        eq_base = svc.project_service.get_project_view("equities").waves[-1].ontology_rev_id
        assert eq_base is not None
        svc.commit_ontology(
            "equities",
            OntologyCommitReq(
                base_revision_id=eq_base,
                operations=[
                    AddConcept(
                        op_id="op_eq_inst",
                        concept_uri=_URI_INST,
                        concept_name="Instrument",
                        description="Enterprise instrument",
                        key_authority_tier="TIER_1_GLOBAL_STANDARD",
                        attributes=[
                            ConceptAttribute(
                                name="ticker",
                                logical_type="UTF8_STRING",
                                sql_type_hint="TEXT",
                                nullable=True,
                                is_business_key=False,
                                is_pii=False,
                            ),
                            ConceptAttribute(
                                name="lot_size",
                                logical_type="INT64",
                                sql_type_hint="INT",
                                nullable=True,
                                is_business_key=False,
                                is_pii=False,
                            ),
                        ],
                        table_bindings=[
                            ConceptTableBinding(
                                source_id=eq_src.source_id,
                                table_id=eq_tbl.table_id,
                                col_name="isin",
                            ),
                            ConceptTableBinding(
                                source_id=eq_src.source_id,
                                table_id=eq_tbl.table_id,
                                col_name="mic",
                            ),
                            ConceptTableBinding(
                                source_id=eq_src.source_id,
                                table_id=eq_tbl.table_id,
                                col_name="ticker",
                                attribute_name="ticker",
                            ),
                            ConceptTableBinding(
                                source_id=eq_src.source_id,
                                table_id=eq_tbl.table_id,
                                col_name="lot_size",
                                attribute_name="lot_size",
                            ),
                        ],
                        rationale="Seed Equities instrument concept",
                    )
                ],
                rationale="Wave 1 Equities ontology",
                low_confidence_grounding_waiver=True,
                grounding_rationale="Approved test fixture binding",
            ),
        )
        drafts_by_proj["equities"] = _build_equities_draft(eq_src.source_id, eq_tbl.table_id)
        eq_run = await svc.build_vault("equities", VaultBuildReq(policy="balanced"))
        assert eq_run.status == "COMPLETED"
        svc.seal_wave("equities")

        svc.propose_conformance_from_project(
            reg_dir, "equities", hub_name="hub_instrument", target_schema_hint="core_eq"
        )
        # Publish epoch 2 with WitnessVectorSpec + LogicalPortContractSpec for AssetRisk Z3.
        port_eq = sign_logical_port(
            LogicalPortContractSpec(
                port_view_name="vw_port_equities_instrument",
                upstream_project_id="equities",
                upstream_wave_number=1,
                entity_name="hub_instrument",
                parent_hk_col="hk_instrument",
                exposed_fields=[
                    _f(1, "ticker", "UTF8_STRING", nullable=True),
                    _f(2, "lot_size", "INT64", nullable=True),
                ],
                contract_sha256="",
            )
        )
        eq_recipe = HashRecipeSpec(
            target_col="hk_instrument",
            recipe_kind="HUB_HK",
            bkcc_literal="GLOBAL",
            source_columns=["isin", "mic"],
            key_columns=["isin", "mic"],
            sort_alphabetically=False,
        )
        eq_witness = WitnessVectorSpec(
            inputs={"isin": "US0378331005", "mic": "XNAS"},
            expected_hk_hex=execute_hash_recipe(
                eq_recipe, {"isin": "US0378331005", "mic": "XNAS"}, key_tier="TIER_1_GLOBAL_STANDARD"
            ),
        )
        hc_eq_v2 = EnterpriseHubContractSpec(
            hub_name="hub_instrument",
            concept_uri=_URI_INST,
            glossary_term=GlossaryTermSpec(
                label="Instrument", definition="Enterprise tradable security."
            ),
            contract_epoch=2,
            grain_lock=LockedHubGrainSpec(
                canonical_bk_tuple=("isin", "mic"),
                key_tier="TIER_1_GLOBAL_STANDARD",
                bk_types={"isin": "UTF8_STRING", "mic": "UTF8_STRING"},
            ),
            hash_recipe=eq_recipe,
            witness_vectors=[eq_witness],
            exported_ports=[port_eq],
            owner_project_id="equities",
            target_schema_hint="core_eq",
            status="ACTIVE",
        )
        svc.publish_conformance_contract(reg_dir, hc_eq_v2)
        assert svc.verify_conformance_registry(reg_dir)["valid"] is True

        eq_bundle = ws / "equities.core.opendv.zip"
        svc.export_bundle("equities", output_path=eq_bundle)
        assert eq_bundle.is_file()

        # 3. FixedIncome attaches source, mounts Equities as HUB_FEEDER, reconciles TIER_3->sal_*.
        svc.init_project(ProjectInitReq(project_id="fixed_income", domain_namespace="fixed_income"))
        fi_src = svc.attach_source(
            "fixed_income", SourceAttachReq(kind="sqlite", uri_or_filename="fixed_income.sqlite")
        )
        fi_tbl = svc.list_tables_index("fixed_income")[0]
        svc.snapshot_conformance_registry("fixed_income", reg_dir)
        fi_mounts = svc.mount_conformance_contract(
            "fixed_income", role="HUB_FEEDER", from_bundle=eq_bundle
        )
        assert fi_mounts[0].mount_role == "HUB_FEEDER"

        fi_base = svc.project_service.get_project_view("fixed_income").waves[-1].ontology_rev_id
        assert fi_base is not None
        svc.commit_ontology(
            "fixed_income",
            OntologyCommitReq(
                base_revision_id=fi_base,
                operations=[
                    AddConcept(
                        op_id="op_fi_inst",
                        concept_uri=_URI_INST,
                        concept_name="Instrument",
                        description="Enterprise instrument",
                        key_authority_tier="TIER_1_GLOBAL_STANDARD",
                        table_bindings=[
                            ConceptTableBinding(
                                source_id=fi_src.source_id,
                                table_id=fi_tbl.table_id,
                                col_name="isin",
                            ),
                            ConceptTableBinding(
                                source_id=fi_src.source_id,
                                table_id=fi_tbl.table_id,
                                col_name="mic",
                            ),
                        ],
                        rationale="Shared instrument feeder binding",
                    ),
                    AddConcept(
                        op_id="op_fi_bond",
                        concept_uri=_URI_BOND,
                        concept_name="FixedincomeBond",
                        description="Fixed income local bond",
                        key_authority_tier="TIER_3_LOCAL_SCOPED",
                        attributes=[
                            ConceptAttribute(
                                name="coupon_bps",
                                logical_type="INT64",
                                sql_type_hint="INT",
                                nullable=True,
                                is_business_key=False,
                                is_pii=False,
                            )
                        ],
                        table_bindings=[
                            ConceptTableBinding(
                                source_id=fi_src.source_id,
                                table_id=fi_tbl.table_id,
                                col_name="bond_id",
                            ),
                            ConceptTableBinding(
                                source_id=fi_src.source_id,
                                table_id=fi_tbl.table_id,
                                col_name="coupon_bps",
                                attribute_name="coupon_bps",
                            ),
                        ],
                        rationale="Local TIER_3 bond concept",
                    ),
                    AddConcept(
                        op_id="op_fi_issuer",
                        concept_uri=_URI_ISSUER,
                        concept_name="Issuer",
                        description="Legal issuer",
                        key_authority_tier="TIER_2_ENTERPRISE_SOR",
                        table_bindings=[
                            ConceptTableBinding(
                                source_id=fi_src.source_id,
                                table_id=fi_tbl.table_id,
                                col_name="issuer_lei",
                            )
                        ],
                        rationale="Issuer concept",
                    ),
                ],
                rationale="Wave 1 FixedIncome ontology",
                low_confidence_grounding_waiver=True,
                grounding_rationale="Approved test fixture bindings",
            ),
        )
        from opendv.service.workflows._vault_conformance import load_conformance_and_mounts

        fi_view = svc.project_service.get_project_view("fixed_income")
        fi_wave = next(w for w in fi_view.waves if w.wave_id == fi_view.open_wave_id)
        _, fi_mount_specs, _ = load_conformance_and_mounts(
            svc.project_service, "fixed_income", fi_wave
        )
        drafts_by_proj["fixed_income"] = _build_fixed_income_draft(
            fi_src.source_id, fi_tbl.table_id, fi_mount_specs
        )
        fi_run = await svc.build_vault("fixed_income", VaultBuildReq(policy="balanced"))
        assert fi_run.status == "COMPLETED"
        svc.seal_wave("fixed_income")
        svc.propose_conformance_from_project(
            reg_dir, "fixed_income", hub_name="hub_issuer", target_schema_hint="core_fi"
        )

        # Verify HUB_FEEDER + sal_* + 00_mounted_stubs_local_only.sql on duckdb_local only.
        fi_bundles = svc.compile_all_targets("fixed_income")
        assert len(fi_bundles) == len(ALL_TARGET_IDS)
        for tb in fi_bundles:
            rels = {a.relpath for a in tb.artifacts}
            if tb.target_id == "duckdb_local":
                assert "00_mounted_stubs_local_only.sql" in rels
            else:
                assert "00_mounted_stubs_local_only.sql" not in rels
            if tb.target_id in SQL_TARGET_IDS:
                assert "dml/hub_instrument__feeder_fixed_income.sql" in rels
                ddl_b, _ = svc.read_target_file(
                    "fixed_income", tb.target_id, "ddl/full_schema_w1.sql"
                )
                assert "CREATE TABLE IF NOT EXISTS raw_vault.hub_instrument" not in ddl_b.decode(
                    "utf-8"
                )

        # Write signed PublishedDomainContract JSON for FixedIncome (hub_issuer + vw_port_fi_issuer).
        fi_recipe = HashRecipeSpec(
            target_col="hk_issuer",
            recipe_kind="HUB_HK",
            bkcc_literal="FI",
            source_columns=["issuer_lei"],
            key_columns=["issuer_lei"],
            sort_alphabetically=False,
        )
        port_fi = sign_logical_port(
            LogicalPortContractSpec(
                port_view_name="vw_port_fi_issuer",
                upstream_project_id="fixed_income",
                upstream_wave_number=1,
                entity_name="hub_issuer",
                parent_hk_col="hk_issuer",
                exposed_fields=[_f(1, "coupon_bps", "INT64", nullable=True)],
                contract_sha256="",
            )
        )
        hc_fi = EnterpriseHubContractSpec(
            hub_name="hub_issuer",
            concept_uri=_URI_ISSUER,
            glossary_term=GlossaryTermSpec(label="Issuer", definition="Fixed income legal issuer."),
            contract_epoch=1,
            grain_lock=LockedHubGrainSpec(
                canonical_bk_tuple=("issuer_lei",),
                key_tier="TIER_2_ENTERPRISE_SOR",
                bk_types={"issuer_lei": "UTF8_STRING"},
            ),
            hash_recipe=fi_recipe,
            exported_ports=[port_fi],
            owner_project_id="fixed_income",
            target_schema_hint="core_fi",
            status="ACTIVE",
        )
        fi_contract = _signed_published_contract(
            project_id="fixed_income",
            wave_number=1,
            epoch=1,
            hub_contracts=[hc_fi],
            ports=[port_fi],
        )
        fi_contract_path = ws / "fixed_income_contract.json"
        fi_contract_path.write_bytes(dumps_jcs_bytes(fi_contract.model_dump(mode="json")))

        # 4. AssetRisk Zone-3 consumer (0 raw tables) mounts Equities (.opendv.zip + upgrade)
        #    and FixedIncome (JSON), runs Stage 3B bypassing Stage 3A, compiles 11 targets + DuckDB.
        svc.init_project(ProjectInitReq(project_id="assetrisk_bv", domain_namespace="risk"))
        assert svc.list_sources("assetrisk_bv") == []
        svc.mount_conformance_contract(
            "assetrisk_bv", role="EXTERNAL_READ_ONLY", from_bundle=eq_bundle
        )
        svc.upgrade_mounted_contract(
            "assetrisk_bv", entity_name="hub_instrument", registry_path=reg_dir
        )
        svc.mount_conformance_contract(
            "assetrisk_bv", role="EXTERNAL_READ_ONLY", contract_file=fi_contract_path
        )
        ar_base = svc.project_service.get_project_view("assetrisk_bv").waves[-1].ontology_rev_id
        assert ar_base is not None
        svc.commit_ontology(
            "assetrisk_bv",
            OntologyCommitReq(
                base_revision_id=ar_base,
                operations=[
                    AddConcept(
                        op_id="op_ar_inst",
                        concept_uri=_URI_INST,
                        concept_name="Instrument",
                        description="Mounted instrument concept",
                        key_authority_tier="TIER_1_GLOBAL_STANDARD",
                        rationale="Zone-3 consumer concept",
                    ),
                ],
                rationale="AssetRisk Zone-3 ontology",
                low_confidence_grounding_waiver=True,
                grounding_rationale="Mounted Zone-3 consumer ontology",
            ),
        )
        z3_calls.clear()
        ar_run = await svc.build_vault("assetrisk_bv", VaultBuildReq(policy="balanced"))
        assert ar_run.status == "COMPLETED"
        # Stage 3A bypassed on 0 raw tables; Stage 3B synthesized Z3/Z4 entities directly.
        assert z3_calls
        assert all(s == "stage3b_zone3" and n == "Stage3BDraftPatch" for s, n in z3_calls)
        ar_ir = svc.get_vault_ir("assetrisk_bv")
        assert {m.entity_name for m in ar_ir.mounted_contracts} == {
            "hub_instrument",
            "hub_issuer",
        }
        assert all(m.mount_role == "EXTERNAL_READ_ONLY" for m in ar_ir.mounted_contracts)
        assert any(bv.sat_name == "bv_sat_issuer_exposure" for bv in ar_ir.business_rule_sats)
        assert any(mv.view_name == "vw_risk_exposure" for mv in ar_ir.information_marts)

        # Compile across all 11 targets with include_estate_tests=True and validate SQL packs.
        ar_bundles = svc.compile_all_targets("assetrisk_bv", include_estate_tests=True)
        assert len(ar_bundles) == len(ALL_TARGET_IDS)
        for tb in ar_bundles:
            rels = {a.relpath for a in tb.artifacts}
            assert "ports/vw_port_equities_instrument.port.json" in rels
            assert "ports/vw_port_fi_issuer.port.json" in rels
            if tb.target_id == "duckdb_local":
                assert "00_mounted_stubs_local_only.sql" in rels
            else:
                assert "00_mounted_stubs_local_only.sql" not in rels
            if tb.target_id in SQL_TARGET_IDS:
                assert not any("__feeder_" in r for r in rels)
                assert "verification/estate_verification_pack.sql" in rels
                pack_bytes, _ = svc.read_target_file(
                    "assetrisk_bv", tb.target_id, "verification/estate_verification_pack.sql"
                )
                validate_readonly_query_pack(
                    pack_bytes.decode("utf-8"),
                    dialect=get_dialect_profile(tb.target_id).sqlglot_dialect,
                )
            elif tb.target_id == "dbt":
                assert "models/mounted_upstream/schema.yml" in rels
                assert "verification/estate_schema_tests.yml" in rels
                bv_bytes, _ = svc.read_target_file(
                    "assetrisk_bv", "dbt", "models/Z3_business_vault/bv_sat_issuer_exposure.sql"
                )
                assert "{{ source(" in bv_bytes.decode("utf-8")

        mig = svc.migrate_target(
            "assetrisk_bv",
            StorageTargetReq(target_id="duckdb_local"),
            include_estate_tests=True,
            execute_estate_tests=True,
            full_rebuild=True,
        )
        assert mig.verified is True
        est_res = svc.run_estate_tests(
            "assetrisk_bv", target_id="duckdb_local", execute_estate_tests=True
        )
        assert est_res["executed"] is True
        assert est_res["proof_scope"] == "ESTATE_WAREHOUSE_PUSHDOWN"

        # 5. Conformance Guided UX FORBIDDEN_GUIDED_JARGON check + QueryLogMiner fail-closed AST check.
        guided = GuidedUxTranslator().translate_run_view(
            RunStateResp(
                run_id="r-conf-guided",
                project_id="assetrisk_bv",
                step="step6",
                status="HOLD_CHECKPOINTED",
                phase="cegar_v5",
                attempt=1,
                budget_turns_used=1,
                budget_tokens_used=100,
                pending_questions=[
                    ClarificationQuestion(
                        question_id="q_conf_1",
                        concept_name="Instrument",
                        title="Confirm upstream instrument interface alignment",
                        prompt="Keep upstream instrument identifier alignment for risk exposure?",
                        sample_rows=["US0378331005 / XNAS"],
                        impact_if_locked="Pins downstream exposure rollups to upstream identifier.",
                        recommended_answer="keep_aligned",
                        scope_entities=["hub_instrument"],
                    )
                ],
            ),
            diagnostics=[
                VerifierDiagnostic(
                    gate="V5",
                    rule_id="DV-CONF-004",
                    severity="BLOCKER",
                    entity_name="hub_instrument",
                    waivable=False,
                    message="Mounted port vw_port_equities_instrument superseded.",
                )
            ],
        )
        plain_texts = [
            guided.headline,
            *guided.steps_summary,
            guided.readiness_brief.confidence_summary,
            *guided.readiness_brief.plain_highlights,
            *guided.readiness_brief.watchlist,
            *guided.readiness_brief.blocked_reasons,
            *(
                txt
                for c in guided.decision_cards
                for txt in (
                    c.title,
                    c.plain_summary,
                    c.why_it_matters,
                    c.lock_in_option_label,
                    c.flexible_option_label,
                    *c.sample_evidence,
                    *(
                        o
                        for opt in c.options
                        for o in (opt.label, opt.description, opt.implications)
                    ),
                )
            ),
        ]
        assert all(not contains_forbidden_jargon(t) for t in plain_texts)
        assert guided.technical_drawer["diagnostic_codes"] == ["V5:DV-CONF-004:hub_instrument"]

        t_eq = TableProfile(
            table_id="s1:eq_instruments",
            table_name="eq_instruments",
            row_count_est=1,
            columns=[
                ColumnProfile(
                    col_name="isin",
                    sql_type="TEXT",
                    nullable=False,
                    is_pk=True,
                    distinct_count_est=1,
                    null_ratio=0.0,
                )
            ],
        )
        t_fi = TableProfile(
            table_id="s2:fi_bonds",
            table_name="fi_bonds",
            row_count_est=1,
            columns=[
                ColumnProfile(
                    col_name="isin",
                    sql_type="TEXT",
                    nullable=False,
                    is_pk=False,
                    distinct_count_est=1,
                    null_ratio=0.0,
                )
            ],
        )
        mined = mine_sql_query_logs(
            [
                "SELECT FROM ((((",
                "EXECUTE IMMEDIATE 'DROP TABLE eq_instruments'",
                "-- SELECT * FROM eq_instruments",
                "SELECT a.isin FROM eq_instruments a JOIN fi_bonds b ON a.isin = b.isin",
            ],
            [t_eq, t_fi],
            source_id="ql_fed",
        )
        assert mined.parsed_query_count == 1
        assert mined.skipped_query_count == 3
        assert len(mined.join_hints) == 1
    finally:
        svc.close()
