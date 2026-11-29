"""Tests for M1B project glossaries, bundles, composite KS, MCP doc tools, and deltas."""

from __future__ import annotations

import json
import os
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from opendv.cli.main import main as cli_main
from opendv.grounding.kernel import CompositeKnowledgeSource, OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import SourceBlob
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
)
from opendv.models.ontology_deltas import (
    AddSynonym,
    RemoveSourceCitation,
    RemoveSynonym,
    RemoveTableBinding,
    SetDescription,
)
from opendv.models.project import (
    ProjectGlossarySpec,
    ProjectSettingsPatchReq,
    RevisionMetadata,
    StagedCandidateSpec,
)
from opendv.models.sources import DocumentMap, SourceProfile
from opendv.models.wire_dtos_discovery import (
    FiboQueryReq,
    ProjectInitReq,
    SourceAttachReq,
)
from opendv.service import OpenDVService, ParsingService
from opendv.service._mcp_doc_grounding_tool import coord_ground_documents
from opendv.service._mcp_ports import BrokerHoldCoordinator
from opendv.service._mcp_scout_tools import scout_read_document_pages
from opendv.service._mcp_tools import BrokerToolContext
from opendv.service.fibo_pack_ops import plan_repin_with_receipt_verification
from opendv.service.workflows._ontology_deltas import compile_and_apply_deltas
from opendv.service.workflows._ontology_knowledge_ctx import (
    build_in_run_ontology,
    build_project_knowledge_source,
    resolve_mapping_pack_meta,
)
from opendv.service.workflows._receipt_verification import collect_active_glossary_digests

_GLOSSARY_V1 = """
version: 1
terms:
  nav_signoff:
    label: Net Asset Value Signoff
    definition: Daily custody valuation signoff workflow for fund NAV.
    aliases:
      - NAV Signoff
      - Custody NAV
    kind: event
"""

_GLOSSARY_V2 = """
version: 1
terms:
  nav_signoff:
    label: Net Asset Value Signoff
    definition: Updated valuation signoff workflow.
    aliases:
      - NAV Signoff
    kind: event
  proxy_vote:
    label: Proxy Voting Instruction
    definition: Institutional shareholder proxy voting ballot instruction.
    aliases:
      - Proxy Ballot
    kind: event
"""


def _make_service(tmp_path: Path) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(ws, state_dir=tmp_path / "state")


def test_project_glossary_lifecycle_validation_and_lease_guard(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    proj = svc.init_project(ProjectInitReq(project_id="gloss-proj", domain_namespace="asset_mgmt"))
    assert proj.active_glossary_sha256 is None
    assert proj.active_glossary_label is None

    # Invalid YAML (empty terms) rejected before DB revision is appended
    with pytest.raises(OpenDVError):
        svc.update_project_settings(
            "gloss-proj",
            ProjectSettingsPatchReq(glossary_yaml="version: 1\nterms: {}\n"),
        )
    assert svc.state_manager.list_revisions("gloss-proj", rev_kind="project_glossary") == []

    # Set v1
    sha1 = load_glossary(glossary_text=_GLOSSARY_V1).sha256
    st1 = svc.update_project_settings(
        "gloss-proj",
        ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V1, glossary_label="Custody v1"),
    )
    assert st1.active_glossary_sha256 == sha1
    assert st1.active_glossary_label == "Custody v1"

    # Update to v2
    sha2 = load_glossary(glossary_text=_GLOSSARY_V2).sha256
    st2 = svc.update_project_settings(
        "gloss-proj",
        ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V2, glossary_label="Custody v2"),
    )
    assert st2.active_glossary_sha256 == sha2
    assert st2.active_glossary_label == "Custody v2"

    # Active lease blocks update with PROJECT_JOB_ACTIVE
    lease_key = "active_job_lease:gloss-proj"
    svc.state_manager.claim_lease("gloss-proj", lease_key=lease_key, holder_run_id="run-busy")
    try:
        with pytest.raises(OpenDVError) as exc_info:
            svc.update_project_settings(
                "gloss-proj",
                ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V1),
            )
        assert exc_info.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
    finally:
        svc.state_manager.release_lease("gloss-proj", lease_key=lease_key, holder_run_id="run-busy")

    # Clear glossary -> sha/label become None, stored revision active=False
    st3 = svc.update_project_settings("gloss-proj", ProjectSettingsPatchReq(glossary_yaml=None))
    assert st3.active_glossary_sha256 is None
    assert st3.active_glossary_label is None

    # Re-set v1 -> monotonic rev_keys 000001..000004
    st4 = svc.update_project_settings(
        "gloss-proj",
        ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V1, glossary_label="Restored v1"),
    )
    assert st4.active_glossary_sha256 == sha1
    revs = svc.state_manager.list_revisions("gloss-proj", rev_kind="project_glossary")
    assert len(revs) == 4
    assert [r["rev_key"].split("-")[1] for r in revs] == ["000001", "000002", "000003", "000004"]
    cleared_payload = ProjectGlossarySpec.model_validate(revs[2]["payload"])
    assert cleared_payload.active is False
    assert cleared_payload.sha256 == ""


