"""M3-3a integration & contract tests for Discovery Subdomain Cutover."""

from __future__ import annotations

import asyncio
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from opendv.grounding.providers.fibo.loader import (
    FiboReferenceOntologyLoader,
    get_default_fibo_loader,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import GroundingReceipt, OcrPageReceipt
from opendv.models.grounding import FiboDriftItem, GroundingPolicy, OntologyGroundReq
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
)
from opendv.models.ontology_deltas import AddConcept
from opendv.models.project import RevisionMetadata
from opendv.models.project_spi import (
    ArtifactKind,
    ArtifactWriteOp,
    InputProvenance,
    ProjectChangeSet,
    WaveMutation,
)
from opendv.models.sources import DocumentMap
from opendv.models.wire_dtos_discovery import (
    CitationResolveReq,
    HoldAnswersReq,
    OntologyCommitReq,
    OntologyConstructReq,
    ProjectInitReq,
    ScanApprovalReq,
    SourceAttachReq,
    SourceReattachReq,
)
from opendv.project.core.waves import build_input_provenance
from opendv.service import OpenDVService
from opendv.service._mcp_ports import (
    list_all_project_artifacts,
    load_hydrated_document_map,
    load_source_profiles_for_wave,
    resolve_doc_source_path_or_bytes,
)
from opendv.service.fibo_pack_ops import plan_repin_with_receipt_verification
from opendv.service.workflows._discovery_wave_ops import (
    load_doc_map_for_source,
    load_matched_ocr_receipts,
)
from opendv.service.workflows._ontology_human_ops import apply_fibo_repin
from opendv.service.workflows._source_docs import (
    get_document_map,
    load_doc_pages_and_ocr_receipts,
    load_doc_pages_for_record,
    resolve_readable_source_path,
)
from tests.helpers import DeterministicMockHarness, InMemoryKeyringBackend, MockTurnScript

REPO_ROOT = Path(__file__).resolve().parents[2]
CUSTODY_PDF = REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"
STEWARDSHIP_MD = REPO_ROOT / "data" / "public_am" / "am_stewardship_domain_notes.md"


def _make_service(
    tmp_path: Path,
    *,
    harness: DeterministicMockHarness | None = None,
) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )


def _certify_wave(svc: OpenDVService, project_id: str, wave_id: str) -> InputProvenance:
    ps = svc.project_service
    view = ps.get_project_view(project_id)
    active = list_all_project_artifacts(ps, project_id, is_active_only=True, include_payload=True)
    wave_arts = list_all_project_artifacts(ps, project_id, wave_id=wave_id, include_payload=True)
    ocrs = list_all_project_artifacts(ps, project_id, kind=ArtifactKind.OCR_RECEIPT, include_payload=True)
    prov = build_input_provenance(
        view,
        active_artifacts=active,
        wave_artifacts=wave_arts,
        ocr_receipts=ocrs,
        target_wave_id=wave_id,
    )
    ir_payload = {"wave_id": wave_id, "hubs": ["hub_party"]}
    ir_op = ArtifactWriteOp(
        revision_id=f"ir-{wave_id}-1",
        kind=ArtifactKind.VAULT_IR,
        key=wave_id,
        wave_id=wave_id,
        content_sha256=sha256_jcs(ir_payload),
        payload=ir_payload,
        input_provenance=prov,
        metadata=RevisionMetadata(actor="human", reason="test certify"),
    )
    ps.commit_changeset(
        ProjectChangeSet(
            project_id=project_id,
            required_lease_epoch=view.lease_fence_epoch,
            wave_mutations=[
                WaveMutation(
                    action="update",
                    wave_id=wave_id,
                    certification_status="CERTIFIED",
                    active_vault_ir_rev_id=ir_op.revision_id,
                )
            ],
            artifact_writes=[ir_op],
        )
    )
    return prov


def _make_pdf_with_text(path: Path, text: str) -> Path:
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT\n/F1 12 Tf\n72 720 Td\n({safe}) Tj\nET\n".encode("latin-1")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
            + stream
            + b"endstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    path.write_bytes(bytes(out))
    return path


