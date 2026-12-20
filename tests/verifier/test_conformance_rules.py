"""Tests for WP-1C.1 Item 36: DV-CONF-001..004, epoch monotonicity, anchor hubs & scorecard."""

from __future__ import annotations

from pathlib import Path

import pytest

from opendv.modeling.models import VerifyDraftRequest
from opendv.modeling.verify_mode import verify_draft_vault
from opendv.models.business_vault import (
    BusinessComputedFieldSpec,
    BusinessRuleSatSpec,
    BusinessSatInputSpec,
    ColRefExpr,
)
from opendv.models.conformance import (
    EnterpriseConformancePack,
    EnterpriseHubContractSpec,
    LogicalPortContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.errors import (
    CONFORMANCE_CONTRACT_VIOLATION,
    MOUNTED_EPOCH_SUPERSEDED,
    ErrorCode,
    OpenDVError,
)
from opendv.models.evolution_lock import EvolutionLockSpec, LockedHubGrainSpec, LockedSatelliteSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    GraphAOntology,
)
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    SourceMutation,
    WaveMutation,
)
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    DecimalType,
    DraftHubSpec,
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
    SourceBindingSpec,
)
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.project._os.proc_fs import local_host_id
from opendv.service.secrets import KeyringSecretStore
from opendv.service.workflows._vault_helpers import (
    load_verifier_inputs,
    resolve_registry_hub_table_ids,
)
from opendv.service.workflows._visibility_scorecard import (
    _V1_V5_RULE_CATALOG,
    get_vault_scorecard,
)
from opendv.service.workflows.vault_svc import VaultService
from opendv.verifier._v25_conf_rules import raise_for_conformance_diagnostics
from opendv.verifier._v5_lock_specs import extract_contract_epochs
from opendv.verifier.ports import VerifierContext
from opendv.verifier.v2_5_gates import run_v1_to_v6_gates


def _term(name: str = "Instrument") -> GlossaryTermSpec:
    return GlossaryTermSpec(
        label=name,
        definition="Canonical enterprise financial instrument identifier.",
    )


def _hub_recipe(
    cols: list[str] | None = None,
    *,
    bkcc_literal: str | None = "GLOBAL",
    bkcc_col: str | None = None,
    sort_alpha: bool = False,
) -> HashRecipeSpec:
    c = cols or ["isin", "mic"]
    return HashRecipeSpec(
        target_col="hk_instrument",
        recipe_kind="HUB_HK",
        bkcc_literal=bkcc_literal,
        bkcc_col=bkcc_col,
        source_columns=c,
        key_columns=c,
        sort_alphabetically=sort_alpha,
    )


def _port(
    view_name: str = "vw_port_eq_instrument",
    *,
    entity: str = "hub_instrument",
    fields: list[IRField] | None = None,
    wave: int = 1,
) -> LogicalPortContractSpec:
    eff = fields or [
        IRField(field_id=1, name="ticker", logical_type="UTF8_STRING", nullable=True, is_pii=False),
        IRField(
            field_id=2, name="price", logical_type=DecimalType(precision=10, scale=2), nullable=True, is_pii=False
        ),
    ]
    return LogicalPortContractSpec(
        port_view_name=view_name,
        upstream_project_id="equities",
        upstream_wave_number=wave,
        entity_name=entity,
        parent_hk_col=f"hk_{entity.removeprefix('hub_')}",
        exposed_fields=eff,
        contract_sha256="a" * 64,
    )


def _hub_contract(
    *,
    hub_name: str = "hub_instrument",
    concept_uri: str = "https://example.org/Instrument",
    epoch: int = 1,
    key_tier: str = "TIER_1_GLOBAL_STANDARD",
    bk_tuple: tuple[str, ...] = ("isin", "mic"),
    bk_types: dict[str, object] | None = None,
    bkcc_literal: str | None = "GLOBAL",
    status: str = "ACTIVE",
    ports: list[LogicalPortContractSpec] | None = None,
) -> EnterpriseHubContractSpec:
    return EnterpriseHubContractSpec(
        hub_name=hub_name,
        concept_uri=concept_uri,
        glossary_term=_term(),
        contract_epoch=epoch,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=bk_tuple,
            key_tier=key_tier,  # type: ignore[arg-type]
            bk_types=bk_types or {"isin": "UTF8_STRING", "mic": "UTF8_STRING"},  # type: ignore[arg-type]
        ),
        hash_recipe=_hub_recipe(list(bk_tuple), bkcc_literal=bkcc_literal),
        exported_ports=ports or [],
        owner_project_id="equities",
        target_schema_hint="core_vault",
        status=status,  # type: ignore[arg-type]
    )


def _mount(
    hc: EnterpriseHubContractSpec | None = None,
    *,
    upstream: str = "equities",
    entity: str = "hub_instrument",
    epoch: int = 1,
    role: str = "EXTERNAL_READ_ONLY",
    ports: list[LogicalPortContractSpec] | None = None,
) -> MountedEntityContractSpec:
    return MountedEntityContractSpec(
        upstream_project_id=upstream,
        upstream_wave_number=1,
        entity_name=entity,
        mount_role=role,  # type: ignore[arg-type]
        contract_epoch=epoch,
        contract_sha256="b" * 64,
        hub_contract=hc,
        logical_ports=ports or [],
    )


