"""Regression tests for M3-2 batch candidate staging and corrupt project lease recovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology_deltas import AddConcept
from opendv.models.project import RevisionMetadata, StagedCandidateSpec
from opendv.models.project_spi import ArtifactKind
from opendv.models.wire_dtos_discovery import ClientAdditiveOp, ProjectInitReq
from opendv.service._mcp_ports import list_all_project_artifacts, stage_candidate_writes
from opendv.service._mcp_tools import coord_propose_ontology_delta
from opendv.service.app_service import OpenDVService
from opendv.service.mcp_broker import JobMcpBroker
from opendv.service.workflows._harness_factory import acquire_project_job_lease


def _make_service(tmp_path: Path) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(workspace_root=ws, state_dir=tmp_path / "state")


def test_coord_propose_ontology_delta_same_batch_duplicate_ops(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-dup", domain_namespace="finance"))
        broker = JobMcpBroker(
            project_id="proj-dup",
            run_id="run-dup-1",
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
        )
        op_fresh = ClientAdditiveOp(
            op=AddConcept(
                concept_uri="urn:opendv:test:invoice",
                concept_name="Invoice",
                description="Commercial invoice.",
            )
        )

        resp = coord_propose_ontology_delta(broker.context, [op_fresh, op_fresh, op_fresh])
        assert resp.staged_count == 3
        assert len(resp.candidate_ids) == 3
        assert len(set(resp.candidate_ids)) == 1

        all_revs = list_all_project_artifacts(
            svc.project_service,
            "proj-dup",
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=False,
        )
        assert len(all_revs) == 3
        assert [r.is_active for r in all_revs] == [False, False, True]
        assert all_revs[0].parent_rev_id is None
        assert all_revs[1].parent_rev_id == all_revs[0].revision_id
        assert all_revs[2].parent_rev_id == all_revs[1].revision_id

        # Subsequent call re-stages cleanly against the active revision
        resp2 = coord_propose_ontology_delta(broker.context, [op_fresh])
        assert resp2.staged_count == 1
        all_revs_after = list_all_project_artifacts(
            svc.project_service,
            "proj-dup",
            kind=ArtifactKind.STAGED_CANDIDATE,
            is_active_only=False,
        )
        assert len(all_revs_after) == 4
        assert all_revs_after[-1].is_active is True
        assert all_revs_after[-1].parent_rev_id == all_revs[2].revision_id
    finally:
        svc.close()


def test_stage_candidate_writes_rejects_same_batch_cross_key_conflict(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-conflict", domain_namespace="finance"))
        spec1 = StagedCandidateSpec(
            candidate_id="CAND-a",
            concept_name="Alpha",
            concept_uri="urn:opendv:test:alpha",
            grounding_path="PATH_B2",
            status="QUARANTINED",
        )
        spec2 = StagedCandidateSpec(
            candidate_id="CAND-b",
            concept_name="Beta",
            concept_uri="urn:opendv:test:beta",
            grounding_path="PATH_B2",
            status="QUARANTINED",
        )
        meta = RevisionMetadata(actor="agent", reason="AddConcept")
        with pytest.raises(OpenDVError) as exc_info:
            stage_candidate_writes(
                svc.project_service,
                "proj-conflict",
                run_id="run-1",
                wave_id="wave-1",
                staged_records=[
                    ("rev-shared", "CAND-a", spec1, meta),
                    ("rev-shared", "CAND-b", spec2, meta),
                ],
            )
        assert exc_info.value.error_code == ErrorCode.REVISION_CONFLICT
    finally:
        svc.close()


def test_service_facade_force_release_and_delete_corrupt_project(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-corrupt", domain_namespace="finance"))
        lease = acquire_project_job_lease(
            svc.project_service,
            "proj-corrupt",
            "run-corrupt",
            harness_provider="gemini",
            step="step6",
        )
        db_path = svc.project_service._projects_root / "proj-corrupt" / "project.sqlite"
        for ext in ("-wal", "-shm"):
            Path(f"{db_path}{ext}").unlink(missing_ok=True)
        db_path.write_bytes(b"NOT_A_VALID_SQLITE_DATABASE")

        assert len(svc.list_leases("proj-corrupt")) == 1
        rel = svc.force_release_lease(
            "proj-corrupt", lease_key=lease.lease_key, reason="recover"
        )
        assert rel.released is True
        assert rel.audit_revision_id is None
        assert rel.lease_fence_epoch == 0
        assert svc.list_leases("proj-corrupt") == []

        svc.delete_project("proj-corrupt", allow_corrupt=True)
        assert svc.list_projects() == []
    finally:
        svc.close()


def _make_pdf_bytes(text: str) -> bytes:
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
    return bytes(out)


def _certify_wave_for_doc_tests(svc: OpenDVService, project_id: str, wave_id: str) -> None:
    from opendv.models.json_hasher import sha256_jcs
    from opendv.models.project_spi import ArtifactWriteOp, ProjectChangeSet, WaveMutation
    from opendv.project.core.waves import build_input_provenance

    ps = svc.project_service
    view = ps.get_project_view(project_id)
    prov = build_input_provenance(
        view,
        active_artifacts=list_all_project_artifacts(ps, project_id, is_active_only=True, include_payload=True),
        wave_artifacts=list_all_project_artifacts(ps, project_id, wave_id=wave_id, include_payload=True),
        ocr_receipts=list_all_project_artifacts(ps, project_id, kind=ArtifactKind.OCR_RECEIPT, include_payload=True),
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


def test_mcp_ports_resolve_doc_source_sha256_and_uploaded_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify resolve_doc_source_path_or_bytes detects tampering and prefers uploaded bytes."""
    from opendv.models.wire_dtos_discovery import SourceAttachReq
    from opendv.service._mcp_ports import resolve_doc_source_path_or_bytes

    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-ports", domain_namespace="finance"))
        note = svc.workspace_root / "doc.md"
        note.write_text("# Doc v1\nOriginal content.\n", encoding="utf-8")
        attached = svc.attach_source(
            "p-ports", SourceAttachReq(kind="markdown", uri_or_filename="doc.md")
        )

        note.write_text("# Doc TAMPERED\nCorrupted bytes.\n", encoding="utf-8")
        with pytest.raises(OpenDVError) as exc_tamper:
            resolve_doc_source_path_or_bytes(svc.project_service, "p-ports", attached)
        assert exc_tamper.value.error_code == ErrorCode.REVISION_CONFLICT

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

        note.write_text("# Doc v1\nOriginal content.\n", encoding="utf-8")
        _certify_wave_for_doc_tests(svc, "p-ports", "wave-1")
        svc.seal_wave("p-ports", wave_id="wave-1")
        from opendv.service._mcp_ports import load_hydrated_document_map

        _, _, sealed_dm, sealed_dm_rev = load_hydrated_document_map(
            svc.project_service, "p-ports", doc_id=attached.source_id, wave_id="wave-1"
        )
        assert sealed_dm.doc_id == attached.source_id and sealed_dm_rev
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


