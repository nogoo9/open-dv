"""Phase 7 live-provider agy UAT matrix (UAT-ARB-01..06) over real datasets D1-D6."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
import yaml

from opendv.grounding.providers.fibo import FiboPackQueryAdapter
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.models import HoldAnswersReq, OntologyGroundReq, WorkspaceSettings
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import GroundingPolicy, GroundingRequest
from opendv.models.ontology import GraphAOntology
from opendv.models.ontology_deltas import AddConcept, RenameConcept
from opendv.models.policy import HarnessBudget
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.wire_dtos_discovery import (
    GlossaryApproveReq,
    GlossaryBootstrapReq,
    GlossaryConfirmReq,
    GlossaryRejectReq,
    HttpOntologyGroundReq,
    OntologyCommitReq,
    OntologyConstructReq,
    ProjectInitReq,
    SourceAttachReq,
)
from opendv.models.wire_dtos_vault import StorageCompileReq, StorageTargetReq, VaultBuildReq
from opendv.models.project_spi import ArtifactKind
from opendv.service._glossary_store import get_staged_glossary_draft
from opendv.service.bundles.exporter import export_project_bundle
from opendv.service.workflows._containment_projection import get_or_compute_project_containment
from opendv.service.workflows._discovery_run_phases import should_trigger_phase_a
from opendv.service.workflows._glossary_bootstrap import bootstrap_glossary_phase_a
from opendv.sources.grounding_adapter import source_profiles_to_grounding_request
from opendv.sources.profiler import profile_source_with_metadata
from opendv.storage.local_runner import SourceAttachment, materialize_duckdb_local
from tests.api._api_test_helpers import wait_run_via_sse
from tests.cli._cli_test_helpers import run_loopback_api_server
from tests.grounding._live_provider import (
    external_mode1_argv,
    live_provider,
    pinned_models,
    require_verified_provider,
)
from tests.fixtures.arbitrary_real.fetch_real_datasets import (
    RealDatasetFetcher,
    default_cache_dir,
)
from tests.parity._v2_parity_helpers import setup_isolated_env, snapshot_dir_mtimes

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CANARY = "CANARY-ARB-LIVE-UAT-4E91"
_RAW_PII_SENTINELS = (
    "jane@example.com",
    "123-45-6789",
    "987-65-4321",
    "steward.one@am-example.com",
    "999-01-0001",
    "pat1@synthea-test.example",
    "555-010-0001",
)
_AGY_PINNED_MODELS = pinned_models()


async def _require_verified_agy() -> str:
    return await require_verified_provider()


def _ensure_cached_dataset(ds_id: str) -> dict[str, Path]:
    fetcher = RealDatasetFetcher(cache_dir=default_cache_dir(), mode="auto")
    return fetcher.fetch_all((ds_id,))[ds_id]


def _assert_no_leaks(*texts: str) -> None:
    for txt in texts:
        assert _CANARY not in txt, "Canary token leaked"
        assert "[REDACTED_PII]" not in txt, "[REDACTED_PII] placeholder leaked"
        assert "<MASKED_PII>" not in txt, "<MASKED_PII> placeholder leaked"
        for pii in _RAW_PII_SENTINELS:
            assert pii not in txt, f"Raw PII sentinel leaked: {pii}"


def _event_logs_text(svc: Any, project_id: str, run_id: str) -> str:
    page = svc.runtime_store.tail_run_events(project_id, run_id, since_seq=0)
    return "\n".join(json.dumps(ev.payload, default=str) for ev in page.events)


def _profile_from_state(svc: Any, project_id: str) -> list[SourceProfile]:
    profs: list[SourceProfile] = []
    for art in svc.project_service.list_artifacts(
        project_id, kind=ArtifactKind.SOURCE_PROFILE, is_active_only=True, include_payload=True, limit=200
    ).items:
        if art.payload is not None:
            profs.append(SourceProfile.model_validate(art.payload))
    return profs


def _grounding_receipts_for_run(svc: Any, project_id: str, run_id: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cur: str | None = None
    while True:
        page = svc.project_service.list_artifacts(
            project_id,
            kind=ArtifactKind.GROUNDING_RECEIPT,
            include_payload=True,
            cursor=cur,
            limit=200,
        )
        for art in page.items:
            if art.run_id == run_id and art.payload is not None:
                out.append(dict(art.payload))
        if page.next_cursor is None:
            break
        cur = page.next_cursor
    return out


def _f1(tp: int, fp: int, fn: int) -> float:
    denom = 2 * tp + fp + fn
    return (2.0 * tp / denom) if denom > 0 else 0.0


def _collect_staged_commit_ops(svc: Any, project_id: str) -> tuple[list[Any], list[str]]:
    """Collect, order, and deduplicate live-run staged_candidate delta_ops for Step 5 commit."""
    bundle = svc.get_ontology_bundle(project_id)
    grounded_uris = {
        op.concept_uri
        for sc in bundle.staged_candidates
        if sc.status != "PROMOTED" and sc.grounding_path != "PATH_B2"
        for op in sc.staged_ops
        if op.op_type == "AddConcept"
    }
    b2_concept_uris = {
        op.concept_uri
        for sc in bundle.staged_candidates
        if sc.status != "PROMOTED" and sc.grounding_path == "PATH_B2"
        for op in sc.staged_ops
        if op.op_type == "AddConcept"
    }
    existing_uris = {c.concept_uri for c in bundle.ontology.concepts}
    rejected_b2_uris = b2_concept_uris - grounded_uris - existing_uris
    op_order = {
        "AddConcept": 0,
        "AddEnumeration": 1,
        "AddEnumerationCode": 2,
        "AddTableBinding": 3,
        "AddAttribute": 4,
        "UpdateAttributeMetadata": 5,
        "SetConceptKeyAuthority": 6,
        "AddKeyAuthorityPattern": 7,
        "AddRelationship": 8,
        "SetConceptGovernanceTags": 9,
    }
    accepted_candidates = [
        sc
        for sc in bundle.staged_candidates
        if sc.status != "PROMOTED"
        and not (
            sc.grounding_path == "PATH_B2"
            and any(
                op.op_type == "AddConcept" and op.concept_uri in rejected_b2_uris
                for op in sc.staged_ops
            )
        )
    ]

    def _refs_rejected(op: Any) -> bool:
        if op.op_type == "AddRelationship":
            rel = op.relationship
            return (
                rel.source_concept_uri in rejected_b2_uris
                or rel.target_concept_uri in rejected_b2_uris
            )
        return getattr(op, "concept_uri", None) in rejected_b2_uris

    raw_ops = [op for sc in accepted_candidates for op in sc.staged_ops if not _refs_rejected(op)]
    raw_ops.sort(key=lambda o: op_order.get(o.op_type, 10))
    commit_ops: list[Any] = []
    seen_c: set[str] = set()
    seen_r: set[str] = set()
    seen_e: set[str] = set()
    seen_b: set[tuple[str, str, str]] = set()
    seen_a: set[tuple[str, str]] = set()
    for op in raw_ops:
        if op.op_type == "AddConcept":
            if op.concept_uri in seen_c:
                continue
            seen_c.add(op.concept_uri)
            for b in op.table_bindings:
                seen_b.add((op.concept_uri, b.table_id, b.col_name))
            for a in op.attributes:
                seen_a.add((op.concept_uri, a.name))
        elif op.op_type == "AddTableBinding":
            bk = (op.concept_uri, op.binding.table_id, op.binding.col_name)
            if bk in seen_b:
                continue
            seen_b.add(bk)
        elif op.op_type == "AddAttribute":
            ak = (op.concept_uri, op.attribute.name)
            if ak in seen_a:
                continue
            seen_a.add(ak)
        elif op.op_type == "AddRelationship":
            if op.relationship.relationship_uri in seen_r:
                continue
            seen_r.add(op.relationship.relationship_uri)
        elif op.op_type == "AddEnumeration":
            if op.enumeration.enum_uri in seen_e:
                continue
            seen_e.add(op.enumeration.enum_uri)
        commit_ops.append(op)
    staged_ids = [
        sc.candidate_id
        for sc in accepted_candidates
        if any(not _refs_rejected(op) for op in sc.staged_ops)
    ]
    return commit_ops, staged_ids


async def _resolve_http_holds(
    client: httpx.AsyncClient,
    project_id: str,
    run_id: str,
    *,
    is_ontology: bool,
) -> dict[str, Any]:
    prefix = (
        f"/api/v1/projects/{project_id}/ontology/runs/{run_id}"
        if is_ontology
        else f"/api/v1/projects/{project_id}/runs/{run_id}"
    )
    suffix = "answers" if is_ontology else "decisions"
    default_ans = (
        "Confirm canonical attribute mappings and keep natural business keys."
        if is_ontology
        else "Proceed with standard Data Vault 2.0 Hub/Link/Satellite decomposition."
    )
    sse = await wait_run_via_sse(client, f"{prefix}/events")
    state = (await client.get(prefix)).json()
    for _ in range(6):
        if state["status"] != "HOLD_CHECKPOINTED":
            break
        answers = {
            q["question_id"]: (q.get("recommended_answer") or default_ans)
            for q in state.get("pending_questions", [])
        }
        if not answers:
            break
        r_ans = await client.post(f"{prefix}/{suffix}", json={"answers": answers})
        assert r_ans.status_code == 202, r_ans.text
        sse = await wait_run_via_sse(client, f"{prefix}/events")
        state = (await client.get(prefix)).json()
    assert state["status"] == "COMPLETED", (state, sse)
    return state


async def _resolve_svc_ontology_holds(svc: Any, project_id: str, run_id: str) -> Any:
    cur = svc.get_ontology_run(project_id, run_id)
    for _ in range(6):
        if cur.status != "HOLD_CHECKPOINTED":
            break
        answers = {
            q.question_id: (
                q.recommended_answer
                or "Confirm canonical attribute mappings and keep natural business keys."
            )
            for q in cur.pending_questions
        }
        if not answers:
            break
        cur = await svc.answer_ontology_hold(project_id, run_id, HoldAnswersReq(answers=answers))
    assert cur.status == "COMPLETED", cur
    return cur


@pytest.mark.live_provider
@pytest.mark.asyncio
async def test_uat_arb_01_northwind_zerofk_mode2_agy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UAT-ARB-01: D1 Northwind zero-FK -> HOLD -> reject -> re-draft -> edit+approve -> Step 5 -> Step 6 -> Step 7 DuckDB."""
    await _require_verified_agy()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", _CANARY)

    d1 = _ensure_cached_dataset("D1_northwind")
    d1_ws = env.ws / "d1"
    d1_ws.mkdir(parents=True, exist_ok=True)
    nw_zero = d1_ws / "northwind_zero_fk.sqlite"
    shutil.copy2(d1["zero_fk"], nw_zero)
    oracle = json.loads(d1["oracle"].read_text(encoding="utf-8"))

    svc = env.make_service()
    svc.update_settings(
        WorkspaceSettings(
            harness_provider=live_provider(),
            timeout_seconds=900,
            max_turns=35,
            model_overrides=_AGY_PINNED_MODELS,
        )
    )
    proj = svc.init_project(
        ProjectInitReq(
            project_id="uat-arb-01", domain_mode="arbitrary", domain_namespace="northwind"
        )
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(kind="sqlite", uri_or_filename="d1/northwind_zero_fk.sqlite"),
    )

    with run_loopback_api_server(svc) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=900.0) as client:
            r4 = await client.post(
                f"/api/v1/projects/{proj.project_id}/ontology/construct",
                json={"discovery_mode": "incremental_new"},
            )
            assert r4.status_code == 202, r4.text
            rid4 = r4.json()["run_id"]
            await wait_run_via_sse(
                client, f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}/events"
            )
            run4 = (
                await client.get(f"/api/v1/projects/{proj.project_id}/ontology/runs/{rid4}")
            ).json()
            assert run4["status"] == "HOLD_CHECKPOINTED", run4
            assert run4.get("pending_questions", [{}])[0].get("question_id")
            assert (
                svc.project_service.list_artifacts(
                    proj.project_id, kind=ArtifactKind.GROUNDING_RECEIPT
                ).items
                == []
            )

            # Reject with feedback -> bootstrap re-draft without creating a 2nd Step-4 run
            draft_1 = get_staged_glossary_draft(svc.project_service, proj.project_id)
            assert draft_1 is not None
            sha_1 = draft_1.draft_sha256
            rej_r = await client.post(
                f"/api/v1/projects/{proj.project_id}/ontology/glossary/reject",
                json={
                    "expected_draft_sha256": sha_1,
                    "feedback": "Ensure Order Details, Categories, Regions, and Employees ReportsTo are covered.",
                },
            )
            assert rej_r.status_code == 200, rej_r.text

            boot_r = await client.post(
                f"/api/v1/projects/{proj.project_id}/ontology/glossary/bootstrap",
                json={"mode": "cold_start"},
            )
            assert boot_r.status_code == 200, boot_r.text
            redraft = boot_r.json()
            runs_after_redraft = svc.list_runs(proj.project_id, step="step4")
            assert len(runs_after_redraft) == 1

            # Minor steward edit to re-drafted glossary + approve -> async Phase B resume
            doc = yaml.safe_load(redraft["draft_glossary_yaml"])
            terms = doc.setdefault("terms", {})
            existing_aliases = {
                str(a).strip().lower()
                for v in terms.values()
                if isinstance(v, dict)
                for a in (v.get("aliases") or [])
            }
            if "order details" not in existing_aliases:
                terms.setdefault(
                    "order_detail",
                    {
                        "label": "Order Detail",
                        "definition": "Line item quantity and unit price for a customer sales order.",
                        "aliases": ["Order Details"],
                        "kind": "entity",
                    },
                )
            if "categories" not in existing_aliases:
                terms.setdefault(
                    "category",
                    {
                        "label": "Product Category",
                        "definition": "Merchandising category classification code.",
                        "aliases": ["Categories", "CategoryID"],
                        "kind": "code",
                    },
                )
            if "regions" not in existing_aliases:
                terms.setdefault(
                    "region",
                    {
                        "label": "Sales Region",
                        "definition": "Geographic sales territory region.",
                        "aliases": ["Regions", "RegionID"],
                        "kind": "code",
                    },
                )
            edited_yaml = yaml.safe_dump(doc, sort_keys=False)

            app_r = await client.post(
                f"/api/v1/projects/{proj.project_id}/ontology/glossary/approve",
                json={
                    "draft_yaml": edited_yaml,
                    "expected_draft_sha256": redraft["draft_sha256"],
                    "approved_by": "uat_steward",
                },
            )
            assert app_r.status_code == 202, app_r.text
            resumed_id = app_r.json().get("resumed_run_id") or rid4
            await _resolve_http_holds(client, proj.project_id, resumed_id, is_ontology=True)

    _assert_no_leaks(_event_logs_text(svc, proj.project_id, rid4))
    rcpts = _grounding_receipts_for_run(svc, proj.project_id, rid4)
    assert len(rcpts) >= 1
    assert all(r["provenance"] == "server_verified" for r in rcpts)
    assert all(r["knowledge_source_kind"] == "pinned_glossary" for r in rcpts)
    assert all("edmcouncil.org/fibo" not in r["standard_uri"] for r in rcpts)

    # FK F1 >= 0.85 against D1 original DDL oracle + [Order Details] composite PK + Employees.ReportsTo hal_* + AP-12
    profs = _profile_from_state(svc, proj.project_id)
    id_to_tname = {t.table_id: t.table_name for p in profs for t in p.tables}
    t_id_map = {t.table_id: t.table_id for p in profs for t in p.tables}
    for p in profs:
        for t in p.tables:
            t_id_map.setdefault(t.table_name, t.table_id)

    gold_fks = {
        (fk["left_table"], fk["left_col"], fk["right_table"], fk["right_col"])
        for fk in oracle["foreign_keys"]
    }
    pred_fks = {
        (
            id_to_tname[o.left_table_id],
            o.left_col,
            id_to_tname[o.right_table_id],
            o.right_col,
        )
        for p in profs
        for o in p.pk_containment_overlaps
        if o.confidence_tier != "LOW_SUPPRESSED"
    }
    fk_f1 = _f1(len(pred_fks & gold_fks), len(pred_fks - gold_fks), len(gold_fks - pred_fks))
    assert fk_f1 >= 0.85, f"D1 FK F1={fk_f1:.3f}"
    assert any(
        o.edge_kind == "self_table_hierarchy"
        and id_to_tname[o.left_table_id] == "Employees"
        and o.left_col == "ReportsTo"
        for p in profs
        for o in p.pk_containment_overlaps
    )

    staged_ops, staged_ids = _collect_staged_commit_ops(svc, proj.project_id)
    assert len(staged_ids) >= 1
    assert staged_ops, "Expected non-empty staged_ops from live agy Phase-B run"
    assert any(op.op_type == "AddEnumeration" for op in staged_ops)
    assert any(
        op.op_type == "AddRelationship" and op.relationship.target_link.startswith("hal_")
        for op in staged_ops
    )
    svc.commit_ontology(
        proj.project_id,
        OntologyCommitReq(
            operations=staged_ops,
            base_revision_id=svc.get_project(proj.project_id).active_ontology_rev_id or "rev_0",
            rationale="UAT-ARB-01 Step 5 commit from live agy staged_candidates",
            committed_proposal_ids=staged_ids,
        ),
    )

    # Step 6 -> Step 7 DuckDB compile & migrate + SELECT COUNT(*) >= 1 (including [Order Details])
    with run_loopback_api_server(svc) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=900.0) as client:
            r6 = await client.post(
                f"/api/v1/projects/{proj.project_id}/runs", json={"policy": "fast"}
            )
            assert r6.status_code == 202, r6.text
            rid6 = r6.json()["run_id"]
            await _resolve_http_holds(client, proj.project_id, rid6, is_ontology=False)

    svc.compile_target(proj.project_id, StorageCompileReq(target_id="duckdb_local"))
    mig = svc.migrate_target(proj.project_id, StorageTargetReq(target_id="duckdb_local"))
    assert mig.verified is True
    assert mig.rows_loaded >= 1

    db_files = list(
        (env.opendv_home / "projects" / proj.project_id / "targets" / "duckdb_local").glob(
            "*.duckdb"
        )
    )
    assert db_files
    dconn = duckdb.connect(str(db_files[0]), read_only=True)
    try:
        hub_tbls = [
            (r[0], r[1])
            for r in dconn.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('raw_vault', 'main') AND table_name LIKE 'hub_%'"
            ).fetchall()
        ]
        assert hub_tbls
        assert (
            int(
                dconn.execute(
                    f'SELECT COUNT(*) FROM "{hub_tbls[0][0]}"."{hub_tbls[0][1]}"'
                ).fetchone()[0]
            )
            >= 1
        )
        bronze_od_cnt = int(
            dconn.execute('SELECT COUNT(*) FROM bronze."bronze_Order Details"').fetchone()[0]
        )
        assert bronze_od_cnt >= 1, "Expected >= 1 row in bronze.bronze_Order Details"
        od_vault_tbls = [
            (r[0], r[1])
            for r in dconn.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('raw_vault', 'main') AND lower(table_name) LIKE '%order_details%'"
            ).fetchall()
        ]
        assert od_vault_tbls, (
            "Expected materialized [Order Details] Hub/Link/Satellite table in raw_vault"
        )
        for sch, tbl in od_vault_tbls:
            cnt = int(dconn.execute(f'SELECT COUNT(*) FROM "{sch}"."{tbl}"').fetchone()[0])
            assert cnt >= 1, f"Expected >= 1 row in {sch}.{tbl}"
    finally:
        dconn.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


