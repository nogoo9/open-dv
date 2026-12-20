"""Unit tests for Layer-3 deterministic Bucket-A patch simulator and modeling exports."""

from __future__ import annotations

import pytest

from opendv.constraints import scan_fragility_surface as canonical_scan_surface
from opendv.modeling._prompt_helpers import scan_fragility_surface as helper_scan_surface
from opendv.modeling._skill_refs import PUBLIC_SKILL_NAMES
from opendv.modeling.patch_simulator import simulate_patch_plan
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.modeling_decisions import ProjectModelingDecision
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.scoring import PatchCandidateInput
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DraftField,
    DraftHubSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
)
from opendv.models.wire_dtos_vault import BucketAOperatorCall
from opendv.verifier.l1_codemods import run_l1_codemods
from opendv.verifier.v2_5_gates import build_evolution_lock_from_certified


def _sample_draft_and_profiles(
    *,
    wave_number: int = 1,
    key_tier: str = "TIER_1_GLOBAL_STANDARD",
    bkcc_value: str = "GLOBAL",
    amount_type: object = "INT32",
    include_alt_col: bool = False,
) -> tuple[DraftVaultIR, list[SourceProfile]]:
    attrs = [
        DraftField(name="amount", logical_type=amount_type, nullable=True, is_pii=False),  # type: ignore[arg-type]
        DraftField(name="line_seq", logical_type="INT64", nullable=True, is_pii=False),
    ]
    col_mappings = {"amount": "amount", "line_seq": "line_seq"}
    triage = [
        ColumnTriageEntry(
            table_id="src1:orders",
            col_name="order_id",
            disposition="MODELED",
            target_ref="hub_order.order_id",
        ),
        ColumnTriageEntry(
            table_id="src1:orders",
            col_name="amount",
            disposition="MODELED",
            target_ref="sat_order_core.amount",
        ),
        ColumnTriageEntry(
            table_id="src1:orders",
            col_name="line_seq",
            disposition="MODELED",
            target_ref="sat_order_core.line_seq",
        ),
    ]
    cols_prof = [
        ColumnProfile(
            col_name="order_id",
            sql_type="VARCHAR",
            nullable=False,
            is_pk=True,
            null_ratio=0.0,
            distinct_count_est=100,
            surrogate_score=0.1,
        ),
        ColumnProfile(
            col_name="amount",
            sql_type="INTEGER",
            nullable=True,
            is_pk=False,
            null_ratio=0.0,
            distinct_count_est=50,
            surrogate_score=0.0,
        ),
        ColumnProfile(
            col_name="line_seq",
            sql_type="BIGINT",
            nullable=True,
            is_pk=False,
            null_ratio=0.0,
            distinct_count_est=10,
            surrogate_score=0.0,
        ),
    ]
    if include_alt_col:
        attrs.append(
            DraftField(name="ext_code", logical_type="UTF8_STRING", nullable=True, is_pii=False)
        )
        col_mappings["ext_code"] = "ext_code"
        triage.append(
            ColumnTriageEntry(
                table_id="src1:orders",
                col_name="ext_code",
                disposition="MODELED",
                target_ref="sat_order_core.ext_code",
            )
        )
        cols_prof.append(
            ColumnProfile(
                col_name="ext_code",
                sql_type="VARCHAR",
                nullable=True,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=25,
                surrogate_score=0.0,
            )
        )

    draft = DraftVaultIR(
        project_id="proj-sim",
        wave_number=wave_number,
        ontology_version="1.0.0",
        hubs=[
            DraftHubSpec(
                hub_name="hub_order",
                key_tier=key_tier,  # type: ignore[arg-type]
                business_keys=[
                    BusinessKeyPart(
                        table_id="src1:orders",
                        col_name="order_id",
                        source_id="src1",
                        key_tier=key_tier,  # type: ignore[arg-type]
                        bkcc_value=bkcc_value,
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src1",
                        table_id="src1:orders",
                        col_mappings={"order_id": "order_id"},
                    )
                ],
            )
        ],
        satellites=[
            DraftSatelliteSpec(
                sat_name="sat_order_core",
                sat_kind="STANDARD",
                parent_name="hub_order",
                source_bindings=[
                    DraftSourceBinding(
                        source_id="src1",
                        table_id="src1:orders",
                        col_mappings=col_mappings,
                    )
                ],
                attributes=attrs,
            )
        ],
        column_triage=triage,
    )
    profiles = [
        SourceProfile(
            source_id="src1",
            schema_fingerprint="fp-src1",
            table_count=1,
            tables=[
                TableProfile(
                    table_id="src1:orders",
                    table_name="orders",
                    row_count_est=100,
                    columns=cols_prof,
                )
            ],
        )
    ]
    return draft, profiles


def test_skill_refs_and_surface_reexport() -> None:
    assert len(PUBLIC_SKILL_NAMES) == 8
    assert PUBLIC_SKILL_NAMES[-3:] == (
        "opendv-constraints",
        "opendv-scoring",
        "opendv-conformance",
    )
    assert helper_scan_surface is canonical_scan_surface