def test_approve_scan_pages_cross_wave_idempotency_empty_rejection_and_local_sha_fallback(
    tmp_path: Path,
) -> None:
    """Scan page approvals keep wave-1 pin idempotent, open wave-2 cross-wave, reject [], and load local SHA fallback."""
    import hashlib

    from pydantic import ValidationError

    from opendv.models.document_ir import SourceBlob
    from opendv.models.events import OcrPageReceipt
    from opendv.models.json_hasher import sha256_jcs
    from opendv.models.project import ConnectorConfigPayload
    from opendv.models.project_spi import ArtifactWriteOp, ProjectChangeSet, SourceMutation
    from opendv.models.sources import DocumentMap
    from opendv.models.wire_dtos_discovery import ScanApprovalReq, SourceAttachReq
    from opendv.service.workflows._source_docs import load_doc_pages_and_ocr_receipts

    with pytest.raises(ValidationError):
        ScanApprovalReq(page_numbers=[], rationale="Empty scan approval should fail.")

    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="p-scan-idem", domain_namespace="finance"))
        pdf_path = svc.workspace_root / "doc.pdf"
        pdf_path.write_bytes(
            _make_pdf_bytes("Wave 1 text exceeding fifty characters for digital classification.")
        )
        src = svc.attach_source(
            "p-scan-idem", SourceAttachReq(kind="pdf", uri_or_filename=str(pdf_path))
        )
        w1_dm_initial = svc.project_service.get_artifact(
            "p-scan-idem", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id
        )

        svc.approve_scan_pages(
            "p-scan-idem",
            src.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="First approval in wave-1"),
        )
        w1_dm_after_first = svc.project_service.get_artifact(
            "p-scan-idem", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id
        )
        assert w1_dm_after_first.revision_id == w1_dm_initial.revision_id

        svc.approve_scan_pages(
            "p-scan-idem",
            src.source_id,
            ScanApprovalReq(page_numbers=[1], rationale="Idempotent repeat in wave-1"),
        )
        assert (
            svc.project_service.get_artifact(
                "p-scan-idem", kind=ArtifactKind.DOCUMENT_MAP, key=src.source_id
            ).revision_id
            == w1_dm_after_first.revision_id
        )

        _certify_wave_for_doc_tests(svc, "p-scan-idem", "wave-1")
        svc.seal_wave("p-scan-idem", wave_id="wave-1")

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

        # Seed a local PDF without SOURCE_ATTACHMENT to exercise local SHA fallback in load_doc_pages_and_ocr_receipts
        local_pdf = svc.workspace_root / "no_attachment.pdf"
        local_pdf.write_bytes(
            _make_pdf_bytes("OVERSIZE LOCAL PDF TEXT exceeding fifty characters for canonical parse.")
        )
        actual_sha = hashlib.sha256(local_pdf.read_bytes()).hexdigest()
        with SourceBlob.from_path(local_pdf) as blob:
            doc_map, _ = svc.parsing.build_document_map(
                blob, doc_id="src-local-only", filename="no_attachment.pdf"
            )
        dm_payload = doc_map.model_dump(mode="json")
        rcpt_bad = OcrPageReceipt(
            receipt_id="ocrr-bad",
            doc_id="src-local-only",
            page_number=1,
            ocr_text_masked="STALE OCR",
            content_sha256=hashlib.sha256(b"STALE OCR").hexdigest(),
            ocr_box_count=1,
            source_binary_sha256="f" * 64,
            document_map_rev_id="dmap-local-1",
        )
        rcpt_good = OcrPageReceipt(
            receipt_id="ocrr-good",
            doc_id="src-local-only",
            page_number=1,
            ocr_text_masked="FRESH OCR",
            content_sha256=hashlib.sha256(b"FRESH OCR").hexdigest(),
            ocr_box_count=1,
            source_binary_sha256=actual_sha,
            document_map_rev_id="dmap-local-1",
        )
        v2 = svc.project_service.get_project_view("p-scan-idem")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="p-scan-idem",
                required_lease_epoch=v2.lease_fence_epoch,
                source_mutations=[
                    SourceMutation(
                        action="upsert",
                        source_id="src-local-only",
                        kind="pdf",
                        uri_or_filename="no_attachment.pdf",
                        connector_config=ConnectorConfigPayload(
                            adapter_id="pdf", display_name="PDF"
                        ).model_dump(mode="json"),
                        status="READY_OFFLINE",
                        page_count=1,
                    )
                ],
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id="dmap-local-1",
                        kind=ArtifactKind.DOCUMENT_MAP,
                        key="src-local-only",
                        wave_id="wave-2",
                        content_sha256=sha256_jcs(dm_payload),
                        payload=dm_payload,
                        metadata=RevisionMetadata(actor="human", reason="local no attachment"),
                    ),
                    *[
                        ArtifactWriteOp(
                            revision_id=r.receipt_id,
                            kind=ArtifactKind.OCR_RECEIPT,
                            key="src-local-only",
                            wave_id="wave-2",
                            content_sha256=sha256_jcs(r.model_dump(mode="json")),
                            payload=r.model_dump(mode="json"),
                            metadata=RevisionMetadata(actor="system", reason="test ocr"),
                            deactivate_prior_active=False,
                        )
                        for r in (rcpt_bad, rcpt_good)
                    ],
                ],
            )
        )
        v2_after = svc.project_service.get_project_view("p-scan-idem")
        src_rec = next(s for s in v2_after.sources if s.source_id == "src-local-only")
        pages, matched_ocr, meta_only = load_doc_pages_and_ocr_receipts(
            svc.project_service,
            svc.workspace_root,
            v2_after,
            src_rec,
            doc_map,
            "dmap-local-1",
            parsing_service=svc.parsing,
        )
        assert meta_only is False
        assert pages is not None and "OVERSIZE LOCAL PDF TEXT" in pages[1]
        assert [r.receipt_id for r in matched_ocr] == ["ocrr-good"]
    finally:
        svc.close()
