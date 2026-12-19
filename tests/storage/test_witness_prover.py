"""Tests for WP-1C.1 Item 37: offline :memory: DuckDB WitnessVectorSpec prover & PII guard."""

from __future__ import annotations

import pytest

from opendv.models.conformance import (
    EnterpriseHubContractSpec,
    MountedEntityContractSpec,
    WitnessVectorSpec,
)
from opendv.models.errors import CONFORMANCE_CONTRACT_VIOLATION, ErrorCode, OpenDVError
from opendv.models.evolution_lock import LockedHubGrainSpec
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.ir_kernel import ZERO_KEY_ERROR, ZERO_KEY_UNKNOWN, execute_hash_recipe
from opendv.models.vault_ir import DecimalType, LinkParticipantSpec
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    IRField,
    LinkParticipantHashSpec,
    PhysicalLayoutHints,
)
from opendv.storage.prover._witness_prover import (
    prove_hash_recipe_witness_vectors,
    prove_mounted_witness_vectors,
    validate_witness_vector_pii,
)
from opendv.storage.prover.duckdb_prover import DuckDbProverAdapter


def _term() -> GlossaryTermSpec:
    return GlossaryTermSpec(
        label="Instrument",
        definition="Synthetic financial instrument identifier for offline hash proofs.",
    )


def _hub_recipe(
    cols: list[str],
    *,
    bkcc_literal: str | None = "GLOBAL",
    bkcc_col: str | None = None,
    sort_alpha: bool = False,
) -> HashRecipeSpec:
    return HashRecipeSpec(
        target_col="hk_instrument",
        recipe_kind="HUB_HK",
        bkcc_literal=bkcc_literal,
        bkcc_col=bkcc_col,
        source_columns=cols,
        key_columns=cols,
        sort_alphabetically=sort_alpha,
    )


def _vec(
    inputs: dict[str, str],
    recipe: HashRecipeSpec,
    *,
    key_tier: str = "TIER_1_GLOBAL_STANDARD",
    bkcc_literal: str | None = None,
    col_types: dict[str, object] | None = None,
) -> WitnessVectorSpec:
    row = dict(inputs)
    eff_recipe = recipe
    if recipe.bkcc_col is not None and bkcc_literal is not None:
        row.setdefault(recipe.bkcc_col, bkcc_literal)
    elif (
        recipe.bkcc_col is None
        and bkcc_literal is not None
        and key_tier != "TIER_1_GLOBAL_STANDARD"
    ):
        eff_recipe = recipe.model_copy(update={"bkcc_literal": bkcc_literal})
    expected = execute_hash_recipe(
        eff_recipe,
        row,
        key_tier=key_tier,  # type: ignore[arg-type]
        column_types=col_types,  # type: ignore[arg-type]
    )
    return WitnessVectorSpec(inputs=inputs, bkcc_literal=bkcc_literal, expected_hk_hex=expected)


