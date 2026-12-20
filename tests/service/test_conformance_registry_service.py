"""Zero-mock service tests for WP-1C.4 (Item 41): registry, mounts, explain-scope, Step 7."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from pathlib import Path

import duckdb
import pytest

from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
)
from opendv.models.conformance import (
    DomainOwnershipContractSpec,
    EnterpriseCrosswalkContractSpec,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    PublishedDomainContract,
    WitnessVectorSpec,
)
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    MOUNTED_EPOCH_SUPERSEDED,
    ErrorCode,
    OpenDVError,
)
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding import GroundingPolicy, OntologyGroundReq
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.json_hasher import dumps_jcs_bytes, sha256_jcs
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    WaveMutation,
)
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import BusinessKeyPart, DraftField, LinkParticipantSpec
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LoadSemanticsSpec,
    PhysicalLayoutHints,
    PitBridgeSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.models.wire_dtos_discovery import ProjectInitReq, SourceAttachReq
from opendv.models.wire_dtos_vault import MountedEpochDiff, StorageCompileReq, StorageTargetReq
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._conformance_registry_io import (
    build_published_contract_from_ir,
    compute_contract_sha256,
    sign_logical_port,
    validate_contract_filename_stem,
    verify_published_contract_digest,
)
from opendv.service.workflows._discovery_wave_ops import open_and_commit_governed_wave
from opendv.service.workflows._vault_provenance import compute_wave_input_provenance
from opendv.storage._readonly_sql_guard import validate_readonly_query_pack
from opendv.storage.sql_compiler.dialect_hashing import compile_hash_recipe_sql


def _compute_real_hk_hex(recipe: HashRecipeSpec, inputs: dict[str, str]) -> str:
    cols = ", ".join(f"'{v.replace(chr(39), chr(39)*2)}' AS \"{k}\"" for k, v in inputs.items())
    expr = compile_hash_recipe_sql(recipe, dialect="duckdb")
    conn = duckdb.connect(":memory:")
    try:
        row = conn.execute(f"SELECT LOWER(HEX({expr})) FROM (SELECT {cols}) AS _s").fetchone()
        assert row is not None and isinstance(row[0], str)
        return row[0]
    finally:
        conn.close()


def _instrument_recipe() -> HashRecipeSpec:
    return HashRecipeSpec(
        target_col="hk_instrument",
        recipe_kind="HUB_HK",
        bkcc_literal="EQ",
        source_columns=["isin"],
        sort_alphabetically=False,
        key_columns=["isin"],
    )


def _hub_contract(
    hub_name: str = "hub_instrument",
    *,
    epoch: int = 1,
    owner: str = "equities",
    status: str = "ACTIVE",
    bk_col: str = "isin",
    bkcc: str = "EQ",
    ports: list[LogicalPortContractSpec] | None = None,
    with_witness: bool = True,
) -> EnterpriseHubContractSpec:
    recipe = HashRecipeSpec(
        target_col=f"hk_{hub_name.removeprefix('hub_')}",
        recipe_kind="HUB_HK",
        bkcc_literal=bkcc,
        source_columns=[bk_col],
        sort_alphabetically=False,
        key_columns=[bk_col],
    )
    vectors = (
        [
            WitnessVectorSpec(
                inputs={bk_col: "US0378331005"},
                bkcc_literal=bkcc,
                expected_hk_hex=_compute_real_hk_hex(recipe, {bk_col: "US0378331005"}),
            )
        ]
        if with_witness
        else []
    )
    return EnterpriseHubContractSpec(
        hub_name=hub_name,
        concept_uri=f"https://spec.edmcouncil.org/fibo/ontology/SEC/{hub_name}",
        glossary_term=GlossaryTermSpec(
            label="Financial Instrument",
            definition="Tradable security identifier.",
            aliases=["security", "isin"],
            kind="entity",
        ),
        contract_epoch=epoch,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=(bk_col,),
            key_tier="TIER_2_ENTERPRISE_SOR",
            bk_types={bk_col: "UTF8_STRING"},
        ),
        hash_recipe=recipe,
        witness_vectors=vectors,
        exported_ports=ports or [],
        owner_project_id=owner,
        target_schema_hint="vault_core",
        status=status,  # type: ignore[arg-type]
    )


def _f(
    field_id: int,
    name: str,
    ltype: str,
    *,
    nullable: bool = False,
    is_pii: bool = False,
) -> IRField:
    return IRField(
        field_id=field_id,
        name=name,
        logical_type=ltype,  # type: ignore[arg-type]
        nullable=nullable,
        is_pii=is_pii,
    )


def _make_sample_ir(
    project_id: str,
    *,
    source_id: str = "src_1",
    t_inst_id: str = "t_inst",
    t_bond_id: str = "t_bond",
    wave: int = 1,
    with_z3: bool = True,
) -> CertifiedVaultIR:
    recipe = _instrument_recipe()
    bond_recipe = HashRecipeSpec(
        target_col="hk_bond",
        recipe_kind="HUB_HK",
        bkcc_literal="FI",
        source_columns=["bond_id"],
        sort_alphabetically=False,
        key_columns=["bond_id"],
    )
    sat_recipe = HashRecipeSpec(
        target_col="hd_instrument_main",
        recipe_kind="SAT_HASH_DIFF",
        source_columns=["ticker"],
        sort_alphabetically=True,
    )
    hints_inst = PhysicalLayoutHints(cluster_by_cols=["hk_instrument"])
    hints_bond = PhysicalLayoutHints(cluster_by_cols=["hk_bond"])
    hints_sal = PhysicalLayoutHints(cluster_by_cols=["hk_sal_instrument"])
    hub = CertifiedHubSpec(
        hub_name="hub_instrument",
        concept_uri="https://spec.edmcouncil.org/fibo/ontology/SEC/hub_instrument",
        key_tier="TIER_2_ENTERPRISE_SOR",
        business_keys=[
            BusinessKeyPart(
                source_id=source_id,
                table_id=t_inst_id,
                col_name="isin",
                key_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_value="EQ",
            )
        ],
        hash_recipe=recipe,
        source_bindings=[
            SourceBindingSpec(
                source_id=source_id,
                table_id=t_inst_id,
                col_mappings={"isin": "isin"},
                hash_recipe=recipe,
            )
        ],
        columns=[
            _f(1, "hk_instrument", "FIXED_BINARY_32"),
            _f(2, "isin", "UTF8_STRING"),
            _f(3, "load_dts", "TIMESTAMP_UTC_US"),
            _f(4, "rec_src", "UTF8_STRING"),
        ],
        physical_hints=hints_inst,
    )
    hub_b = CertifiedHubSpec(
        hub_name="hub_bond",
        concept_uri="https://spec.edmcouncil.org/fibo/ontology/SEC/hub_bond",
        key_tier="TIER_3_LOCAL_SCOPED",
        business_keys=[
            BusinessKeyPart(
                source_id=source_id,
                table_id=t_bond_id,
                col_name="bond_id",
                key_tier="TIER_3_LOCAL_SCOPED",
                bkcc_value="FI",
            )
        ],
        hash_recipe=bond_recipe,
        source_bindings=[
            SourceBindingSpec(
                source_id=source_id,
                table_id=t_bond_id,
                col_mappings={"bond_id": "bond_id"},
                hash_recipe=bond_recipe,
            )
        ],
        columns=[
            _f(1, "hk_bond", "FIXED_BINARY_32"),
            _f(2, "bond_id", "UTF8_STRING"),
            _f(3, "load_dts", "TIMESTAMP_UTC_US"),
            _f(4, "rec_src", "UTF8_STRING"),
        ],
        physical_hints=hints_bond,
    )
    sat = CertifiedSatelliteSpec(
        sat_name="sat_instrument_main",
        parent_name="hub_instrument",
        source_id=source_id,
        source_table_id=t_inst_id,
        sat_kind="STANDARD",
        attributes=[DraftField(name="ticker", logical_type="UTF8_STRING", nullable=True, is_pii=False)],
        source_bindings=[
            SourceBindingSpec(
                source_id=source_id,
                table_id=t_inst_id,
                col_mappings={"isin": "isin", "ticker": "ticker"},
                hash_recipe=sat_recipe,
            )
        ],
        hash_recipe=sat_recipe,
        columns=[
            _f(1, "hk_instrument", "FIXED_BINARY_32"),
            _f(2, "load_dts", "TIMESTAMP_UTC_US"),
            _f(3, "hash_diff", "FIXED_BINARY_32"),
            _f(4, "ticker", "UTF8_STRING", nullable=True),
            _f(5, "rec_src", "UTF8_STRING"),
        ],
        physical_hints=hints_inst,
    )
    sal = CertifiedLinkSpec(
        link_name="sal_instrument",
        link_kind="SAME_AS",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_instrument",
                role_name="primary",
                source_col_names=["isin"],
                fk_col_name="hk_instrument",
            ),
            LinkParticipantSpec(
                hub_name="hub_bond",
                role_name="alias",
                source_col_names=["bond_id"],
                fk_col_name="hk_bond",
            ),
        ],
        hash_recipe=HashRecipeSpec(
            target_col="hk_sal_instrument",
            recipe_kind="LINK_HK",
            source_columns=["hk_instrument", "hk_bond"],
            sort_alphabetically=False,
        ),
        load_semantics=LoadSemanticsSpec(source_table_id=t_inst_id),
        columns=[
            _f(1, "hk_sal_instrument", "FIXED_BINARY_32"),
            _f(2, "hk_instrument", "FIXED_BINARY_32"),
            _f(3, "hk_bond", "FIXED_BINARY_32"),
            _f(4, "load_dts", "TIMESTAMP_UTC_US"),
            _f(5, "rec_src", "UTF8_STRING"),
        ],
        physical_hints=hints_sal,
    )
    pits = (
        [
            PitBridgeSpec(
                object_name="pit_instrument",
                object_kind="PIT",
                root_hub="hub_instrument",
                target_satellites_or_links=["sat_instrument_main"],
                grain_cols=["hk_instrument", "snapshot_dts"],
            )
        ]
        if with_z3
        else []
    )
    bvs = (
        [
            BusinessRuleSatSpec(
                sat_name="bv_sat_instrument_flag",
                parent_name="hub_instrument",
                parent_hk_col="hk_instrument",
                rule_id="BR-INST-01",
                inputs=[
                    BusinessSatInputSpec(
                        alias="h",
                        entity_name="hub_instrument",
                        join_kind="ANCHOR",
                    ),
                    BusinessSatInputSpec(
                        alias="s",
                        entity_name="sat_instrument_main",
                        join_kind="LEFT",
                        join_on_hk_col="hk_instrument",
                    ),
                ],
                computed_fields=[
                    BusinessComputedFieldSpec(
                        name="ticker_copy",
                        logical_type="UTF8_STRING",
                        expr=ColRefExpr(source_alias="s", column_name="ticker"),
                    )
                ],
                columns=[
                    _f(1, "hk_instrument", "FIXED_BINARY_32"),
                    _f(2, "load_dts", "TIMESTAMP_UTC_US"),
                    _f(3, "hash_diff", "FIXED_BINARY_32"),
                    _f(4, "ticker_copy", "UTF8_STRING", nullable=True),
                    _f(5, "rec_src", "UTF8_STRING"),
                ],
                rationale="Expose latest instrument ticker via BV rule satellite.",
            )
        ]
        if with_z3
        else []
    )
    port = sign_logical_port(
        LogicalPortContractSpec(
            port_view_name="vw_port_equities_instrument",
            upstream_project_id=project_id,
            upstream_wave_number=wave,
            entity_name="hub_instrument",
            parent_hk_col="hk_instrument",
            exposed_fields=[_f(1, "ticker", "UTF8_STRING", nullable=True)],
            contract_sha256="",
        )
    )
    return CertifiedVaultIR(
        project_id=project_id,
        ontology_version="1.0.0",
        wave_number=wave,
        bronze_tables=[
            BronzeTableSpec(
                source_id=source_id,
                source_table_id=t_inst_id,
                table_name="instruments",
                columns=[_f(1, "isin", "UTF8_STRING"), _f(2, "ticker", "UTF8_STRING", nullable=True)],
            ),
            BronzeTableSpec(
                source_id=source_id,
                source_table_id=t_bond_id,
                table_name="bonds",
                columns=[_f(1, "bond_id", "UTF8_STRING")],
            ),
        ],
        staging_views=[
            StagingViewSpec(
                view_name="stg_instruments",
                source_id=source_id,
                source_table_id=t_inst_id,
                col_lineage_mappings={"isin": "isin", "ticker": "ticker"},
                hash_recipes=[recipe, sat_recipe],
                projected_fields=[
                    _f(1, "hk_instrument", "FIXED_BINARY_32"),
                    _f(2, "hd_instrument_main", "FIXED_BINARY_32"),
                    _f(3, "isin", "UTF8_STRING"),
                    _f(4, "ticker", "UTF8_STRING", nullable=True),
                    _f(5, "load_dts", "TIMESTAMP_UTC_US"),
                    _f(6, "rec_src", "UTF8_STRING"),
                ],
            ),
            StagingViewSpec(
                view_name="stg_bonds",
                source_id=source_id,
                source_table_id=t_bond_id,
                col_lineage_mappings={"bond_id": "bond_id"},
                hash_recipes=[bond_recipe],
                projected_fields=[
                    _f(1, "hk_bond", "FIXED_BINARY_32"),
                    _f(2, "bond_id", "UTF8_STRING"),
                    _f(3, "load_dts", "TIMESTAMP_UTC_US"),
                    _f(4, "rec_src", "UTF8_STRING"),
                ],
            ),
        ],
        hubs=[hub, hub_b],
        links=[sal],
        satellites=[sat],
        pit_bridges=pits,
        business_rule_sats=bvs,
        logical_ports=[port],
    )


def _seed_sqlite_source(db_path: Path, *, add_col: bool = False) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        extra = ", sector TEXT" if add_col else ""
        conn.execute(f"CREATE TABLE instruments (isin TEXT PRIMARY KEY, ticker TEXT{extra})")
        conn.execute("CREATE TABLE bonds (bond_id TEXT PRIMARY KEY)")
        if add_col:
            conn.execute(
                "INSERT INTO instruments (isin, ticker, sector) VALUES ('US0378331005', 'AAPL', 'Tech')"
            )
        else:
            conn.execute("INSERT INTO instruments (isin, ticker) VALUES ('US0378331005', 'AAPL')")
        conn.execute("INSERT INTO bonds (bond_id) VALUES ('B-001')")
        conn.commit()
    finally:
        conn.close()


def _commit_ir_to_wave(
    svc: OpenDVService, project_id: str, ir: CertifiedVaultIR, *, seal: bool = False
) -> str:
    payload = ir.model_dump(mode="json")
    rev_id = f"rev-ir-w{ir.wave_number}-{sha256_jcs(payload)[:8]}"
    with svc.project_service.project_lock(project_id):
        view = svc.project_service.get_project_view(project_id)
        eff_wave = view.open_wave_id or "wave-1"
        prov = compute_wave_input_provenance(svc.project_service, view, eff_wave) if seal else None
        op = ArtifactWriteOp(
            revision_id=rev_id,
            kind=ArtifactKind.VAULT_IR,
            key="default",
            wave_id=eff_wave,
            content_sha256=sha256_jcs(payload),
            payload=payload,
            input_provenance=prov,
            metadata=RevisionMetadata(actor="system", reason="test_seed"),
            deactivate_prior_active=True,
        )
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id=project_id,
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[op],
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id=eff_wave,
                        active_vault_ir_rev_id=rev_id,
                        certification_status="CERTIFIED",
                    )
                ],
            )
        )
    if seal:
        svc.project_service.seal_wave(project_id, wave_id=eff_wave, actor="human")
    return rev_id


def _make_svc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[OpenDVService, Path]:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", str(ws))
    return OpenDVService(ws, state_dir=tmp_path / "state"), ws


def test_registry_lifecycle_jcs_witness_and_security_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, ws = _make_svc(tmp_path, monkeypatch)
    outside = tmp_path / "outside_reg"
    outside.mkdir()
    reg_dir = ws / "conformance_registry"
    try:
        with pytest.raises(OpenDVError) as exc_trav:
            svc.init_conformance_registry(ws / ".." / "outside_reg")
        assert exc_trav.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

        with pytest.raises(OpenDVError) as exc_esc:
            svc.init_conformance_registry(outside)
        assert exc_esc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        with pytest.raises(OpenDVError) as exc_rem:
            svc.init_conformance_registry(reg_dir, is_remote_request=True)
        assert exc_rem.value.error_code == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN

        init_res = svc.init_conformance_registry(reg_dir)
        assert init_res["initialized"] is True
        assert not (reg_dir / "manifest.json").exists()

        port_v1 = sign_logical_port(
            LogicalPortContractSpec(
                port_view_name="vw_port_equities_instrument",
                upstream_project_id="equities",
                upstream_wave_number=1,
                entity_name="hub_instrument",
                parent_hk_col="hk_instrument",
                exposed_fields=[_f(1, "ticker", "UTF8_STRING", nullable=True)],
                contract_sha256="",
            )
        )
        hc_v1 = _hub_contract(epoch=1, ports=[port_v1])
        pub = svc.publish_conformance_contract(reg_dir, hc_v1)
        disk_path = reg_dir / pub["relpath"]
        assert disk_path.read_bytes() == dumps_jcs_bytes(hc_v1.model_dump(mode="json"))
        assert hashlib.sha256(disk_path.read_bytes()).hexdigest() == pub["contract_sha256"]
        assert (
            svc.publish_conformance_contract(reg_dir, hc_v1)["contract_sha256"]
            == pub["contract_sha256"]
        )

        hc_same_bad = hc_v1.model_copy(update={"target_schema_hint": "other_schema"})
        with pytest.raises(OpenDVError) as exc_same:
            svc.publish_conformance_contract(reg_dir, hc_same_bad)
        assert exc_same.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_same.value.context or {}).get("reason") == MOUNTED_EPOCH_SUPERSEDED

        hc_v0 = _hub_contract(epoch=0, ports=[port_v1])
        with pytest.raises(OpenDVError) as exc_reg:
            svc.publish_conformance_contract(reg_dir, hc_v0)
        assert exc_reg.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_reg.value.context or {}).get("reason") == MOUNTED_EPOCH_SUPERSEDED

        hc_v2_break = _hub_contract(epoch=2, ports=[])
        with pytest.raises(OpenDVError) as exc_brk:
            svc.publish_conformance_contract(reg_dir, hc_v2_break)
        assert exc_brk.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert (exc_brk.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION

        port_v2 = sign_logical_port(
            LogicalPortContractSpec(
                port_view_name="vw_port_equities_instrument_ext",
                upstream_project_id="equities",
                upstream_wave_number=2,
                entity_name="hub_instrument",
                parent_hk_col="hk_instrument",
                exposed_fields=[_f(2, "sector", "UTF8_STRING", nullable=True)],
                contract_sha256="",
            )
        )
        hc_v2_ok = _hub_contract(epoch=2, ports=[port_v1, port_v2])
        diff_ok = svc.diff_conformance_contracts(hc_v1, hc_v2_ok)
        assert diff_ok["is_breaking"] is False
        assert diff_ok["added_ports"] == ["vw_port_equities_instrument_ext"]
        diff_bad = svc.diff_conformance_contracts(hc_v1, hc_v2_break)
        assert diff_bad["is_breaking"] is True
        assert diff_bad["removed_ports"] == ["vw_port_equities_instrument"]
        svc.publish_conformance_contract(reg_dir, hc_v2_ok)

        ver = svc.verify_conformance_registry(reg_dir)
        assert ver["valid"] is True
        assert ver["witness_checks_passed"] == 1
        assert svc.get_conformance_registry_status(reg_dir)["hub_count"] == 1
        assert len(svc.list_conformance_contracts(reg_dir)["hubs"]) == 1

        bad_vec = WitnessVectorSpec(
            inputs={"isin": "US0378331005"}, bkcc_literal="EQ", expected_hk_hex="0" * 64
        )
        bad_hc = _hub_contract("hub_bad", epoch=1, with_witness=False).model_copy(
            update={"witness_vectors": [bad_vec]}
        )
        with pytest.raises(OpenDVError) as exc_wit:
            svc.publish_conformance_contract(reg_dir, bad_hc)
        assert exc_wit.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert (exc_wit.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION

        dom = DomainOwnershipContractSpec(
            project_id="equities",
            owned_tables=["t_inst"],
            owned_hubs=["hub_instrument"],
            contract_epoch=1,
        )
        svc.publish_conformance_contract(reg_dir, dom)
        (reg_dir / "domains" / "wrong_name.json").write_bytes(
            dumps_jcs_bytes(dom.model_dump(mode="json"))
        )
        with pytest.raises(OpenDVError) as exc_fn:
            svc.verify_conformance_registry(reg_dir)
        assert exc_fn.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert (exc_fn.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION
    finally:
        svc.close()


def test_propose_mount_from_file_and_bundle_upgrade_and_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, ws = _make_svc(tmp_path, monkeypatch)
    reg_dir = ws / "reg"
    try:
        svc.init_conformance_registry(reg_dir)
        svc.init_project(ProjectInitReq(project_id="equities", domain_namespace="equities"))
        ir_eq = _make_sample_ir("equities", wave=1)
        _commit_ir_to_wave(svc, "equities", ir_eq)

        prop_hub = svc.propose_conformance_from_project(
            reg_dir, "equities", hub_name="hub_instrument"
        )
        assert any(p["name"] == "hub_instrument" for p in prop_hub["proposals"])
        prop_cw = svc.propose_conformance_from_project(
            reg_dir, "equities", crosswalk_name="sal_instrument"
        )
        assert prop_cw["proposals"][0]["contract_type"] == "crosswalk"

        bundle_path, _ = svc.export_bundle("equities", output_path=ws / "equities.opendv.zip")
        svc.init_project(ProjectInitReq(project_id="asset_risk", domain_namespace="risk"))
        mounted = svc.mount_conformance_contract(
            "asset_risk",
            role="EXTERNAL_READ_ONLY",
            from_bundle=bundle_path,
            entity_name="hub_instrument",
        )
        assert len(mounted) == 1
        assert mounted[0].entity_name == "hub_instrument"

        hc_v2 = _hub_contract(
            epoch=2,
            owner="equities",
            with_witness=False,
            ports=[
                *ir_eq.logical_ports,
                sign_logical_port(
                    LogicalPortContractSpec(
                        port_view_name="vw_port_equities_instrument_v2",
                        upstream_project_id="equities",
                        upstream_wave_number=2,
                        entity_name="hub_instrument",
                        parent_hk_col="hk_instrument",
                        exposed_fields=[_f(2, "sector", "UTF8_STRING", nullable=True)],
                        contract_sha256="",
                    )
                ),
            ],
        )
        contract_v2 = PublishedDomainContract(
            project_id="equities",
            wave_number=2,
            contract_epoch=2,
            hub_contracts=[hc_v2],
            logical_ports=list(hc_v2.exported_ports),
            contract_sha256="",
        )
        contract_v2 = contract_v2.model_copy(
            update={"contract_sha256": compute_contract_sha256(contract_v2.model_dump(mode="json"))}
        )
        v2_file = ws / "equities_v2.contract.json"
        v2_file.write_bytes(dumps_jcs_bytes(contract_v2.model_dump(mode="json")))

        (reg_dir / "hubs" / "hub_instrument.json").unlink()
        svc.publish_conformance_contract(reg_dir, hc_v2)
        svc.snapshot_conformance_registry("asset_risk", reg_dir)

        assert svc.list_mounted_contracts("asset_risk")[0]["advisories"] == [
            "UPSTREAM_WAVE_AVAILABLE"
        ]
        diffs = svc.diff_mounted_contracts("asset_risk")
        assert diffs[0]["available_epoch"] == 2
        assert diffs[0]["is_breaking"] is False

        upgraded = svc.upgrade_mounted_contract("asset_risk", contract_file=v2_file)
        assert upgraded[0].contract_epoch == 2
        assert svc.list_mounted_contracts("asset_risk")[0]["advisories"] == []

        pub_v1 = build_published_contract_from_ir(ir_eq, contract_epoch=1)
        v1_file = ws / "equities_v1.contract.json"
        v1_file.write_bytes(dumps_jcs_bytes(pub_v1.model_dump(mode="json")))
        with pytest.raises(OpenDVError) as exc_down:
            svc.mount_conformance_contract(
                "asset_risk", role="EXTERNAL_READ_ONLY", contract_file=v1_file
            )
        assert exc_down.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_down.value.context or {}).get("reason") == MOUNTED_EPOCH_SUPERSEDED

        bad_file = ws / "bad.contract.json"
        bad_payload = contract_v2.model_dump(mode="json")
        bad_payload["contract_sha256"] = "f" * 64
        bad_file.write_bytes(dumps_jcs_bytes(bad_payload))
        with pytest.raises(OpenDVError) as exc_tamper:
            svc.mount_conformance_contract(
                "asset_risk", role="EXTERNAL_READ_ONLY", contract_file=bad_file
            )
        assert exc_tamper.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert (exc_tamper.value.context or {}).get("reason") == CONFORMANCE_CONTRACT_VIOLATION

        db_path = ws / "src.sqlite"
        _seed_sqlite_source(db_path)
        svc.attach_source(
            "asset_risk", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_path))
        )
        g_resp = asyncio.run(
            svc.ground_ontology(
                OntologyGroundReq(
                    project_id="asset_risk",
                    policy=GroundingPolicy(
                        mode="deterministic_only", skip_reason="conformance_test"
                    ),
                )
            )
        )
        inst_res = next(t for t in g_resp.tables if t.table_name == "instruments")
        assert any(
            a.entry_id == "https://spec.edmcouncil.org/fibo/ontology/SEC/hub_instrument"
            for a in inst_res.inferred_table_anchors
        )
    finally:
        svc.close()


def test_explain_scope_delta_zone3_and_storage_estate_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, ws = _make_svc(tmp_path, monkeypatch)
    reg_dir = ws / "reg"
    try:
        svc.init_conformance_registry(reg_dir)
        svc.init_project(ProjectInitReq(project_id="z3_cons", domain_namespace="risk"))
        hc = _hub_contract(epoch=1, owner="equities", with_witness=False)
        pub = PublishedDomainContract(
            project_id="equities",
            wave_number=1,
            contract_epoch=1,
            hub_contracts=[hc],
            logical_ports=[],
            contract_sha256="",
        )
        pub = pub.model_copy(
            update={"contract_sha256": compute_contract_sha256(pub.model_dump(mode="json"))}
        )
        cfile = ws / "eq.json"
        cfile.write_bytes(dumps_jcs_bytes(pub.model_dump(mode="json")))
        svc.mount_conformance_contract("z3_cons", role="EXTERNAL_READ_ONLY", contract_file=cfile)
        scope_z3 = svc.explain_run_scope("z3_cons")
        assert scope_z3.skip_stage3a is True
        assert scope_z3.has_zone3_consumer is True
        assert scope_z3.estimated_shards == 0

        svc.init_project(ProjectInitReq(project_id="domain_eq", domain_namespace="equities"))
        db_w1 = ws / "w1.sqlite"
        _seed_sqlite_source(db_w1, add_col=False)
        src = svc.attach_source(
            "domain_eq", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_w1))
        )
        t_inst_id = next(
            t.table_id for t in svc.list_tables_index("domain_eq") if t.table_name == "instruments"
        )
        t_bond_id = next(
            t.table_id for t in svc.list_tables_index("domain_eq") if t.table_name == "bonds"
        )
        ir_w1 = _make_sample_ir(
            "domain_eq",
            source_id=src.source_id,
            t_inst_id=t_inst_id,
            t_bond_id=t_bond_id,
            wave=1,
            with_z3=True,
        )
        _commit_ir_to_wave(svc, "domain_eq", ir_w1, seal=True)

        open_and_commit_governed_wave(svc.project_service, "domain_eq", allow_auto_open=True)
        view2 = svc.project_service.get_project_view("domain_eq")
        assert view2.open_wave_id is not None
        sp_w2 = SourceProfile(
            source_id=src.source_id,
            table_count=2,
            schema_fingerprint="fp-w2",
            tables=[
                TableProfile(
                    table_id=t_inst_id,
                    table_name="instruments",
                    row_count_est=1,
                    columns=[
                        ColumnProfile(
                            col_name="isin",
                            sql_type="TEXT",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        ),
                        ColumnProfile(
                            col_name="ticker",
                            sql_type="TEXT",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        ),
                        ColumnProfile(
                            col_name="sector",
                            sql_type="TEXT",
                            nullable=True,
                            is_pk=False,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        ),
                    ],
                ),
                TableProfile(
                    table_id=t_bond_id,
                    table_name="bonds",
                    row_count_est=1,
                    columns=[
                        ColumnProfile(
                            col_name="bond_id",
                            sql_type="TEXT",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        )
                    ],
                ),
            ],
        )
        sp_payload = sp_w2.model_dump(mode="json")
        with svc.project_service.project_lock("domain_eq"):
            v = svc.project_service.get_project_view("domain_eq")
            svc.project_service.commit_changeset(
                ProjectChangeSet(
                    project_id="domain_eq",
                    required_lease_epoch=v.lease_fence_epoch,
                    artifact_writes=[
                        ArtifactWriteOp(
                            revision_id="sp-w2-delta",
                            kind=ArtifactKind.SOURCE_PROFILE,
                            key=src.source_id,
                            wave_id=view2.open_wave_id,
                            content_sha256=sha256_jcs(sp_payload),
                            payload=sp_payload,
                            metadata=RevisionMetadata(actor="system", reason="wave2_profile"),
                            deactivate_prior_active=True,
                        )
                    ],
                )
            )
        scope_delta = svc.explain_run_scope("domain_eq")
        assert scope_delta.dirty_tables == [t_inst_id]
        assert scope_delta.clean_tables == [t_bond_id]
        assert "pit_instrument" in scope_delta.invalidated_z3
        assert "bv_sat_instrument_flag" in scope_delta.invalidated_z3
        assert "hub_bond" in scope_delta.carried_forward_entities
        assert scope_delta.skip_stage3a is False

        scope_full = svc.explain_run_scope("domain_eq", full_rebuild=True)
        assert scope_full.full_rebuild is True
        assert sorted(scope_full.dirty_tables) == sorted([t_inst_id, t_bond_id])
        assert scope_full.clean_tables == []

        _commit_ir_to_wave(svc, "domain_eq", ir_w1.model_copy(update={"wave_number": 2}))
        cw = EnterpriseCrosswalkContractSpec(
            sal_name="sal_instrument",
            left_hub="hub_instrument",
            right_hub="hub_bond",
            contract_epoch=1,
            crosswalk_bindings=[],
            status="ACTIVE",
        )
        sf_bundle = svc.compile_target(
            "domain_eq",
            StorageCompileReq(target_id="snowflake"),
            crosswalk_contracts=[cw],
            core_schema_override="ent_core",
            include_estate_tests=True,
            full_rebuild=True,
        )
        assert not isinstance(sf_bundle, list)
        assert sf_bundle.manifest.estate_sql_pack_sha256 is not None
        sf_pack, _ = svc.read_target_file(
            "domain_eq", "snowflake", "verification/estate_verification_pack.sql"
        )
        validate_readonly_query_pack(sf_pack.decode("utf-8"), dialect="snowflake")

        dbt_bundle = svc.compile_target(
            "domain_eq",
            StorageCompileReq(target_id="dbt", dbt_sql_dialect="duckdb"),
            include_estate_tests=True,
        )
        assert not isinstance(dbt_bundle, list)
        rels = {a.relpath for a in dbt_bundle.artifacts}
        assert "verification/estate_verification_pack.sql" in rels
        assert "verification/estate_schema_tests.yml" in rels

        with pytest.raises(OpenDVError) as exc_emit_only:
            svc.compile_target(
                "domain_eq",
                StorageCompileReq(target_id="snowflake"),
                execute_estate_tests=True,
            )
        assert exc_emit_only.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        with pytest.raises(OpenDVError) as exc_remote:
            svc.run_estate_tests(
                "domain_eq",
                target_id="duckdb_local",
                execute_estate_tests=True,
                is_remote_request=True,
            )
        assert exc_remote.value.error_code == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN

        mig = svc.migrate_target(
            "domain_eq",
            StorageTargetReq(target_id="duckdb_local"),
            include_estate_tests=True,
            execute_estate_tests=True,
            full_rebuild=True,
        )
        assert mig.verified is True
        duck_manifests = [
            m for m in svc.list_target_manifests("domain_eq") if m.target_id == "duckdb_local"
        ]
        assert duck_manifests[-1].proof_scope == "ESTATE_WAREHOUSE_PUSHDOWN"
        assert duck_manifests[-1].estate_sql_pack_sha256 is not None

        res = svc.run_estate_tests(
            "domain_eq", target_id="duckdb_local", execute_estate_tests=True
        )
        assert res["executed"] is True
        assert res["proof_scope"] == "ESTATE_WAREHOUSE_PUSHDOWN"
        assert isinstance(res["results"], list)
    finally:
        svc.close()


def test_audit_regressions_guards_digests_leases_and_federation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, ws = _make_svc(tmp_path, monkeypatch)
    reg_dir = ws / "reg_audit"
    outside = tmp_path / "outside_audit"
    outside.mkdir()
    try:
        # Major 2 + Nits: filename stem validation, non-canonical JCS, blank digests
        for bad_stem in ("..", "a..b", "CON", "nul.txt", "LPT9", "hub_a ", "hub_a."):
            with pytest.raises(OpenDVError) as exc_stem:
                validate_contract_filename_stem(bad_stem, "hub_name")
            assert exc_stem.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        svc.init_conformance_registry(reg_dir)
        port_signed = sign_logical_port(
            LogicalPortContractSpec(
                port_view_name="vw_port_eq_inst",
                upstream_project_id="equities",
                upstream_wave_number=1,
                entity_name="hub_instrument",
                parent_hk_col="hk_instrument",
                exposed_fields=[_f(1, "ticker", "UTF8_STRING", nullable=True)],
                contract_sha256="",
            )
        )
        port_blank = port_signed.model_copy(update={"contract_sha256": ""})
        hc_blank_port = _hub_contract(epoch=1, owner="equities", ports=[port_blank])
        pub_blank_root = PublishedDomainContract(
            project_id="equities",
            wave_number=1,
            contract_epoch=1,
            hub_contracts=[],
            logical_ports=[port_signed],
            contract_sha256="",
        )
        with pytest.raises(OpenDVError) as exc_b1:
            verify_published_contract_digest(pub_blank_root)
        assert exc_b1.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

        pub_blank_lp = PublishedDomainContract(
            project_id="equities",
            wave_number=1,
            contract_epoch=1,
            hub_contracts=[],
            logical_ports=[port_blank],
            contract_sha256="",
        )
        pub_blank_lp = pub_blank_lp.model_copy(
            update={"contract_sha256": compute_contract_sha256(pub_blank_lp.model_dump(mode="json"))}
        )
        with pytest.raises(OpenDVError) as exc_b2:
            verify_published_contract_digest(pub_blank_lp)
        assert exc_b2.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

        pub_blank_exp = PublishedDomainContract(
            project_id="equities",
            wave_number=1,
            contract_epoch=1,
            hub_contracts=[hc_blank_port],
            logical_ports=[],
            contract_sha256="",
        )
        pub_blank_exp = pub_blank_exp.model_copy(
            update={"contract_sha256": compute_contract_sha256(pub_blank_exp.model_dump(mode="json"))}
        )
        with pytest.raises(OpenDVError) as exc_b3:
            verify_published_contract_digest(pub_blank_exp)
        assert exc_b3.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

        # Hand-edited non-canonical JCS whitespace fails closed
        hc_ok = _hub_contract(epoch=1, owner="equities", with_witness=False)
        (reg_dir / "hubs" / "hub_instrument.json").write_text(
            hc_ok.model_dump_json(indent=2), encoding="utf-8"
        )
        with pytest.raises(OpenDVError) as exc_jcs:
            svc.verify_conformance_registry(reg_dir)
        assert exc_jcs.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        (reg_dir / "hubs" / "hub_instrument.json").unlink()

        # Major 7: propose pre-validates path/remote before locking & merges 2 Hubs in same wave
        svc.init_project(ProjectInitReq(project_id="eq_prop", domain_namespace="equities"))
        ir_eq = _make_sample_ir("eq_prop", wave=1)
        _commit_ir_to_wave(svc, "eq_prop", ir_eq, seal=True)
        with pytest.raises(OpenDVError) as exc_rem_p:
            svc.propose_conformance_from_project(reg_dir, "eq_prop", is_remote_request=True)
        assert exc_rem_p.value.error_code == ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN
        with pytest.raises(OpenDVError) as exc_esc_p:
            svc.propose_conformance_from_project(outside, "eq_prop")
        assert exc_esc_p.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        svc.propose_conformance_from_project(reg_dir, "eq_prop", hub_name="hub_instrument")
        svc.propose_conformance_from_project(reg_dir, "eq_prop", hub_name="hub_bond")
        dom_loaded = next(
            d for d in svc.list_conformance_contracts(reg_dir)["domains"] if d["project_id"] == "eq_prop"
        )
        assert dom_loaded["owned_hubs"] == ["hub_bond", "hub_instrument"]

        # Major 6: port-only removed_ports breaking diff, exported_ports, owner & status rank,
        # same-epoch digest mismatch on upgrade, and combined Hub+ports digest
        svc.init_project(ProjectInitReq(project_id="cons_m6", domain_namespace="risk"))
        pub_port_only_v1 = PublishedDomainContract(
            project_id="equities",
            wave_number=1,
            contract_epoch=1,
            hub_contracts=[],
            logical_ports=[port_signed],
            contract_sha256="",
        )
        pub_port_only_v1 = pub_port_only_v1.model_copy(
            update={
                "contract_sha256": compute_contract_sha256(pub_port_only_v1.model_dump(mode="json"))
            }
        )
        po_v1 = ws / "po_v1.json"
        po_v1.write_bytes(dumps_jcs_bytes(pub_port_only_v1.model_dump(mode="json")))
        svc.mount_conformance_contract("cons_m6", role="EXTERNAL_READ_ONLY", contract_file=po_v1)

        pub_port_only_v2 = PublishedDomainContract(
            project_id="equities",
            wave_number=2,
            contract_epoch=2,
            hub_contracts=[],
            logical_ports=[],
            contract_sha256="",
        )
        pub_port_only_v2 = pub_port_only_v2.model_copy(
            update={
                "contract_sha256": compute_contract_sha256(pub_port_only_v2.model_dump(mode="json"))
            }
        )
        po_v2 = ws / "po_v2.json"
        po_v2.write_bytes(dumps_jcs_bytes(pub_port_only_v2.model_dump(mode="json")))
        po_diff = svc.diff_mounted_contracts("cons_m6", contract_file=po_v2)
        assert po_diff[0]["is_breaking"] is True
        assert po_diff[0]["removed_ports"] == ["vw_port_eq_inst"]

        # Hub mount: same-epoch mutation to logical_ports & upgrade digest mismatch
        svc.init_project(ProjectInitReq(project_id="cons_m6_hub", domain_namespace="risk"))
        hc_e1 = _hub_contract(epoch=1, owner="equities", with_witness=False, ports=[port_signed])
        pub_h1 = PublishedDomainContract(
            project_id="equities",
            wave_number=1,
            contract_epoch=1,
            hub_contracts=[hc_e1],
            logical_ports=[port_signed],
            contract_sha256="",
        )
        pub_h1 = pub_h1.model_copy(
            update={"contract_sha256": compute_contract_sha256(pub_h1.model_dump(mode="json"))}
        )
        h1_file = ws / "h1.json"
        h1_file.write_bytes(dumps_jcs_bytes(pub_h1.model_dump(mode="json")))
        svc.mount_conformance_contract(
            "cons_m6_hub", role="EXTERNAL_READ_ONLY", contract_file=h1_file
        )

        port_extra = sign_logical_port(
            LogicalPortContractSpec(
                port_view_name="vw_port_eq_inst_extra",
                upstream_project_id="equities",
                upstream_wave_number=1,
                entity_name="hub_instrument",
                parent_hk_col="hk_instrument",
                exposed_fields=[_f(2, "sector", "UTF8_STRING", nullable=True)],
                contract_sha256="",
            )
        )
        pub_h1_mut = PublishedDomainContract(
            project_id="equities",
            wave_number=1,
            contract_epoch=1,
            hub_contracts=[hc_e1],
            logical_ports=[port_signed, port_extra],
            contract_sha256="",
        )
        pub_h1_mut = pub_h1_mut.model_copy(
            update={"contract_sha256": compute_contract_sha256(pub_h1_mut.model_dump(mode="json"))}
        )
        h1_mut_file = ws / "h1_mut.json"
        h1_mut_file.write_bytes(dumps_jcs_bytes(pub_h1_mut.model_dump(mode="json")))
        with pytest.raises(OpenDVError) as exc_lp_mut:
            svc.mount_conformance_contract(
                "cons_m6_hub", role="EXTERNAL_READ_ONLY", contract_file=h1_mut_file
            )
        assert exc_lp_mut.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_lp_mut.value.context or {}).get("reason") == MOUNTED_EPOCH_SUPERSEDED

        # Registry snapshot with same epoch & different digest fails upgrade;
        # wrong owner_project_id does not collide; ACTIVE beats SUPERSEDED on tied epoch
        reg_m6 = ws / "reg_m6"
        svc.init_conformance_registry(reg_m6)
        hc_e1_bad = hc_e1.model_copy(update={"target_schema_hint": "other_core"})
        svc.publish_conformance_contract(reg_m6, hc_e1_bad)
        with pytest.raises(OpenDVError) as exc_upg_dig:
            svc.upgrade_mounted_contract("cons_m6_hub", registry_path=reg_m6)
        assert exc_upg_dig.value.error_code == ErrorCode.REVISION_CONFLICT
        assert (exc_upg_dig.value.context or {}).get("reason") == MOUNTED_EPOCH_SUPERSEDED

        hc_other_owner = _hub_contract(epoch=9, owner="other_domain", with_witness=False)
        hc_e2_exp = _hub_contract(
            epoch=2, owner="equities", status="ACTIVE", with_witness=False, ports=[port_signed, port_extra]
        )
        hc_e2_sup = _hub_contract(
            epoch=2, owner="equities", status="SUPERSEDED", with_witness=False, ports=[port_signed]
        )
        pub_tie = PublishedDomainContract(
            project_id="equities",
            wave_number=2,
            contract_epoch=2,
            hub_contracts=[hc_e2_sup, hc_e2_exp, hc_other_owner],
            logical_ports=[],
            contract_sha256="",
        )
        pub_tie = pub_tie.model_copy(
            update={"contract_sha256": compute_contract_sha256(pub_tie.model_dump(mode="json"))}
        )
        tie_file = ws / "tie.json"
        tie_file.write_bytes(dumps_jcs_bytes(pub_tie.model_dump(mode="json")))
        d_tie = svc.diff_mounted_contracts("cons_m6_hub", contract_file=tie_file)
        assert d_tie[0]["available_epoch"] == 2
        assert d_tie[0]["is_breaking"] is False
        assert d_tie[0]["added_ports"] == ["vw_port_eq_inst_extra"]

        # Major 7: explain_run_scope dropped table + full_rebuild invalidated_z3 + typed DTO
        svc.init_project(ProjectInitReq(project_id="exp_drop", domain_namespace="equities"))
        db_drop = ws / "drop.sqlite"
        _seed_sqlite_source(db_drop)
        src_d = svc.attach_source(
            "exp_drop", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_drop))
        )
        t_inst = next(
            t.table_id for t in svc.list_tables_index("exp_drop") if t.table_name == "instruments"
        )
        t_bond = next(
            t.table_id for t in svc.list_tables_index("exp_drop") if t.table_name == "bonds"
        )
        ir_d = _make_sample_ir(
            "exp_drop", source_id=src_d.source_id, t_inst_id=t_inst, t_bond_id=t_bond, wave=1
        )
        _commit_ir_to_wave(svc, "exp_drop", ir_d, seal=True)
        open_and_commit_governed_wave(svc.project_service, "exp_drop", allow_auto_open=True)
        v_open = svc.project_service.get_project_view("exp_drop")
        assert v_open.open_wave_id is not None
        sp_dropped = SourceProfile(
            source_id=src_d.source_id,
            table_count=1,
            schema_fingerprint="fp-drop",
            tables=[
                TableProfile(
                    table_id=t_bond,
                    table_name="bonds",
                    row_count_est=1,
                    columns=[
                        ColumnProfile(
                            col_name="bond_id",
                            sql_type="TEXT",
                            nullable=False,
                            is_pk=True,
                            null_ratio=0.0,
                            distinct_count_est=1,
                        )
                    ],
                )
            ],
        )
        sp_p = sp_dropped.model_dump(mode="json")
        with svc.project_service.project_lock("exp_drop"):
            vv = svc.project_service.get_project_view("exp_drop")
            svc.project_service.commit_changeset(
                ProjectChangeSet(
                    project_id="exp_drop",
                    required_lease_epoch=vv.lease_fence_epoch,
                    artifact_writes=[
                        ArtifactWriteOp(
                            revision_id="sp-drop-w2",
                            kind=ArtifactKind.SOURCE_PROFILE,
                            key=src_d.source_id,
                            wave_id=v_open.open_wave_id,
                            content_sha256=sha256_jcs(sp_p),
                            payload=sp_p,
                            metadata=RevisionMetadata(actor="system", reason="drop_table"),
                            deactivate_prior_active=True,
                        )
                    ],
                )
            )
        scope_drop = svc.explain_run_scope("exp_drop")
        assert t_inst in scope_drop.dirty_tables
        assert "pit_instrument" in scope_drop.invalidated_z3
        assert "bv_sat_instrument_flag" in scope_drop.invalidated_z3
        assert scope_drop.skip_stage3a is False
        scope_rb = svc.explain_run_scope("exp_drop", full_rebuild=True)
        assert "pit_instrument" in scope_rb.invalidated_z3
        assert "bv_sat_instrument_flag" in scope_rb.invalidated_z3
        assert "pit_instrument" in scope_rb.dirty_entities
        scope_typed = svc.explain_run_scope("cons_m6_hub")
        assert all(isinstance(d, MountedEpochDiff) for d in scope_typed.mounted_epoch_diffs)

        # Majors 1, 3, 4, 5: guard before rmtree, all+execute rejected, crosswalk/schema threaded,
        # duckdb_export_read lease claimed & released, violation_count>0 fails closed
        _commit_ir_to_wave(svc, "exp_drop", ir_d.model_copy(update={"wave_number": 2}))
        svc.compile_target("exp_drop", StorageCompileReq(target_id="snowflake"))
        sf_dir = svc.runtime_store.runtime_project_dir("exp_drop") / "targets" / "snowflake"
        sentinel = sf_dir / "keep_me.txt"
        sentinel.write_text("intact", encoding="utf-8")
        with pytest.raises(OpenDVError) as exc_regen_guard:
            svc.regenerate_target(
                "exp_drop",
                StorageTargetReq(target_id="snowflake"),
                execute_estate_tests=True,
            )
        assert exc_regen_guard.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        assert sentinel.is_file()

        with pytest.raises(OpenDVError) as exc_all:
            svc.compile_target(
                "exp_drop",
                StorageCompileReq(target_id="all"),
                execute_estate_tests=True,
            )
        assert exc_all.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
        assert not (
            svc.runtime_store.runtime_project_dir("exp_drop") / "targets" / "postgres"
        ).exists()

        svc.migrate_target(
            "exp_drop",
            StorageTargetReq(target_id="duckdb_local"),
            core_schema_override="ent_core",
            include_estate_tests=True,
            execute_estate_tests=True,
            full_rebuild=True,
            high_water_mark="2020-01-01T00:00:00Z",
        )
        # Re-running with changed high_water_mark updates the emitted estate SQL pack SHA
        pack_path = (
            svc.runtime_store.runtime_project_dir("exp_drop")
            / "targets"
            / "duckdb_local"
            / "verification"
            / "estate_verification_pack.sql"
        )
        sha_2020 = hashlib.sha256(pack_path.read_bytes()).hexdigest()
        svc.migrate_target(
            "exp_drop",
            StorageTargetReq(target_id="duckdb_local"),
            include_estate_tests=True,
            high_water_mark="2025-01-01T00:00:00Z",
        )
        assert hashlib.sha256(pack_path.read_bytes()).hexdigest() != sha_2020

        # Active duckdb_write lease blocks run_estate_tests(execute_estate_tests=True)
        w_lease = svc.project_service.claim_job_lease(
            "exp_drop",
            lease_kind="duckdb_write",
            target_id="duckdb_local",
            holder_run_id="writer-hold",
            ttl_seconds=60,
            step="step7",
        )
        try:
            with pytest.raises(OpenDVError) as exc_lease:
                svc.run_estate_tests(
                    "exp_drop", target_id="duckdb_local", execute_estate_tests=True
                )
            assert exc_lease.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        finally:
            svc.project_service.release_job_lease(
                "exp_drop", lease_key=w_lease.lease_key, holder_run_id="writer-hold"
            )

        # Orphan satellite row -> violation_count > 0 fails closed with VERIFICATION_GATE_FAILED
        db_file = (
            svc.runtime_store.runtime_project_dir("exp_drop")
            / "targets"
            / "duckdb_local"
            / "exp_drop.duckdb"
        )
        dconn = duckdb.connect(str(db_file))
        try:
            dconn.execute(
                "INSERT INTO raw_vault.sat_instrument_main "
                "(hk_instrument, load_dts, hash_diff, ticker, rec_src) VALUES ("
                "CAST('\\x11\\x11\\x11\\x11\\x11\\x11\\x11\\x11"
                "\\x11\\x11\\x11\\x11\\x11\\x11\\x11\\x11"
                "\\x11\\x11\\x11\\x11\\x11\\x11\\x11\\x11"
                "\\x11\\x11\\x11\\x11\\x11\\x11\\x11\\x11' AS BLOB), "
                "TIMESTAMP '2026-01-01 00:00:00', "
                "CAST('\\x22\\x22\\x22\\x22\\x22\\x22\\x22\\x22"
                "\\x22\\x22\\x22\\x22\\x22\\x22\\x22\\x22"
                "\\x22\\x22\\x22\\x22\\x22\\x22\\x22\\x22"
                "\\x22\\x22\\x22\\x22\\x22\\x22\\x22\\x22' AS BLOB), "
                "'ORPH', 'test_src')"
            )
        finally:
            dconn.close()
        with pytest.raises(OpenDVError) as exc_viol:
            svc.run_estate_tests(
                "exp_drop", target_id="duckdb_local", execute_estate_tests=True
            )
        assert exc_viol.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert (exc_viol.value.context or {}).get("reason") == "estate_verification_failed"

        # Verify crosswalk_contracts + core_schema_override thread into materialize_duckdb_local
        from opendv.models.conformance import MountedEntityContractSpec

        hc_feed = _hub_contract(epoch=1, owner="equities", with_witness=False)
        mc_feed = MountedEntityContractSpec(
            upstream_project_id="equities",
            upstream_wave_number=1,
            entity_name="hub_instrument",
            mount_role="HUB_FEEDER",
            contract_epoch=1,
            contract_sha256="a" * 64,
            hub_contract=hc_feed,
            logical_ports=[],
        )
        ir_feed = ir_d.model_copy(
            update={"project_id": "feed_proj", "wave_number": 1, "mounted_contracts": [mc_feed]}
        )
        svc.init_project(ProjectInitReq(project_id="feed_proj", domain_namespace="equities"))
        db_f = ws / "feed.sqlite"
        _seed_sqlite_source(db_f)
        svc.attach_source("feed_proj", SourceAttachReq(kind="sqlite", uri_or_filename=str(db_f)))
        _commit_ir_to_wave(svc, "feed_proj", ir_feed)
        cw_feed = EnterpriseCrosswalkContractSpec(
            sal_name="sal_instrument",
            left_hub="hub_instrument",
            right_hub="hub_bond",
            contract_epoch=1,
            crosswalk_bindings=[],
            status="ACTIVE",
        )
        svc.migrate_target(
            "feed_proj",
            StorageTargetReq(target_id="duckdb_local"),
            crosswalk_contracts=[cw_feed],
            core_schema_override="ent_core",
            full_rebuild=True,
        )
        stubs_sql, _ = svc.read_target_file(
            "feed_proj", "duckdb_local", "00_mounted_stubs_local_only.sql"
        )
        assert "ent_core" in stubs_sql.decode("utf-8")
    finally:
        svc.close()