def test_bundle_roundtrip_preserves_glossary_and_verifies_receipts(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.init_project(ProjectInitReq(project_id="bundle-proj", domain_namespace="asset_mgmt"))
    sha1 = load_glossary(glossary_text=_GLOSSARY_V1).sha256
    svc.update_project_settings(
        "bundle-proj",
        ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V1, glossary_label="Historic v1"),
    )
    svc.update_project_settings("bundle-proj", ProjectSettingsPatchReq(glossary_yaml=None))
    sha2 = load_glossary(glossary_text=_GLOSSARY_V2).sha256
    svc.update_project_settings(
        "bundle-proj",
        ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V2, glossary_label="Active v2"),
    )

    csv_path = svc.workspace_root / "items.csv"
    csv_path.write_text("id,name\n1,Widget\n", encoding="utf-8")
    csv_sum = svc.attach_source(
        "bundle-proj", SourceAttachReq(kind="csv", uri_or_filename=str(csv_path))
    )
    csv_rec = svc.state_manager.get_source_record("bundle-proj", csv_sum.source_id)
    csv_prof = SourceProfile.model_validate(csv_rec["profile"])
    tbl = csv_prof.tables[0]

    doc_sum = svc.upload_source(
        "bundle-proj",
        filename="policy.md",
        content=b"# Custody Policy\nNet Asset Value Signoff occurs daily.\n",
    )
    rec = svc.state_manager.get_source_record("bundle-proj", doc_sum.source_id)
    dmap = DocumentMap.model_validate(rec["document_map"])
    page_sha = dmap.pages[0].canonical_text_sha256

    absent_path = svc.workspace_root / "absent.md"
    absent_path.write_text("# Absent Policy\nProxy Voting Instruction.\n", encoding="utf-8")
    absent_sum = svc.attach_source(
        "bundle-proj", SourceAttachReq(kind="markdown", uri_or_filename=str(absent_path))
    )
    absent_rec = svc.state_manager.get_source_record("bundle-proj", absent_sum.source_id)
    absent_dmap = DocumentMap.model_validate(absent_rec["document_map"])
    absent_sha = absent_dmap.pages[0].canonical_text_sha256

    fibo_sha = get_bundled_fibo_pack_sha256()
    fibo_rcpt = GroundingReceipt(
        receipt_id="rcpt-fibo-ok",
        target_kind="table_anchor",
        table_id=tbl.table_id,
        schema_fingerprint=csv_prof.schema_fingerprint,
        standard_uri="https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount",
        reference_pack_id="fibo-core",
        reference_pack_sha256=fibo_sha,
        mapping_type="skos:exactMatch",
        confidence=Decimal("0.9100"),
        provenance="server_verified",
    )
    hist_gloss_rcpt = GroundingReceipt(
        receipt_id="rcpt-gloss-hist",
        target_kind="document_concept",
        doc_id=dmap.doc_id,
        doc_sha256=page_sha,
        page_number=1,
        standard_uri="urn:opendv:glossary:nav_signoff",
        reference_pack_id="glossary",
        reference_pack_sha256=sha1,
        mapping_type="skos:exactMatch",
        confidence=Decimal("0.9500"),
        provenance="server_verified",
    )
    unmatched_gloss_rcpt = GroundingReceipt(
        receipt_id="rcpt-gloss-unmatched",
        target_kind="document_concept",
        doc_id=dmap.doc_id,
        doc_sha256=page_sha,
        page_number=1,
        standard_uri="urn:opendv:glossary:nav_signoff",
        reference_pack_id="glossary",
        reference_pack_sha256="f" * 64,
        mapping_type="skos:exactMatch",
        confidence=Decimal("0.8800"),
        provenance="server_verified",
    )
    absent_doc_rcpt = GroundingReceipt(
        receipt_id="rcpt-doc-missing",
        target_kind="document_concept",
        doc_id=absent_dmap.doc_id,
        doc_sha256=absent_sha,
        page_number=1,
        standard_uri="urn:opendv:glossary:proxy_vote",
        reference_pack_id="glossary",
        reference_pack_sha256=sha2,
        mapping_type="skos:closeMatch",
        confidence=Decimal("0.8200"),
        provenance="server_verified",
    )
    for rcpt in (fibo_rcpt, hist_gloss_rcpt, unmatched_gloss_rcpt, absent_doc_rcpt):
        svc.state_manager.append_event_or_receipt(
            "bundle-proj", record_kind="grounding_receipt", run_id=None, payload=rcpt
        )

    out_zip = tmp_path / "export.full.opendv.zip"
    svc.export_bundle("bundle-proj", mode="full_demo", output_path=out_zip)
    with zipfile.ZipFile(out_zip) as zf:
        assert "project_glossary.json" in zf.namelist()
        gloss_json = json.loads(zf.read("project_glossary.json").decode("utf-8"))
        assert isinstance(gloss_json, list) and gloss_json[-1]["payload"]["sha256"] == sha2

    target_svc = _make_service(tmp_path / "imported")
    report = target_svc.import_bundle(out_zip, enforce_workspace_containment=False)
    imp_state = target_svc.get_project(report.project_id)
    assert imp_state.active_glossary_sha256 == sha2
    assert imp_state.active_glossary_label == "Active v2"

    hist_digests = collect_active_glossary_digests(
        target_svc.state_manager, report.project_id, include_historical=True
    )
    assert sha1 in hist_digests and sha2 in hist_digests
    assert "" not in hist_digests

    # SCEN-07: imported receipts retain imported_unverified provenance
    imp_rows = target_svc.state_manager.list_events_or_receipts(
        report.project_id, record_kind="grounding_receipt"
    )
    imp_recs = {
        r["payload"]["receipt_id"]: GroundingReceipt.model_validate(r["payload"]) for r in imp_rows
    }
    assert all(r.provenance == "imported_unverified" for r in imp_recs.values())
    assert "rcpt-fibo-ok" not in report.unverified_receipt_ids
    assert "rcpt-gloss-hist" not in report.unverified_receipt_ids
    assert "rcpt-gloss-unmatched" in report.unverified_receipt_ids
    assert "rcpt-doc-missing" in report.unverified_receipt_ids