def test_witness_prover_bit_exact_parity_across_tiers_types_and_sentinels() -> None:
    # Tier 1 composite string keys
    rec_t1 = _hub_recipe(["isin", "mic"], bkcc_literal="GLOBAL")
    vecs_t1 = [
        _vec({"isin": "US0378331005", "mic": "XNAS"}, rec_t1),
        _vec({"isin": "GB0002374006", "mic": "XLON"}, rec_t1),
        WitnessVectorSpec(inputs={"isin": "", "mic": ""}, expected_hk_hex=ZERO_KEY_UNKNOWN),
    ]
    ok, ces = prove_hash_recipe_witness_vectors(
        rec_t1, vecs_t1, key_tier="TIER_1_GLOBAL_STANDARD", entity_name="hub_instrument"
    )
    assert ok and ces == []

    # Tier 1 single-key -1 / -2 sentinels
    rec_single = _hub_recipe(["acct_code"], bkcc_literal="GLOBAL")
    vecs_sent = [
        WitnessVectorSpec(inputs={"acct_code": "-1"}, expected_hk_hex=ZERO_KEY_UNKNOWN),
        WitnessVectorSpec(inputs={"acct_code": "-2"}, expected_hk_hex=ZERO_KEY_ERROR),
    ]
    ok_s, ces_s = prove_hash_recipe_witness_vectors(
        rec_single, vecs_sent, key_tier="TIER_1_GLOBAL_STANDARD", entity_name="hub_acct"
    )
    assert ok_s and ces_s == []

    # Tier 2 with bkcc_col + typed INT64 / DecimalType(18, 4) / DATE32
    rec_t2 = _hub_recipe(["lot_id", "unit_price", "trade_dt"], bkcc_literal="CRM", bkcc_col="src_sys")
    col_types = {
        "lot_id": "INT64",
        "unit_price": DecimalType(precision=18, scale=4),
        "trade_dt": "DATE32",
    }
    vecs_t2 = [
        _vec(
            {"lot_id": "42", "unit_price": "123.4500", "trade_dt": "2026-06-15"},
            rec_t2,
            key_tier="TIER_2_ENTERPRISE_SOR",
            bkcc_literal="ERP",
            col_types=col_types,
        )
    ]
    ok_t2, ces_t2 = prove_hash_recipe_witness_vectors(
        rec_t2,
        vecs_t2,
        key_tier="TIER_2_ENTERPRISE_SOR",
        col_types=col_types,  # type: ignore[arg-type]
        entity_name="hub_lot",
    )
    assert ok_t2 and ces_t2 == []

    # Tier 3 with per-vector bkcc_literal
    rec_t3 = _hub_recipe(["local_key"], bkcc_literal=None)
    vecs_t3 = [
        _vec({"local_key": "K100"}, rec_t3, key_tier="TIER_3_LOCAL_SCOPED", bkcc_literal="EQ_DOM"),
    ]
    ok_t3, ces_t3 = prove_hash_recipe_witness_vectors(
        rec_t3, vecs_t3, key_tier="TIER_3_LOCAL_SCOPED", entity_name="hub_eq_local"
    )
    assert ok_t3 and ces_t3 == []


