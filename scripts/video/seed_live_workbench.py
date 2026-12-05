"""Boot an isolated loopback Open-DV Workbench on port 18420 for recording real app clips."""

from __future__ import annotations

import contextlib
import os
import pathlib
import re
import shutil
import sys

import uvicorn

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "src"))

from tests.api._api_test_helpers import (  # noqa: E402
    build_wave1_am_draft,
    build_wave1_commit_ops,
    build_wave2_am_draft,
    load_project_profiles,
)
from tests.helpers.fake_external_mcp import LoopbackFakeExternalMcpServer  # noqa: E402
from tests.helpers.mock_harness import DeterministicMockHarness, MockTurnScript  # noqa: E402

from opendv.api import create_app  # noqa: E402
from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256  # noqa: E402
from opendv.models import WorkspaceSettings  # noqa: E402
from opendv.models.diagnostics import ClarificationQuestion  # noqa: E402
from opendv.models.errors import OpenDVError  # noqa: E402
from opendv.models.ontology import (  # noqa: E402
    ConceptTableBinding,
    ExternalMapping,
    ExternalMcpEvidenceRef,
)
from opendv.models.ontology_deltas import AddConcept  # noqa: E402
from opendv.models.wire_dtos_discovery import FiboQueryReq, ScoutDigest  # noqa: E402
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict  # noqa: E402
from opendv.service.app_service import OpenDVService  # noqa: E402
from opendv.service.external_mcp import ExternalMcpGateway  # noqa: E402

TMP_ROOT = pathlib.Path(os.environ["OPENDV_LIVE_TMP"]).resolve()
WS_DIR = TMP_ROOT / "ws"
STATE_DIR = TMP_ROOT / "state"
PORT = int(os.environ.get("OPENDV_LIVE_PORT", "18420"))

WS_DIR.mkdir(parents=True, exist_ok=True)
STATE_DIR.mkdir(parents=True, exist_ok=True)

ws_am = WS_DIR / "public_am"
ws_am.mkdir(parents=True, exist_ok=True)
for item in (REPO_ROOT / "data" / "public_am").iterdir():
    if item.is_file() and not (ws_am / item.name).exists():
        shutil.copy2(item, ws_am / item.name)

svc_ref: list[OpenDVService] = []


def _resolve_pid(prompt: str) -> str:
    svc = svc_ref[0]
    m = re.search(r"Project:\s*([a-z0-9][a-z0-9_-]*)", prompt, re.IGNORECASE)
    if m:
        return m.group(1)
    for summary in svc.list_projects():
        if svc.get_project(summary.project_id).has_active_lease:
            return summary.project_id
    return svc.list_projects()[0].project_id


class PromoMockHarness(DeterministicMockHarness):
    """Drives Clarification Hold on initial ontology pass for live Hold capture."""

    async def run_turn(self, request, *, event_sink=None, scout_dispatcher=None):
        svc = svc_ref[0]
        pid = _resolve_pid(request.prompt)
        proj = svc.get_project(pid)
        if (
            request.agent_id == "ontology-first-mate"
            and request.checkpoint is None
            and not proj.latest_sealed_wave_id
        ):
            gw = ExternalMcpGateway(
                project_service=svc.project_service,
                secret_store=svc.secret_store,
                settings_store=svc.settings_store,
            )
            with contextlib.suppress(OpenDVError, ValueError):
                await gw.invoke_tool(
                    project_id=pid,
                    run_id=request.run_id,
                    server_id="ext_doc",
                    tool_name="lookup_entity",
                    arguments={"symbol": "Filer"},
                )
            tbls = svc.list_tables_index(pid)
            if scout_dispatcher is not None and tbls:
                await scout_dispatcher.dispatch_scout(
                    "table_cluster",
                    [t.table_id for t in tbls[:2]],
                    run_id=request.run_id,
                )
            script = MockTurnScript(
                structured_output={
                    "proposed_ops": [],
                    "clarification_questions": [
                        ClarificationQuestion(
                            question_id="q-filer-bk",
                            concept_name="Institutional Filer",
                            title="Confirm SEC filer identifier (filer_cik vs issuer cik)",
                            prompt=(
                                "Two attached files use 'cik' with 0% overlap. "
                                "Confirm filer_cik identifies Institutional Filer."
                            ),
                            sample_rows=[
                                "filer_cik | entity",
                                "0001067983 | Berkshire Hathaway (SEC 13F Filer)",
                                "0000320193 | Apple Inc. (Security Master Issuer)",
                            ],
                            impact_if_locked=(
                                "Separates Institutional Filer from Issuer via "
                                "TIER_3_LOCAL_SCOPED BKCC."
                            ),
                            recommended_answer="Split SEC_13F filer_cik as InstitutionalFiler",
                        ).model_dump(mode="json")
                    ],
                    "summary": "Waiting for Steward clarification of Institutional Filer CIK.",
                }
            )
            return await DeterministicMockHarness(selector=lambda _r: script).run_turn(
                request, event_sink=event_sink, scout_dispatcher=scout_dispatcher
            )
        return await super().run_turn(
            request, event_sink=event_sink, scout_dispatcher=scout_dispatcher
        )