def test_discovery_sources_attach_upload_reattach_preview_and_detach(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-src", domain_namespace="finance"))
        csv_file = svc.workspace_root / "accounts.csv"
        csv_file.write_text("acct_id,balance\nA1,100\nA2,200\n", encoding="utf-8")

        attached = svc.attach_source(
            "p-src", SourceAttachReq(kind="csv", uri_or_filename="accounts.csv")
        )
        assert attached.connector_config is not None
        assert attached.connector_config.uploaded_relpath is None
        att_env = svc.project_service.get_artifact(
            "p-src", kind=ArtifactKind.SOURCE_ATTACHMENT, key=attached.source_id, include_payload=False
        )
        assert att_env.content_sha256 == hashlib.sha256(csv_file.read_bytes()).hexdigest()

        uploaded = svc.upload_source(
            "p-src",
            filename="holdings.csv",
            content=b"hold_id,qty\nH1,10\n",
            kind="csv",
        )
        assert uploaded.connector_config is not None
        assert uploaded.connector_config.uploaded_relpath is not None
        assert uploaded.connector_config.uploaded_relpath.startswith(
            f"sources/{uploaded.source_id}/"
        )

        # Both local and uploaded sources support table index and preview
        idx = svc.list_tables_index("p-src")
        assert len(idx) == 2
        prev_local = svc.preview_table("p-src", attached.source_id, "accounts")
        assert prev_local.rows == [["A1", "100"], ["A2", "200"]]
        prev_up = svc.preview_table_by_id("p-src", f"{uploaded.source_id}:holdings")
        assert prev_up.rows == [["H1", "10"]]

        # Proving sample cache lives under .runtime/projects/p-src/proving_samples/
        rt_cache = (
            svc.runtime_store.runtime_project_dir("p-src")
            / "proving_samples"
            / f"{attached.source_id}.json"
        )
        assert rt_cache.is_file()

        # Reattach local CSV to updated file
        csv_v2 = svc.workspace_root / "accounts_v2.csv"
        csv_v2.write_text("acct_id,balance\nA3,300\n", encoding="utf-8")
        reattached = svc.reattach_source(
            "p-src", attached.source_id, SourceReattachReq(uri_or_filename="accounts_v2.csv")
        )
        assert reattached.connector_config is not None
        assert reattached.connector_config.uploaded_relpath is None
        assert svc.preview_table("p-src", attached.source_id, "accounts_v2").rows == [["A3", "300"]]

        # Unsealed detach removes source and proving cache
        svc.detach_source("p-src", attached.source_id)
        assert not rt_cache.exists()
        assert [s.source_id for s in svc.list_sources("p-src")] == [uploaded.source_id]
    finally:
        svc.close()


def test_sealed_source_delete_raises_409_source_committed_in_vault(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-seal-del", domain_namespace="finance"))
        csv_file = svc.workspace_root / "trades.csv"
        csv_file.write_text("trade_id,notional\nT1,500\n", encoding="utf-8")
        src = svc.attach_source("p-seal-del", SourceAttachReq(kind="csv", uri_or_filename="trades.csv"))

        _certify_wave(svc, "p-seal-del", "wave-1")
        svc.seal_wave("p-seal-del", wave_id="wave-1")

        with pytest.raises(OpenDVError) as exc_info:
            svc.detach_source("p-seal-del", src.source_id)
        assert exc_info.value.error_code == ErrorCode.SOURCE_COMMITTED_IN_VAULT
    finally:
        svc.close()


def test_approved_scan_pages_resets_certification_and_reattach_preserves_consent(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-scan", domain_namespace="asset_management"))
        local_pdf = svc.workspace_root / "custody.pdf"
        local_pdf.write_bytes(CUSTODY_PDF.read_bytes())

        src = svc.attach_source(
            "p-scan", SourceAttachReq(kind="pdf", uri_or_filename="custody.pdf")
        )
        with pytest.raises(OpenDVError) as blocked:
            svc.get_document_pages("p-scan", src.source_id, page_start=4, page_end=4)
        assert blocked.value.error_code == ErrorCode.UNREDACTED_SCAN_BLOCKED

        _certify_wave(svc, "p-scan", "wave-1")
        w_before = svc.get_wave_detail("p-scan", "wave-1").wave
        assert w_before.certification_status == "CERTIFIED"

        dm = svc.approve_scan_pages(
            "p-scan",
            src.source_id,
            ScanApprovalReq(
                page_numbers=[4],
                allow_unredacted_external_ocr=True,
                rationale="Steward approved page 4 scan for test.",
            ),
        )
        assert dm.approved_scan_pages == [4]
        w_after = svc.get_wave_detail("p-scan", "wave-1").wave
        assert w_after.certification_status is None

        # Consent preserved across reattach
        reattached = svc.reattach_source("p-scan", src.source_id, SourceReattachReq())
        assert reattached.approved_scan_pages == [4]
        assert svc.get_document_map("p-scan", src.source_id).approved_scan_pages == [4]
    finally:
        svc.close()


def test_source_blob_binary_sha256_mismatch_and_missing_file_errors(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-sha", domain_namespace="finance"))
        note = svc.workspace_root / "policy.md"
        note.write_text("# Policy v1\nCustody rules apply.\n", encoding="utf-8")
        src = svc.attach_source(
            "p-sha", SourceAttachReq(kind="markdown", uri_or_filename="policy.md")
        )
        dmap = svc.get_document_map("p-sha", src.source_id)

        # Modify workspace file externally -> 409 REVISION_CONFLICT
        note.write_text("# Policy TAMPERED\nDifferent bytes.\n", encoding="utf-8")
        with pytest.raises(OpenDVError) as conflict_path:
            resolve_readable_source_path(svc.project_service, svc.workspace_root, "p-sha", src)
        assert conflict_path.value.error_code == ErrorCode.REVISION_CONFLICT

        with pytest.raises(OpenDVError) as conflict_load:
            load_doc_pages_for_record(
                svc.project_service,
                svc.workspace_root,
                "p-sha",
                src.source_id,
                src,
                dmap,
                parsing_service=svc.parsing,
            )
        assert conflict_load.value.error_code == ErrorCode.REVISION_CONFLICT

        # Delete workspace file -> SOURCE_BINARY_ABSENT
        note.unlink()
        with pytest.raises(OpenDVError) as absent_exc:
            load_doc_pages_for_record(
                svc.project_service,
                svc.workspace_root,
                "p-sha",
                src.source_id,
                src,
                dmap,
                parsing_service=svc.parsing,
            )
        assert absent_exc.value.error_code == ErrorCode.SOURCE_BINARY_ABSENT
    finally:
        svc.close()


def test_historical_wave_pinned_revisions_and_ocr_receipt_digest_matching(
    tmp_path: Path,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-hist", domain_namespace="finance"))
        pdf_v1 = _make_pdf_with_text(
            svc.workspace_root / "doc.pdf",
            "WAVE ONE TEXT canonical dense sentence exceeding fifty characters for testing.",
        )
        sha_v1 = hashlib.sha256(pdf_v1.read_bytes()).hexdigest()
        src = svc.attach_source("p-hist", SourceAttachReq(kind="pdf", uri_or_filename="doc.pdf"))
        dmap_v1_env = svc.project_service.get_artifact(
            "p-hist", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id, include_payload=True
        )
        dmap_v1 = DocumentMap.model_validate(dmap_v1_env.payload)

        ocr_text_v1 = "WAVE ONE OCR QUOTE"
        ocr_sha_v1 = hashlib.sha256(ocr_text_v1.encode("utf-8")).hexdigest()
        rcpt_v1 = OcrPageReceipt(
            receipt_id="ocrr-v1",
            doc_id=src.source_id,
            page_number=1,
            ocr_text_masked=ocr_text_v1,
            content_sha256=ocr_sha_v1,
            ocr_box_count=1,
            source_binary_sha256=sha_v1,
            document_map_rev_id=dmap_v1_env.revision_id,
        )
        view = svc.project_service.get_project_view("p-hist")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-hist",
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=rcpt_v1.receipt_id,
                        kind=ArtifactKind.OCR_RECEIPT,
                        key=src.source_id,
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(rcpt_v1.model_dump(mode="json")),
                        payload=rcpt_v1.model_dump(mode="json"),
                        metadata=RevisionMetadata(actor="system", reason="v1 ocr"),
                        deactivate_prior_active=False,
                    )
                ],
            )
        )
        _certify_wave(svc, "p-hist", "wave-1")
        svc.seal_wave("p-hist", wave_id="wave-1")

        # Reattach in Wave 2 with new PDF bytes
        pdf_v2 = _make_pdf_with_text(
            svc.workspace_root / "doc.pdf",
            "WAVE TWO TEXT canonical dense sentence exceeding fifty characters for testing.",
        )
        sha_v2 = hashlib.sha256(pdf_v2.read_bytes()).hexdigest()
        assert sha_v2 != sha_v1
        svc.reattach_source("p-hist", src.source_id, SourceReattachReq(uri_or_filename="doc.pdf"))
        dmap_v2_env = svc.project_service.get_artifact(
            "p-hist", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id, include_payload=True
        )
        ocr_text_v2 = "WAVE TWO OCR QUOTE"
        rcpt_v2 = OcrPageReceipt(
            receipt_id="ocrr-v2",
            doc_id=src.source_id,
            page_number=1,
            ocr_text_masked=ocr_text_v2,
            content_sha256=hashlib.sha256(ocr_text_v2.encode("utf-8")).hexdigest(),
            ocr_box_count=1,
            source_binary_sha256=sha_v2,
            document_map_rev_id=dmap_v2_env.revision_id,
        )
        view2 = svc.project_service.get_project_view("p-hist")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-hist",
                required_lease_epoch=view2.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=rcpt_v2.receipt_id,
                        kind=ArtifactKind.OCR_RECEIPT,
                        key=src.source_id,
                        wave_id="wave-2",
                        content_sha256=sha256_jcs(rcpt_v2.model_dump(mode="json")),
                        payload=rcpt_v2.model_dump(mode="json"),
                        metadata=RevisionMetadata(actor="system", reason="v2 ocr"),
                        deactivate_prior_active=False,
                    )
                ],
            )
        )

        # Historical wave-1 read via _mcp_ports resolves pinned attachment bytes BEFORE disk
        p_w1, bytes_w1 = resolve_doc_source_path_or_bytes(
            svc.project_service, "p-hist", src, wave_id="wave-1"
        )
        assert p_w1 is None and bytes_w1 is not None
        assert hashlib.sha256(bytes_w1).hexdigest() == sha_v1

        pages_w1 = load_doc_pages_for_record(
            svc.project_service,
            svc.workspace_root,
            "p-hist",
            src.source_id,
            src,
            dmap_v1,
            parsing_service=svc.parsing,
            wave_id="wave-1",
        )
        assert pages_w1 is not None and "WAVE ONE TEXT" in pages_w1[1]

        matched_v1 = load_matched_ocr_receipts(
            svc.project_service,
            "p-hist",
            source_id=src.source_id,
            dmap=dmap_v1,
            dmap_rev_id=dmap_v1_env.revision_id,
            expected_binary_sha256=sha_v1,
            wave_id="wave-1",
        )
        assert [r.receipt_id for r in matched_v1] == ["ocrr-v1"]

        # Mismatched binary sha256 excludes stale receipt
        assert (
            load_matched_ocr_receipts(
                svc.project_service,
                "p-hist",
                source_id=src.source_id,
                dmap=dmap_v1,
                dmap_rev_id=dmap_v1_env.revision_id,
                expected_binary_sha256="0" * 64,
            )
            == []
        )

        span_w1 = svc.discovery.resolve_citation_span(
            "p-hist",
            CitationResolveReq(doc_id=src.source_id, page_number=1, verbatim_quote="WAVE ONE TEXT"),
            wave_id="wave-1",
        )
        assert span_w1.matched is True
    finally:
        svc.close()