def test_mounted_witness_prover_dv_dyn_006_and_007_via_duckdb_adapter() -> None:
    rec = _hub_recipe(["isin", "mic"], bkcc_literal="GLOBAL")
    vecs = [
        _vec({"isin": "US0378331005", "mic": "XNAS"}, rec),
        _vec({"isin": "US5949181045", "mic": "XNAS"}, rec),
    ]
    hc = EnterpriseHubContractSpec(
        hub_name="hub_instrument",
        concept_uri="https://example.org/Instrument",
        glossary_term=_term(),
        contract_epoch=1,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=("isin", "mic"),
            key_tier="TIER_1_GLOBAL_STANDARD",
            bk_types={"isin": "UTF8_STRING", "mic": "UTF8_STRING"},
        ),
        hash_recipe=rec,
        witness_vectors=vecs,
        owner_project_id="equities",
        target_schema_hint="core_vault",
    )
    mount = MountedEntityContractSpec(
        upstream_project_id="equities",
        upstream_wave_number=1,
        entity_name="hub_instrument",
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=1,
        contract_sha256="c" * 64,
        hub_contract=hc,
    )
    sat = CertifiedSatelliteSpec(
        sat_name="sat_risk_inst",
        sat_kind="STANDARD",
        parent_name="hub_instrument",
        source_id="src1",
        source_table_id="src1:risk",
        columns=[
            IRField(field_id=1, name="hk_instrument", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
            IRField(field_id=3, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
            IRField(field_id=4, name="hash_diff", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
        ],
        physical_hints=PhysicalLayoutHints(),
    )
    lnk_ok = CertifiedLinkSpec(
        link_name="lnk_risk_inst",
        link_kind="STANDARD",
        participants=[
            LinkParticipantSpec(
                hub_name="hub_instrument",
                role_name="inst",
                fk_col_name="hk_instrument",
                source_col_names=["sec_isin", "sec_mic"],
            ),
        ],
        columns=[
            IRField(field_id=1, name="hk_risk_inst", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=2, name="hk_instrument", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False),
            IRField(field_id=3, name="load_dts", logical_type="TIMESTAMP_UTC_US", nullable=False, is_pii=False),
            IRField(field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        ],
        hash_recipe=HashRecipeSpec(
            target_col="hk_risk_inst",
            recipe_kind="LINK_HK",
            source_columns=["sec_isin", "sec_mic"],
            sort_alphabetically=False,
            participant_specs=[
                LinkParticipantHashSpec(
                    hub_name="hub_instrument",
                    role_name="inst",
                    key_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_literal="GLOBAL",
                    source_columns=["sec_isin", "sec_mic"],
                )
            ],
        ),
        physical_hints=PhysicalLayoutHints(),
    )
    ir_ok = CertifiedVaultIR(
        project_id="risk_bv",
        ontology_version="1.0",
        wave_number=1,
        satellites=[sat],
        links=[lnk_ok],
        mounted_contracts=[mount],
    )
    adapter = DuckDbProverAdapter()
    rep_ok = adapter.prove(ir_ok, [], real_row_proving=False)
    assert rep_ok.dyn_results["DV-DYN-006"] is True
    assert rep_ok.dyn_results["DV-DYN-007"] is True

    # Mismatched Link participant BKCC -> DV-DYN-007 False.
    lnk_bad = lnk_ok.model_copy(
        update={
            "hash_recipe": lnk_ok.hash_recipe.model_copy(  # type: ignore[union-attr]
                update={
                    "participant_specs": [
                        LinkParticipantHashSpec(
                            hub_name="hub_instrument",
                            role_name="inst",
                            key_tier="TIER_2_ENTERPRISE_SOR",
                            bkcc_literal="WRONG",
                            source_columns=["sec_isin", "sec_mic"],
                        )
                    ]
                }
            )
        }
    )
    ir_bad_lnk = ir_ok.model_copy(update={"links": [lnk_bad]})
    rep_bad_lnk = adapter.prove(ir_bad_lnk, [], real_row_proving=False)
    assert rep_bad_lnk.dyn_results["DV-DYN-006"] is True
    assert rep_bad_lnk.dyn_results["DV-DYN-007"] is False
    assert any(c.get("issue") == "witness_vector_hk_mismatch" for c in rep_bad_lnk.counterexamples)

    # Corrupted expected_hk_hex fails DV-DYN-006 and DV-DYN-007 without leaking input values.
    bad_hc = hc.model_copy(
        update={
            "witness_vectors": [
                WitnessVectorSpec(inputs={"isin": "US0378331005", "mic": "XNAS"}, expected_hk_hex="1" * 64)
            ]
        }
    )
    ir_bad_vec = ir_ok.model_copy(
        update={"mounted_contracts": [mount.model_copy(update={"hub_contract": bad_hc})]}
    )
    w_dyn, w_ce = prove_mounted_witness_vectors(ir_bad_vec)
    assert w_dyn["DV-DYN-006"] is False and w_dyn["DV-DYN-007"] is False
    assert w_ce and "US0378331005" not in str(w_ce)

    # Local Hub with reversed column order / wrong bkcc -> DV-DYN-006 False.
    bad_local_hub = CertifiedHubSpec(
        hub_name="hub_instrument",
        key_tier="TIER_1_GLOBAL_STANDARD",
        columns=[
            IRField(field_id=1, name="hk_instrument", logical_type="FIXED_BINARY_32", nullable=False, is_pii=False)
        ],
        hash_recipe=_hub_recipe(["mic", "isin"], bkcc_literal="GLOBAL"),
        physical_hints=PhysicalLayoutHints(),
    )
    ir_bad_hub = CertifiedVaultIR(
        project_id="risk_bv",
        ontology_version="1.0",
        wave_number=1,
        hubs=[bad_local_hub],
        satellites=[sat],
        mounted_contracts=[mount],
    )
    h_dyn, _ = prove_mounted_witness_vectors(ir_bad_hub)
    assert h_dyn["DV-DYN-006"] is False


@pytest.mark.parametrize(
    "bad_inputs,expected_hex",
    [
        ({"email": "alice@corp.example"}, "a" * 64),
        ({"tax_id": "123-45-6789"}, "a" * 64),
        ({"isin": "<MASKED_PII>"}, "a" * 64),
        ({"isin": "[REDACTED_EMAIL]"}, "a" * 64),
        ({"isin": "US0378331005"}, "not-64-hex"),
    ],
)
def test_witness_prover_pii_and_placeholder_guard_fails_closed(
    bad_inputs: dict[str, str],
    expected_hex: str,
) -> None:
    # Bypass Pydantic construction with model_construct to prove runtime re-validation fires.
    bypassed = WitnessVectorSpec.model_construct(
        inputs=bad_inputs, bkcc_literal=None, expected_hk_hex=expected_hex
    )
    with pytest.raises(OpenDVError) as exc_info:
        validate_witness_vector_pii(bypassed, entity_name="hub_instrument")
    assert exc_info.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
    assert exc_info.value.context is not None
    assert exc_info.value.context["reason"] == CONFORMANCE_CONTRACT_VIOLATION

    # Also fail closed through DuckDbProverAdapter.prove() before DuckDB execution.
    rec = _hub_recipe(["isin"], bkcc_literal="GLOBAL")
    hc = EnterpriseHubContractSpec.model_construct(
        hub_name="hub_instrument",
        concept_uri="https://example.org/Instrument",
        glossary_term=_term(),
        contract_epoch=1,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=("isin",),
            key_tier="TIER_1_GLOBAL_STANDARD",
            bk_types={"isin": "UTF8_STRING"},
        ),
        hash_recipe=rec,
        witness_vectors=[bypassed],
        exported_ports=[],
        owner_project_id="equities",
        target_schema_hint="core_vault",
        status="ACTIVE",
    )
    mount = MountedEntityContractSpec.model_construct(
        upstream_project_id="equities",
        upstream_wave_number=1,
        entity_name="hub_instrument",
        mount_role="EXTERNAL_READ_ONLY",
        contract_epoch=1,
        contract_sha256="c" * 64,
        hub_contract=hc,
        logical_ports=[],
    )
    ir = CertifiedVaultIR(
        project_id="risk_bv",
        ontology_version="1.0",
        wave_number=1,
        mounted_contracts=[mount],
    )
    with pytest.raises(OpenDVError) as exc_info2:
        DuckDbProverAdapter().prove(ir, [], real_row_proving=False)
    assert exc_info2.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
    assert exc_info2.value.context is not None
    assert exc_info2.value.context["reason"] == CONFORMANCE_CONTRACT_VIOLATION


def test_witness_prover_rejects_unsafe_ident_and_bkcc_placeholder() -> None:
    rec_bad_ident = _hub_recipe(["isin; DROP TABLE x"], bkcc_literal="GLOBAL")
    vec = WitnessVectorSpec(inputs={"isin": "US0378331005"}, expected_hk_hex="a" * 64)
    with pytest.raises(OpenDVError) as exc1:
        prove_hash_recipe_witness_vectors(rec_bad_ident, [vec], entity_name="hub_instrument")
    assert exc1.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

    rec_bad_bkcc = _hub_recipe(["isin"], bkcc_literal="[REDACTED_TOKEN]")
    with pytest.raises(OpenDVError) as exc2:
        prove_hash_recipe_witness_vectors(rec_bad_bkcc, [vec], entity_name="hub_instrument")
    assert exc2.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED


def test_witness_prover_rejects_drifted_bkcc_on_tier2_tier3_and_source_bindings() -> None:
    # TIER_2 recipe with drifted bkcc_literal="WRONG" must NOT be overwritten by vec.bkcc_literal="ERP".
    rec_t2_ok = _hub_recipe(["lot_id"], bkcc_literal="ERP")
    vec_t2 = _vec({"lot_id": "42"}, rec_t2_ok, key_tier="TIER_2_ENTERPRISE_SOR", bkcc_literal="ERP")
    rec_t2_bad = _hub_recipe(["lot_id"], bkcc_literal="WRONG")
    ok_t2, ce_t2 = prove_hash_recipe_witness_vectors(
        rec_t2_bad, [vec_t2], key_tier="TIER_2_ENTERPRISE_SOR", entity_name="hub_lot"
    )
    assert not ok_t2 and any(c.get("issue") == "witness_bkcc_literal_mismatch" for c in ce_t2)

    # TIER_3 mounted local_hub with drifted bkcc_literal or missing bkcc_literal fails closed.
    rec_t3_up = _hub_recipe(["local_key"], bkcc_literal="EQ_DOM")
    vec_t3 = _vec(
        {"local_key": "K100"}, rec_t3_up, key_tier="TIER_3_LOCAL_SCOPED", bkcc_literal="EQ_DOM"
    )
    hc = EnterpriseHubContractSpec(
        hub_name="hub_eq_local",
        concept_uri="https://example.org/Local",
        glossary_term=_term(),
        contract_epoch=1,
        grain_lock=LockedHubGrainSpec(
            canonical_bk_tuple=("local_key",),
            key_tier="TIER_3_LOCAL_SCOPED",
            bk_types={"local_key": "UTF8_STRING"},
        ),
        hash_recipe=rec_t3_up,
        witness_vectors=[vec_t3],
        owner_project_id="equities",
        target_schema_hint="core_vault",
    )
    mount = MountedEntityContractSpec(
        upstream_project_id="equities",
        upstream_wave_number=1,
        entity_name="hub_eq_local",
        mount_role="HUB_FEEDER",
        contract_epoch=1,
        contract_sha256="d" * 64,
        hub_contract=hc,
    )
    from opendv.models.vault_ir_certified import SourceBindingSpec

    for bad_rec in (
        _hub_recipe(["local_key"], bkcc_literal="DRIFTED"),
        _hub_recipe(["local_key"], bkcc_literal=None),
    ):
        ir_local = CertifiedVaultIR(
            project_id="risk",
            ontology_version="1.0",
            wave_number=1,
            hubs=[
                CertifiedHubSpec(
                    hub_name="hub_eq_local",
                    key_tier="TIER_3_LOCAL_SCOPED",
                    columns=[
                        IRField(
                            field_id=1, name="hk_eq_local", logical_type="FIXED_BINARY_32",
                            nullable=False, is_pii=False,
                        )
                    ],
                    hash_recipe=bad_rec,
                    physical_hints=PhysicalLayoutHints(),
                )
            ],
            mounted_contracts=[mount],
        )
        dyn, _ = prove_mounted_witness_vectors(ir_local)
        assert dyn["DV-DYN-006"] is False

    # Source binding hash_recipe with drifted bkcc_literal fails even when top-level hub recipe matches.
    ir_sb = CertifiedVaultIR(
        project_id="risk",
        ontology_version="1.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_eq_local",
                key_tier="TIER_3_LOCAL_SCOPED",
                columns=[
                    IRField(
                        field_id=1, name="hk_eq_local", logical_type="FIXED_BINARY_32",
                        nullable=False, is_pii=False,
                    )
                ],
                hash_recipe=rec_t3_up,
                source_bindings=[
                    SourceBindingSpec(
                        source_id="s1",
                        table_id="s1:tbl",
                        col_mappings={"local_key": "local_key"},
                        key_tier="TIER_3_LOCAL_SCOPED",
                        hash_recipe=_hub_recipe(["local_key"], bkcc_literal="BAD_SB"),
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
        ],
        mounted_contracts=[mount],
    )
    dyn_sb, ce_sb = prove_mounted_witness_vectors(ir_sb)
    assert dyn_sb["DV-DYN-006"] is False
    assert any("s1:tbl" in str(c.get("entity_name")) for c in ce_sb)

    # Pre-DuckDB validation rejects placeholder in local_hub/participant recipe bkcc_literal.
    ir_bad_rec = ir_sb.model_copy(
        update={
            "hubs": [
                ir_sb.hubs[0].model_copy(
                    update={"hash_recipe": _hub_recipe(["local_key"], bkcc_literal="[REDACTED_X]")}
                )
            ]
        }
    )
    with pytest.raises(OpenDVError) as exc_rec:
        prove_mounted_witness_vectors(ir_bad_rec)
    assert exc_rec.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED

    # Context-supplied mounted_contracts propagate through DuckDbProverAdapter.prove().
    ir_no_embed = CertifiedVaultIR(
        project_id="risk",
        ontology_version="1.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_eq_local",
                key_tier="TIER_3_LOCAL_SCOPED",
                columns=[
                    IRField(
                        field_id=1, name="hk_eq_local", logical_type="FIXED_BINARY_32",
                        nullable=False, is_pii=False,
                    )
                ],
                hash_recipe=_hub_recipe(["local_key"], bkcc_literal="DRIFTED"),
                physical_hints=PhysicalLayoutHints(),
            )
        ],
    )
    rep_ctx = DuckDbProverAdapter().prove(
        ir_no_embed, [], real_row_proving=False, mounted_contracts=[mount]
    )
    assert rep_ctx.dyn_results["DV-DYN-006"] is False


def test_witness_prover_delimiter_collision_missing_col_digest_key_pii_and_scrub() -> None:
    rec = _hub_recipe(["a", "b"], bkcc_literal="GLOBAL")
    v1 = _vec({"a": "A||B", "b": "C"}, rec)
    v2 = _vec({"a": "A", "b": "B||C"}, rec)
    assert v1.expected_hk_hex != v2.expected_hk_hex
    ok, ces = prove_hash_recipe_witness_vectors(
        rec, [v1, v2], key_tier="TIER_1_GLOBAL_STANDARD", entity_name="hub_delim"
    )
    assert ok and ces == []
    swapped = WitnessVectorSpec(inputs={"a": "A||B", "b": "C"}, expected_hk_hex=v2.expected_hk_hex)
    ok_sw, _ = prove_hash_recipe_witness_vectors(
        rec, [swapped], key_tier="TIER_1_GLOBAL_STANDARD", entity_name="hub_delim"
    )
    assert not ok_sw

    # Missing required column fails closed instead of coercing to NULL.
    missing_vec = WitnessVectorSpec(inputs={"a": "ONLY_A"}, expected_hk_hex=v1.expected_hk_hex)
    ok_m, ce_m = prove_hash_recipe_witness_vectors(
        rec, [missing_vec], key_tier="TIER_1_GLOBAL_STANDARD", entity_name="hub_delim"
    )
    assert not ok_m and any(c.get("issue") == "witness_missing_input_columns" for c in ce_m)

    # Digest-named keys cannot bypass RE_HEX_64 / HIGH_ENTROPY_SECRET / PII_TOKEN_RE guards.
    for key, val in (
        ("hk_test", "0123456789abcdef" * 4),
        ("salted_digest", "aBcDeF0123456789!@#$%^&*xYz987"),
        ("user_sha256", "deadbeef" * 8),
        ("isin", "<PII:0123456789abcdef>"),
    ):
        with pytest.raises(OpenDVError) as exc_pii:
            WitnessVectorSpec(inputs={key: val}, expected_hk_hex="a" * 64)
        assert exc_pii.value.error_code == ErrorCode.VERIFICATION_GATE_FAILED
        assert exc_pii.value.context is not None
        assert exc_pii.value.context["reason"] == CONFORMANCE_CONTRACT_VIOLATION

    # Error scrubbing fires even when scrub_fn=None so witness inputs never leak.
    rec_int = _hub_recipe(["lot_id"], bkcc_literal="GLOBAL")
    bad_type_vec = WitnessVectorSpec(inputs={"lot_id": "SECRET_VAL_XYZ"}, expected_hk_hex="a" * 64)
    ok_err, ce_err = prove_hash_recipe_witness_vectors(
        rec_int,
        [bad_type_vec],
        key_tier="TIER_1_GLOBAL_STANDARD",
        col_types={"lot_id": "INT64"},
        entity_name="hub_lot",
        scrub_fn=None,
    )
    assert not ok_err and ce_err
    assert "SECRET_VAL_XYZ" not in str(ce_err)