def test_composite_ks_child_pack_meta_and_fibo_qa(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.init_project(ProjectInitReq(project_id="qa-proj", domain_namespace="asset_mgmt"))
    sha1 = load_glossary(glossary_text=_GLOSSARY_V1).sha256
    svc.update_project_settings(
        "qa-proj",
        ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V1, glossary_label="Fund Ops"),
    )

    # fibo_qa with project_id composes glossary + FIBO
    qa_resp = svc.fibo_qa(
        FiboQueryReq(query="Net Asset Value Signoff", top_k=5), project_id="qa-proj"
    )
    assert any(m.concept_uri == "urn:opendv:glossary:nav_signoff" for m in qa_resp.matches)
    fibo_qa_resp = svc.fibo_qa(
        FiboQueryReq(query="Legal Entity", top_k=5), project_id="qa-proj"
    )
    assert any(
        m.concept_uri.startswith("https://spec.edmcouncil.org/fibo/") for m in fibo_qa_resp.matches
    )

    fibo_src = FiboKnowledgeSource()
    gloss_src = GlossaryKnowledgeSource(glossary_text=_GLOSSARY_V1)
    comp = CompositeKnowledgeSource([gloss_src, fibo_src])

    gloss_hits = comp.recall_by_text("Net Asset Value Signoff", top_k=5)
    fibo_hits = comp.recall_by_text("Legal Entity", top_k=5)
    assert gloss_hits and fibo_hits
    g_entry = next(h.entry_id for h in gloss_hits if h.entry_id == "urn:opendv:glossary:nav_signoff")
    f_entry = next(
        h.entry_id for h in fibo_hits if h.entry_id.startswith("https://spec.edmcouncil.org/fibo/")
    )

    g_src = comp.resolve_entry_source(g_entry)
    f_src = comp.resolve_entry_source(f_entry)
    assert g_src is not None and g_src.source_id == "glossary" and g_src.sha256 == sha1
    assert (
        f_src is not None
        and f_src.source_id == fibo_src.metadata.source_id
        and f_src.sha256 == fibo_src.metadata.sha256
    )

    assert resolve_mapping_pack_meta(
        g_entry, None, comp, fallback_id="fallback", fallback_sha256="0"
    ) == ("glossary", sha1)
    assert resolve_mapping_pack_meta(
        f_entry, None, comp, fallback_id="fallback", fallback_sha256="0"
    ) == (
        fibo_src.metadata.source_id,
        fibo_src.metadata.sha256,
    )
    assert comp.score("Net Asset Value Signoff", g_entry) > Decimal("0")
    assert comp.score("Legal Entity", f_entry) > Decimal("0")