def _local_hub(
    hub_name: str = "hub_instrument",
    *,
    concept_uri: str = "https://example.org/Instrument",
    key_tier: str = "TIER_1_GLOBAL_STANDARD",
    bk_cols: tuple[str, ...] = ("isin", "mic"),
    bk_type: str = "UTF8_STRING",
    bkcc_value: str = "GLOBAL",
    bkcc_literal: str | None = "GLOBAL",
) -> CertifiedHubSpec:
    bks = [
        BusinessKeyPart(
            source_id="src1",
            table_id="src1:inst",
            col_name=col,
            canonical_col_name=col,
            key_tier=key_tier,  # type: ignore[arg-type]
            bkcc_value=bkcc_value,
        )
        for col in bk_cols
    ]
    cols = [
        IRField(
            field_id=1, name=f"hk_{hub_name.removeprefix('hub_')}",
            logical_type="FIXED_BINARY_32", nullable=False, is_pii=False,
        ),
        IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
        IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        *(
            IRField(field_id=4 + i, name=c, logical_type=bk_type, nullable=False, is_pii=False)  # type: ignore[arg-type]
            for i, c in enumerate(bk_cols)
        ),
    ]
    return CertifiedHubSpec(
        hub_name=hub_name,
        concept_uri=concept_uri,
        key_tier=key_tier,  # type: ignore[arg-type]
        business_keys=bks,
        source_bindings=[
            SourceBindingSpec(
                source_id="src1",
                table_id="src1:inst",
                col_mappings={c: c for c in bk_cols},
                key_tier=key_tier,  # type: ignore[arg-type]
            )
        ],
        columns=cols,
        hash_recipe=_hub_recipe(list(bk_cols), bkcc_literal=bkcc_literal),
        physical_hints=PhysicalLayoutHints(),
    )


def _ir(
    *,
    hubs: list[CertifiedHubSpec] | None = None,
    links: list[CertifiedLinkSpec] | None = None,
    sats: list[CertifiedSatelliteSpec] | None = None,
    pits: list[PitBridgeSpec] | None = None,
    bvs: list[BusinessRuleSatSpec] | None = None,
    marts: list[MartViewSpec] | None = None,
    mounts: list[MountedEntityContractSpec] | None = None,
    ports: list[LogicalPortContractSpec] | None = None,
    wave: int = 1,
) -> CertifiedVaultIR:
    return CertifiedVaultIR(
        project_id="consumer",
        ontology_version="1.0",
        wave_number=wave,
        hubs=hubs or [],
        links=links or [],
        satellites=sats or [],
        pit_bridges=pits or [],
        business_rule_sats=bvs or [],
        information_marts=marts or [],
        mounted_contracts=mounts or [],
        logical_ports=ports or [],
    )


def test_dv_conf_001_grain_bkcc_and_diamond_conflicts() -> None:
    hc = _hub_contract(ports=[_port()])
    pack = EnterpriseConformancePack(hubs=[hc])

    ok_ir = _ir(hubs=[_local_hub()], mounts=[_mount(hc)])
    ok_rep = run_v1_to_v6_gates(ok_ir, VerifierContext(conformance_pack=pack), include_v6b=False)
    assert not [d for d in ok_rep.all_diagnostics if d.rule_id.startswith("DV-CONF-")]

    bad_hub = _local_hub(bk_cols=("mic", "isin"), bk_type="INT64", bkcc_value="EQ", bkcc_literal="EQ")
    bad_ir = _ir(hubs=[bad_hub])
    bad_rep = run_v1_to_v6_gates(bad_ir, VerifierContext(conformance_pack=pack), include_v6b=False)
    c1 = [d for d in bad_rep.all_diagnostics if d.rule_id == "DV-CONF-001"]
    assert len(c1) == 1 and c1[0].gate == "V5" and c1[0].severity == "BLOCKER"
    assert not c1[0].waivable
    with pytest.raises(OpenDVError) as exc_info:
        raise_for_conformance_diagnostics(c1)
    assert exc_info.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
    assert exc_info.value.context is not None
    assert exc_info.value.context["reason"] == CONFORMANCE_CONTRACT_VIOLATION

    # Diamond conflict across two distinct upstream mounts for the same Hub.
    hc_alt = _hub_contract(bk_tuple=("cusip",), bk_types={"cusip": "UTF8_STRING"})
    diam_ir = _ir(
        mounts=[
            _mount(hc, upstream="equities"),
            _mount(hc_alt, upstream="fixed_income"),
        ]
    )
    diam_rep = run_v1_to_v6_gates(diam_ir, VerifierContext(), include_v6b=False)
    assert any(d.rule_id == "DV-CONF-001" and d.entity_name == "hub_instrument" for d in diam_rep.all_diagnostics)


def test_dv_conf_002_unmerged_shared_hub_requires_tier3() -> None:
    hc = _hub_contract()
    pack = EnterpriseConformancePack(hubs=[hc])

    bad_hub = _local_hub(
        "hub_fixedincome_bond",
        key_tier="TIER_2_ENTERPRISE_SOR",
        bkcc_value="FI",
        bkcc_literal="FI",
    )
    rep_bad = run_v1_to_v6_gates(_ir(hubs=[bad_hub]), VerifierContext(conformance_pack=pack), include_v6b=False)
    c2 = [d for d in rep_bad.all_diagnostics if d.rule_id == "DV-CONF-002"]
    assert len(c2) == 1 and c2[0].gate == "V1" and c2[0].severity == "BLOCKER"

    ok_hub = _local_hub(
        "hub_fixedincome_bond",
        key_tier="TIER_3_LOCAL_SCOPED",
        bkcc_value="FI",
        bkcc_literal="FI",
    )
    rep_ok = run_v1_to_v6_gates(_ir(hubs=[ok_hub]), VerifierContext(conformance_pack=pack), include_v6b=False)
    assert not [d for d in rep_ok.all_diagnostics if d.rule_id == "DV-CONF-002"]


def test_dv_conf_003_forbids_raw_sat_mounts_and_allows_mounted_refs() -> None:
    hc = _hub_contract(ports=[_port()])
    mount_hub = _mount(hc, ports=[_port()])

    # Direct raw sat mount + bad port prefix + bv_sat/mart raw sat refs must emit DV-CONF-003.
    bad_ir = _ir(
        mounts=[mount_hub, _mount(entity="sat_eq_instrument")],
        ports=[_port(view_name="raw_eq_instrument")],
        bvs=[
            BusinessRuleSatSpec(
                sat_name="bv_sat_exposure",
                parent_name="hub_instrument",
                parent_hk_col="hk_instrument",
                rule_id="R1",
                inputs=[
                    BusinessSatInputSpec(alias="h", entity_name="hub_instrument", join_kind="ANCHOR"),
                    BusinessSatInputSpec(alias="s", entity_name="sat_eq_instrument", join_kind="LEFT"),
                ],
                computed_fields=[
                    BusinessComputedFieldSpec(
                        name="ticker_copy",
                        logical_type="UTF8_STRING",
                        expr=ColRefExpr(source_alias="s", column_name="ticker"),
                    )
                ],
            )
        ],
        marts=[
            MartViewSpec(
                view_name="mart_exposure",
                root_entity="hub_instrument",
                joined_entities=["sat_eq_instrument"],
                select_exprs={"ticker": "s.ticker"},
            )
        ],
    )
    rep_bad = run_v1_to_v6_gates(bad_ir, VerifierContext(), include_v6b=False)
    c3_ents = {d.entity_name for d in rep_bad.all_diagnostics if d.rule_id == "DV-CONF-003"}
    assert c3_ents >= {"sat_eq_instrument", "raw_eq_instrument", "bv_sat_exposure", "mart_exposure"}

    # Clean consumer referencing mounted hub_instrument + vw_port_eq_instrument passes V1 refs.
    local_hub = _local_hub("hub_account", concept_uri="https://example.org/Account", bk_cols=("acct_id",))
    lnk = CertifiedLinkSpec(
        link_name="lnk_acct_inst",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_account",
                role_name="acct",
                fk_col_name="hk_account",
                source_col_names=["acct_id"],
            ),
            LinkParticipantSpec(
                hub_name="hub_instrument",
                role_name="inst",
                fk_col_name="hk_instrument",
                source_col_names=["isin", "mic"],
            ),
        ],
        physical_hints=PhysicalLayoutHints(),
    )
    sat_local = CertifiedSatelliteSpec(
        sat_name="sat_local_inst_note",
        sat_kind="STANDARD",
        parent_name="hub_instrument",
        source_id="src1",
        source_table_id="src1:inst",
        physical_hints=PhysicalLayoutHints(),
    )
    pit = PitBridgeSpec(
        object_name="pit_inst_snap",
        object_kind="PIT",
        root_hub="hub_instrument",
        target_satellites_or_links=["vw_port_eq_instrument"],
        grain_cols=["hk_instrument", "snapshot_dts"],
    )
    bv_ok = BusinessRuleSatSpec(
        sat_name="bv_sat_exposure_ok",
        parent_name="hub_instrument",
        parent_hk_col="hk_instrument",
        rule_id="R2",
        inputs=[
            BusinessSatInputSpec(alias="h", entity_name="hub_instrument", join_kind="ANCHOR"),
            BusinessSatInputSpec(alias="p", entity_name="vw_port_eq_instrument", join_kind="LEFT"),
        ],
        computed_fields=[
            BusinessComputedFieldSpec(
                name="ticker_copy",
                logical_type="UTF8_STRING",
                expr=ColRefExpr(source_alias="p", column_name="ticker"),
            )
        ],
    )
    ok_ir = _ir(
        hubs=[local_hub], links=[lnk], sats=[sat_local], pits=[pit], bvs=[bv_ok],
        mounts=[mount_hub],
    )
    rep_ok = run_v1_to_v6_gates(ok_ir, VerifierContext(), include_v6b=False)
    v1_bad = [
        d for d in rep_ok.all_diagnostics
        if d.rule_id in {"DV-CONF-003", "DV-STR-003", "DV-STR-005", "DV-STR-016"}
    ]
    assert v1_bad == []