def test_lazy_wave_n_plus_1_vs_explicit_sealed_wave_409(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-wave", domain_namespace="finance"))
        note = svc.workspace_root / "note.md"
        note.write_text("# Note\nSome text.\n", encoding="utf-8")
        src = svc.attach_source("p-wave", SourceAttachReq(kind="markdown", uri_or_filename="note.md"))
        _certify_wave(svc, "p-wave", "wave-1")
        svc.seal_wave("p-wave", wave_id="wave-1")

        state_sealed = svc.get_project("p-wave")
        assert state_sealed.open_wave_id is None
        assert state_sealed.latest_sealed_wave_id == "wave-1"

        # Explicit sealed wave targets fail 409 WAVE_SEALED
        for call in (
            lambda: svc.discovery.attach_source(
                "p-wave",
                SourceAttachReq(kind="markdown", uri_or_filename="note.md"),
                wave_id="wave-1",
            ),
            lambda: svc.discovery.upload_source(
                "p-wave", filename="x.md", content=b"hi", kind="markdown", wave_id="wave-1"
            ),
            lambda: svc.discovery.reattach_source(
                "p-wave", src.source_id, SourceReattachReq(), wave_id="wave-1"
            ),
            lambda: svc.discovery.approve_scan_pages(
                "p-wave",
                src.source_id,
                ScanApprovalReq(page_numbers=[1], rationale="Approve page 1 scan for test."),
                wave_id="wave-1",
            ),
            lambda: svc.discovery.commit_ontology(
                "p-wave",
                OntologyCommitReq(
                    base_revision_id="ont-seed",
                    operations=[
                        AddConcept(
                            concept_uri="urn:finance:Alpha",
                            concept_name="Alpha",
                            description="Alpha",
                        )
                    ],
                    waive_quarantine=True,
                    rationale="Waive alpha concept for sealed wave test",
                ),
                wave_id="wave-1",
            ),
        ):
            with pytest.raises(OpenDVError) as exc_info:
                call()
            assert exc_info.value.error_code == ErrorCode.WAVE_SEALED

        # Unknown wave fails 404 RESOURCE_NOT_FOUND
        with pytest.raises(OpenDVError) as not_found:
            svc.discovery.attach_source(
                "p-wave",
                SourceAttachReq(kind="markdown", uri_or_filename="note.md"),
                wave_id="wave-99",
            )
        assert not_found.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

        # Untargeted governed write auto-opens wave-2
        svc.approve_scan_pages(
            "p-wave",
            src.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="Approve page 1 scan in wave 2."),
        )
        state_w2 = svc.get_project("p-wave")
        assert state_w2.open_wave_id == "wave-2"
        assert state_w2.latest_sealed_wave_id == "wave-1"

        # Seal wave-2 and verify untargeted commit_ontology auto-opens wave-3
        _certify_wave(svc, "p-wave", "wave-2")
        svc.seal_wave("p-wave", wave_id="wave-2")
        assert svc.get_project("p-wave").open_wave_id is None
        base_rev = svc.get_project("p-wave").active_ontology_rev_id
        assert base_rev is not None
        rev_w3 = svc.commit_ontology(
            "p-wave",
            OntologyCommitReq(
                base_revision_id=base_rev,
                operations=[
                    AddConcept(
                        concept_uri="urn:finance:Beta",
                        concept_name="Beta",
                        description="Beta entity",
                    )
                ],
                waive_quarantine=True,
                rationale="Waive beta concept for wave-3 auto-open test",
            ),
        )
        assert rev_w3.revision_id.startswith("ont-")
        assert svc.get_project("p-wave").open_wave_id == "wave-3"
    finally:
        svc.close()