def test_run_scoped_staging_coord_ground_docs_and_scout_redaction(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.init_project(ProjectInitReq(project_id="mcp-proj", domain_namespace="asset_mgmt"))
    svc.update_project_settings(
        "mcp-proj", ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V2, glossary_label="Ops v2")
    )

    doc1 = svc.workspace_root / "nav_steward.md"
    doc1.write_text(
        (
            "# Net Asset Value Signoff\n\n"
            "Contact alice.steward@example.org for Custody NAV.\n\n"
            "# Proxy Voting Instruction\n\n"
            "Proxy Voting Instruction requires Proxy Ballot audit.\n"
        ),
        encoding="utf-8",
    )
    doc2 = svc.workspace_root / "sec_notes.md"
    doc2.write_text("# Custody Scope\nNet Asset Value Signoff applies to Custody.\n", encoding="utf-8")
    s1 = svc.attach_source("mcp-proj", SourceAttachReq(kind="markdown", uri_or_filename=str(doc1)))
    s2 = svc.attach_source("mcp-proj", SourceAttachReq(kind="markdown", uri_or_filename=str(doc2)))

    # AP-11: run-scoped staged_candidate deduplication across two runs & full_rebuild
    for idx, (rid, cname) in enumerate(
        [("run-1", "Shared Concept"), ("run-2", "Shared Concept"), ("run-2", "Run2 Only")],
        start=1,
    ):
        svc.state_manager.save_revision(
            "mcp-proj",
            revision_id=f"rev-cand-{idx}",
            rev_kind="staged_candidate",
            rev_key=f"CAND-SH-{idx}",
            parent_rev_id=None,
            payload=StagedCandidateSpec(
                candidate_id=f"CAND-SH-{idx}",
                concept_name=cname,
                concept_uri=f"urn:asset_mgmt:{cname.replace(' ', '')}",
                grounding_path="PATH_A1",
                status="QUARANTINED",
                run_id=rid,
                op_type="AddConcept",
            ),
            metadata=RevisionMetadata(actor="agent", reason="AddConcept"),
        )
    ont_r1 = build_in_run_ontology(svc.state_manager, "mcp-proj", run_id="run-1")
    ont_r2 = build_in_run_ontology(svc.state_manager, "mcp-proj", run_id="run-2")
    ont_all = build_in_run_ontology(svc.state_manager, "mcp-proj", run_id=None)
    assert ont_r1 is not None and [c.concept_name for c in ont_r1.concepts] == ["Shared Concept"]
    assert ont_r2 is not None and {c.concept_name for c in ont_r2.concepts} == {
        "Shared Concept",
        "Run2 Only",
    }
    assert ont_all is not None and [c.concept_name for c in ont_all.concepts].count(
        "Shared Concept"
    ) == 1
    assert any(c.concept_name == "Run2 Only" for c in ont_all.concepts)

    rebuild_src = build_project_knowledge_source(
        svc.state_manager, "mcp-proj", run_id="run-2", discovery_mode="full_rebuild"
    )
    assert isinstance(rebuild_src, OverlayKnowledgeSource)

    psvc = ParsingService(allowed_roots=[svc.workspace_root])
    ir1 = psvc.parse_document(SourceBlob.from_path(doc1), sink_class="LOCAL_HUMAN_IO", redaction="off")
    rec1 = svc.state_manager.get_source_record("mcp-proj", s1.source_id)
    dm1 = DocumentMap.model_validate(rec1["document_map"])

    hold = BrokerHoldCoordinator(
        project_id="mcp-proj", run_id="run-ground", state_store=svc.state_manager
    )
    ctx = BrokerToolContext(
        project_id="mcp-proj",
        run_id="run-ground",
        state_store=svc.state_manager,
        hold_coord=hold,
        parsing_service=psvc,
        parsed_irs={dm1.doc_id: ir1, s1.source_id: ir1},
        source_path_resolver=lambda _pid, sid: doc1 if sid == s1.source_id else doc2,
    )

    # Multi-doc offset rejected; single-doc offset works; receipts minted server-side
    with pytest.raises(OpenDVError) as offset_err:
        coord_ground_documents(ctx, doc_ids=[s1.source_id, s2.source_id], mention_offset=1)
    assert offset_err.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    g_res = coord_ground_documents(ctx, doc_ids=[dm1.doc_id])
    assert len(g_res["documents"]) == 1
    mentions = g_res["documents"][0]["mentions"]
    assert len(mentions) >= 2
    assert any(m["grounding_receipt_id"] for m in mentions)

    g_page2 = coord_ground_documents(ctx, doc_ids=[dm1.doc_id], mention_offset=1)
    assert len(g_page2["documents"][0]["mentions"]) == len(mentions) - 1

    # Remove disk file to prove scout_read_document_pages hits ctx.parsed_irs & redacts PII
    doc1.unlink()
    pages = scout_read_document_pages(ctx, dm1.doc_id, 1, 1)
    assert len(pages) == 1
    assert "alice.steward@example.org" not in pages[0].masked_text
    assert "<MASKED_PII" in pages[0].masked_text


def test_delta_ops_citation_binding_repin_and_cli_glossary_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = _make_service(tmp_path)
    svc.init_project(ProjectInitReq(project_id="delta-doc", domain_namespace="asset_mgmt"))
    sha1 = load_glossary(glossary_text=_GLOSSARY_V1).sha256
    svc.update_project_settings(
        "delta-doc", ProjectSettingsPatchReq(glossary_yaml=_GLOSSARY_V1)
    )
    active_digests = frozenset({sha1})

    doc_p = svc.workspace_root / "cite.md"
    doc_p.write_text("# NAV Section\nNet Asset Value Signoff clause.\n", encoding="utf-8")
    ds = svc.attach_source("delta-doc", SourceAttachReq(kind="markdown", uri_or_filename=str(doc_p)))
    dm = DocumentMap.model_validate(
        svc.state_manager.get_source_record("delta-doc", ds.source_id)["document_map"]
    )
    page_sha = dm.pages[0].canonical_text_sha256
    cit = DocumentCitationRef(
        doc_id=dm.doc_id,
        page_number=1,
        verbatim_quote="Net Asset Value Signoff clause.",
        occurrence=1,
        char_start=0,
        char_end=10,
        content_sha256=page_sha,
    )
    rcpt = GroundingReceipt(
        receipt_id="rcpt-doc-c1",
        target_kind="document_concept",
        doc_id=dm.doc_id,
        doc_sha256=page_sha,
        page_number=1,
        standard_uri="urn:opendv:glossary:nav_signoff",
        reference_pack_id="glossary",
        reference_pack_sha256=sha1,
        mapping_type="skos:exactMatch",
        confidence=Decimal("0.9400"),
        provenance="server_verified",
    )
    base_ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="asset_mgmt",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:asset_mgmt:NavSignoff",
                concept_name="Net Asset Value Signoff",
                description="Net Asset Value Signoff business concept.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    ConceptAttribute(
                        name="nav_id",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(source_id="src-1", table_id="t1", col_name="nav_id")
                ],
                source_citations=[cit],
                external_mappings=[
                    ExternalMapping(
                        standard_uri="urn:opendv:glossary:nav_signoff",
                        reference_pack_id="glossary",
                        reference_pack_sha256=sha1,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9400"),
                        grounding_receipt_id=rcpt.receipt_id,
                    )
                ],
            )
        ],
    )
    rcpt_map = {rcpt.receipt_id: rcpt}
    doc_map_idx = {dm.doc_id: dm}
    ks = GlossaryKnowledgeSource(glossary_text=_GLOSSARY_V1)

    # AddSynonym + SetDescription (agent) and RemoveSynonym (human) preserve receipt
    after_add = compile_and_apply_deltas(
        base_ont,
        [
            AddSynonym(concept_uri="urn:asset_mgmt:NavSignoff", synonym="Custody NAV"),
            SetDescription(
                concept_uri="urn:asset_mgmt:NavSignoff",
                description="Steward-approved NAV signoff.",
            ),
        ],
        actor="agent",
        matcher=ks,
        receipts_by_id=rcpt_map,
        doc_maps_by_id=doc_map_idx,
        active_glossary_digests=active_digests,
    )
    assert after_add.concepts[0].external_mappings[0].grounding_receipt_id == rcpt.receipt_id

    after_syn = compile_and_apply_deltas(
        after_add,
        [RemoveSynonym(concept_uri="urn:asset_mgmt:NavSignoff", synonym="Custody NAV")],
        actor="human",
        matcher=ks,
        receipts_by_id=rcpt_map,
        doc_maps_by_id=doc_map_idx,
        active_glossary_digests=active_digests,
    )
    assert after_syn.concepts[0].external_mappings[0].grounding_receipt_id == rcpt.receipt_id

    with pytest.raises(OpenDVError) as lock_exc:
        compile_and_apply_deltas(
            after_syn,
            [SetDescription(concept_uri="urn:asset_mgmt:NavSignoff", description="Overwrite.")],
            actor="agent",
            matcher=ks,
        )
    assert lock_exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    with pytest.raises(OpenDVError):
        compile_and_apply_deltas(
            base_ont,
            [SetDescription(concept_uri="urn:asset_mgmt:NavSignoff", description="Saw <MASKED_PII>")],
            actor="agent",
            matcher=ks,
        )

    # RemoveTableBinding preserves document receipt; RemoveSourceCitation clears orphaned doc receipt
    after_tbl_rm = compile_and_apply_deltas(
        base_ont,
        [
            RemoveTableBinding(
                concept_uri="urn:asset_mgmt:NavSignoff",
                source_id="src-1",
                table_id="t1",
                col_name="nav_id",
            )
        ],
        actor="human",
        matcher=ks,
        receipts_by_id=rcpt_map,
        doc_maps_by_id=doc_map_idx,
        active_glossary_digests=active_digests,
    )
    assert after_tbl_rm.concepts[0].external_mappings[0].grounding_receipt_id == rcpt.receipt_id

    after_cit_rm = compile_and_apply_deltas(
        base_ont,
        [
            RemoveSourceCitation(
                concept_uri="urn:asset_mgmt:NavSignoff",
                doc_id=cit.doc_id,
                page_number=cit.page_number,
                verbatim_quote=cit.verbatim_quote,
                occurrence=cit.occurrence,
            )
        ],
        actor="human",
        matcher=ks,
        receipts_by_id=rcpt_map,
        doc_maps_by_id=doc_map_idx,
        active_glossary_digests=active_digests,
    )
    assert after_cit_rm.concepts[0].external_mappings[0].grounding_receipt_id is None

    # plan_repin_with_receipt_verification preserves document receipt with table_anchor_uri=None
    fresh_rcpt, carried_conf, fresh_id = plan_repin_with_receipt_verification(
        concept=base_ont.concepts[0],
        prior_mapping=base_ont.concepts[0].external_mappings[0],
        replacement_uri="https://spec.edmcouncil.org/fibo/ontology/FND/Accounting/CurrencyAmount/MonetaryAmount",
        new_pack_id="fibo-core",
        new_pack_sha256=get_bundled_fibo_pack_sha256(),
        lexical_score=Decimal("0.7000"),
        receipts_by_id=rcpt_map,
        table_fingerprints={},
        doc_maps_by_id=doc_map_idx,
    )
    assert fresh_rcpt is not None and fresh_id == fresh_rcpt.receipt_id
    assert fresh_rcpt.target_kind == "document_concept" and fresh_rcpt.table_anchor_uri is None
    assert carried_conf == Decimal("0.9400")

    # CLI settings set/clear + standalone --doc --glossary
    cli_ws = tmp_path / "cli_ws"
    cli_ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(cli_ws / ".opendv"))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", f"{cli_ws}{os.pathsep}{tmp_path}")
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    monkeypatch.delenv("OPENDV_API_URL", raising=False)
    monkeypatch.chdir(cli_ws)

    gloss_file = cli_ws / "glossary.yaml"
    gloss_file.write_bytes(_GLOSSARY_V1.encode("utf-8"))
    cli_doc = cli_ws / "note.md"
    cli_doc.write_text("# Net Asset Value Signoff\nNAV Signoff note.\n", encoding="utf-8")

    assert cli_main(["--json", "project", "init", "--project", "cli-p", "--namespace", "ops"]) == 0
    capsys.readouterr()
    assert (
        cli_main(
            [
                "--json",
                "project",
                "settings",
                "set",
                "--project",
                "cli-p",
                "--glossary",
                str(gloss_file),
                "--glossary-label",
                "CLI Ops",
            ]
        )
        == 0
    )
    set_out = json.loads(capsys.readouterr().out)
    assert set_out["data"]["active_glossary_sha256"] == sha1
    assert set_out["data"]["active_glossary_label"] == "CLI Ops"

    assert (
        cli_main(["--json", "project", "settings", "set", "--project", "cli-p", "--clear", "glossary"])
        == 0
    )
    clr_out = json.loads(capsys.readouterr().out)
    assert clr_out["data"]["active_glossary_sha256"] is None

    assert cli_main(["--json", "ontology", "ground", "--doc", str(cli_doc), "--glossary", str(gloss_file)]) == 0
    gnd_out = json.loads(capsys.readouterr().out)
    assert gnd_out["ok"] is True and len(gnd_out["data"]["documents"]) == 1