def test_dv_conf_004_epoch_monotonicity_and_additive_vs_breaking_ports() -> None:
    p1 = _port()
    hc1 = _hub_contract(epoch=1, ports=[p1])
    prior_ir = _ir(mounts=[_mount(hc1, epoch=1, ports=[p1])], wave=1)
    assert extract_contract_epochs(prior_ir) == {
        "equities:hub_instrument": 1,
        "hub:hub_instrument": 1,
    }

    # Additive evolution: widened decimal + extra column passes with zero DV-CONF-004.
    p2_add = _port(
        wave=2,
        fields=[
            IRField(field_id=1, name="ticker", logical_type="UTF8_STRING", nullable=True, is_pii=False),
            IRField(
                field_id=2, name="price", logical_type=DecimalType(precision=18, scale=4), nullable=True, is_pii=False
            ),
            IRField(field_id=3, name="sector", logical_type="UTF8_STRING", nullable=True, is_pii=False),
        ],
    )
    hc2_add = _hub_contract(epoch=2, ports=[p2_add])
    add_ir = _ir(mounts=[_mount(hc2_add, epoch=2, ports=[p2_add])], wave=2)
    rep_add = run_v1_to_v6_gates(
        add_ir,
        VerifierContext(
            prior_certified_ir=prior_ir,
            conformance_pack=EnterpriseConformancePack(hubs=[hc2_add]),
        ),
        include_v6b=False,
    )
    assert not [d for d in rep_add.all_diagnostics if d.rule_id == "DV-CONF-004"]

    # Breaking: epoch regression + dropped column + incompatible EVO-05 type shift.
    p2_bad = _port(
        wave=2,
        fields=[
            IRField(field_id=1, name="price", logical_type="INT32", nullable=False, is_pii=False),
        ],
    )
    hc_old = _hub_contract(epoch=1, ports=[p2_bad])
    reg_ir = _ir(mounts=[_mount(hc_old, epoch=1, ports=[p2_bad])], wave=2)
    prior_ep2 = _ir(mounts=[_mount(_hub_contract(epoch=2, ports=[p1]), epoch=2, ports=[p1])])
    rep_bad = run_v1_to_v6_gates(
        reg_ir,
        VerifierContext(prior_certified_ir=prior_ep2),
        include_v6b=False,
    )
    c4 = [d for d in rep_bad.all_diagnostics if d.rule_id == "DV-CONF-004"]
    assert len(c4) >= 3
    with pytest.raises(OpenDVError) as exc_info:
        raise_for_conformance_diagnostics(c4)
    assert exc_info.value.error_code == ErrorCode.REVISION_CONFLICT
    assert exc_info.value.http_status == 409
    assert exc_info.value.context is not None
    assert exc_info.value.context["reason"] == MOUNTED_EPOCH_SUPERSEDED

    # EvolutionLockSpec EVO-05 mismatch against exported port column type.
    locks = EvolutionLockSpec(
        wave_number=1,
        locked_sat_specs={
            "sat_eq_instrument": LockedSatelliteSpec(
                sat_kind="STANDARD",
                parent_name="hub_instrument",
                attr_types={"price": "UTF8_STRING"},
            )
        },
    )
    rep_lock = run_v1_to_v6_gates(
        _ir(mounts=[_mount(hc1, ports=[p1])]),
        VerifierContext(evolution_locks=locks),
        include_v6b=False,
    )
    assert any(d.rule_id == "DV-CONF-004" for d in rep_lock.all_diagnostics)

    # Registry contract superseded epoch with breaking removal triggers DV-CONF-004.
    hc_sup = _hub_contract(epoch=2, status="SUPERSEDED", ports=[])
    rep_sup = run_v1_to_v6_gates(
        _ir(mounts=[_mount(hc1, epoch=1, ports=[p1])]),
        VerifierContext(conformance_pack=EnterpriseConformancePack(hubs=[hc_sup])),
        include_v6b=False,
    )
    assert any(d.rule_id == "DV-CONF-004" for d in rep_sup.all_diagnostics)


def _col(name: str, *, is_pk: bool = True) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type="TEXT",
        nullable=not is_pk,
        is_pk=is_pk,
        null_ratio=0.0,
        distinct_count_est=10,
    )


def test_verify_draft_vault_and_v1b_recognize_mounted_contracts() -> None:
    hc = _hub_contract(ports=[_port()])
    ont = GraphAOntology(
        ontology_version="1.0",
        domain_namespace="capital_markets",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="https://example.org/Instrument",
                concept_name="Instrument",
                description="Financial instrument traded across venues.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[
                    ConceptTableBinding(source_id="src1", table_id="src1:inst", col_name="isin")
                ],
            )
        ],
    )
    prof = SourceProfile(
        source_id="src1",
        schema_fingerprint="f" * 64,
        table_count=1,
        tables=[
            TableProfile(
                table_id="src1:inst",
                table_name="inst",
                row_count_est=10,
                columns=[_col("isin")],
            )
        ],
    )
    draft = DraftVaultIR(
        project_id="consumer",
        ontology_version="1.0",
        wave_number=1,
        hubs=[
            DraftHubSpec(
                hub_name="hub_instrument",
                concept_uri="https://example.org/Instrument",
                key_tier="TIER_2_ENTERPRISE_SOR",  # intentional mismatch -> DV-CONF-001
                business_keys=[
                    BusinessKeyPart(
                        source_id="src1",
                        table_id="src1:inst",
                        col_name="isin",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="EQ",
                    )
                ],
            )
        ],
        mounted_contracts=[_mount(hc)],
    )
    res = verify_draft_vault(
        VerifyDraftRequest(
            draft_ir=draft,
            ontology=ont,
            profiles=[prof],
            policy="symbolic_only",
        )
    )
    assert any(d.rule_id == "DV-CONF-001" for d in res.verifier_report.all_diagnostics)

    # Consumer with zero local hub_instrument but mounted contract satisfies V1b DV-STR-018.
    empty_draft = DraftVaultIR(
        project_id="consumer",
        ontology_version="1.0",
        wave_number=1,
        mounted_contracts=[_mount(hc)],
    )
    res_m = verify_draft_vault(
        VerifyDraftRequest(
            draft_ir=empty_draft,
            ontology=ont,
            profiles=[prof],
            policy="symbolic_only",
        )
    )
    assert not any(d.rule_id == "DV-STR-018" for d in res_m.verifier_report.all_diagnostics)