def _selector(req):
    svc = svc_ref[0]
    pid = _resolve_pid(req.prompt)
    if req.agent_id in ("table-cluster-scout", "page-range-scout"):
        m_t = re.search(r"target '([^']+)'", req.prompt)
        tid = m_t.group(1) if m_t else "unknown"
        sk = "table_cluster" if req.agent_id == "table-cluster-scout" else "page_range"
        return MockTurnScript(
            structured_output=ScoutDigest(
                scout_kind=sk,
                target_id=tid,
                candidate_concepts=["Institutional Filer"],
                key_columns=["filer_cik"],
            )
        )
    if req.agent_id == "ontology-first-mate":
        proj = svc.get_project(pid)
        srcs = svc.list_sources(pid)
        w2_eu = next((s for s in srcs if "wave2_eu" in s.uri_or_filename), None)
        w2_nav = next((s for s in srcs if "bitemporal_nav" in s.uri_or_filename), None)
        w2_otc = next((s for s in srcs if "otc_collateral" in s.uri_or_filename), None)
        w2_alloc = next((s for s in srcs if "prime_allocations" in s.uri_or_filename), None)
        if proj.latest_sealed_wave_id and w2_eu and w2_nav and w2_otc and w2_alloc:
            w2_ops = [
                AddConcept(
                    concept_uri="urn:asset_mgmt:IssuerLei",
                    concept_name="Issuer LEI",
                    description="ISO 17442 Legal Entity Identifier from EU custody.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_default="GLOBAL",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=w2_eu.source_id,
                            table_id=f"{w2_eu.source_id}:wave2_eu_custody_lei_and_drift",
                            col_name="lei_code",
                        )
                    ],
                ).model_dump(mode="json"),
                AddConcept(
                    concept_uri="urn:asset_mgmt:SecurityIsin",
                    concept_name="Security ISIN",
                    description="ISO 6166 global security identifier.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_default="GLOBAL",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=w2_eu.source_id,
                            table_id=f"{w2_eu.source_id}:wave2_eu_custody_lei_and_drift",
                            col_name="isin",
                        )
                    ],
                ).model_dump(mode="json"),
                AddConcept(
                    concept_uri="urn:asset_mgmt:FundNav",
                    concept_name="Fund NAV",
                    description="Bi-temporal restated fund net asset value.",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    bkcc_default="FUND_ADMIN",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=w2_nav.source_id,
                            table_id=f"{w2_nav.source_id}:wave2_bitemporal_nav_restatements",
                            col_name="fund_code",
                        )
                    ],
                ).model_dump(mode="json"),
                AddConcept(
                    concept_uri="urn:asset_mgmt:OtcCollateral",
                    concept_name="OTC Collateral",
                    description="Bilateral OTC collateral identified by UTI.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    bkcc_default="GLOBAL",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=w2_otc.source_id,
                            table_id=f"{w2_otc.source_id}:wave2_ambiguous_otc_collateral",
                            col_name="uti_id",
                        )
                    ],
                ).model_dump(mode="json"),
                AddConcept(
                    concept_uri="urn:asset_mgmt:PrimeAllocation",
                    concept_name="Prime Allocation",
                    description="Prime brokerage multi-active block allocation.",
                    key_authority_tier="TIER_2_ENTERPRISE_SOR",
                    bkcc_default="PRIME",
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=w2_alloc.source_id,
                            table_id=f"{w2_alloc.source_id}:prime_allocations_w2",
                            col_name="block_id",
                        )
                    ],
                ).model_dump(mode="json"),
            ]
            return MockTurnScript(
                structured_output={
                    "proposed_ops": w2_ops,
                    "clarification_questions": [],
                    "summary": (
                        "Staged Wave 2 EU LEI, Security ISIN, Bi-Temporal Fund NAV, "
                        "OTC Collateral, and Prime Allocation concepts."
                    ),
                }
            )
        sqlite_src = next((s for s in srcs if s.kind == "sqlite"), None)
        pq_src = next((s for s in srcs if s.kind == "parquet"), None)
        md_src = next(
            (s for s in srcs if "am_stewardship_domain_notes" in s.uri_or_filename), None
        ) or next((s for s in srcs if s.kind in ("markdown", "domain_note")), None)
        q_line = ""
        if md_src:
            pgs = svc.get_document_pages(pid, md_src.source_id, page_start=1, page_end=1)
            if pgs and pgs[0].masked_text.strip():
                q_line = pgs[0].masked_text.splitlines()[0].strip()
        fibo_hits = svc.fibo_qa(FiboQueryReq(query="Financial Security", top_k=1)).matches
        fibo_uri = (
            fibo_hits[0].concept_uri
            if fibo_hits
            else "https://spec.edmcouncil.org/fibo/ontology/FND/AgentsAndPeople/Agents/AutonomousAgent"
        )
        rcpts = svc.list_external_mcp_receipts(pid)
        mcp_refs = (
            [
                ExternalMcpEvidenceRef(
                    receipt_id=rcpts[0].receipt_id,
                    server_id=rcpts[0].server_id,
                    tool_name=rcpts[0].tool_name,
                    content_sha256=rcpts[0].content_sha256,
                    masked_excerpt=rcpts[0].masked_excerpt,
                ).model_dump(mode="json")
            ]
            if rcpts
            else []
        )
        ops = []
        if sqlite_src and pq_src and md_src and q_line:
            ops = build_wave1_commit_ops(
                sqlite_src.source_id, pq_src.source_id, md_src.source_id, q_line
            )
            ops[0]["external_mappings"] = [
                ExternalMapping(
                    standard_uri=fibo_uri,
                    mapping_type="skos:exactMatch",
                    confidence=0.96,
                    reference_pack_id="fibo-core",
                    reference_pack_sha256=get_bundled_fibo_pack_sha256(),
                ).model_dump(mode="json")
            ]
            ops[0]["mcp_evidence"] = mcp_refs
        return MockTurnScript(
            structured_output={
                "proposed_ops": ops,
                "clarification_questions": [],
                "summary": "Staged FIBO matches, doc citations, and Institutional Filer concept.",
            }
        )
    if req.agent_id == "ship-vault":
        profs = [p for p in load_project_profiles(svc, pid) if p.tables]
        bundle = svc.get_ontology_bundle(pid)
        tnames = {t.table_name for p in profs for t in p.tables}
        w2_req = {
            "wave2_eu_custody_lei_and_drift",
            "wave2_bitemporal_nav_restatements",
            "wave2_ambiguous_otc_collateral",
            "prime_allocations_w2",
        }
        draft_fn = build_wave2_am_draft if w2_req <= tnames else build_wave1_am_draft
        return MockTurnScript(
            structured_output=draft_fn(
                pid, bundle.ontology.ontology_version, profs
            )
        )
    if req.agent_id == "dv-semantic-critic":
        return MockTurnScript(
            structured_output=SemanticCriticVerdict(
                score=95,
                findings=["Clean DV 2.0 structure with PII isolation."],
                accepted_waiver_ids=["WAIV-AP004", "WAIV-AP004-NAV"],
            )
        )
    if req.agent_id == "dv-horizon-critic":
        return MockTurnScript(
            structured_output=HorizonCriticVerdict(
                score=94,
                classification="REASONABLY_STABLE",
                absorbed_natively=[
                    "Nullable CUSIP in securities history via companion Satellite",
                    "EU ISO-17442 LEI onboarding via additive Same-As Link (sal_issuer)",
                    "Restated NAV accruals via bi-temporal applied_dts satellite grain",
                ],
                bucket_c_watchlist=[
                    "Monitor custodian fee column additions in Wave 2 Parquet",
                    "Review institutional_filers BKCC stability across prime allocations",
                ],
            )
        )
    return MockTurnScript(text_output="{}")


def main() -> None:
    mcp = LoopbackFakeExternalMcpServer(server_id="ext_doc")
    mcp.start()
    try:
        svc = OpenDVService(
            WS_DIR, state_dir=STATE_DIR, harness=PromoMockHarness(selector=_selector)
        )
        svc_ref.append(svc)
        svc.update_settings(
            WorkspaceSettings(secret_backend="user_state_file", harness_provider="agy")
        )
        svc.upsert_mcp_server(
            mcp.server_spec(allow_scout_calls=True, allow_document_pages=True)
        )
        uvicorn.run(create_app(svc), host="127.0.0.1", port=PORT, log_level="warning")
    finally:
        mcp.stop()


if __name__ == "__main__":
    main()