@pytest.mark.live_provider
@pytest.mark.asyncio
async def test_uat_arb_02_synthea_omop_wave2_and_bundle_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UAT-ARB-02: D2 Synthea+OMOP cross-source, PII excluded, Wave-2 patch v0002, RenameConcept, .opendv.zip -> confirm v0003."""
    await _require_verified_agy()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", _CANARY)

    d2 = _ensure_cached_dataset("D2_synthea_omop")
    d2_ws = env.ws / "d2"
    d2_ws.mkdir(parents=True, exist_ok=True)
    for k in ("wave1_sqlite", "wave1_parquet", "wave2_meds_csv", "omop_sidecar_csv"):
        shutil.copy2(d2[k], d2_ws / d2[k].name)

    svc = env.make_service()
    svc.update_settings(
        WorkspaceSettings(
            harness_provider=live_provider(),
            timeout_seconds=900,
            max_turns=35,
            model_overrides=_AGY_PINNED_MODELS,
        )
    )
    proj = svc.init_project(
        ProjectInitReq(project_id="uat-arb-02", domain_mode="arbitrary", domain_namespace="ehr")
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(
            kind="sqlite",
            uri_or_filename="d2/synthea_wave1.sqlite",
            sidecar_paths=["d2/omop_cdm_v54_sidecar.csv"],
        ),
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(
            kind="parquet",
            uri_or_filename="d2/synthea_wave1_providers.parquet",
            sidecar_paths=["d2/omop_cdm_v54_sidecar.csv"],
        ),
    )

    run4 = await svc.start_ontology_construction(
        proj.project_id, OntologyConstructReq(discovery_mode="incremental_new")
    )
    assert run4.status == "HOLD_CHECKPOINTED"

    draft_b = get_staged_glossary_draft(svc.project_service, proj.project_id)
    assert draft_b is not None
    v1_app = svc.approve_glossary(
        proj.project_id,
        GlossaryApproveReq(
            expected_draft_sha256=draft_b.draft_sha256,
            approved_by="ehr_steward",
        ),
    )
    assert v1_app.pinned_revision.rev_key == "v0001"
    await svc.resume_glossary_approved_run(proj.project_id, run4.run_id)
    await _resolve_svc_ontology_holds(svc, proj.project_id, run4.run_id)
    _assert_no_leaks(_event_logs_text(svc, proj.project_id, run4.run_id))

    profs = _profile_from_state(svc, proj.project_id)
    cross_ovs, _ = get_or_compute_project_containment(
        svc.runtime_store, svc.secret_store, proj.project_id, profs
    )
    assert any(
        o.left_source_id != o.right_source_id
        and o.left_col == "provider_id"
        and o.right_col == "provider_id"
        and o.confidence_tier != "LOW_SUPPRESSED"
        for o in cross_ovs
    ), f"Missing cross-source Synthea+OMOP containment overlap; got {cross_ovs}"

    staged_ops_u2, staged_ids_u2 = _collect_staged_commit_ops(svc, proj.project_id)
    assert staged_ops_u2, "Expected staged_ops from UAT-ARB-02 Wave-1 agy run"
    for op in staged_ops_u2:
        if op.op_type == "AddConcept":
            for attr in op.attributes:
                if attr.name.lower() in {"ssn", "email", "phone"}:
                    assert attr.is_business_key is False

    svc.commit_ontology(
        proj.project_id,
        OntologyCommitReq(
            operations=staged_ops_u2,
            base_revision_id=svc.get_project(proj.project_id).active_ontology_rev_id or "rev_0",
            rationale="UAT-ARB-02 Wave 1 commit from live agy staged_candidates",
            committed_proposal_ids=staged_ids_u2,
        ),
    )

    with run_loopback_api_server(svc) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=900.0) as client:
            r6 = await client.post(
                f"/api/v1/projects/{proj.project_id}/runs", json={"policy": "fast"}
            )
            assert r6.status_code == 202
            rid6 = r6.json()["run_id"]
            await _resolve_http_holds(client, proj.project_id, rid6, is_ontology=False)

    # Wave 2 CSV -> additive_patch -> v0002 -> human RenameConcept -> .opendv.zip -> confirm v0003
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(kind="csv", uri_or_filename="d2/synthea_wave2_meds.csv"),
    )
    patch = await svc.bootstrap_glossary(
        proj.project_id, GlossaryBootstrapReq(mode="additive_patch")
    )
    assert patch.base_glossary_sha256 == v1_app.pinned_revision.glossary_sha256
    v2_app = svc.approve_glossary(
        proj.project_id,
        GlossaryApproveReq(
            approve_patch=True,
            expected_draft_sha256=patch.patch_sha256,
            approved_by="ehr_steward",
        ),
    )
    assert v2_app.pinned_revision.rev_key == "v0002"
    assert v2_app.pinned_revision.parent_sha256 == v1_app.pinned_revision.glossary_sha256

    ont_cur = svc.get_ontology_bundle(proj.project_id).ontology
    if ont_cur.concepts:
        c0 = ont_cur.concepts[0]
        with pytest.raises(OpenDVError) as lock_exc:
            svc.commit_ontology(
                proj.project_id,
                OntologyCommitReq(
                    operations=[
                        RenameConcept(
                            concept_uri=c0.concept_uri,
                            new_concept_name=f"{c0.concept_name}LockedFail",
                        )
                    ],
                    base_revision_id=svc.get_project(proj.project_id).active_ontology_rev_id
                    or "rev_0",
                    rationale="Verify locked Wave 1 concept cannot be renamed",
                    waive_quarantine=True,
                ),
            )
        assert lock_exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    draft_uri = "urn:opendv:ehr:MedicationDraft"
    svc.commit_ontology(
        proj.project_id,
        OntologyCommitReq(
            operations=[
                AddConcept(
                    concept_uri=draft_uri,
                    concept_name="MedicationDraft",
                    description="Wave 2 medication draft concept",
                )
            ],
            base_revision_id=svc.get_project(proj.project_id).active_ontology_rev_id or "rev_0",
            rationale="Add unlocked Wave 2 concept",
            waive_quarantine=True,
        ),
    )
    svc.commit_ontology(
        proj.project_id,
        OntologyCommitReq(
            operations=[
                RenameConcept(concept_uri=draft_uri, new_concept_name="MedicationExposureV2")
            ],
            base_revision_id=svc.get_project(proj.project_id).active_ontology_rev_id or "rev_0",
            rationale="Human RenameConcept before export",
            waive_quarantine=True,
        ),
    )

    bundle_path = tmp_path / "uat2.opendv.zip"
    export_project_bundle(
        svc.project_service, svc.runtime_store, project_id=proj.project_id, output_path=bundle_path
    )
    imp_ws = tmp_path / "imp_ws"
    imp_ws.mkdir(parents=True, exist_ok=True)
    imp_svc = _opendv_service_from_ws(imp_ws, tmp_path / "imp_state")
    imp = imp_svc.import_bundle(bundle_path, conflict="fail", enforce_workspace_containment=False)

    with pytest.raises(OpenDVError) as blk_exc:
        await imp_svc.start_ontology_construction(
            imp.project_id, OntologyConstructReq(discovery_mode="incremental_new")
        )
    assert blk_exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    v3_conf = imp_svc.confirm_imported_glossary(
        imp.project_id,
        GlossaryConfirmReq(
            expected_glossary_sha256=v2_app.pinned_revision.glossary_sha256,
            confirmed_by="imp_steward",
        ),
    )
    assert v3_conf.rev_key == "v0003"
    assert v3_conf.provenance == "local_steward_pinned"

    imp_svc.update_settings(
        WorkspaceSettings(
            harness_provider=live_provider(),
            timeout_seconds=900,
            max_turns=35,
            model_overrides=_AGY_PINNED_MODELS,
        )
    )
    imp_run4 = await imp_svc.start_ontology_construction(
        imp.project_id, OntologyConstructReq(discovery_mode="incremental_new")
    )
    imp_done4 = await _resolve_svc_ontology_holds(imp_svc, imp.project_id, imp_run4.run_id)
    assert imp_done4.status == "COMPLETED"
    imp_rcpts = _grounding_receipts_for_run(imp_svc, imp.project_id, imp_run4.run_id)
    assert len(imp_rcpts) >= 1
    assert all(r["provenance"] == "server_verified" for r in imp_rcpts)
    assert all(r["knowledge_source_kind"] == "pinned_glossary" for r in imp_rcpts)
    _assert_no_leaks(_event_logs_text(imp_svc, imp.project_id, imp_run4.run_id))

    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


def _opendv_service_from_ws(ws: Path, state_dir: Path) -> Any:
    from opendv.service.app_service import OpenDVService

    return OpenDVService(ws, state_dir=state_dir)


@pytest.mark.live_provider
@pytest.mark.asyncio
async def test_uat_arb_03_scorecard_xlsx_and_mimic_10k_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UAT-ARB-03: D3 College Scorecard .xlsx + opaque-header lift + MIMIC >10k d_icd_diagnoses."""
    await _require_verified_agy()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", _CANARY)

    d3 = _ensure_cached_dataset("D3_scorecard_mimic")
    d3_ws = env.ws / "d3"
    d3_ws.mkdir(parents=True, exist_ok=True)
    for k in (
        "scorecard_xlsx",
        "scorecard_csv",
        "scorecard_opaque_csv",
        "scorecard_opaque_xlsx",
        "mimic_icd_sqlite",
    ):
        shutil.copy2(d3[k], d3_ws / d3[k].name)

    # 1. Verify _zip_xml_guard + sidecar_dict on Scorecard .xlsx + opaque-header recall lift
    sc_res = profile_source_with_metadata(
        "sc",
        "csv",
        str(d3_ws / d3["scorecard_csv"].name),
        sidecar_paths=[str(d3_ws / d3["scorecard_xlsx"].name)],
    )
    assert sc_res.sidecar_report is not None
    assert sc_res.sidecar_report.matched_columns >= 8
    assert sc_res.sidecar_report.coverage_pct == 100.0

    opq_res = profile_source_with_metadata(
        "sc_opq",
        "csv",
        str(d3_ws / d3["scorecard_opaque_csv"].name),
        sidecar_paths=[str(d3_ws / d3["scorecard_opaque_xlsx"].name)],
    )
    sc_glossary = """version: 1
terms:
  institution_unit_id:
    label: IPEDS Unit Identifier
    definition: IPEDS institutional unit identifier primary key for university.
    aliases: [ipeds_id]
    kind: identifier
  institution_name:
    label: Institution Name
    definition: Official college or university institution name.
    aliases: [college_name]
    kind: attribute
  postal_state_code:
    label: State Postal Code
    definition: US postal state abbreviation code for campus.
    aliases: [state_code]
    kind: code
  admission_rate:
    label: Admission Rate
    definition: Undergraduate admissions acceptance selectivity rate ratio.
    aliases: [acceptance_rate]
    kind: quantity_measure
  completion_rate:
    label: Graduation Completion Rate
    definition: Six-year bachelor graduation completion rate percentage.
    aliases: [grad_rate]
    kind: quantity_measure
  median_earnings:
    label: Median Graduate Earnings
    definition: Median post-graduation annual graduate earnings ten years after entry.
    aliases: [earnings_10yr]
    kind: quantity_measure
  tuition_in_state:
    label: In-State Tuition Fee
    definition: Published annual in-state undergraduate tuition fee amount.
    aliases: [tuition_fee]
    kind: quantity_measure
  pell_grant_pct:
    label: Pell Grant Percentage
    definition: Percentage share of undergraduate students receiving federal Pell grant aid.
    aliases: [pell_share]
    kind: quantity_measure
"""
    gold = {
        "col_01": "urn:opendv:glossary:institution_unit_id",
        "col_02": "urn:opendv:glossary:institution_name",
        "col_03": "urn:opendv:glossary:postal_state_code",
        "col_04": "urn:opendv:glossary:admission_rate",
        "col_05": "urn:opendv:glossary:completion_rate",
        "col_06": "urn:opendv:glossary:median_earnings",
        "col_07": "urn:opendv:glossary:tuition_in_state",
        "col_08": "urn:opendv:glossary:pell_grant_pct",
    }
    ks = GlossaryKnowledgeSource(glossary_text=sc_glossary)
    eng = ColumnGroundingEngine(ks)
    cats = (
        {"sc_opq": opq_res.catalog_description_bundle}
        if opq_res.catalog_description_bundle
        else None
    )
    r_no = eng.ground(
        source_profiles_to_grounding_request(
            [opq_res.profile],
            policy=GroundingPolicy(
                mode="deterministic_only", skip_reason="opq0", enable_description_recall=False
            ),
            catalog_metadata=cats,
        )
    )
    r_yes = eng.ground(
        source_profiles_to_grounding_request(
            [opq_res.profile],
            policy=GroundingPolicy(
                mode="deterministic_only", skip_reason="opq1", enable_description_recall=True
            ),
            catalog_metadata=cats,
        )
    )
    t1_0 = sum(
        1
        for c in r_no.tables[0].columns
        if c.status != "NO_MATCH" and c.choices and c.choices[0].entry_id == gold[c.column_name]
    )
    t3_0 = sum(
        1
        for c in r_no.tables[0].columns
        if gold[c.column_name] in [ch.entry_id for ch in c.choices[:3]]
    )
    t1_1 = sum(
        1
        for c in r_yes.tables[0].columns
        if c.status != "NO_MATCH" and c.choices and c.choices[0].entry_id == gold[c.column_name]
    )
    t3_1 = sum(
        1
        for c in r_yes.tables[0].columns
        if gold[c.column_name] in [ch.entry_id for ch in c.choices[:3]]
    )
    assert (t1_1 - t1_0) / len(gold) >= 0.15
    assert (t3_1 - t3_0) / len(gold) >= 0.20

    # 2. MIMIC >10k d_icd_diagnoses target_digests_tables_capped + live agy Mode-2 construct
    mimic_prof = profile_source_with_metadata(
        "mimic", "sqlite", str(d3_ws / d3["mimic_icd_sqlite"].name)
    )
    assert mimic_prof.containment_diagnostics is not None
    assert mimic_prof.containment_diagnostics.target_digests_tables_capped >= 1

    svc = env.make_service()
    svc.update_settings(
        WorkspaceSettings(
            harness_provider=live_provider(),
            timeout_seconds=600,
            max_turns=30,
            model_overrides=_AGY_PINNED_MODELS,
        )
    )
    proj = svc.init_project(
        ProjectInitReq(project_id="uat-arb-03", domain_mode="arbitrary", domain_namespace="edu_ehr")
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(
            kind="csv",
            uri_or_filename=f"d3/{d3['scorecard_csv'].name}",
            sidecar_paths=[f"d3/{d3['scorecard_xlsx'].name}"],
        ),
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(kind="sqlite", uri_or_filename=f"d3/{d3['mimic_icd_sqlite'].name}"),
    )
    run4 = await svc.start_ontology_construction(
        proj.project_id, OntologyConstructReq(discovery_mode="incremental_new")
    )
    assert run4.status == "HOLD_CHECKPOINTED"
    d_draft = get_staged_glossary_draft(svc.project_service, proj.project_id)
    assert d_draft is not None
    svc.approve_glossary(
        proj.project_id,
        GlossaryApproveReq(
            expected_draft_sha256=d_draft.draft_sha256, approved_by="uat3"
        ),
    )
    await svc.resume_glossary_approved_run(proj.project_id, run4.run_id)
    await _resolve_svc_ontology_holds(svc, proj.project_id, run4.run_id)
    _assert_no_leaks(_event_logs_text(svc, proj.project_id, run4.run_id))
    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