def test_load_verifier_inputs_anchor_hubs_scorecard_and_vault_svc_409(tmp_path: Path) -> None:
    cat = {(g, r) for g, r, _ in _V1_V5_RULE_CATALOG}
    assert {("V1", "DV-CONF-002"), ("V1", "DV-CONF-003"), ("V5", "DV-CONF-001"), ("V5", "DV-CONF-004")} <= cat

    opendv_home = tmp_path / ".opendv"
    user_state = tmp_path / "user_state"
    host_id = local_host_id(state_dir=user_state)
    rt = SqliteRuntimeStore(opendv_home, host_id=host_id)
    ps = ProjectService(
        SqliteProjectStore(opendv_home),
        rt,
        user_state_dir=user_state,
        host_id=host_id,
    )
    secrets = KeyringSecretStore(state_dir=user_state)
    view = ps.init_project("fed_demo", "fed_demo", ProjectSettingsSnapshot())
    wid = view.open_wave_id
    assert wid is not None

    hc1 = _hub_contract(epoch=1, ports=[_port()])
    hc2_breaking = _hub_contract(epoch=2, ports=[])  # removes vw_port_eq_instrument -> DV-CONF-004
    pack = EnterpriseConformancePack(hubs=[hc2_breaking])
    mount = _mount(hc1, epoch=1, ports=[_port()])

    ont = GraphAOntology(
        ontology_version="1.0",
        domain_namespace="capital_markets",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="https://example.org/Instrument",
                concept_name="Instrument",
                description="Financial instrument traded across venues.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[
                    ConceptTableBinding(source_id="src1", table_id="src1:tbl_inst", col_name="isin")
                ],
            )
        ],
    )
    prof = SourceProfile(
        source_id="src1",
        schema_fingerprint="f" * 64,
        table_count=2,
        tables=[
            TableProfile(
                table_id="src1:tbl_inst",
                table_name="tbl_inst",
                row_count_est=10,
                columns=[_col("isin"), _col("mic")],
            ),
            TableProfile(
                table_id="src1:orders",
                table_name="orders",
                row_count_est=10,
                columns=[_col("order_id")],
            ),
        ],
    )
    ir = _ir(mounts=[mount])
    ir.project_id = "fed_demo"

    # Verify resolve_registry_hub_table_ids matches ontology concept binding cleanly.
    reg_tids = resolve_registry_hub_table_ids(pack, [mount], ont, prof.tables)
    assert reg_tids == frozenset({"src1:tbl_inst"})

    meta = RevisionMetadata(actor="human", reason="test seed")
    ont_pl = ont.model_dump(mode="json")
    prof_pl = prof.model_dump(mode="json")
    pack_pl = pack.model_dump(mode="json")
    mount_pl = mount.model_dump(mode="json")
    ir_pl = ir.model_dump(mode="json")
    ps.commit_changeset(
        ProjectChangeSet(
            project_id="fed_demo",
            required_lease_epoch=view.lease_fence_epoch,
            source_mutations=[
                SourceMutation(
                    action="upsert",
                    source_id="src1",
                    kind="sqlite",
                    uri_or_filename="sqlite://test",
                    connector_config={
                        "adapter_id": "sqlite",
                        "display_name": "Src1",
                        "uri_or_path": "sqlite://test",
                    },
                    status="READY_OFFLINE",
                    table_count=2,
                )
            ],
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(ont_pl),
                    payload=ont_pl,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="prof-1",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src1",
                    wave_id=wid,
                    content_sha256=sha256_jcs(prof_pl),
                    payload=prof_pl,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="conf-1",
                    kind=ArtifactKind.CONFORMANCE_SNAPSHOT,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(pack_pl),
                    payload=pack_pl,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="mnt-1",
                    kind=ArtifactKind.MOUNTED_CONTRACT,
                    key="equities:hub_instrument",
                    wave_id=wid,
                    content_sha256=sha256_jcs(mount_pl),
                    payload=mount_pl,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="ir-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(ir_pl),
                    payload=ir_pl,
                    metadata=meta,
                ),
            ],
        )
    )
    # Mark wave active_vault_ir_rev_id + certification_status so verify_vault proceeds.
    v2 = ps.get_project_view("fed_demo")
    ps.commit_changeset(
        ProjectChangeSet(
            project_id="fed_demo",
            required_lease_epoch=v2.lease_fence_epoch,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id=wid,
                    ontology_rev_id="ont-1",
                    active_vault_ir_rev_id="ir-1",
                    certification_status="CERTIFIED",
                )
            ],
        )
    )

    _, _, clusters, _, _, _, ctx = load_verifier_inputs(ps, rt, tmp_path, "fed_demo")
    assert ctx.conformance_pack is not None
    assert len(ctx.mounted_contracts) == 1
    assert len(ctx.logical_ports) == 1
    # tbl_inst is isolated as an anchor hub cluster by registry_hub_table_ids -> cluster_tables()
    cluster_sets = [set(tids) for _, tids in clusters]
    assert {"src1:tbl_inst"} in cluster_sets

    scorecard = get_vault_scorecard(ps, rt, "fed_demo", limit=200)
    by_rule = {c.rule_id: c for c in scorecard.checks}
    assert by_rule["DV-CONF-004"].gate == "V5"
    assert by_rule["DV-CONF-004"].status == "FAIL"
    assert by_rule["DV-CONF-001"].status == "PASS"
    assert by_rule["DV-CONF-002"].status == "PASS"
    assert by_rule["DV-CONF-003"].status == "PASS"

    vsvc = VaultService(
        project_service=ps,
        runtime_store=rt,
        secret_store=secrets,
        workspace_root=tmp_path,
    )
    with pytest.raises(OpenDVError) as exc_info:
        vsvc.verify_vault("fed_demo")
    assert exc_info.value.error_code == ErrorCode.REVISION_CONFLICT
    assert exc_info.value.http_status == 409
    assert exc_info.value.context is not None
    assert exc_info.value.context["reason"] == MOUNTED_EPOCH_SUPERSEDED

    # apply_vault_waivers() rejects with 409 BEFORE mutating SQLite (zero new waivers / IR revs).
    from opendv.models.wire_dtos_vault import VaultBuildReq, WaiverSubmitReq
    from opendv.service.workflows._vault_requests import build_initial_modeling_request

    before_view = ps.get_project_view("fed_demo")
    before_waivers = ps.list_artifacts("fed_demo", kind=ArtifactKind.VAULT_WAIVER)
    before_ir_rev = next(w for w in before_view.waves if w.wave_id == wid).active_vault_ir_rev_id
    with pytest.raises(OpenDVError) as exc_w:
        vsvc.apply_vault_waivers(
            "fed_demo",
            [
                WaiverSubmitReq(
                    waiver_id="WAIV-test0001",
                    rule_id="DV-AP-001",
                    entity_name="sat_x",
                    rationale="Steward waiver rationale that must not persist on 409.",
                )
            ],
        )
    assert exc_w.value.error_code == ErrorCode.REVISION_CONFLICT
    assert exc_w.value.http_status == 409
    assert exc_w.value.context is not None
    assert exc_w.value.context["reason"] == MOUNTED_EPOCH_SUPERSEDED
    assert ps.list_artifacts("fed_demo", kind=ArtifactKind.VAULT_WAIVER) == before_waivers
    after_view = ps.get_project_view("fed_demo")
    assert next(w for w in after_view.waves if w.wave_id == wid).active_vault_ir_rev_id == before_ir_rev

    # build_initial_modeling_request() propagates mounted_contracts onto DVModelingRequest.
    from tests.helpers.mock_harness import DeterministicMockHarness

    m_req = build_initial_modeling_request(
        ps,
        rt,
        tmp_path,
        view=after_view,
        run_id="run-fed-prop",
        req=VaultBuildReq(policy="balanced"),
        harness=DeterministicMockHarness(),
    )
    assert len(m_req.mounted_contracts) == 1
    assert m_req.mounted_contracts[0].entity_name == "hub_instrument"


