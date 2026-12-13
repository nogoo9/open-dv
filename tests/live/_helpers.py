"""Shared live-suite assertions, staged-op collector, and REST/CLI/broker helpers."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import duckdb
import httpx
from typer.testing import CliRunner

from opendv.cli.main import app as cli_app
from opendv.models import HoldAnswersReq
from opendv.models.ontology import ColumnExclusionSpec
from opendv.models.policy import STEP4_DEFAULT_BUDGET
from opendv.models.project import ProjectSettingsPatchReq
from opendv.models.project_spi import ArtifactKind
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.models.wire_dtos_discovery import GlossaryApproveReq, ProjectInitReq, SourceAttachReq
from opendv.models.wire_dtos_visibility import OntologyAccountabilityPreviewReq
from opendv.service import OpenDVService, ParsingService
from opendv.service._glossary_store import get_staged_glossary_draft
from opendv.service.mcp_broker import JobMcpBroker
from opendv.service.workflows._ontology_knowledge_ctx import (
    KnowledgeSourceQueryAdapter,
    build_reference_knowledge_source,
)
from tests.api._api_test_helpers import wait_run_via_sse
from tests.fixtures.arbitrary_real.fetch_real_datasets import (
    RealDatasetFetcher,
    default_cache_dir,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLIC_AM = REPO_ROOT / "data" / "public_am"
CANARY_TOKEN = "CANARY-ARB-LIVE-UAT-4E91"
RAW_PII_SENTINELS = (
    "ABA 021000021",
    "021000021",
    "123-45-6789",
    "987-65-4321",
    "steward.one@am-example.com",
    "steward.two@am-example.com",
    "212-555-0101",
    "212-555-0102",
    "jane@example.com",
    "999-01-0001",
    "pat1@synthea-test.example",
    "555-010-0001",
)

_SMOKE_GLOSSARY = """
version: 1
terms:
  custody_sweep:
    label: Custody Cash Sweep
    kind: entity
    definition: Overnight automated cash sweep arrangement across custody accounts.