def test_apply_fibo_repin_cutover_and_lazy_wave_open(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-repin", domain_namespace="asset_management"))
        csv_file = svc.workspace_root / "bonds.csv"
        csv_file.write_text("bond_id,cusip\nB1,123\n", encoding="utf-8")
        src = svc.attach_source("p-repin", SourceAttachReq(kind="csv", uri_or_filename="bonds.csv"))
        prof_env = svc.project_service.get_artifact(
            "p-repin", kind=ArtifactKind.SOURCE_PROFILE, key=src.source_id, include_payload=True
        )
        schema_fp = str((prof_env.payload or {})["schema_fingerprint"])
        table_id = f"{src.source_id}:bonds"

        default_loader = get_default_fibo_loader()
        old_uri = "https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/Bonds/LegacyBond"
        new_uri = "https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/Bonds/Bond"
        assert default_loader._pack_path is not None
        pack_dict = json.loads(default_loader._pack_path.read_text(encoding="utf-8"))
        classes = pack_dict["classes"]
        classes[new_uri]["replaces_uris"] = sorted(
            {*classes[new_uri].get("replaces_uris", []), old_uri}
        )
        classes[old_uri] = {
            "uri": old_uri,
            "label": "Legacy Bond",
            "definition": "Deprecated bond.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": True,
            "replaced_by": new_uri,
        }
        from opendv.models.json_hasher import dumps_jcs_bytes

        pack_bytes = dumps_jcs_bytes(pack_dict)
        pack_sha = hashlib.sha256(pack_bytes).hexdigest()
        loader = FiboReferenceOntologyLoader.from_bytes(
            pack_bytes, expected_sha256=pack_sha, verify_integrity=True
        )
        rcpt = GroundingReceipt(
            target_kind="column",
            table_id=table_id,
            source_column="bond_id",
            schema_fingerprint=schema_fp,
            standard_uri=old_uri,
            reference_pack_id=loader.pack_id,
            reference_pack_sha256=loader.pack_sha256,
            confidence=Decimal("0.9200"),
            mapping_type="skos:exactMatch",
            provenance="server_verified",
        )
        ont = GraphAOntology(
            ontology_version="1.0.0",
            domain_namespace="asset_management",
            concepts=[
                CanonicalBusinessConcept(
                    concept_uri="urn:asset_management:Bond",
                    concept_name="Bond",
                    description="Debt bond.",
                    key_authority_tier="TIER_1_GLOBAL_STANDARD",
                    attributes=[
                        ConceptAttribute(
                            name="bond_id",
                            logical_type="UTF8_STRING",
                            sql_type_hint="VARCHAR",
                            nullable=False,
                            is_business_key=True,
                            is_pii=False,
                        )
                    ],
                    table_bindings=[
                        ConceptTableBinding(
                            source_id=src.source_id, table_id=table_id, col_name="bond_id"
                        )
                    ],
                    external_mappings=[
                        ExternalMapping(
                            standard_uri=old_uri,
                            reference_pack_id=loader.pack_id,
                            reference_pack_sha256=loader.pack_sha256,
                            mapping_type="skos:exactMatch",
                            confidence=Decimal("0.9200"),
                            grounding_receipt_id=rcpt.receipt_id,
                        )
                    ],
                )
            ],
        )
        view = svc.project_service.get_project_view("p-repin")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-repin",
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=rcpt.receipt_id,
                        kind=ArtifactKind.GROUNDING_RECEIPT,
                        key=rcpt.receipt_id,
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(rcpt.model_dump(mode="json")),
                        payload=rcpt.model_dump(mode="json"),
                        metadata=RevisionMetadata(actor="system", reason="seed receipt"),
                        deactivate_prior_active=False,
                    ),
                    ArtifactWriteOp(
                        revision_id="ont-1.0.0-seed",
                        kind=ArtifactKind.ONTOLOGY,
                        key="default",
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(ont.model_dump(mode="json")),
                        payload=ont.model_dump(mode="json"),
                        metadata=RevisionMetadata(actor="human", reason="seed ont"),
                    ),
                ],
            )
        )
        _certify_wave(svc, "p-repin", "wave-1")
        svc.seal_wave("p-repin", wave_id="wave-1")

        items = [
            FiboDriftItem(
                tier="deprecated_with_replacement",
                target_kind="concept",
                target_id="urn:asset_management:Bond",
                old_standard_uri=old_uri,
                replacement_uri=new_uri,
                detail="Replaced",
            )
        ]
        # Explicit sealed wave fails 409 WAVE_SEALED
        with pytest.raises(OpenDVError) as sealed_exc:
            apply_fibo_repin(
                svc.project_service,
                "p-repin",
                "ont-1.0.0-seed",
                ont,
                loader,
                items,
                plan_fn=plan_repin_with_receipt_verification,
                wave_id="wave-1",
            )
        assert sealed_exc.value.error_code == ErrorCode.WAVE_SEALED

        # Untargeted repin auto-opens wave-2 and commits fresh receipt + canonical default ontology
        applied = apply_fibo_repin(
            svc.project_service,
            "p-repin",
            "ont-1.0.0-seed",
            ont,
            loader,
            items,
            plan_fn=plan_repin_with_receipt_verification,
        )
        assert applied == 1
        st = svc.get_project("p-repin")
        assert st.open_wave_id == "wave-2"
        assert st.active_ontology_rev_id is not None
        assert st.active_ontology_rev_id != "ont-1.0.0-seed"
        new_ont_env = svc.project_service.get_artifact(
            "p-repin", kind=ArtifactKind.ONTOLOGY, key="default", include_payload=True
        )
        assert new_ont_env.revision_id == st.active_ontology_rev_id
        new_ont = GraphAOntology.model_validate(new_ont_env.payload)
        assert new_ont.concepts[0].external_mappings[0].standard_uri == new_uri
        assert new_ont.concepts[0].external_mappings[0].grounding_receipt_id is not None
    finally:
        svc.close()


@pytest.mark.asyncio
async def test_async_discovery_methods_use_to_thread_and_step4_hold_resume(
    tmp_path: Path,
) -> None:
    harness = DeterministicMockHarness(
        scripts_by_agent={
            "ontology-first-mate": [
                MockTurnScript(
                    structured_output={
                        "proposed_ops": [],
                        "clarification_questions": [
                            {
                                "question_id": "q1",
                                "concept_name": "Party",
                                "title": "Party entity scope",
                                "prompt": "Confirm Party entity scope?",
                                "sample_rows": ["party_id=P1"],
                                "impact_if_locked": "Locks hub_party grain.",
                            }
                        ],
                        "staged_candidate_ids": [],
                        "summary": "Need clarification.",
                    }
                ),
                MockTurnScript(
                    structured_output={
                        "proposed_ops": [
                            {
                                "op_type": "AddConcept",
                                "concept_uri": "urn:finance:Party",
                                "concept_name": "Party",
                                "description": "Counterparty.",
                                "key_authority_tier": "TIER_1_GLOBAL_STANDARD",
                            }
                        ],
                        "clarification_questions": [],
                        "staged_candidate_ids": [],
                        "summary": "Staged Party.",
                    }
                ),
            ]
        }
    )
    svc = _make_service(tmp_path, harness=harness)
    try:
        svc.init_project(ProjectInitReq(project_id="p-async", domain_namespace="finance"))
        csv_file = svc.workspace_root / "parties.csv"
        csv_file.write_text("party_id,legal_name\nP1,Acme Corp\n", encoding="utf-8")
        svc.attach_source("p-async", SourceAttachReq(kind="csv", uri_or_filename="parties.csv"))

        orig_to_thread = asyncio.to_thread
        thread_calls: list[str] = []

        async def _spy_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
            thread_calls.append(getattr(func, "__name__", str(func)))
            return await orig_to_thread(func, *args, **kwargs)

        with patch("opendv.service.workflows.discovery_svc.asyncio.to_thread", side_effect=_spy_to_thread):
            ground_resp = await svc.ground_ontology(
                OntologyGroundReq(
                    project_id="p-async",
                    policy=GroundingPolicy(
                        mode="deterministic_only",
                        skip_reason="Unit test offline grounding.",
                    ),
                )
            )
        assert ground_resp is not None
        assert "_prepare_project_grounding" in thread_calls

        thread_calls.clear()
        with patch("opendv.service.workflows._discovery_run.asyncio.to_thread", side_effect=_spy_to_thread):
            hold_state = await svc.start_ontology_construction(
                "p-async", OntologyConstructReq(discovery_mode="incremental_new")
            )
            assert hold_state.status == "HOLD_CHECKPOINTED"
            assert "_prepare_turn_and_claim_lease" in thread_calls

            thread_calls.clear()
            done_state = await svc.answer_ontology_hold(
                "p-async", hold_state.run_id, HoldAnswersReq(answers={"q1": "Yes"})
            )
            assert done_state.status == "COMPLETED"
            assert "load_latest_run_state" in thread_calls
            assert "stage_coordinator_proposed_ops" in thread_calls
    finally:
        svc.close()


def test_mcp_ports_resolve_doc_source_sha256_and_uploaded_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-ports", domain_namespace="finance"))
        note = svc.workspace_root / "doc.md"
        note.write_text("# Doc v1\nOriginal content.\n", encoding="utf-8")
        attached = svc.attach_source(
            "p-ports", SourceAttachReq(kind="markdown", uri_or_filename="doc.md")
        )

        # Tampering workspace file triggers 409 REVISION_CONFLICT via _mcp_ports
        note.write_text("# Doc TAMPERED\nCorrupted bytes.\n", encoding="utf-8")
        with pytest.raises(OpenDVError) as exc_tamper:
            resolve_doc_source_path_or_bytes(svc.project_service, "p-ports", attached)
        assert exc_tamper.value.error_code == ErrorCode.REVISION_CONFLICT

        # Uploaded source prioritizes SOURCE_ATTACHMENT over a same-named file in CWD
        cwd_dir = tmp_path / "cwd_trap"
        cwd_dir.mkdir(parents=True, exist_ok=True)
        (cwd_dir / "shadowed.md").write_text("# Trap CWD file\nDo not read me.\n", encoding="utf-8")
        monkeypatch.chdir(cwd_dir)

        uploaded_bytes = b"# Uploaded Truth\nCanonical uploaded content.\n"
        uploaded = svc.upload_source(
            "p-ports",
            filename="shadowed.md",
            content=uploaded_bytes,
            kind="markdown",
        )
        disk_path, raw_bytes = resolve_doc_source_path_or_bytes(
            svc.project_service, "p-ports", uploaded
        )
        assert disk_path is None
        assert raw_bytes == uploaded_bytes

        # Tampering attachment on disk in SEALED wave also triggers 409 REVISION_CONFLICT
        note.write_text("# Doc v1\nOriginal content.\n", encoding="utf-8")
        _certify_wave(svc, "p-ports", "wave-1")
        svc.seal_wave("p-ports", wave_id="wave-1")
        att_env = svc.project_service.get_artifact(
            "p-ports", kind=ArtifactKind.SOURCE_ATTACHMENT, key=uploaded.source_id
        )
        assert att_env.attachment_ref is not None
        att_disk = svc.project_service._projects_root / "p-ports" / att_env.attachment_ref
        att_disk.write_bytes(b"# Tampered sealed attachment\n")
        with pytest.raises(OpenDVError) as exc_sealed_tamper:
            resolve_doc_source_path_or_bytes(
                svc.project_service, "p-ports", uploaded, wave_id="wave-1"
            )
        assert exc_sealed_tamper.value.error_code == ErrorCode.REVISION_CONFLICT
    finally:
        svc.close()