def test_missing_draft_ir_fails_closed() -> None:
    report = simulate_patch_plan(
        [
            PatchCandidateInput(
                patch_id="p1",
                ops=[
                    BucketAOperatorCall(
                        operator="WIDEN_TYPE_TO_DECIMAL",
                        sat_name="sat_order_core",
                        params={"target_column": "amount", "precision": "38", "scale": "10"},
                    )
                ],
            )
        ],
        draft_ir=None,
    )
    assert report.status == "UNSIMULATABLE_NO_DRAFT_IR"
    assert report.results == []


def test_stale_draft_sha_fails_closed() -> None:
    draft_a, profiles = _sample_draft_and_profiles(amount_type="INT32")
    draft_b, _ = _sample_draft_and_profiles(amount_type="INT64")
    _, cert_b, _ = run_l1_codemods(draft_b, profiles=profiles)

    report = simulate_patch_plan(
        [
            PatchCandidateInput(
                patch_id="p1",
                ops=[
                    BucketAOperatorCall(
                        operator="WIDEN_TYPE_TO_DECIMAL",
                        sat_name="sat_order_core",
                        params={"target_column": "amount", "precision": "38", "scale": "10"},
                    )
                ],
            )
        ],
        draft_ir=draft_a,
        profiles=profiles,
        baseline_ir=cert_b,
    )
    assert report.status == "UNSIMULATABLE_STALE_DRAFT"
    assert report.baseline_ir_sha256 is not None
    assert report.results == []


def test_max_patches_limit_enforced() -> None:
    draft, profiles = _sample_draft_and_profiles()
    patches = [
        PatchCandidateInput(
            patch_id=f"p{i}",
            ops=[
                BucketAOperatorCall(
                    operator="SET_BKCC",
                    target_hub="hub_order",
                    params={"bkcc_value": "GLOBAL"},
                )
            ],
        )
        for i in range(9)
    ]
    with pytest.raises(OpenDVError) as exc_info:
        simulate_patch_plan(patches, draft_ir=draft, profiles=profiles)
    assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT


def test_patch_candidates_outcomes_and_independence() -> None:
    draft, profiles = _sample_draft_and_profiles(amount_type="INT32")
    _, base_cert, _ = run_l1_codemods(draft, profiles=profiles)

    patches = [
        PatchCandidateInput(
            patch_id="p-invalid",
            ops=[
                BucketAOperatorCall(
                    operator="SET_BKCC",
                    target_hub="hub_missing",
                    params={"bkcc_value": "GLOBAL"},
                )
            ],
        ),
        PatchCandidateInput(
            patch_id="p-noop",
            ops=[
                BucketAOperatorCall(
                    operator="SET_BKCC",
                    target_hub="hub_order",
                    params={"bkcc_value": "GLOBAL"},
                )
            ],
        ),
        PatchCandidateInput(
            patch_id="p-widen",
            ops=[
                BucketAOperatorCall(
                    operator="WIDEN_TYPE_TO_DECIMAL",
                    sat_name="sat_order_core",
                    params={"target_column": "amount", "precision": "38", "scale": "10"},
                )
            ],
        ),
        PatchCandidateInput(
            patch_id="p-mas",
            ops=[
                BucketAOperatorCall(
                    operator="INJECT_MAS_CDK",
                    sat_name="sat_order_core",
                    params={"cdk_col": "line_seq"},
                )
            ],
        ),
    ]

    rep = simulate_patch_plan(
        patches,
        draft_ir=draft,
        profiles=profiles,
        baseline_ir=base_cert,
    )
    assert rep.status == "READY"
    assert rep.baseline_score is not None
    by_id = {r.patch_id: r for r in rep.results}

    assert by_id["p-invalid"].status == "REJECTED_INVALID_PARAMS"
    assert by_id["p-noop"].status == "REJECTED_NOOP"

    widen = by_id["p-widen"]
    assert widen.status == "APPLIED_VERIFIED"
    assert widen.score_before == rep.baseline_score
    assert widen.score_after is not None
    assert widen.score_after > widen.score_before
    assert widen.score_delta == round(widen.score_after - widen.score_before, 2)
    assert "CON-TYP-001" in widen.resolved_rule_ids

    # Independent evaluation: p-mas runs on original draft without p-widen mutation
    mas = by_id["p-mas"]
    assert mas.status == "APPLIED_VERIFIED"
    assert "CON-SAT-001" in mas.resolved_rule_ids
    assert "CON-TYP-001" not in mas.resolved_rule_ids


def test_companion_reroute_and_bucket_b_escalation() -> None:
    draft, profiles = _sample_draft_and_profiles(
        wave_number=2, key_tier="TIER_2_ENTERPRISE_SOR", bkcc_value="SRC1"
    )
    _, prior_cert, _ = run_l1_codemods(draft, profiles=profiles)
    locks: EvolutionLockSpec = build_evolution_lock_from_certified(prior_cert)

    rep = simulate_patch_plan(
        [
            PatchCandidateInput(
                patch_id="p-locked-bkcc",
                ops=[
                    BucketAOperatorCall(
                        operator="SET_BKCC",
                        target_hub="hub_order",
                        params={"bkcc_value": "NEW_SCOPE"},
                    )
                ],
            ),
            PatchCandidateInput(
                patch_id="p-companion-mas",
                ops=[
                    BucketAOperatorCall(
                        operator="INJECT_MAS_CDK",
                        sat_name="sat_order_core",
                        params={"cdk_col": "line_seq"},
                    )
                ],
            ),
        ],
        draft_ir=draft,
        profiles=profiles,
        locks=locks,
        prior_ir=prior_cert,
    )
    assert rep.status == "READY"
    by_id = {r.patch_id: r for r in rep.results}
    assert by_id["p-locked-bkcc"].status == "ESCALATED_BUCKET_B"
    assert by_id["p-companion-mas"].status == "ESCALATED_BUCKET_B"


def test_symbolic_regression_and_decision_conflict() -> None:
    draft, profiles = _sample_draft_and_profiles(amount_type="INT32", include_alt_col=True)
    bad_decision = ProjectModelingDecision(
        decision_id="dec-1",
        status="ACTIVE",
        origin="manual_steward",
        dedup_key="general:hub_bad:keep_order_hub",
        title="Keep order hub boundary",
        custom_direction="Do not create hub_bad from missing column.",
        scope_entities=["hub_bad"],
        created_at="2026-12-15T00:00:00Z",
        updated_at="2026-12-15T00:00:00Z",
    )
    # Promoting a missing source column creates hub_bad with an unresolvable BK (DV-COL-002 BLOCKER).
    regress_patch = PatchCandidateInput(
        patch_id="p-regress-v1",
        ops=[
            BucketAOperatorCall(
                operator="PROMOTE_COLUMN_TO_HUB",
                sat_name="sat_order_core",
                table_id="src1:orders",
                source_column="nonexistent_col",
                params={
                    "new_hub_name": "hub_bad",
                    "new_link_name": "lnk_order_bad",
                    "key_tier": "TIER_1_GLOBAL_STANDARD",
                },
            )
        ],
    )
    rep = simulate_patch_plan(
        [regress_patch],
        draft_ir=draft,
        profiles=profiles,
        modeling_preferences=ModelingPreferences(),
    )
    assert rep.status == "READY"
    res = rep.results[0]
    assert res.patch_id == "p-regress-v1"
    assert res.status == "REJECTED_SYMBOLIC_REGRESSION"
    assert "DV-COL-002" in res.introduced_rule_ids

    rep_dec = simulate_patch_plan(
        [regress_patch.model_copy(update={"patch_id": "p-conflict"})],
        draft_ir=draft,
        profiles=profiles,
        active_modeling_decisions=[bad_decision],
    )
    assert rep_dec.results[0].status == "REJECTED_SYMBOLIC_REGRESSION"
    assert "Non-waivable modeling decision conflict" in (rep_dec.results[0].reason or "")


def test_cooperative_timeout_marks_remaining_skipped() -> None:
    draft, profiles = _sample_draft_and_profiles(amount_type="INT32")
    patches = [
        PatchCandidateInput(
            patch_id="p1",
            ops=[
                BucketAOperatorCall(
                    operator="WIDEN_TYPE_TO_DECIMAL",
                    sat_name="sat_order_core",
                    params={"target_column": "amount", "precision": "38", "scale": "10"},
                )
            ],
        ),
        PatchCandidateInput(
            patch_id="p2",
            ops=[
                BucketAOperatorCall(
                    operator="INJECT_MAS_CDK",
                    sat_name="sat_order_core",
                    params={"cdk_col": "line_seq"},
                )
            ],
        ),
    ]
    rep = simulate_patch_plan(
        patches,
        draft_ir=draft,
        profiles=profiles,
        timeout_seconds=-1.0,
    )
    assert rep.status == "TIMED_OUT"
    assert [r.status for r in rep.results] == ["SKIPPED_TIMEOUT", "SKIPPED_TIMEOUT"]


def test_waive_all_v6b_option_stateless() -> None:
    draft, profiles = _sample_draft_and_profiles(amount_type="INT32")
    rep = simulate_patch_plan(
        [
            PatchCandidateInput(
                patch_id="p-widen",
                ops=[
                    BucketAOperatorCall(
                        operator="WIDEN_TYPE_TO_DECIMAL",
                        sat_name="sat_order_core",
                        params={"target_column": "amount", "precision": "38", "scale": "10"},
                    )
                ],
            )
        ],
        draft_ir=draft,
        profiles=profiles,
        waive_all_v6b=True,
    )
    assert rep.status == "READY"
    assert rep.results[0].status == "APPLIED_VERIFIED"