"""


def assert_no_leaks(*texts: str, canary: str = CANARY_TOKEN) -> None:
    """Assert zero canary, placeholder, or raw PII sentinel leaks in serialized outputs."""
    for txt in texts:
        assert canary not in txt, "Canary token leaked"
        assert "[REDACTED_PII]" not in txt, "[REDACTED_PII] placeholder leaked"
        assert "<MASKED_PII>" not in txt, "<MASKED_PII> placeholder leaked"
        for pii in RAW_PII_SENTINELS:
            assert pii not in txt, f"Raw PII sentinel leaked: {pii}"


def copy_public_am(ws: Path, filenames: tuple[str, ...]) -> Path:
    """Copy checked-in ``data/public_am`` files into ``ws/public_am``."""
    am_dir = ws / "public_am"
    am_dir.mkdir(parents=True, exist_ok=True)
    for fname in filenames:
        shutil.copy2(PUBLIC_AM / fname, am_dir / fname)
    return am_dir


def ensure_cached_dataset(ds_id: str) -> dict[str, Path]:
    """Fetch or load a cached real dataset from ``default_cache_dir()``."""
    fetcher = RealDatasetFetcher(cache_dir=default_cache_dir(), mode="auto")
    return fetcher.fetch_all((ds_id,))[ds_id]


def cli_api_json(args: list[str], *, env: dict[str, str]) -> dict[str, Any]:
    """Invoke ``opendv --json ...`` via Typer CliRunner and parse the JSON envelope."""
    res = CliRunner().invoke(cli_app, ["--json", *args], env=env)
    assert res.exit_code == 0, f"CLI {args} exit={res.exit_code}: {res.output}"
    parsed: dict[str, Any] = json.loads(res.stdout.strip() or "{}")
    return parsed


def event_logs_text(svc: OpenDVService, project_id: str, run_id: str) -> str:
    """Serialize all run stream events for leak scanning."""
    page = svc.runtime_store.tail_run_events(project_id, run_id, since_seq=0)
    return "\n".join(json.dumps(ev.payload, default=str) for ev in page.events)


def profile_from_state(svc: OpenDVService, project_id: str) -> list[SourceProfile]:
    """Load active SOURCE_PROFILE artifacts for ``project_id``."""
    profs: list[SourceProfile] = []
    for art in svc.project_service.list_artifacts(
        project_id,
        kind=ArtifactKind.SOURCE_PROFILE,
        is_active_only=True,
        include_payload=True,
        limit=200,
    ).items:
        if art.payload is not None:
            profs.append(SourceProfile.model_validate(art.payload))
    return profs


def grounding_receipts_for_run(
    svc: OpenDVService, project_id: str, run_id: str
) -> list[dict[str, Any]]:
    """Collect all GROUNDING_RECEIPT payloads emitted by ``run_id``."""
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


def collect_staged_commit_ops(
    svc: OpenDVService,
    project_id: str,
    *,
    include_tentative: bool = False,
    include_quarantined: bool = False,
) -> tuple[list[Any], list[str]]:
    """Collect, order, and deduplicate live-run staged_candidate delta_ops for Step 5 commit."""
    bundle = svc.get_ontology_bundle(project_id)
    active = [
        sc
        for sc in bundle.staged_candidates
        if sc.status not in ("PROMOTED", "DISMISSED")
        and (include_tentative or not sc.requires_confirmation)
    ]
    grounded_uris = {
        op.concept_uri
        for sc in active
        if sc.grounding_path != "PATH_B2"
        for op in sc.staged_ops
        if op.op_type == "AddConcept"
    }
    b2_concept_uris = {
        op.concept_uri
        for sc in active
        if sc.grounding_path == "PATH_B2"
        for op in sc.staged_ops
        if op.op_type == "AddConcept"
    }
    existing_uris = {c.concept_uri for c in bundle.ontology.concepts}
    rejected_b2_uris: set[str] = (
        set() if include_quarantined else (b2_concept_uris - grounded_uris - existing_uris)
    )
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
    accepted_candidates = sorted(
        [
            sc
            for sc in active
            if not (
                sc.grounding_path == "PATH_B2"
                and any(
                    op.op_type == "AddConcept" and op.concept_uri in rejected_b2_uris
                    for op in sc.staged_ops
                )
            )
        ],
        key=lambda sc: (1 if sc.grounding_path == "PATH_B2" else 0),
    )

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
    seen_c: set[str] = set(existing_uris)
    owned_bks: dict[tuple[str, str], str] = {}
    if include_quarantined:
        for c in bundle.ontology.concepts:
            c_bks = {a.name for a in c.attributes if a.is_business_key}
            for tb in c.table_bindings:
                if tb.table_id and (
                    not c_bks or tb.attribute_name in c_bks or tb.col_name in c_bks
                ):
                    owned_bks.setdefault((tb.table_id, tb.col_name.casefold()), c.concept_uri)
    alias_uri: dict[str, str] = {}
    seen_r: set[str] = set()
    seen_e: set[str] = set()
    seen_b: set[tuple[str, str, str]] = set()
    seen_a: set[tuple[str, str]] = set()
    for op in raw_ops:
        if op.op_type == "AddConcept":
            if op.concept_uri in seen_c or op.concept_uri in alias_uri:
                continue
            if include_quarantined:
                op_bks = {a.name for a in op.attributes if a.is_business_key}
                bk_pairs = {
                    (b.table_id, b.col_name.casefold())
                    for b in op.table_bindings
                    if b.table_id
                    and (not op_bks or b.attribute_name in op_bks or b.col_name in op_bks)
                }
                if bk_pairs and bk_pairs.issubset(owned_bks.keys()):
                    alias_uri[op.concept_uri] = owned_bks[sorted(bk_pairs)[0]]
                    continue
                for bp in bk_pairs:
                    owned_bks.setdefault(bp, op.concept_uri)
            seen_c.add(op.concept_uri)
            for b in op.table_bindings:
                seen_b.add((op.concept_uri, b.table_id, b.col_name))
            for a in op.attributes:
                seen_a.add((op.concept_uri, a.name))
        elif op.op_type == "AddRelationship":
            rel = op.relationship
            src_u = alias_uri.get(rel.source_concept_uri, rel.source_concept_uri)
            tgt_u = alias_uri.get(rel.target_concept_uri, rel.target_concept_uri)
            if src_u == tgt_u and rel.source_concept_uri != rel.target_concept_uri:
                continue
            if (src_u, tgt_u) != (rel.source_concept_uri, rel.target_concept_uri):
                rel = rel.model_copy(
                    update={"source_concept_uri": src_u, "target_concept_uri": tgt_u}
                )
                op = op.model_copy(update={"relationship": rel})
            if rel.relationship_uri in seen_r:
                continue
            seen_r.add(rel.relationship_uri)
        elif getattr(op, "concept_uri", None) in alias_uri:
            continue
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


def build_accountability_exclusions(
    svc: OpenDVService,
    project_id: str,
    operations: list[Any] | None = None,
    *,
    yaml_text: str | None = None,
    base_revision_id: str | None = None,
) -> list[ColumnExclusionSpec]:
    """Compute ColumnExclusionSpec entries for any remaining unmapped or suggested columns."""
    prev = svc.preview_ontology_accountability(
        project_id,
        OntologyAccountabilityPreviewReq(
            base_revision_id=base_revision_id,
            operations=operations,
            yaml_text=yaml_text,
        ),
    )
    exclusions: list[ColumnExclusionSpec] = []
    for entry in prev.entries:
        if entry.state == "SUGGESTED_EXCLUSION":
            cat = entry.suggested_category or "system_audit"
            exclusions.append(
                ColumnExclusionSpec(
                    source_id=entry.source_id,
                    table_id=entry.table_id,
                    col_name=entry.col_name,
                    category=cat,
                    rationale=entry.suggested_rationale
                    or f"Confirm suggested {cat} exclusion during live UAT commit.",
                    confirmed_by="human",
                )
            )
        elif entry.state in ("UNMAPPED", "STAGED_UNACCEPTED", "NEEDS_CONFIRMATION"):
            exclusions.append(
                ColumnExclusionSpec(
                    source_id=entry.source_id,
                    table_id=entry.table_id,
                    col_name=entry.col_name,
                    category="user_excluded",
                    rationale="Excluded unmapped column for 100% column accountability gate.",
                    confirmed_by="human",
                )
            )
    return exclusions


async def resolve_http_holds(
    client: httpx.AsyncClient,
    project_id: str,
    run_id: str,
    *,
    is_ontology: bool,
) -> dict[str, Any]:
    """Drive a Step 4 or Step 6 HTTP run through SSE + any HOLD_CHECKPOINTED interrupts."""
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
    state: dict[str, Any] = (await client.get(prefix)).json()
    for _ in range(6):
        if state["status"] != "HOLD_CHECKPOINTED":
            break
        if is_ontology and state.get("phase") == "glossary_approval":
            draft_r = await client.post(
                f"/api/v1/projects/{project_id}/ontology/glossary/bootstrap",
                json={"mode": "cold_start"},
            )
            assert draft_r.status_code == 200, draft_r.text
            app_r = await client.post(
                f"/api/v1/projects/{project_id}/ontology/glossary/approve",
                json={
                    "expected_draft_sha256": draft_r.json()["draft_sha256"],
                    "approved_by": "steward",
                },
            )
            assert app_r.status_code in (200, 202), app_r.text
            resumed = app_r.json().get("resumed_run_id") or run_id
            prefix = f"/api/v1/projects/{project_id}/ontology/runs/{resumed}"
        else:
            answers = {
                q["question_id"]: (
                    q.get("recommended_answer")
                    or (q["options"][0]["option_id"] if q.get("options") else default_ans)
                )
                for q in state.get("pending_questions", [])
            }
            if not answers:
                break
            r_ans = await client.post(f"{prefix}/{suffix}", json={"answers": answers})
            assert r_ans.status_code == 202, r_ans.text
        sse = await wait_run_via_sse(client, f"{prefix}/events")
        state = (await client.get(prefix)).json()
    assert state["status"] in ("COMPLETED", "CERTIFIED_FAST"), (state, sse)
    return state


async def resolve_svc_ontology_holds(svc: OpenDVService, project_id: str, run_id: str) -> Any:
    """Resolve any Step 4 service-level HOLD_CHECKPOINTED interrupts to completion."""
    cur = svc.get_ontology_run(project_id, run_id)
    for _ in range(6):
        if cur.status != "HOLD_CHECKPOINTED":
            break
        if cur.phase == "glossary_approval":
            draft = get_staged_glossary_draft(svc.project_service, project_id)
            assert draft is not None
            _, resumed = svc.discovery.approve_glossary(
                project_id,
                GlossaryApproveReq(
                    expected_draft_sha256=draft.draft_sha256,
                    approved_by="steward",
                ),
            )
            cur = await svc.discovery.resume_glossary_approved_run(
                project_id, resumed or run_id
            )
            continue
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


async def resolve_svc_vault_holds(svc: OpenDVService, project_id: str, run_id: str) -> Any:
    """Resolve any Step 6 service-level HOLD_CHECKPOINTED interrupts to completion."""
    cur = svc.get_vault_run(project_id, run_id)
    for _ in range(6):
        if cur.status != "HOLD_CHECKPOINTED":
            break
        answers = {
            q.question_id: (
                q.recommended_answer
                or (q.options[0].option_id if q.options else "Proceed with standard DV 2.0.")
            )
            for q in cur.pending_questions
        }
        if not answers:
            break
        cur = await svc.submit_vault_decisions(project_id, run_id, HoldAnswersReq(answers=answers))
    assert cur.status in ("COMPLETED", "CERTIFIED_FAST"), cur
    return cur


def find_materialized_duckdb(opendv_home: Path, project_id: str) -> Path:
    """Locate the materialized ``duckdb_local`` database under ``.runtime/projects`` or legacy ``projects``."""
    for base in (opendv_home / ".runtime" / "projects", opendv_home / "projects"):
        db_files = sorted((base / project_id / "targets" / "duckdb_local").glob("*.duckdb"))
        if db_files:
            return db_files[0]
    raise AssertionError(f"Missing materialized .duckdb for {project_id}")


def count_raw_vault_hub_rows(opendv_home: Path, project_id: str) -> int:
    """Connect read-only to materialized DuckDB and return row count of the first hub_* table."""
    db_path = find_materialized_duckdb(opendv_home, project_id)
    dconn = duckdb.connect(str(db_path), read_only=True)
    try:
        hub_tbls = [
            (r[0], r[1])
            for r in dconn.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('raw_vault', 'main') AND table_name LIKE 'hub_%'"
            ).fetchall()
        ]
        assert hub_tbls, "No hub_* table found in materialized DuckDB"
        row = dconn.execute(f'SELECT COUNT(*) FROM "{hub_tbls[0][0]}"."{hub_tbls[0][1]}"').fetchone()
        return int(row[0] if row else 0)
    finally:
        dconn.close()


async def make_step4_broker(
    tmp_path: Path, *, project_id: str = "mcp-par"
) -> tuple[OpenDVService, JobMcpBroker, str]:
    """Create a minimal markdown project + started Step 4 JobMcpBroker for smoke/parity turns."""
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(ws, state_dir=tmp_path / "state")
    svc.init_project(ProjectInitReq(project_id=project_id, domain_namespace="asset_mgmt"))
    svc.update_project_settings(
        project_id, ProjectSettingsPatchReq(glossary_yaml=_SMOKE_GLOSSARY, glossary_label="Par")
    )
    md_path = ws / "sweep.md"
    md_path.write_text(
        "# Custody Cash Sweep\nCustody Cash Sweep transfers idle balances overnight.\n",
        encoding="utf-8",
    )
    src_sum = svc.attach_source(
        project_id, SourceAttachReq(kind="markdown", uri_or_filename=str(md_path))
    )
    dmap = DocumentMap.model_validate(
        svc.project_service.get_artifact(
            project_id, kind=ArtifactKind.DOCUMENT_MAP, key=src_sum.source_id
        ).payload
    )
    ref_src = build_reference_knowledge_source(svc.project_service, project_id)
    adapter = KnowledgeSourceQueryAdapter(ref_src)
    psvc = ParsingService(allowed_roots=[ws])
    broker = JobMcpBroker(
        project_id=project_id,
        run_id="run-par",
        project_service=svc.project_service,
        runtime_store=svc.runtime_store,
        bm25_matcher=adapter,
        budget=STEP4_DEFAULT_BUDGET,
        source_path_resolver=lambda _pid, _did: md_path,
        parsing_service=psvc,
        fibo_source=ref_src,
    )
    await broker.start()
    return svc, broker, dmap.doc_id


__all__ = [
    "CANARY_TOKEN",
    "PUBLIC_AM",
    "RAW_PII_SENTINELS",
    "REPO_ROOT",
    "assert_no_leaks",
    "build_accountability_exclusions",
    "cli_api_json",
    "collect_staged_commit_ops",
    "copy_public_am",
    "count_raw_vault_hub_rows",
    "ensure_cached_dataset",
    "event_logs_text",
    "find_materialized_duckdb",
    "grounding_receipts_for_run",
    "make_step4_broker",
    "profile_from_state",
    "resolve_http_holds",
    "resolve_svc_ontology_holds",
    "resolve_svc_vault_holds",
]