def test_multi_wave_reattach_commit_ontology_seal_wave2_no_stale_pins(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-multi", domain_namespace="finance"))
        doc_path = svc.workspace_root / "policy.md"
        v1_text = "# Policy v1\nWave 1 canonical content.\n"
        doc_path.write_text(v1_text, encoding="utf-8")
        src = svc.attach_source(
            "p-multi", SourceAttachReq(kind="markdown", uri_or_filename="policy.md")
        )
        sha_v1 = hashlib.sha256(doc_path.read_bytes()).hexdigest()
        dmap_v1_rev = svc.project_service.get_artifact(
            "p-multi", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id, include_payload=False
        ).revision_id

        init_ont_rev = svc.get_project("p-multi").active_ontology_rev_id
        assert init_ont_rev is not None
        ont_v1 = svc.commit_ontology(
            "p-multi",
            OntologyCommitReq(
                base_revision_id=init_ont_rev,
                operations=[
                    AddConcept(
                        concept_uri="urn:finance:Account",
                        concept_name="Account",
                        description="Wave 1 account",
                    )
                ],
                waive_quarantine=True,
                rationale="Wave 1 ontology commit for multi-wave pin test.",
            ),
        )
        _certify_wave(svc, "p-multi", "wave-1")
        svc.seal_wave("p-multi", wave_id="wave-1")

        # Wave 2: reattach (auto-opens wave-2) + commit_ontology -> certify & seal wave-2
        v2_text = "# Policy v2\nWave 2 updated content.\n"
        doc_path.write_text(v2_text, encoding="utf-8")
        sha_v2 = hashlib.sha256(doc_path.read_bytes()).hexdigest()
        svc.reattach_source("p-multi", src.source_id, SourceReattachReq(uri_or_filename="policy.md"))

        prof_v2_rev = svc.project_service.get_artifact(
            "p-multi", kind=ArtifactKind.SOURCE_PROFILE, key=src.source_id, include_payload=False
        ).revision_id
        dmap_v2_rev = svc.project_service.get_artifact(
            "p-multi", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id, include_payload=False
        ).revision_id
        att_v2_rev = svc.project_service.get_artifact(
            "p-multi", kind=ArtifactKind.SOURCE_ATTACHMENT, key=src.source_id, include_payload=False
        ).revision_id

        ont_v2 = svc.commit_ontology(
            "p-multi",
            OntologyCommitReq(
                base_revision_id=ont_v1.revision_id,
                operations=[
                    AddConcept(
                        concept_uri="urn:finance:Ledger",
                        concept_name="Ledger",
                        description="Wave 2 ledger",
                    )
                ],
                waive_quarantine=True,
                rationale="Wave 2 ontology commit for multi-wave pin test.",
            ),
        )
        _certify_wave(svc, "p-multi", "wave-2")
        svc.seal_wave("p-multi", wave_id="wave-2")

        # Wave 3: overwrite file on disk and reattach in wave-3
        v3_text = "# Policy v3\nWave 3 newer content.\n"
        doc_path.write_text(v3_text, encoding="utf-8")
        svc.reattach_source("p-multi", src.source_id, SourceReattachReq(uri_or_filename="policy.md"))
        assert svc.get_project("p-multi").open_wave_id == "wave-3"

        w2_pins = svc.project_service.list_wave_pins("p-multi", "wave-2")
        assert [p.revision_id for p in w2_pins if p.role == "source_profile"] == [prof_v2_rev]
        assert [p.revision_id for p in w2_pins if p.role == "document_map"] == [dmap_v2_rev]
        assert [p.revision_id for p in w2_pins if p.role == "source_attachment"] == [att_v2_rev]
        assert [p.revision_id for p in w2_pins if p.role == "ontology"] == [ont_v2.revision_id]

        _, w2_profiles = load_source_profiles_for_wave(
            svc.project_service, "p-multi", wave_id="wave-2"
        )
        assert len(w2_profiles) == 1
        assert w2_profiles[0].source_id == src.source_id

        _, w2_bytes = resolve_doc_source_path_or_bytes(
            svc.project_service, "p-multi", src, wave_id="wave-2"
        )
        assert w2_bytes is not None
        assert hashlib.sha256(w2_bytes).hexdigest() == sha_v2

        w2_view = svc.project_service.get_project_view("p-multi")
        w2_dmap, w2_dmap_rev = load_doc_map_for_source(
            svc.project_service, w2_view, src, wave_id="wave-2"
        )
        assert w2_dmap_rev == dmap_v2_rev
        _, _, w2_hyd_dmap, w2_hyd_rev = load_hydrated_document_map(
            svc.project_service, "p-multi", src.source_id, wave_id="wave-2"
        )
        assert w2_hyd_rev == dmap_v2_rev
        pages_w2 = load_doc_pages_for_record(
            svc.project_service,
            svc.workspace_root,
            "p-multi",
            src.source_id,
            src,
            w2_dmap,
            parsing_service=svc.parsing,
            wave_id="wave-2",
        )
        assert pages_w2 is not None and "Wave 2 updated content" in pages_w2[1]

        # Wave 1 remains strictly v1
        _, w1_bytes = resolve_doc_source_path_or_bytes(
            svc.project_service, "p-multi", src, wave_id="wave-1"
        )
        assert w1_bytes is not None
        assert hashlib.sha256(w1_bytes).hexdigest() == sha_v1
        _, w1_dmap_rev = load_doc_map_for_source(
            svc.project_service, w2_view, src, wave_id="wave-1"
        )
        assert w1_dmap_rev == dmap_v1_rev
        assert w2_hyd_dmap.doc_id == src.source_id
    finally:
        svc.close()


def test_two_step_auto_open_then_reattach_seal_wave2_no_duplicate_pins(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-twostep", domain_namespace="finance"))
        doc_path = svc.workspace_root / "guide.md"
        doc_path.write_text("# Guide v1\nInitial wave 1 guide.\n", encoding="utf-8")
        src = svc.attach_source(
            "p-twostep", SourceAttachReq(kind="markdown", uri_or_filename="guide.md")
        )
        _certify_wave(svc, "p-twostep", "wave-1")
        svc.seal_wave("p-twostep", wave_id="wave-1")

        # Step 1: approve_scan_pages auto-opens wave-2 with inherited v1 pins
        svc.approve_scan_pages(
            "p-twostep",
            src.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="Auto-open wave-2 via scan approval."),
        )
        assert svc.get_project("p-twostep").open_wave_id == "wave-2"

        # Step 2: reattach_source writes v2 into already-open wave-2
        v2_text = "# Guide v2\nUpdated wave 2 guide.\n"
        doc_path.write_text(v2_text, encoding="utf-8")
        sha_v2 = hashlib.sha256(doc_path.read_bytes()).hexdigest()
        svc.reattach_source(
            "p-twostep", src.source_id, SourceReattachReq(uri_or_filename="guide.md")
        )

        # Prior stale v1 source pins were pruned from OPEN wave-2 (ontology pin remains)
        open_w2_pins = svc.project_service.list_wave_pins("p-twostep", "wave-2")
        assert [p for p in open_w2_pins if p.source_id == src.source_id] == []
        assert [p.role for p in open_w2_pins] == ["ontology"]

        prof_v2_rev = svc.project_service.get_artifact(
            "p-twostep", kind=ArtifactKind.SOURCE_PROFILE, key=src.source_id, include_payload=False
        ).revision_id
        dmap_v2_rev = svc.project_service.get_artifact(
            "p-twostep", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id, include_payload=False
        ).revision_id
        att_v2_rev = svc.project_service.get_artifact(
            "p-twostep",
            kind=ArtifactKind.SOURCE_ATTACHMENT,
            key=src.source_id,
            include_payload=False,
        ).revision_id

        _certify_wave(svc, "p-twostep", "wave-2")
        svc.seal_wave("p-twostep", wave_id="wave-2")

        # Overwrite on disk for wave-3
        doc_path.write_text("# Guide v3\nWave 3 guide.\n", encoding="utf-8")
        svc.reattach_source(
            "p-twostep", src.source_id, SourceReattachReq(uri_or_filename="guide.md")
        )

        w2_pins = svc.project_service.list_wave_pins("p-twostep", "wave-2")
        assert [p.revision_id for p in w2_pins if p.role == "source_profile"] == [prof_v2_rev]
        assert [p.revision_id for p in w2_pins if p.role == "document_map"] == [dmap_v2_rev]
        assert [p.revision_id for p in w2_pins if p.role == "source_attachment"] == [att_v2_rev]

        _, w2_profiles = load_source_profiles_for_wave(
            svc.project_service, "p-twostep", wave_id="wave-2"
        )
        assert len(w2_profiles) == 1

        _, w2_bytes = resolve_doc_source_path_or_bytes(
            svc.project_service, "p-twostep", src, wave_id="wave-2"
        )
        assert w2_bytes is not None
        assert hashlib.sha256(w2_bytes).hexdigest() == sha_v2
    finally:
        svc.close()


def test_load_doc_pages_and_ocr_receipts_local_sha_fallback_without_attachment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-ocr-fb", domain_namespace="finance"))
        pdf_path = _make_pdf_with_text(
            svc.workspace_root / "oversize.pdf",
            "OVERSIZE LOCAL PDF TEXT exceeding fifty characters for canonical page parse.",
        )
        actual_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

        # Simulate >250 MB local file where SOURCE_ATTACHMENT is omitted
        monkeypatch.setattr(
            "opendv.service.workflows._discovery_source_ops.MAX_UPLOAD_BYTES", 10
        )
        src = svc.attach_source(
            "p-ocr-fb", SourceAttachReq(kind="pdf", uri_or_filename="oversize.pdf")
        )
        with pytest.raises(OpenDVError) as no_att:
            svc.project_service.get_artifact(
                "p-ocr-fb", kind=ArtifactKind.SOURCE_ATTACHMENT, key=src.source_id
            )
        assert no_att.value.error_code == ErrorCode.RESOURCE_NOT_FOUND

        dmap_env = svc.project_service.get_artifact(
            "p-ocr-fb", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id, include_payload=True
        )
        dmap = DocumentMap.model_validate(dmap_env.payload)
        rcpt_bad = OcrPageReceipt(
            receipt_id="ocrr-bad",
            doc_id=src.source_id,
            page_number=1,
            ocr_text_masked="STALE OCR",
            content_sha256=hashlib.sha256(b"STALE OCR").hexdigest(),
            ocr_box_count=1,
            source_binary_sha256="f" * 64,
            document_map_rev_id=dmap_env.revision_id,
        )
        rcpt_good = OcrPageReceipt(
            receipt_id="ocrr-good",
            doc_id=src.source_id,
            page_number=1,
            ocr_text_masked="FRESH OCR",
            content_sha256=hashlib.sha256(b"FRESH OCR").hexdigest(),
            ocr_box_count=1,
            source_binary_sha256=actual_sha,
            document_map_rev_id=dmap_env.revision_id,
        )
        view = svc.project_service.get_project_view("p-ocr-fb")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-ocr-fb",
                required_lease_epoch=view.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=r.receipt_id,
                        kind=ArtifactKind.OCR_RECEIPT,
                        key=src.source_id,
                        wave_id="wave-1",
                        content_sha256=sha256_jcs(r.model_dump(mode="json")),
                        payload=r.model_dump(mode="json"),
                        metadata=RevisionMetadata(actor="system", reason="test ocr"),
                        deactivate_prior_active=False,
                    )
                    for r in (rcpt_bad, rcpt_good)
                ],
            )
        )

        pages, matched_ocr, meta_only = load_doc_pages_and_ocr_receipts(
            svc.project_service,
            svc.workspace_root,
            view,
            src,
            dmap,
            dmap_env.revision_id,
            parsing_service=svc.parsing,
        )
        assert meta_only is False
        assert pages is not None and "OVERSIZE LOCAL PDF TEXT" in pages[1]
        assert [r.receipt_id for r in matched_ocr] == ["ocrr-good"]
    finally:
        svc.close()