def test_diamond_additive_bindings_reorder_epoch_masking_recursive_bridge_and_packs(
    tmp_path: Path,
) -> None:
    # 1. Multi-domain diamond mount with distinct table_id keys & identical canonical grain passes DV-CONF-001.
    hc_eq = _hub_contract(epoch=1, ports=[_port()]).model_copy(
        update={
            "grain_lock": LockedHubGrainSpec(
                canonical_bk_tuple=("isin", "mic"),
                key_tier="TIER_1_GLOBAL_STANDARD",
                bk_types={"isin": "UTF8_STRING", "mic": "UTF8_STRING"},
                bkcc_literals={"eq:inst": "GLOBAL"},
                bkcc_cols={"eq:inst": None},
            )
        }
    )
    hc_fi = _hub_contract(epoch=1, ports=[]).model_copy(
        update={
            "owner_project_id": "fixed_income",
            "grain_lock": LockedHubGrainSpec(
                canonical_bk_tuple=("isin", "mic"),
                key_tier="TIER_1_GLOBAL_STANDARD",
                bk_types={"isin": "UTF8_STRING", "mic": "UTF8_STRING"},
                bkcc_literals={"fi:inst": "GLOBAL"},
                bkcc_cols={"fi:inst": None},
            ),
        }
    )
    ok_diam = run_v1_to_v6_gates(
        _ir(mounts=[_mount(hc_eq, upstream="equities"), _mount(hc_fi, upstream="fixed_income")]),
        VerifierContext(),
        include_v6b=False,
    )
    assert not [d for d in ok_diam.all_diagnostics if d.rule_id == "DV-CONF-001"]

    # Additive epoch bump adding a new table_id binding passes DV-CONF-004.
    hc_ep2_add = hc_eq.model_copy(
        update={
            "contract_epoch": 2,
            "grain_lock": hc_eq.grain_lock.model_copy(
                update={"bkcc_literals": {"eq:inst": "GLOBAL", "eq:inst_v2": "GLOBAL"}}
            ),
        }
    )
    ok_ep2 = run_v1_to_v6_gates(
        _ir(mounts=[_mount(hc_eq, epoch=1, ports=[_port()])]),
        VerifierContext(conformance_pack=EnterpriseConformancePack(hubs=[hc_ep2_add])),
        include_v6b=False,
    )
    assert not [d for d in ok_ep2.all_diagnostics if d.rule_id == "DV-CONF-004"]

    # Mutating a shared table_id bkcc_literal across epoch bump triggers DV-CONF-004.
    hc_ep2_mut = hc_eq.model_copy(
        update={
            "contract_epoch": 2,
            "grain_lock": hc_eq.grain_lock.model_copy(
                update={"bkcc_literals": {"eq:inst": "DIFFERENT"}}
            ),
        }
    )
    bad_ep2 = run_v1_to_v6_gates(
        _ir(mounts=[_mount(hc_eq, epoch=1, ports=[_port()])]),
        VerifierContext(conformance_pack=EnterpriseConformancePack(hubs=[hc_ep2_mut])),
        include_v6b=False,
    )
    assert any(d.rule_id == "DV-CONF-004" for d in bad_ep2.all_diagnostics)

    # 2. Reordered hash_recipe.key_columns (["mic", "isin"] vs ("isin", "mic")), missing hash_recipe,
    #    missing bk_types column, and hub_contract.hub_name != entity_name all trigger DV-CONF-001.
    reord_hub = _local_hub(bk_cols=("isin", "mic")).model_copy(
        update={"hash_recipe": _hub_recipe(["mic", "isin"], bkcc_literal="GLOBAL")}
    )
    rep_reord = run_v1_to_v6_gates(
        _ir(hubs=[reord_hub]),
        VerifierContext(conformance_pack=EnterpriseConformancePack(hubs=[hc_eq])),
        include_v6b=False,
    )
    assert any(
        d.rule_id == "DV-CONF-001" and "hash_recipe key columns" in d.message
        for d in rep_reord.all_diagnostics
    )
    no_rec_hub = _local_hub().model_copy(update={"hash_recipe": None})
    no_type_hub = _local_hub().model_copy(
        update={"columns": [c for c in _local_hub().columns if c.name != "mic"]}
    )
    rep_miss = run_v1_to_v6_gates(
        _ir(hubs=[no_rec_hub], mounts=[_mount(hc_eq, entity="hub_wrong_alias")]),
        VerifierContext(conformance_pack=EnterpriseConformancePack(hubs=[hc_eq])),
        include_v6b=False,
    )
    assert any(
        d.rule_id == "DV-CONF-001" and "missing hash_recipe" in d.message
        for d in rep_miss.all_diagnostics
    )
    assert any(
        d.rule_id == "DV-CONF-001" and d.entity_name == "hub_wrong_alias"
        for d in rep_miss.all_diagnostics
    )
    rep_notype = run_v1_to_v6_gates(
        _ir(hubs=[no_type_hub]),
        VerifierContext(conformance_pack=EnterpriseConformancePack(hubs=[hc_eq])),
        include_v6b=False,
    )
    assert any(
        d.rule_id == "DV-CONF-001" and "missing logical type" in d.message
        for d in rep_notype.all_diagnostics
    )

    # 3. Tied epoch prefers ACTIVE over SUPERSEDED regardless of pack order.
    hc_sup_tie = _hub_contract(epoch=2, status="SUPERSEDED", ports=[])
    hc_act_tie = _hub_contract(epoch=2, status="ACTIVE", ports=[_port()])
    rep_tie = run_v1_to_v6_gates(
        _ir(mounts=[_mount(hc_eq, epoch=1, ports=[_port()])]),
        VerifierContext(conformance_pack=EnterpriseConformancePack(hubs=[hc_act_tie, hc_sup_tie])),
        include_v6b=False,
    )
    assert not [d for d in rep_tie.all_diagnostics if d.rule_id == "DV-CONF-004"]

    # 4. Epoch regression in ir.mounted_contracts is NOT masked by newer ctx.mounted_contracts,
    #    and dropped contracts emit DV-CONF-004.
    prior_ep2 = _ir(mounts=[_mount(_hub_contract(epoch=2, ports=[_port()]), epoch=2, ports=[_port()])])
    rep_unmask = run_v1_to_v6_gates(
        _ir(mounts=[_mount(_hub_contract(epoch=1, ports=[_port()]), epoch=1, ports=[_port()])]),
        VerifierContext(
            prior_certified_ir=prior_ep2,
            mounted_contracts=[_mount(_hub_contract(epoch=2, ports=[_port()]), epoch=2, ports=[_port()])],
        ),
        include_v6b=False,
    )
    assert any(
        d.rule_id == "DV-CONF-004" and "regressed in IR" in d.message
        for d in rep_unmask.all_diagnostics
    )
    rep_drop = run_v1_to_v6_gates(_ir(mounts=[]), VerifierContext(prior_certified_ir=prior_ep2), include_v6b=False)
    assert any(d.rule_id == "DV-CONF-004" and "dropped" in d.message for d in rep_drop.all_diagnostics)

    # 5. Sibling satellite attr collisions checked without overwrite; local sat does not clobber port.
    locks_sib = EvolutionLockSpec(
        wave_number=1,
        locked_sat_specs={
            "sat_a": LockedSatelliteSpec(
                sat_kind="STANDARD", parent_name="hub_instrument", attr_types={"price": "UTF8_STRING"}
            ),
            "sat_b": LockedSatelliteSpec(
                sat_kind="STANDARD", parent_name="hub_instrument",
                attr_types={"price": DecimalType(precision=10, scale=2)},
            ),
        },
    )
    rep_sib = run_v1_to_v6_gates(
        _ir(mounts=[_mount(hc_eq, ports=[_port()])]),
        VerifierContext(evolution_locks=locks_sib),
        include_v6b=False,
    )
    assert any(d.rule_id == "DV-CONF-004" and "sat_a" in d.message for d in rep_sib.all_diagnostics)

    # 6. Broken local recursive hal_* Bridge with a mounted contract triggers DV-STR-016,
    #    and mounted Link references fail closed without silent stripping.
    local_hub = _local_hub("hub_org", concept_uri="https://example.org/Org", bk_cols=("org_id",))
    bad_rec_bridge = PitBridgeSpec(
        object_name="brg_org_rec",
        object_kind="BRIDGE",
        root_hub="hub_org",
        target_satellites_or_links=[],
        grain_cols=["hk_org"],
        recursive_hal_link="lnk_missing_hal",
        max_recursion_depth=4,
    )
    mounted_lnk = _mount(None, upstream="equities", entity="lnk_eq_trade")
    esat_mounted = CertifiedSatelliteSpec(
        sat_name="esat_eq_trade", sat_kind="ESAT", parent_name="lnk_eq_trade",
        source_id="src1", source_table_id="src1:inst", driving_keys=["hk_instrument"],
        physical_hints=PhysicalLayoutHints(),
    )
    brg_mounted_lnk = PitBridgeSpec(
        object_name="brg_mounted_lnk",
        object_kind="BRIDGE",
        root_hub="hub_org",
        target_satellites_or_links=["lnk_eq_trade"],
        grain_cols=["hk_org"],
    )
    rep_brg = run_v1_to_v6_gates(
        _ir(
            hubs=[local_hub],
            sats=[esat_mounted],
            pits=[bad_rec_bridge, brg_mounted_lnk],
            mounts=[_mount(hc_eq), mounted_lnk],
        ),
        VerifierContext(),
        include_v6b=False,
    )
    d16 = [d for d in rep_brg.all_diagnostics if d.rule_id == "DV-STR-016"]
    assert any(d.entity_name == "brg_org_rec" for d in d16)
    assert any(d.entity_name == "brg_mounted_lnk" for d in d16)
    assert any(
        d.rule_id == "DV-STR-007" and "mounted Link" in d.message
        for d in rep_brg.all_diagnostics
    )

    # 7. Multiple active CONFORMANCE_SNAPSHOT artifacts merge deterministically; conflicts fail closed.
    from opendv.service.workflows._vault_conformance import load_conformance_and_mounts

    opendv_home = tmp_path / ".opendv_packs"
    user_state = tmp_path / "user_state_packs"
    host_id = local_host_id(state_dir=user_state)
    rt = SqliteRuntimeStore(opendv_home, host_id=host_id)
    ps = ProjectService(SqliteProjectStore(opendv_home), rt, user_state_dir=user_state, host_id=host_id)
    view = ps.init_project("pack_merge", "pack_merge", ProjectSettingsSnapshot())
    wid = view.open_wave_id
    assert wid is not None
    p_a = EnterpriseConformancePack(hubs=[_hub_contract(hub_name="hub_alpha")]).model_dump(mode="json")
    p_b = EnterpriseConformancePack(hubs=[_hub_contract(hub_name="hub_beta")]).model_dump(mode="json")
    meta = RevisionMetadata(actor="human", reason="merge test")
    ps.commit_changeset(
        ProjectChangeSet(
            project_id="pack_merge",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="c-a", kind=ArtifactKind.CONFORMANCE_SNAPSHOT, key="dom_a",
                    wave_id=wid, content_sha256=sha256_jcs(p_a), payload=p_a, metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="c-b", kind=ArtifactKind.CONFORMANCE_SNAPSHOT, key="dom_b",
                    wave_id=wid, content_sha256=sha256_jcs(p_b), payload=p_b, metadata=meta,
                ),
            ],
        )
    )
    merged_pack, _, _ = load_conformance_and_mounts(
        ps, "pack_merge", next(w for w in ps.get_project_view("pack_merge").waves if w.wave_id == wid)
    )
    assert merged_pack is not None
    assert {h.hub_name for h in merged_pack.hubs} == {"hub_alpha", "hub_beta"}

    # Conflicting snapshot for identical (hub_name, owner_project_id, epoch, status) fails closed.
    v_cur = ps.get_project_view("pack_merge")
    p_conflict = EnterpriseConformancePack(
        hubs=[_hub_contract(hub_name="hub_alpha", bk_tuple=("cusip",), bk_types={"cusip": "UTF8_STRING"})]
    ).model_dump(mode="json")
    ps.commit_changeset(
        ProjectChangeSet(
            project_id="pack_merge",
            required_lease_epoch=v_cur.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="c-conf", kind=ArtifactKind.CONFORMANCE_SNAPSHOT, key="dom_conflict",
                    wave_id=wid, content_sha256=sha256_jcs(p_conflict), payload=p_conflict, metadata=meta,
                ),
            ],
        )
    )
    with pytest.raises(OpenDVError) as exc_conf:
        load_conformance_and_mounts(
            ps, "pack_merge", next(w for w in ps.get_project_view("pack_merge").waves if w.wave_id == wid)
        )
    assert exc_conf.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