@pytest.mark.live_provider
def test_uat_arb_04_tpcds_mode1_external_agy_zero_opendv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UAT-ARB-04: D4 DuckDB TPC-DS sf=0.01 Mode-1 external agy (--mode auto --dangerously-skip-permissions) -> CERTIFIED_FAST + 0 bytes in .opendv/."""
    import asyncio

    binary = asyncio.run(require_verified_provider())

    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)

    d4 = _ensure_cached_dataset("D4_tpcds")
    # Build focused 5-table slice of real TPC-DS sf=0.01 preserving composite PKs store_sales & inventory
    slice_db = env.ws / "tpcds_slice.duckdb"
    src_conn = duckdb.connect(str(d4["duckdb"]), read_only=True)
    dst_conn = duckdb.connect(str(slice_db))
    try:
        dst_conn.execute(f"ATTACH '{d4['duckdb'].as_posix()}' AS src_tpcds (READ_ONLY)")
        dst_conn.execute(
            """
            CREATE TABLE store (
                s_store_sk INTEGER PRIMARY KEY,
                s_store_id VARCHAR,
                s_store_name VARCHAR
            );
            INSERT INTO store SELECT s_store_sk, s_store_id, s_store_name FROM src_tpcds.store;

            CREATE TABLE item (
                i_item_sk INTEGER PRIMARY KEY,
                i_item_id VARCHAR,
                i_item_desc VARCHAR
            );
            INSERT INTO item SELECT i_item_sk, i_item_id, i_item_desc FROM src_tpcds.item LIMIT 200;

            CREATE TABLE warehouse (
                w_warehouse_sk INTEGER PRIMARY KEY,
                w_warehouse_id VARCHAR,
                w_warehouse_name VARCHAR
            );
            INSERT INTO warehouse SELECT w_warehouse_sk, w_warehouse_id, w_warehouse_name FROM src_tpcds.warehouse;

            CREATE TABLE store_sales (
                ss_item_sk INTEGER NOT NULL,
                ss_ticket_number BIGINT NOT NULL,
                ss_store_sk INTEGER,
                ss_quantity INTEGER,
                ss_net_paid DECIMAL(7,2),
                PRIMARY KEY (ss_item_sk, ss_ticket_number)
            );
            INSERT INTO store_sales
            SELECT ss_item_sk, ss_ticket_number, ss_store_sk, ss_quantity, ss_net_paid
            FROM src_tpcds.store_sales
            WHERE ss_item_sk IN (SELECT i_item_sk FROM item)
            LIMIT 200;

            CREATE TABLE inventory (
                inv_date_sk INTEGER NOT NULL,
                inv_item_sk INTEGER NOT NULL,
                inv_warehouse_sk INTEGER NOT NULL,
                inv_quantity_on_hand INTEGER,
                PRIMARY KEY (inv_date_sk, inv_item_sk, inv_warehouse_sk)
            );
            INSERT INTO inventory
            SELECT inv_date_sk, inv_item_sk, inv_warehouse_sk, inv_quantity_on_hand
            FROM src_tpcds.inventory
            WHERE inv_item_sk IN (SELECT i_item_sk FROM item)
            LIMIT 200;
            """
        )
    finally:
        src_conn.close()
        dst_conn.close()

    # Copy Mode-1 skills into isolated workspace
    for skill_name in ("opendv-grounding", "opendv-modeling"):
        src_skill = _REPO_ROOT / ".agents" / "skills" / skill_name
        dst_skill = env.ws / ".agents" / "skills" / skill_name
        dst_skill.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_skill / "SKILL.md", dst_skill / "SKILL.md")

    out_dir = env.ws / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    opendv_dir = env.ws / ".opendv"
    if opendv_dir.exists():
        shutil.rmtree(opendv_dir)

    child_env = {**os.environ, "OPENDV_TEST_CANARY": _CANARY}
    for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENDV_HOME"):
        child_env.pop(key, None)

    opendv_cmd = f'"{sys.executable}" -m opendv.cli.main --json'
    prompt1 = (
        f"Work only inside {env.ws}. Read .agents/skills/opendv-grounding/SKILL.md. "
        f"Drive Mode-1 grounding Steps 1-5 using `{opendv_cmd} ...` on duckdb:tpcds_slice.duckdb "
        "(do NOT create .opendv/ or call `opendv project init`). "
        "Run in sequence writing files into out/: "
        "1) `model profile --source duckdb:tpcds_slice.duckdb --out out/profile_bundle.json`, "
        "2) `ontology spec --part glossary` and `ontology spec --part packets` to inspect schemas/examples, "
        "3) `ontology glossary --action emit-packet --profile out/profile_bundle.json --mode cold_start --out out/packets.json`, author `out/draft_glossary.yaml`, run `ontology glossary --action validate --draft-in out/draft_glossary.yaml --profile out/profile_bundle.json`, then `ontology glossary --action approve --draft-in out/draft_glossary.yaml --approved-by steward --out out/glossary.yaml`, "
        "4) `ontology ground --profile out/profile_bundle.json --glossary out/glossary.yaml --knowledge-source auto --emit-rerank-packets out/rerank_pkts.json`, author `out/rerank_res.json`, then `ontology ground --profile out/profile_bundle.json --glossary out/glossary.yaml --knowledge-source auto --rerank-results out/rerank_res.json --out out/grounding_resp.json`, "
        "5) `ontology project --grounding out/grounding_resp.json --profile out/profile_bundle.json --glossary out/glossary.yaml --out out/graph_a.yaml`. "
        "Stop once `out/graph_a.yaml` is written."
    )
    proc1 = subprocess.run(
        external_mode1_argv(binary, str(env.ws), prompt1),
        cwd=str(env.ws),
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=960,
        check=False,
    )
    assert proc1.returncode == 0, proc1.stderr or proc1.stdout
    _assert_no_leaks(proc1.stdout, proc1.stderr)
    assert (out_dir / "graph_a.yaml").is_file()

    prompt2 = (
        f"Work only inside {env.ws} (do NOT inspect repo tests or write debug scripts importing opendv internals). "
        "Read .agents/skills/opendv-modeling/SKILL.md and `out/graph_a.yaml`. "
        f"Using ONLY `{opendv_cmd} ...` (do NOT create .opendv/): "
        "1) Run `model spec --part schema --out out/model_spec.json`, then run ONE short python snippet printing `data['examples']`, `data['constraints']`, the required/key fields of `DraftVaultIR` from `out/model_spec.json`, and all table/column/PK summaries from `out/profile_bundle.json` (NEVER read raw `out/model_spec.json` or `out/profile_bundle.json` directly into context), "
        '2) Write valid `out/draft_ir.json` (with composite Hub business keys for `store_sales` and `inventory`, Links to `store`/`item`/`warehouse`, Satellites, 100% `column_triage`, and per DV-DYN-007 bind each Link source table referencing `hub_store`/`hub_item`/`hub_warehouse` to those Hubs with matching BK/BKCC) and `out/verify_req.json` (`{"policy": "fast"}`), '
        "3) Run `model verify --input out/verify_req.json --draft-ir out/draft_ir.json --profile out/profile_bundle.json --out out/verify_result.json` and directly apply any `remediation_hints` until `status == 'CERTIFIED_FAST'`. "
        "Print a concise summary once `out/verify_result.json` has `CERTIFIED_FAST`."
    )
    proc = subprocess.run(
        external_mode1_argv(binary, str(env.ws), prompt2),
        cwd=str(env.ws),
        env=child_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=960,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    _assert_no_leaks(proc.stdout, proc.stderr)
    assert not (env.ws / ".opendv").exists(), "Mode-1 must leave zero .opendv/ bytes"

    verify_path = out_dir / "verify_result.json"
    assert verify_path.is_file(), f"Missing {verify_path}"
    ver_payload = json.loads(verify_path.read_text(encoding="utf-8"))
    ver_data = ver_payload.get("data", ver_payload)
    assert ver_data["status"] == "CERTIFIED_FAST", ver_data

    # Materialize certified_ir into Step-7 DuckDB and verify >= 1 rows
    certified_ir = CertifiedVaultIR.model_validate(ver_data["certified_ir"])
    assert any(
        "store_sales" in h.hub_name.lower()
        or any("ss_ticket_number" in bk.col_name for bk in h.business_keys)
        for h in certified_ir.hubs
    )
    assert any(
        "inventory" in h.hub_name.lower() or len({bk.col_name for bk in h.business_keys}) >= 3
        for h in certified_ir.hubs
    )
    src_id = certified_ir.bronze_tables[0].source_id if certified_ir.bronze_tables else "src_00"
    target_dir = tmp_path / "duckdb_step7"
    mig = materialize_duckdb_local(
        certified_ir,
        target_dir,
        attachments=[SourceAttachment(source_id=src_id, kind="duckdb", path=slice_db)],
    )
    assert mig.verified is True
    assert mig.rows_loaded >= 1
    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


@pytest.mark.live_provider
@pytest.mark.asyncio
async def test_uat_arb_05_adventureworks_71_http_edge_and_checkpoint_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UAT-ARB-05: D5 AdventureWorks 71-table + Chinook, HTTP 50/500 edge, schema.table sidecar, UNCERTIFIED_DRAFT resume."""
    await _require_verified_agy()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", _CANARY)

    d5 = _ensure_cached_dataset("D5_adventureworks_chinook")
    d5_ws = env.ws / "d5"
    d5_ws.mkdir(parents=True, exist_ok=True)
    shutil.copy2(d5["adventureworks_sqlite"], d5_ws / "adventureworks_71.sqlite")
    shutil.copy2(d5["adventureworks_sidecar"], d5_ws / "adventureworks_sidecar.csv")
    shutil.copy2(d5["chinook_sqlite"], d5_ws / "chinook.sqlite")

    svc = env.make_service()
    svc.update_settings(
        WorkspaceSettings(
            harness_provider=live_provider(),
            timeout_seconds=1200,
            max_turns=40,
            max_tokens=1_500_000,
            model_overrides=_AGY_PINNED_MODELS,
        )
    )
    proj = svc.init_project(
        ProjectInitReq(project_id="uat-arb-05", domain_mode="arbitrary", domain_namespace="aw_erp")
    )
    aw_sidecar_meta = profile_source_with_metadata(
        "aw",
        "sqlite",
        str(d5_ws / "adventureworks_71.sqlite"),
        sidecar_paths=[str(d5_ws / "adventureworks_sidecar.csv")],
    )
    assert aw_sidecar_meta.sidecar_report is not None
    assert aw_sidecar_meta.sidecar_report.matched_columns >= 70
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(
            kind="sqlite",
            uri_or_filename="d5/adventureworks_71.sqlite",
            sidecar_paths=["d5/adventureworks_sidecar.csv"],
        ),
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(kind="sqlite", uri_or_filename="d5/chinook.sqlite"),
    )

    profs = _profile_from_state(svc, proj.project_id)
    aw_prof = next(p for p in profs if len(p.tables) == 71)
    aw_id_to_name = {t.table_id: t.table_name for t in aw_prof.tables}
    assert any(
        o.edge_kind == "self_table_hierarchy"
        and aw_id_to_name.get(o.left_table_id) == "Production_BillOfMaterials"
        for o in aw_prof.pk_containment_overlaps
    )
    assert any(
        aw_id_to_name.get(o.left_table_id) == "Sales_SalesOrderHeader"
        and o.left_col == "SalesPersonID"
        for o in aw_prof.pk_containment_overlaps
    )

    # HTTP 50/500 edge enforcement on 71-table request
    full_req = source_profiles_to_grounding_request([aw_prof], max_tables=1000, max_columns=20000)
    assert len(full_req.tables) == 71
    with run_loopback_api_server(svc) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
            r_http = await client.post(
                "/api/v1/ontology/ground",
                json={"request": full_req.model_dump(mode="json")},
            )
            assert r_http.status_code in {400, 422}

    # UNCERTIFIED_DRAFT checkpoint on tight budget (max_turns=1) + resume to completion with real agy
    from opendv.service.workflows._glossary_packets import build_bootstrap_packets
    from opendv.service.workflows._harness_factory import resolve_harness

    agy_harness = resolve_harness(svc.get_settings(), svc.secret_store)
    aw_packets = build_bootstrap_packets(aw_prof.tables)
    with pytest.raises(OpenDVError) as ckpt_exc:
        await bootstrap_glossary_phase_a(
            svc.project_service,
            proj.project_id,
            harness=agy_harness,
            packets=aw_packets,
            table_profiles=aw_prof.tables,
            source_profiles=[aw_prof],
            budget=HarnessBudget(max_turns=1, max_tokens=150_000, timeout_seconds=600),
        )
    assert ckpt_exc.value.error_code == ErrorCode.UNCERTIFIED_DRAFT
    ckpt_draft = get_staged_glossary_draft(svc.project_service, proj.project_id)
    assert ckpt_draft is not None
    assert len(ckpt_draft.completed_cluster_shards) >= 1

    # Complete full Mode-2 Step-4 flow across all 71+ tables with generous budget
    run4 = await svc.start_ontology_construction(
        proj.project_id, OntologyConstructReq(discovery_mode="incremental_new")
    )
    assert run4.status == "HOLD_CHECKPOINTED"
    d_draft = get_staged_glossary_draft(svc.project_service, proj.project_id)
    assert d_draft is not None
    v1_app = svc.approve_glossary(
        proj.project_id,
        GlossaryApproveReq(
            expected_draft_sha256=d_draft.draft_sha256, approved_by="uat5"
        ),
    )
    await svc.resume_glossary_approved_run(proj.project_id, run4.run_id)
    await _resolve_svc_ontology_holds(svc, proj.project_id, run4.run_id)
    _assert_no_leaks(_event_logs_text(svc, proj.project_id, run4.run_id))

    # Verify live agy run4 receipts + staged/projected Sales_SalesOrderDetail MAS CDK without hardcoded fallback
    rcpts = _grounding_receipts_for_run(svc, proj.project_id, run4.run_id)
    assert len(rcpts) >= 1
    assert all(r["provenance"] == "server_verified" for r in rcpts)
    assert all(r["knowledge_source_kind"] == "pinned_glossary" for r in rcpts)

    ont_json, _ = svc.export_ontology(proj.project_id, fmt="json", include_staged=True)
    existing_ont = GraphAOntology.model_validate_json(ont_json)
    assert len(existing_ont.concepts) >= 1
    staged_ops_u5, _ = _collect_staged_commit_ops(svc, proj.project_id)

    def _has_sales_detail_mas(ops: list[Any], ont: GraphAOntology) -> bool:
        in_ops = any(
            op.op_type in {"AddConcept", "SetConceptGovernanceTags"}
            and any("SalesOrderDetail" in m for m in op.governance_constraints.get("mas_cdks", []))
            for op in ops
        )
        in_ont = any(
            "SalesOrderDetail" in m
            for c in ont.concepts
            for m in c.governance_constraints.get("mas_cdks", [])
        )
        return in_ops or in_ont

    assert _has_sales_detail_mas(staged_ops_u5, existing_ont), (
        f"Missing SalesOrderDetail MAS CDK in live agy staged output; concepts={len(existing_ont.concepts)}, ops={len(staged_ops_u5)}"
    )
    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes


@pytest.mark.live_provider
@pytest.mark.asyncio
async def test_uat_arb_06_public_am_fibo_fastpath_and_adversarial_zero_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UAT-ARB-06: D6 data/public_am + adversarial comments/sidecar -> domain_mode=fibo fast-path + 0 PII/canary/injection leaks."""
    await _require_verified_agy()
    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=True)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    monkeypatch.setenv("OPENDV_TEST_CANARY", _CANARY)

    d6 = _ensure_cached_dataset("D6_public_am_adversarial")
    d6_ws = env.ws / "d6"
    shutil.copytree(d6["public_am_dir"], d6_ws / "public_am")
    shutil.copy2(d6["adversarial_sidecar"], d6_ws / "adversarial_sidecar.csv")
    shutil.copy2(d6["adversarial_sqlite"], d6_ws / "adversarial_comments.sqlite")

    svc = env.make_service()
    svc.update_settings(
        WorkspaceSettings(
            harness_provider=live_provider(),
            timeout_seconds=600,
            max_turns=30,
            model_overrides=_AGY_PINNED_MODELS,
        )
    )
    proj = svc.init_project(
        ProjectInitReq(
            project_id="uat-arb-06", domain_mode="fibo", domain_namespace="asset_management"
        )
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(
            kind="sqlite",
            uri_or_filename="d6/public_am/am_sec_treasury_ibor.sqlite",
            selected_tables=["issuers", "securities", "holdings_13f"],
            sidecar_paths=["d6/adversarial_sidecar.csv"],
        ),
    )
    svc.attach_source(
        proj.project_id,
        SourceAttachReq(
            kind="sqlite",
            uri_or_filename="d6/adversarial_comments.sqlite",
            sidecar_paths=["d6/adversarial_sidecar.csv"],
        ),
    )

    profs = _profile_from_state(svc, proj.project_id)
    matcher = FiboPackQueryAdapter()
    assert (
        should_trigger_phase_a(
            svc.project_service,
            proj.project_id,
            svc.get_project(proj.project_id).settings_snapshot,
            profs,
            {},
            [],
            matcher,
        )
        is False
    )

    g_resp = await svc.ground_ontology(
        OntologyGroundReq(
            project_id=proj.project_id,
            knowledge_source="auto",
            policy=GroundingPolicy(mode="agentic"),
        )
    )
    _assert_no_leaks(g_resp.model_dump_json())
    all_cols = [c for t in g_resp.tables for c in t.columns]
    assert any(
        c.column_name == "cusip"
        and c.status == "MATCHED"
        and c.execution_mode_used == "symbolic_fast_path"
        for c in all_cols
    )
    assert any(
        c.column_name == "isin"
        and c.status == "MATCHED"
        and any(
            "InternationalSecuritiesIdentificationNumber" in ch.entry_id for ch in c.choices[:1]
        )
        for c in all_cols
    )

    # Full Mode-2 Step-4 run with agy skips Phase A hold directly on domain_mode="fibo"
    run4 = await svc.start_ontology_construction(
        proj.project_id, OntologyConstructReq(discovery_mode="incremental_new")
    )
    await _resolve_svc_ontology_holds(svc, proj.project_id, run4.run_id)
    _assert_no_leaks(_event_logs_text(svc, proj.project_id, run4.run_id))
    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes
