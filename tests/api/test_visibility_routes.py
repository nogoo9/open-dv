"""Backend API integration, security, pagination & 10k-scale payload tests (Track 1)."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opendv.api.server import create_app
from opendv.models import ProjectInitReq, SourceAttachReq
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.grounding_ext import (
    GlossaryCoverageStats,
    GlossaryDraftBundle,
    PinnedGlossaryRevision,
)
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import CanonicalBusinessConcept, ConceptTableBinding, GraphAOntology
from opendv.models.project import (
    RevisionMetadata,
    StagedCandidateSpec,
)
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    ProjectChangeSet,
    ProjectHeadUpdate,
    WaveMutation,
)
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._discovery_run_ctx import format_step4_prompt
from opendv.service._glossary_store import (
    save_pinned_glossary,
    save_staged_glossary_draft,
)
from tests.storage.test_sample_proof_prover import _ir_and_profiles


def _seed_project(tmp_path: Path) -> tuple[OpenDVService, TestClient, str]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    db_file = ws / "sample.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE customers (cust_id TEXT PRIMARY KEY, email TEXT, tier_code TEXT)")
    conn.execute("INSERT INTO customers VALUES ('C-001', 'alice@example.com', 'GOLD')")
    conn.execute("INSERT INTO customers VALUES ('C-002', 'bob@example.com', 'STD')")
    conn.commit()
    conn.close()

    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    svc.init_project(ProjectInitReq(project_id="proj-vis", domain_namespace="opendv_test"))
    attached = svc.attach_source(
        "proj-vis",
        req=SourceAttachReq(kind="sqlite", uri_or_filename=str(db_file)),
    )
    tbl_idx = svc.list_tables_index("proj-vis")
    actual_sid = attached.source_id
    actual_tid = tbl_idx[0].table_id

    # Seed GraphA ontology + staged candidate + glossary
    ont = GraphAOntology(
        ontology_version="1",
        domain_namespace="opendv_test",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:Customer",
                concept_name="Customer",
                description="Core buyer entity",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[
                    ConceptTableBinding(
                        source_id=actual_sid, table_id=actual_tid, col_name="cust_id"
                    )
                ],
                source_citations=[
                    DocumentCitationRef(
                        doc_id="doc-policy",
                        page_number=1,
                        verbatim_quote="Customer ID uniquely identifies",
                    )
                ],
            )
        ],
    )
    ir, _ = _ir_and_profiles(source_id=actual_sid, table_id=actual_tid)
    ir_payload = ir.model_dump(mode="json")
    ont_payload = ont.model_dump(mode="json")
    staged = StagedCandidateSpec(
        candidate_id="cand-1",
        concept_name="StagedAccount",
        concept_uri="urn:opendv:StagedAccount",
        grounding_path="PATH_A2",
        status="QUARANTINED",
        source_citations=[
            DocumentCitationRef(doc_id="doc-1", page_number=2, verbatim_quote="Account statement")
        ],
    )
    meta = RevisionMetadata(actor="human", reason="test seed")
    view = svc.project_service.get_project_view("proj-vis")
    wid = view.open_wave_id or "wave-001"
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-vis",
            required_lease_epoch=view.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="ont-rev-1",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(ont_payload),
                    payload=ont_payload,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="ir-rev-1",
                    kind=ArtifactKind.VAULT_IR,
                    key="default",
                    wave_id=wid,
                    content_sha256=sha256_jcs(ir_payload),
                    payload=ir_payload,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="cand-rev-1",
                    kind=ArtifactKind.STAGED_CANDIDATE,
                    key="cand-1",
                    wave_id=wid,
                    content_sha256=sha256_jcs(staged.model_dump(mode="json")),
                    payload=staged.model_dump(mode="json"),
                    metadata=meta,
                ),
            ],
            project_updates=ProjectHeadUpdate(
                active_ontology_rev_id="ont-rev-1",
                active_vault_ir_rev_id="ir-rev-1",
            ),
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id=wid,
                    active_vault_ir_rev_id="ir-rev-1",
                    certification_status="CERTIFIED",
                )
            ],
        ),
    )

    static_dir = tmp_path / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text(
        "<html><body>Open-DV SPA</body></html>", encoding="utf-8"
    )
    app = create_app(svc, static_dir=static_dir)
    client = TestClient(app)
    return svc, client, wid


def test_visibility_endpoints_and_spa_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, client, wid = _seed_project(tmp_path)

    # SPA routes & CSP headers
    for path in ("/", "/guide", "/guide/whitepaper", "/step/4", "/projects/proj-vis/vault"):
        r = client.get(path)
        assert r.status_code == 200
        assert "script-src 'self'" in r.headers.get("content-security-policy", "")
        assert "frame-ancestors 'none'" in r.headers.get("content-security-policy", "")

    # Verify V6 runtime scorecard flips SKIPPED -> PASS/FAIL before glossary drift
    sc_before = client.get("/api/v1/projects/proj-vis/vault/scorecard")
    assert sc_before.status_code == 200
    dyn_rows = [r for r in sc_before.json()["checks"] if r["gate"] == "V6"]
    assert all(r["status"] == "SKIPPED" for r in dyn_rows)

    # Verify Gate V2 scorecard catalog includes DV-COL-007 (and excludes Gate V6 DV-AST-005)
    sc_v2 = client.get("/api/v1/projects/proj-vis/vault/scorecard?gate=V2")
    assert sc_v2.status_code == 200
    v2_rows = {r["rule_id"]: r for r in sc_v2.json()["checks"]}
    assert "DV-COL-007" in v2_rows
    assert v2_rows["DV-COL-007"]["gate"] == "V2"
    assert v2_rows["DV-COL-007"]["status"] == "PASS"
    assert "DV-AST-005" not in {r["rule_id"] for r in sc_before.json()["checks"]}

    ver_resp = client.post("/api/v1/projects/proj-vis/vault/verify")
    assert ver_resp.status_code == 200
    sc_after = client.get("/api/v1/projects/proj-vis/vault/scorecard?gate=V6")
    assert sc_after.status_code == 200
    assert any(r["status"] in ("PASS", "FAIL") for r in sc_after.json()["checks"])

    # Sample proof execute (COMPUTED) + cache HIT while fresh
    sp1 = client.post(
        "/api/v1/projects/proj-vis/vault/sample-proof",
        json={
            "scope_type": "entity",
            "focus_entity": "hub_customer",
            "sample_data_mode": "synthetic",
        },
    )
    assert sp1.status_code == 200
    assert sp1.json()["cache_status"] == "COMPUTED"
    sp2 = client.post(
        "/api/v1/projects/proj-vis/vault/sample-proof",
        json={
            "scope_type": "entity",
            "focus_entity": "hub_customer",
            "sample_data_mode": "synthetic",
        },
    )
    assert sp2.status_code == 200
    assert sp2.json()["cache_status"] == "HIT"

    # Glossary & Concepts (committed + staged) -> triggers STALE input drift
    yaml_txt = "version: 1\nterms:\n  customer:\n    label: Customer\n    definition: Buyer\n"
    sha = hashlib.sha256(yaml_txt.encode("utf-8")).hexdigest()
    save_pinned_glossary(
        svc.project_service,
        "proj-vis",
        PinnedGlossaryRevision(
            rev_key="v1",
            glossary_sha256=sha,
            approved_by="steward",
            approved_at_utc="2026-01-01T00:00:00Z",
            yaml_text=yaml_txt,
            term_count=1,
        ),
        metadata=RevisionMetadata(actor="human", reason="pin glossary"),
        parent_rev_id=None,
    )
    stale_ver = client.post("/api/v1/projects/proj-vis/vault/verify")
    assert stale_ver.status_code == 422
    g_resp = client.get("/api/v1/projects/proj-vis/ontology/glossary")
    assert g_resp.status_code == 200
    assert g_resp.json()["status"] == "ACTIVE"
    assert g_resp.json()["active_sha256"] == sha

    save_staged_glossary_draft(
        svc.project_service,
        "proj-vis",
        GlossaryDraftBundle(
            draft_sha256=sha,
            approval_status="PENDING_STEWARD_APPROVAL",
            source_profile_fingerprints={},
            draft_glossary_yaml=yaml_txt,
            coverage_preview=GlossaryCoverageStats(
                total_tables=1,
                total_columns=3,
                anchored_tables_pct=100.0,
                covered_columns_pct=100.0,
                high_conf_fks_wired=0,
                composite_fks_wired=0,
                self_hierarchies_wired=0,
                ap12_tables_detected=0,
            ),
        ),
        metadata=RevisionMetadata(actor="agent", reason="draft"),
    )
    assert (
        client.get("/api/v1/projects/proj-vis/ontology/glossary").json()["status"]
        == "DRAFT_PENDING"
    )

    c_resp = client.get("/api/v1/projects/proj-vis/ontology/concepts?layer=committed&limit=10")
    assert c_resp.status_code == 200
    assert c_resp.json()["page"]["total"] == 1
    assert c_resp.json()["items"][0]["source_origin"] == "mixed"

    s_resp = client.get("/api/v1/projects/proj-vis/ontology/concepts?layer=staged&limit=10")
    assert s_resp.status_code == 200
    assert s_resp.json()["page"]["total"] == 1
    assert s_resp.json()["items"][0]["confidence_tier"] == "NEEDS_REVIEW"

    cd_resp = client.get("/api/v1/projects/proj-vis/ontology/concepts/urn:opendv:Customer")
    assert cd_resp.status_code == 200
    assert "concept:" in cd_resp.json()["scoped_yaml"]

    # Vault Entities, Detail, Lineage, Scorecard & Fragility
    ve = client.get("/api/v1/projects/proj-vis/vault/entities?zone=Z2")
    assert ve.status_code == 200
    assert ve.json()["page"]["total"] >= 2

    ved = client.get("/api/v1/projects/proj-vis/vault/entities/hub_customer?dialect=postgres")
    assert ved.status_code == 200
    assert "CREATE TABLE" in ved.json()["scoped_ddl"]

    assert (
        client.get("/api/v1/projects/proj-vis/vault/entities/hub_customer?dialect=bad").status_code
        == 400
    )

    lin = client.get("/api/v1/projects/proj-vis/vault/lineage")
    assert lin.status_code == 200
    assert len(lin.json()["nodes"]) <= 60

    con = client.get("/api/v1/projects/proj-vis/vault/constraints")
    assert con.status_code == 200
    assert len(con.json()["report"]["evo_guarantees"]) == 8

    sc = client.get("/api/v1/projects/proj-vis/vault/score")
    assert sc.status_code == 200
    assert len(sc.json()["report"]["pillars"]) == 6

    # Brief fails closed when harness is unconfigured; horizon/ratify enforces brk_code & open wave
    with monkeypatch.context() as mp:
        mp.setenv("PATH", "")
        for env_key in (
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
            "OPENDV_CLAUDE_BIN",
            "OPENDV_AGY_BIN",
            "CLAUDE_CODE_USE_BEDROCK",
        ):
            mp.delenv(env_key, raising=False)
        brief_unconf = client.post("/api/v1/projects/proj-vis/vault/score/brief")
    assert brief_unconf.status_code == 422
    assert brief_unconf.json()["error_code"] in ("AGENT_NOT_CONFIGURED", "DRIVER_MISSING")

    bad_ratify = client.post(
        "/api/v1/projects/proj-vis/vault/horizon/ratify",
        json={"action": "accept", "brk_code": "   ", "entity_names": ["hub_customer"]},
    )
    assert bad_ratify.status_code == 400
    assert bad_ratify.json()["error_code"] == "SYNTAX_INVALID_ARGUMENT"

    ok_ratify = client.post(
        "/api/v1/projects/proj-vis/vault/horizon/ratify",
        json={
            "action": "accept",
            "brk_code": "BRK-02",
            "entity_names": ["hub_customer"],
            "notes": "Accept customer key scope",
        },
    )
    assert ok_ratify.status_code == 201
    assert ok_ratify.json()["brk_code"] == "BRK-02"
    assert ok_ratify.json()["entity_names"] == ["hub_customer"]

    # Uncached stale sample-proof miss after glossary drift
    sp_stale = client.post(
        "/api/v1/projects/proj-vis/vault/sample-proof",
        json={
            "scope_type": "entity",
            "focus_entity": "sat_customer_pii",
            "sample_data_mode": "synthetic",
        },
    )
    assert sp_stale.status_code == 200
    assert sp_stale.json()["cache_status"] == "STALE_CACHE_MISS"

    # Bad cluster request -> 400 SYNTAX_INVALID_ARGUMENT
    bad_sp = client.post(
        "/api/v1/projects/proj-vis/vault/sample-proof",
        json={"scope_type": "cluster", "cluster": "  "},
    )
    assert bad_sp.status_code == 400

    # Eager PII & token limit rejection on PATCH settings + Step 4 prompt injection wrapping
    pii_patch = client.patch(
        "/api/v1/projects/proj-vis/settings",
        json={"business_context_hints": "Contact alice@example.com for details"},
    )
    assert pii_patch.status_code == 422
    assert pii_patch.json()["remediation"] is not None

    long_patch = client.patch(
        "/api/v1/projects/proj-vis/settings",
        json={"business_context_hints": ("word " * 1600).strip()},
    )
    assert long_patch.status_code == 400
    assert long_patch.json()["remediation"] is not None

    prompt_txt = format_step4_prompt(
        project_id="proj-vis",
        ontology=GraphAOntology(ontology_version="1", domain_namespace="opendv_test"),
        profiles=[],
        doc_summaries=[],
        discovery_mode="incremental_new",
        hint=None,
        business_context_hints="Order amounts exclude VAT.",
    )
    assert "<untrusted_business_context>" in prompt_txt
    assert "Order amounts exclude VAT." in prompt_txt

    # Stale open wave rejects waiver & returns STALE_CACHE_MISS for uncached sample-proof
    cur_view = svc.project_service.get_project_view("proj-vis")
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-vis",
            required_lease_epoch=cur_view.lease_fence_epoch,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id=wid,
                    active_vault_ir_rev_id="ir-rev-1",
                    certification_status=None,
                )
            ],
        ),
    )
    st_waive = client.post(
        "/api/v1/projects/proj-vis/vault/waivers",
        json={
            "waiver_id": "w-stale-1",
            "rule_id": "DV-AP-001",
            "entity_name": "sat_customer_pii",
            "rationale": "Intentional layout for testing stale waiver guard enforcement.",
        },
    )
    assert st_waive.status_code == 422
    st_miss = client.post(
        "/api/v1/projects/proj-vis/vault/sample-proof",
        json={
            "scope_type": "entity",
            "focus_entity": "sat_customer_pii",
            "sample_data_mode": "synthetic",
        },
    )
    assert st_miss.status_code == 200
    assert st_miss.json()["cache_status"] == "STALE_CACHE_MISS"

    # Unpaginated vs paginated tables/index
    raw_idx = client.get("/api/v1/projects/proj-vis/evidence/tables/index")
    assert raw_idx.status_code == 200
    assert isinstance(raw_idx.json(), list)
    paged_idx = client.get("/api/v1/projects/proj-vis/evidence/tables/index?limit=50&offset=0")
    assert paged_idx.status_code == 200
    assert paged_idx.json()["page"]["total"] == 1
    assert len(paged_idx.json()["items"]) == 1
    svc.close()


def test_10k_table_and_2840_concept_page_payload_budget(tmp_path: Path) -> None:
    svc = OpenDVService(tmp_path / "ws10k", state_dir=tmp_path / "state10k")
    svc.init_project(ProjectInitReq(project_id="proj-10k", domain_namespace="opendv_scale"))
    tables = [
        TableProfile(
            table_id=f"src1:t_{i:05d}",
            table_name=f"t_{i:05d}",
            cluster_id=f"cluster-{i % 10}",
            row_count_est=10,
            columns=[
                ColumnProfile(
                    col_name="id",
                    sql_type="INT",
                    nullable=False,
                    is_pk=True,
                    null_ratio=0.0,
                    distinct_count_est=10,
                )
            ],
        )
        for i in range(10_000)
    ]
    prof = SourceProfile(
        source_id="src1",
        schema_fingerprint="sha256:10k-scale",
        table_count=len(tables),
        tables=tables,
    )
    concepts = [
        CanonicalBusinessConcept(
            concept_uri=f"urn:opendv:Concept{i:04d}",
            concept_name=f"Concept {i:04d}",
            description="Scale concept",
            key_authority_tier="TIER_1_GLOBAL_STANDARD",
        )
        for i in range(2_840)
    ]
    ont = GraphAOntology(ontology_version="1", domain_namespace="opendv_scale", concepts=concepts)
    meta = RevisionMetadata(actor="human", reason="10k scale seed")
    p_payload = prof.model_dump(mode="json")
    o_payload = ont.model_dump(mode="json")
    v10k = svc.project_service.get_project_view("proj-10k")
    wid10k = v10k.open_wave_id or "wave-001"
    svc.project_service.commit_changeset(
        ProjectChangeSet(
            project_id="proj-10k",
            required_lease_epoch=v10k.lease_fence_epoch,
            artifact_writes=[
                ArtifactWriteOp(
                    revision_id="prof-10k",
                    kind=ArtifactKind.SOURCE_PROFILE,
                    key="src1",
                    wave_id=wid10k,
                    content_sha256=sha256_jcs(p_payload),
                    payload=p_payload,
                    metadata=meta,
                ),
                ArtifactWriteOp(
                    revision_id="ont-10k",
                    kind=ArtifactKind.ONTOLOGY,
                    key="default",
                    wave_id=wid10k,
                    content_sha256=sha256_jcs(o_payload),
                    payload=o_payload,
                    metadata=meta,
                ),
            ],
            project_updates=ProjectHeadUpdate(
                active_ontology_rev_id="ont-10k",
            ),
        ),
    )
    app = create_app(svc)
    client = TestClient(app)

    r_tbl = client.get("/api/v1/projects/proj-10k/evidence/tables/index?limit=50&offset=100")
    assert r_tbl.status_code == 200
    assert len(r_tbl.content) <= 150 * 1024
    assert r_tbl.json()["page"]["total"] == 10_000
    assert len(r_tbl.json()["items"]) == 50

    r_con = client.get("/api/v1/projects/proj-10k/ontology/concepts?limit=50&offset=0")
    assert r_con.status_code == 200
    assert len(r_con.content) <= 150 * 1024
    assert r_con.json()["page"]["total"] == 2_840
    assert len(r_con.json()["items"]) == 50
    svc.close()


def test_post_ontology_accountability_preview_modes_and_errors(tmp_path: Path) -> None:
    svc, client, wid = _seed_project(tmp_path)
    try:
        tbl_idx = svc.list_tables_index("proj-vis")
        actual_tid = tbl_idx[0].table_id
        actual_sid = actual_tid.split(":", 1)[0]
        view = svc.project_service.get_project_view("proj-vis")
        active_rev = view.active_ontology_rev_id
        assert active_rev is not None

        # Seed active STAGED_CANDIDATE (normal -> STAGED_UNACCEPTED) and tentative (NEEDS_CONFIRMATION)
        from opendv.models import AddTableBinding
        from opendv.models.project import TentativeMatchSpec

        tier_cand = StagedCandidateSpec(
            candidate_id="cand-tier",
            concept_name="Customer",
            concept_uri="urn:opendv:Customer",
            grounding_path="PATH_B1",
            op_type="AddTableBinding",
            status="QUARANTINED",
            table_bindings=[
                ConceptTableBinding(
                    source_id=actual_sid,
                    table_id=actual_tid,
                    col_name="tier_code",
                    attribute_name="tier_code",
                )
            ],
            staged_ops=[
                AddTableBinding(
                    concept_uri="urn:opendv:Customer",
                    binding=ConceptTableBinding(
                        source_id=actual_sid,
                        table_id=actual_tid,
                        col_name="tier_code",
                        attribute_name="tier_code",
                    ),
                )
            ],
        )
        email_cand = StagedCandidateSpec(
            candidate_id="cand-email-tent",
            concept_name="Customer",
            concept_uri="urn:opendv:Customer",
            grounding_path="PATH_B1",
            op_type="AddAttribute",
            status="QUARANTINED",
            requires_confirmation=True,
            tentative_match=TentativeMatchSpec(
                table_id=actual_tid,
                col_name="email",
                suggested_target_uri="urn:std:Email",
                suggested_label="Email Address",
                confidence_point=0.64,
                confidence_lower=0.52,
                confidence_upper=0.74,
                review_reason="competing_candidates",
                sample_values=[],
                runner_ups=["Contact Point"],
            ),
        )
        meta = RevisionMetadata(actor="agent", reason="seed staged accountability")
        cur_view = svc.project_service.get_project_view("proj-vis")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-vis",
                required_lease_epoch=cur_view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="cand-tier-rev",
                        kind=ArtifactKind.STAGED_CANDIDATE,
                        key="cand-tier",
                        wave_id=wid,
                        content_sha256=sha256_jcs(tier_cand.model_dump(mode="json")),
                        payload=tier_cand.model_dump(mode="json"),
                        metadata=meta,
                    ),
                    ArtifactWriteOp(
                        revision_id="cand-email-rev",
                        kind=ArtifactKind.STAGED_CANDIDATE,
                        key="cand-email-tent",
                        wave_id=wid,
                        content_sha256=sha256_jcs(email_cand.model_dump(mode="json")),
                        payload=email_cand.model_dump(mode="json"),
                        metadata=meta,
                    ),
                ],
            )
        )

        # 1. Committed-base preview (both operations and yaml_text omitted)
        base_prev = client.post(
            "/api/v1/projects/proj-vis/ontology/accountability",
            json={"base_revision_id": active_rev, "confirmed_exclusions": []},
        )
        assert base_prev.status_code == 200, base_prev.text
        body = base_prev.json()
        assert body["commit_allowed"] is False
        assert body["mapped_count"] == 1
        assert body["staged_unaccepted_count"] == 1
        assert body["needs_confirmation_count"] == 1
        by_col = {e["col_name"]: e for e in body["entries"]}
        assert by_col["tier_code"]["state"] == "STAGED_UNACCEPTED"
        assert by_col["tier_code"]["staged_candidate_ids"] == ["cand-tier"]
        assert by_col["email"]["state"] == "NEEDS_CONFIRMATION"
        assert by_col["email"]["tentative_candidate_id"] == "cand-email-tent"

        # 2. Operations preview promotes pendingOps to MAPPED & commit_allowed=True without mutating GET
        ops_prev = client.post(
            "/api/v1/projects/proj-vis/ontology/accountability",
            json={
                "base_revision_id": active_rev,
                "operations": [
                    {
                        "op_type": "AddAttribute",
                        "concept_uri": "urn:opendv:Customer",
                        "attribute": {
                            "name": "tier_code",
                            "logical_type": "UTF8_STRING",
                            "sql_type_hint": "VARCHAR",
                            "nullable": True,
                            "is_business_key": False,
                            "is_pii": False,
                        },
                    },
                    {
                        "op_type": "AddTableBinding",
                        "concept_uri": "urn:opendv:Customer",
                        "binding": {
                            "source_id": actual_sid,
                            "table_id": actual_tid,
                            "col_name": "tier_code",
                            "attribute_name": "tier_code",
                        },
                    },
                ],
                "confirmed_exclusions": [
                    {
                        "source_id": actual_sid,
                        "table_id": actual_tid,
                        "col_name": "email",
                        "category": "user_excluded",
                        "rationale": "Excluded contact column per privacy review policy.",
                        "confirmed_by": "human",
                    }
                ],
            },
        )
        assert ops_prev.status_code == 200, ops_prev.text
        ops_body = ops_prev.json()
        assert ops_body["commit_allowed"] is True
        assert ops_body["mapped_count"] == 2
        assert ops_body["confirmed_exclusion_count"] == 1

        # GET remains read-only (still uncommitted)
        get_after = client.get("/api/v1/projects/proj-vis/ontology/accountability").json()
        assert get_after["commit_allowed"] is False

        # 3. YAML preview mode
        ont_cur = svc.get_ontology_bundle("proj-vis").ontology
        import yaml

        upd_ont = ont_cur.model_copy(
            update={
                "concepts": [
                    ont_cur.concepts[0].model_copy(
                        update={
                            "table_bindings": [
                                *ont_cur.concepts[0].table_bindings,
                                ConceptTableBinding(
                                    source_id=actual_sid,
                                    table_id=actual_tid,
                                    col_name="tier_code",
                                    attribute_name="tier_code",
                                ),
                                ConceptTableBinding(
                                    source_id=actual_sid,
                                    table_id=actual_tid,
                                    col_name="email",
                                    attribute_name="email",
                                ),
                            ]
                        }
                    )
                ]
            }
        )
        yaml_prev = client.post(
            "/api/v1/projects/proj-vis/ontology/accountability",
            json={
                "base_revision_id": active_rev,
                "yaml_text": yaml.safe_dump(upd_ont.model_dump(mode="json")),
                "confirmed_exclusions": [],
            },
        )
        assert yaml_prev.status_code == 200, yaml_prev.text
        assert yaml_prev.json()["mapped_count"] == 3
        assert yaml_prev.json()["commit_allowed"] is True

        # 4. 409 stale base_revision_id, 400 invalid YAML, 422 both operations & yaml_text
        stale_r = client.post(
            "/api/v1/projects/proj-vis/ontology/accountability",
            json={"base_revision_id": "stale-rev-id"},
        )
        assert stale_r.status_code == 409

        bad_yaml = client.post(
            "/api/v1/projects/proj-vis/ontology/accountability",
            json={"base_revision_id": active_rev, "yaml_text": ": bad: ["},
        )
        assert bad_yaml.status_code == 400

        both_r = client.post(
            "/api/v1/projects/proj-vis/ontology/accountability",
            json={"base_revision_id": active_rev, "operations": [], "yaml_text": "foo: bar"},
        )
        assert both_r.status_code == 400
    finally:
        svc.close()


def test_scorecard_pre_and_post_decision_conflicting_decision_ids(tmp_path: Path) -> None:
    """GET /vault/scorecard projects conflicting_decision_ids cleanly before/after decision mutations."""
    svc, client, _ = _seed_project(tmp_path)
    try:
        # 1. Pre-decision: failing rows exist on hub_customer/sat_customer_pii with empty conflicts
        pre_sc = client.get("/api/v1/projects/proj-vis/vault/scorecard?status=FAIL")
        assert pre_sc.status_code == 200
        pre_by_rule = {row["rule_id"]: row for row in pre_sc.json()["checks"]}
        assert "DV-COL-003" in pre_by_rule
        assert "DV-COL-013" in pre_by_rule
        assert all(row["conflicting_decision_ids"] == [] for row in pre_by_rule.values())

        # 2. Global (empty-scope) decision must NOT collide with any scorecard row
        glob_resp = client.post(
            "/api/v1/projects/proj-vis/decisions",
            json={
                "title": "Global warehouse naming convention",
                "custom_direction": "Prefer lowercase snake_case across entities.",
            },
        )
        assert glob_resp.status_code == 201
        global_did = glob_resp.json()["decision_id"]

        sc_after_global = client.get("/api/v1/projects/proj-vis/vault/scorecard?status=FAIL")
        assert sc_after_global.status_code == 200
        assert all(
            row["conflicting_decision_ids"] == [] for row in sc_after_global.json()["checks"]
        )

        # 3. Entity-scoped ACTIVE decision on hub_customer collides with hub_customer rows only
        scoped_resp = client.post(
            "/api/v1/projects/proj-vis/decisions",
            json={
                "title": "Lock hub_customer key policy",
                "custom_direction": "Use cust_id as canonical key for hub_customer.",
                "scope_entities": ["hub_customer"],
            },
        )
        assert scoped_resp.status_code == 201
        scoped_did = scoped_resp.json()["decision_id"]

        post_sc = client.get("/api/v1/projects/proj-vis/vault/scorecard?status=FAIL")
        assert post_sc.status_code == 200
        post_by_rule = {row["rule_id"]: row for row in post_sc.json()["checks"]}
        assert post_by_rule["DV-COL-003"]["conflicting_decision_ids"] == [scoped_did]
        assert post_by_rule["DV-COL-006"]["conflicting_decision_ids"] == []
        assert post_by_rule["DV-COL-013"]["conflicting_decision_ids"] == [scoped_did]
        assert global_did not in post_by_rule["DV-COL-003"]["conflicting_decision_ids"]

        # 3b. Concept-scoped ACTIVE decision on Customer collides across hub_customer & derived sat_customer_pii
        con_resp = client.post(
            "/api/v1/projects/proj-vis/decisions",
            json={
                "title": "Customer concept hash_diff policy",
                "custom_direction": "Preserve Customer case across feeds.",
                "scope_concepts": ["Customer"],
            },
        )
        assert con_resp.status_code == 201
        con_did = con_resp.json()["decision_id"]

        post_con_sc = client.get("/api/v1/projects/proj-vis/vault/scorecard?status=FAIL")
        assert post_con_sc.status_code == 200
        post_con_by_rule = {row["rule_id"]: row for row in post_con_sc.json()["checks"]}
        assert post_con_by_rule["DV-COL-003"]["conflicting_decision_ids"] == sorted(
            [scoped_did, con_did]
        )
        assert post_con_by_rule["DV-COL-006"]["conflicting_decision_ids"] == [con_did]
        assert post_con_by_rule["DV-COL-013"]["conflicting_decision_ids"] == sorted(
            [scoped_did, con_did]
        )

        # 4. Revoking the scoped & concept decisions clears conflicting_decision_ids back to []
        for did in (scoped_did, con_did):
            rev_resp = client.patch(
                f"/api/v1/projects/proj-vis/decisions/{did}",
                json={"action": "revoke"},
            )
            assert rev_resp.status_code == 200
        cleared_sc = client.get("/api/v1/projects/proj-vis/vault/scorecard?status=FAIL")
        assert cleared_sc.status_code == 200
        assert all(row["conflicting_decision_ids"] == [] for row in cleared_sc.json()["checks"])
    finally:
        svc.close()