def test_approve_scan_pages_cross_wave_pin_and_same_wave_idempotency(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-scan-idem", domain_namespace="finance"))
        pdf_path = _make_pdf_with_text(
            svc.workspace_root / "doc.pdf",
            "Wave 1 text exceeding fifty characters for digital classification.",
        )
        src = svc.attach_source(
            "p-scan-idem", SourceAttachReq(kind="pdf", uri_or_filename=str(pdf_path))
        )

        w1_dm_initial = svc.project_service.get_artifact(
            "p-scan-idem", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id
        )

        # Same-wave approval preserves DOCUMENT_MAP revision_id (so OCR receipts stay matched)
        svc.approve_scan_pages(
            "p-scan-idem",
            src.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="First approval in wave-1"),
        )
        w1_dm_after_first = svc.project_service.get_artifact(
            "p-scan-idem", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id
        )
        assert w1_dm_after_first.wave_id == "wave-1"
        assert w1_dm_after_first.revision_id == w1_dm_initial.revision_id
        assert svc.get_document_map("p-scan-idem", src.source_id).approved_scan_pages == [1]

        # Same-wave idempotent repeat does not churn DOCUMENT_MAP revision_id
        svc.approve_scan_pages(
            "p-scan-idem",
            src.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="Idempotent repeat in wave-1"),
        )
        w1_dm_after_repeat = svc.project_service.get_artifact(
            "p-scan-idem", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id
        )
        assert w1_dm_after_repeat.revision_id == w1_dm_after_first.revision_id

        _certify_wave(svc, "p-scan-idem", "wave-1")
        svc.seal_wave("p-scan-idem", wave_id="wave-1")

        # Cross-wave approval with identical page_numbers=[1] still commits wave-2 DOCUMENT_MAP
        svc.approve_scan_pages(
            "p-scan-idem",
            src.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="Cross-wave approval opens wave-2"),
        )
        w2_dm = svc.project_service.get_artifact(
            "p-scan-idem", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id
        )
        assert w2_dm.wave_id == "wave-2"
        assert w2_dm.revision_id != w1_dm_after_first.revision_id
        assert w2_dm.parent_rev_id == w1_dm_after_first.revision_id
        assert DocumentMap.model_validate(w2_dm.payload).approved_scan_pages == [1]

        # Wave-1 historical revision remains inactive in wave-1 and pinned in wave-1
        w1_hist = svc.project_service.get_artifact(
            "p-scan-idem", revision_id=w1_dm_after_first.revision_id
        )
        assert w1_hist.wave_id == "wave-1"
        assert w1_hist.is_active is False
        w1_dm_pins = [
            p
            for p in svc.project_service.list_wave_pins("p-scan-idem", "wave-1")
            if p.role == "document_map" and p.source_id == src.source_id
        ]
        assert [p.revision_id for p in w1_dm_pins] == [w1_dm_after_first.revision_id]

        # Wave-2 pin points exclusively to new wave-2 DOCUMENT_MAP revision
        w2_dm_pins = [
            p
            for p in svc.project_service.list_wave_pins("p-scan-idem", "wave-2")
            if p.role == "document_map" and p.source_id == src.source_id
        ]
        assert [p.revision_id for p in w2_dm_pins] == [w2_dm.revision_id]
    finally:
        svc.close()


def test_approve_scan_pages_rejects_empty_page_numbers_without_opening_wave(
    tmp_path: Path,
) -> None:
    """GAP-R5-2: Empty page_numbers=[] must fail validation and never auto-open wave-2."""
    from fastapi.testclient import TestClient
    from pydantic import ValidationError

    from opendv.api.server import create_app

    with pytest.raises(ValidationError):
        ScanApprovalReq(page_numbers=[], rationale="Empty scan approval should fail.")

    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-scan-empty", domain_namespace="finance"))
        pdf_path = _make_pdf_with_text(
            svc.workspace_root / "doc.pdf",
            "Wave 1 text exceeding fifty characters for digital classification.",
        )
        src = svc.attach_source(
            "p-scan-empty", SourceAttachReq(kind="pdf", uri_or_filename=str(pdf_path))
        )
        svc.approve_scan_pages(
            "p-scan-empty",
            src.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="Approve page 1 in wave-1"),
        )
        _certify_wave(svc, "p-scan-empty", "wave-1")
        svc.seal_wave("p-scan-empty", wave_id="wave-1")

        bypassed = ScanApprovalReq.model_construct(
            page_numbers=[],
            rationale="Bypassed empty page list on sealed wave.",
            allow_unredacted_external_ocr=False,
        )
        with pytest.raises(OpenDVError) as exc_info:
            svc.approve_scan_pages("p-scan-empty", src.source_id, bypassed)
        assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

        app = create_app(svc, static_dir=tmp_path / "empty_static")
        with TestClient(app) as client:
            resp = client.post(
                f"/api/v1/projects/p-scan-empty/evidence/documents/{src.source_id}/approve-scan",
                json={"page_numbers": [], "rationale": "Empty HTTP payload on sealed wave"},
            )
            assert resp.status_code == 400
            assert resp.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT

        assert [w.wave_id for w in svc.list_waves("p-scan-empty")] == ["wave-1"]
        assert svc.get_project("p-scan-empty").open_wave_id is None
        assert svc.get_document_map("p-scan-empty", src.source_id).approved_scan_pages == [1]
    finally:
        svc.close()
