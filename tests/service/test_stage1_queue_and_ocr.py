"""Service-layer tests for Stage 1 queue concurrency, local OCR hydration, catalog, and locks."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from opendv.grounding.providers.fibo.loader import FiboPackQueryAdapter
from opendv.models.document_ir import PageSlice, PageSpan, ParsedDocumentIR, ParseProvenance
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.events import OcrPageReceipt
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import ConceptAttribute
from opendv.models.ontology_deltas import AddConcept
from opendv.models.project import (
    ProjectSettingsPatchReq,
    ProjectSettingsSnapshot,
    RevisionMetadata,
    WorkspaceSettings,
)
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp, ProjectChangeSet, WaveMutation
from opendv.models.sources import DocumentMap, PageMapSpec
from opendv.models.wire_dtos_discovery import (
    OntologyCommitReq,
    OntologyConstructReq,
    ProjectInitReq,
    ScanApprovalReq,
    SourceAttachReq,
    SourceReattachReq,
)
from opendv.models.wire_dtos_ingestion import Stage1OcrEnqueueReq
from opendv.models.wire_dtos_vault import VaultBuildReq
from opendv.project.core.waves import compute_settings_modeling_sha256
from opendv.service import OpenDVService
from opendv.service._mcp_doc_grounding_tool import coord_ground_documents
from opendv.service._mcp_scout_tools import scout_read_document_pages, scout_view_page_image
from opendv.service._mcp_tools import BrokerToolContext
from opendv.service.mcp_broker import JobMcpBroker
from opendv.service.workflows._discovery_run_ctx import build_source_and_doc_context
from opendv.service.workflows._discovery_wave_ops import (
    expected_attachment_sha256,
    load_doc_map_for_source,
    load_matched_ocr_receipts,
    make_json_write_op,
)
from opendv.service.workflows._ocr_hydration import hydrate_parsed_ir_with_ocr
from tests.helpers import InMemoryKeyringBackend

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED_PDF = REPO_ROOT / "examples" / "sample_pdfs" / "institutional_scanned_schedule_ocr_test.pdf"


def _make_service(tmp_path: Path) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        keyring_backend=InMemoryKeyringBackend(),
    )


def _wait_terminal(svc: OpenDVService, project_id: str, job_id: str, timeout: float = 15.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rec = svc.stage1_queue.get_job(project_id, job_id)
        if rec is not None and rec.status in ("COMPLETED", "FAILED", "CANCELLED"):
            return rec
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not terminate within {timeout}s")


def _fake_pdf_bytes() -> bytes:
    """Valid minimal single-page scanned-style PDF payload."""
    stream = b"q\n100 0 0 100 50 600 cm\nQ\n"
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
        + stream
        + b"endstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for obj in objs:
        offs.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for o in offs:
        out.extend(f"{o:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def _attach_scanned_doc(svc: OpenDVService, project_id: str, filename: str = "scan.pdf") -> str:
    pdf_bytes = SCANNED_PDF.read_bytes() if SCANNED_PDF.is_file() else _fake_pdf_bytes()
    summary = svc.upload_source(project_id, filename=filename, content=pdf_bytes, kind="pdf")
    return summary.source_id


def test_1_dynamic_concurrency_and_omp_thread_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dynamic stage1_max_concurrency wakes queued jobs on update and sets OMP_THREAD_LIMIT=1."""
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-conc", domain_namespace="finance"))
        ws = svc.get_settings()
        svc.update_settings(ws.model_copy(update={"stage1_max_concurrency": 1}))

        gate = threading.Event()
        started: list[int] = []
        lock = threading.Lock()

        def _make_blocker(idx: int):
            def _work(cancel_ev: threading.Event, _prog: Any) -> None:
                with lock:
                    started.append(idx)
                gate.wait(timeout=5.0)
                assert not cancel_ev.is_set()

            return _work

        j1 = svc.stage1_queue.enqueue("proj-conc", "upload_ingest", "f1.csv", _make_blocker(1))
        j2 = svc.stage1_queue.enqueue("proj-conc", "upload_ingest", "f2.csv", _make_blocker(2))
        j3 = svc.stage1_queue.enqueue("proj-conc", "upload_ingest", "f3.csv", _make_blocker(3))

        time.sleep(0.08)
        snap = svc.get_stage1_jobs("proj-conc")
        assert snap.running_count == 1
        assert snap.queued_count == 2
        assert any(j.job_id == j2.job_id and j.waiting_for_workspace_slot for j in snap.jobs)

        svc.update_settings(ws.model_copy(update={"stage1_max_concurrency": 3}))
        time.sleep(0.08)
        snap2 = svc.get_stage1_jobs("proj-conc")
        assert snap2.running_count == 3
        assert snap2.queued_count == 0
        gate.set()
        for jid in (j1.job_id, j2.job_id, j3.job_id):
            assert _wait_terminal(svc, "proj-conc", jid).status == "COMPLETED"

        # Verify OMP_THREAD_LIMIT=1 propagation when unset
        from opendv.parsing import redaction

        orig_which = shutil.which
        orig_find_spec = importlib.util.find_spec
        orig_import_module = importlib.import_module
        monkeypatch.delenv("OMP_THREAD_LIMIT", raising=False)
        monkeypatch.setattr(
            shutil,
            "which",
            lambda name, *a, **kw: "/usr/bin/tesseract" if name == "tesseract" else orig_which(name, *a, **kw),
        )
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, *a, **kw: object() if name == "pytesseract" else orig_find_spec(name, *a, **kw),
        )

        class _FakeOutput:
            DICT = "dict"

        class _FakePyTesseract:
            Output = _FakeOutput()

            @staticmethod
            def image_to_data(_img: Any, output_type: Any = None) -> dict[str, Any]:
                assert os.environ.get("OMP_THREAD_LIMIT") == "1"
                return {
                    "text": ["Balance"],
                    "conf": ["95"],
                    "left": [10],
                    "top": [10],
                    "width": [50],
                    "height": [20],
                }

        monkeypatch.setattr(
            importlib,
            "import_module",
            lambda name, *a, **kw: _FakePyTesseract if name == "pytesseract" else orig_import_module(name, *a, **kw),
        )
        import io
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (100, 40), "white").save(buf, format="PNG")
        boxes, txt = redaction.run_pytesseract_ocr(buf.getvalue())
        assert len(boxes) == 1
        assert txt == "Balance"
    finally:
        svc.close()


def test_2_cooperative_cancel_queued_and_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling QUEUED cancels instantly; cancelling RUNNING halts cleanly at checkpoint."""
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-cancel", domain_namespace="finance"))
        ws = svc.get_settings()
        svc.update_settings(ws.model_copy(update={"stage1_max_concurrency": 1}))

        entered_running = threading.Event()
        release_running = threading.Event()

        def _work1(cancel_ev: threading.Event, _prog: Any) -> None:
            entered_running.set()
            deadline = time.monotonic() + 5.0
            while not cancel_ev.is_set() and time.monotonic() < deadline:
                time.sleep(0.01)
            release_running.set()
            if cancel_ev.is_set():
                from opendv.service.workflows._stage1_queue import Stage1JobCancelledError

                raise Stage1JobCancelledError()

        j_run = svc.stage1_queue.enqueue("proj-cancel", "ocr_local", "run.pdf", _work1)
        assert entered_running.wait(timeout=3.0)
        j_queue = svc.stage1_queue.enqueue("proj-cancel", "ocr_local", "q.pdf", lambda _e, _p: None)

        svc.delete_stage1_job("proj-cancel", j_queue.job_id)
        q_rec = svc.stage1_queue.get_job("proj-cancel", j_queue.job_id)
        assert q_rec is not None and q_rec.status == "CANCELLED"

        svc.delete_stage1_job("proj-cancel", j_run.job_id)
        assert release_running.wait(timeout=3.0)
        assert _wait_terminal(svc, "proj-cancel", j_run.job_id).status == "CANCELLED"

        # Dismiss terminal job removes it
        svc.delete_stage1_job("proj-cancel", j_run.job_id)
        assert svc.stage1_queue.get_job("proj-cancel", j_run.job_id) is None
    finally:
        svc.close()


def test_3_and_4_ocr_dedup_zero_box_and_retry_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OCR deduplicates active jobs, commits 0-box blank pages, and retries skip completed pages."""
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-ocr", domain_namespace="finance"))
        sid = _attach_scanned_doc(svc, "proj-ocr", "scanned_sched.pdf")
        dmap = svc.get_document_map("proj-ocr", sid)
        scanned_pages = [p.page_number for p in dmap.pages if p.is_scanned_or_low_density]
        assert len(scanned_pages) >= 1
        target_pages = scanned_pages[:2] if len(scanned_pages) >= 2 else scanned_pages

        orig_which = shutil.which
        orig_find_spec = importlib.util.find_spec
        orig_import_module = importlib.import_module
        monkeypatch.setattr(
            shutil,
            "which",
            lambda name, *a, **kw: "/usr/bin/tesseract" if name == "tesseract" else orig_which(name, *a, **kw),
        )
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, *a, **kw: object() if name == "pytesseract" else orig_find_spec(name, *a, **kw),
        )

        gate = threading.Event()
        calls: list[int] = []
        fail_on_second = {"enabled": True}

        class _FakeOutput:
            DICT = "dict"

        class _FakePyTesseract:
            Output = _FakeOutput()

            @staticmethod
            def image_to_data(_img: Any, output_type: Any = None) -> dict[str, Any]:
                if fail_on_second["enabled"]:
                    pnum = target_pages[len(calls)] if len(calls) < len(target_pages) else target_pages[-1]
                else:
                    pnum = target_pages[1] if len(target_pages) >= 2 else target_pages[0]
                calls.append(pnum)
                gate.wait(timeout=5.0)
                if fail_on_second["enabled"] and len(target_pages) >= 2 and pnum == target_pages[1]:
                    raise RuntimeError("transient tesseract crash")
                if pnum == target_pages[0]:
                    return {"text": [], "conf": [], "left": [], "top": [], "width": [], "height": []}
                return {
                    "text": ["Loan", "Principal"],
                    "conf": ["95", "95"],
                    "left": [1, 10],
                    "top": [1, 1],
                    "width": [8, 10],
                    "height": [9, 9],
                }

        monkeypatch.setattr(
            importlib,
            "import_module",
            lambda name, *a, **kw: _FakePyTesseract if name == "pytesseract" else orig_import_module(name, *a, **kw),
        )

        job1 = svc.enqueue_stage1_ocr(
            "proj-ocr",
            Stage1OcrEnqueueReq(
                source_id=sid,
                page_numbers=target_pages,
                rationale="Manual OCR approval for scanned schedule",
            ),
        )
        # Dedup while active
        job_dup = svc.enqueue_stage1_ocr(
            "proj-ocr",
            Stage1OcrEnqueueReq(
                source_id=sid,
                page_numbers=target_pages,
                rationale="Duplicate click",
            ),
        )
        assert job_dup.job_id == job1.job_id

        gate.set()
        term1 = _wait_terminal(svc, "proj-ocr", job1.job_id)

        if len(target_pages) >= 2:
            assert term1.status == "FAILED"
            assert term1.retryable is True
            # Retry skips page 1 (which already committed a 0-box receipt)
            calls.clear()
            fail_on_second["enabled"] = False
            retried = svc.retry_stage1_job("proj-ocr", job1.job_id)
            assert retried.attempt == 2
            term2 = _wait_terminal(svc, "proj-ocr", retried.job_id)
            assert term2.status == "COMPLETED"
            assert calls == [target_pages[1]]
        else:
            assert term1.status == "COMPLETED"

        # Matched receipts include 0-box receipt for page 0
        rcpts = load_matched_ocr_receipts(svc.project_service, "proj-ocr", source_id=sid)
        by_pg = {r.page_number: r for r in rcpts}
        assert by_pg[target_pages[0]].ocr_box_count == 0
        assert by_pg[target_pages[0]].ocr_text_masked == ""
    finally:
        svc.close()


def test_5_receipt_survival_and_all_readers_hydration(tmp_path: Path) -> None:
    """Receipts survive DocumentMap rev advance and hydrate Stage 1, Stage 2, ctx, and scouts."""
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-hyd", domain_namespace="finance"))
        sid = _attach_scanned_doc(svc, "proj-hyd", "sched.pdf")
        view = svc.project_service.get_project_view("proj-hyd")
        src = next(s for s in view.sources if s.source_id == sid)
        dmap, dmap_rev_id = load_doc_map_for_source(svc.project_service, view, src)
        att_sha = expected_attachment_sha256(svc.project_service, view, sid)
        scanned = [p.page_number for p in dmap.pages if p.is_scanned_or_low_density]
        p1 = scanned[0] if scanned else 1

        svc.approve_scan_pages(
            "proj-hyd", sid, ScanApprovalReq(page_numbers=[p1], rationale="Approve scanned page")
        )
        # Commit an OCR_RECEIPT tied to an older document_map_rev_id + matching source_binary_sha256
        rcpt = OcrPageReceipt(
            receipt_id="ocrr-revsurvive1",
            doc_id=dmap.doc_id,
            page_number=p1,
            ocr_text_masked="Account Holder <MASKED_PII> holds Commercial Loan Facility.",
            content_sha256="abc123",
            ocr_box_count=5,
            source_binary_sha256=att_sha,
            document_map_rev_id="stale-old-dmap-rev-id",
        )
        payload = rcpt.model_dump(mode="json")
        view2 = svc.project_service.get_project_view("proj-hyd")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-hyd",
                required_lease_epoch=view2.lease_fence_epoch,
                artifact_writes=[
                    ArtifactWriteOp(
                        revision_id=rcpt.receipt_id,
                        kind=ArtifactKind.OCR_RECEIPT,
                        key=sid,
                        wave_id=view2.open_wave_id,
                        content_sha256=sha256_jcs(payload),
                        payload=payload,
                        metadata=RevisionMetadata(actor="human", reason="test"),
                        deactivate_prior_active=False,
                    )
                ],
            )
        )
        matched = load_matched_ocr_receipts(
            svc.project_service,
            "proj-hyd",
            source_id=sid,
            dmap=dmap,
            dmap_rev_id=dmap_rev_id,
            expected_binary_sha256=att_sha,
        )
        assert any(r.receipt_id == rcpt.receipt_id for r in matched)

        # Stage 1 preview + skip_unapproved
        pages = svc.get_document_pages("proj-hyd", sid, page_start=1, page_end=2, skip_unapproved=True)
        assert any(
            v.page_number == p1 and "Commercial Loan Facility" in v.masked_text for v in pages
        )

        # Coordinator context readiness counts OCR-hydrated page
        _profs, _pp, summaries = build_source_and_doc_context(
            svc.project_service, "proj-hyd", svc.workspace_root, parsing_service=svc.parsing
        )
        assert any("READY" in s for s in summaries)

        # Synthetic IR hydration with <MASKED_PII> leaves unrelated quote intact
        syn_ir = ParsedDocumentIR(
            provenance=ParseProvenance(
                parser_id="test",
                parser_version="1.0",
                source_uri_sanitized="bytes://sched.pdf",
                binary_sha256=att_sha or "0" * 64,
                format_id="pdf",
                page_count=1,
                ocr_pages_detected=1,
            ),
            pages=[
                PageSlice(
                    page_number=p1,
                    slice_kind="physical_page",
                    renderable=True,
                    canonical_text="",
                    canonical_text_sha256="0" * 64,
                    raw_text_length=0,
                    non_ws_chars=0,
                    image_block_count=1,
                    needs_ocr=True,
                    extracted_via="ocr_text",
                )
            ],
            blocks=[],
        )
        hydrated_ir = hydrate_parsed_ir_with_ocr(syn_ir, {p1: rcpt})
        assert len(hydrated_ir.blocks) == 1
        assert "Commercial Loan Facility" in hydrated_ir.blocks[0].text
        assert hydrated_ir.blocks[0].spans[0] == PageSpan(
            page_number=p1,
            char_start=0,
            char_end=len(rcpt.ocr_text_masked),
        )

        # MCP doc grounding + scout read + scout view cache hit
        lease = svc.project_service.claim_job_lease(
            "proj-hyd",
            lease_kind="active_job_lease",
            holder_run_id="run4-test1",
            ttl_seconds=120,
            step="step4",
        )
        view_leased = svc.project_service.get_project_view("proj-hyd")
        broker = JobMcpBroker(
            project_service=svc.project_service,
            runtime_store=svc.runtime_store,
            project_id="proj-hyd",
            run_id="run4-test1",
            wave_id=view_leased.open_wave_id,
            expected_lease_epoch=view_leased.lease_fence_epoch,
            bm25_matcher=svc.matcher,
        )
        ctx = broker.context
        ground_res = coord_ground_documents(ctx, doc_ids=[sid])
        assert ground_res["documents"]
        assert ctx.parsed_irs[sid].blocks

        scout_pages = scout_read_document_pages(ctx, sid, p1, p1)
        assert any("Commercial Loan Facility" in v.masked_text for v in scout_pages)

        img_res = scout_view_page_image(ctx, sid, p1)
        assert img_res.redacted_png_b64 == ""
        assert img_res.receipt_id == rcpt.receipt_id
        assert "Commercial Loan Facility" in img_res.ocr_text
        svc.project_service.release_job_lease(
            "proj-hyd", lease_key=lease.lease_key, holder_run_id="run4-test1"
        )
    finally:
        svc.close()


def test_6_and_7_auto_approve_invariance_and_mutual_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """auto_approve_ocr skips SEALED waves & settings_modeling_sha256; S1<->S2/3 exclude."""
    svc = _make_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-gate", domain_namespace="finance"))
        csv_file = svc.workspace_root / "items.csv"
        csv_file.write_text("item_id,name\n1,Widget\n", encoding="utf-8")
        svc.attach_source("proj-gate", SourceAttachReq(kind="csv", uri_or_filename="items.csv"))
        sid_doc = _attach_scanned_doc(svc, "proj-gate", "doc1.pdf")

        # settings_modeling_sha256 invariant to auto_approve_ocr
        s1 = ProjectSettingsSnapshot(auto_approve_ocr=False)
        s2 = ProjectSettingsSnapshot(auto_approve_ocr=True)
        assert compute_settings_modeling_sha256(s1) == compute_settings_modeling_sha256(s2)

        # Mutual exclusion: active lease blocks apply_project_settings_update & Stage 1 ops
        lease = svc.project_service.claim_job_lease(
            "proj-gate",
            lease_kind="active_job_lease",
            holder_run_id="run-block-1",
            ttl_seconds=120,
            step="step4",
        )
        with pytest.raises(OpenDVError) as exc_info:
            svc.update_project_settings(
                "proj-gate", ProjectSettingsPatchReq(domain_mode="arbitrary")
            )
        assert exc_info.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

        with pytest.raises(OpenDVError) as exc_detach:
            svc.detach_source("proj-gate", sid_doc)
        assert exc_detach.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

        svc.project_service.release_job_lease(
            "proj-gate", lease_key=lease.lease_key, holder_run_id="run-block-1"
        )

        # Active QUEUED/RUNNING Stage 1 blocks Stage 2 & Stage 3, while FAILED allows
        gate = threading.Event()
        j_block = svc.stage1_queue.enqueue(
            "proj-gate",
            "ocr_local",
            "Blocking OCR",
            lambda _ev, _pr: gate.wait(timeout=5.0),
            source_id=sid_doc,
        )
        with pytest.raises(OpenDVError) as exc_det_ocr:
            svc.detach_source("proj-gate", sid_doc)
        assert exc_det_ocr.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

        with pytest.raises(OpenDVError) as exc_reatt_ocr:
            svc.reattach_source("proj-gate", sid_doc, SourceReattachReq())
        assert exc_reatt_ocr.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE

        # Stage 2 & Stage 3 blocked by pre_claim_guard
        from opendv.service.workflows._harness_factory import acquire_project_job_lease

        with pytest.raises(OpenDVError) as exc_s2:
            acquire_project_job_lease(
                svc.project_service,
                "proj-gate",
                "run4-x",
                pre_claim_guard=lambda: svc.stage1_queue.assert_no_active_jobs("proj-gate"),
            )
        assert exc_s2.value.error_code == ErrorCode.PROJECT_JOB_ACTIVE
        assert (exc_s2.value.context or {}).get("reason") == "stage1_queue_active"

        gate.set()
        _wait_terminal(svc, "proj-gate", j_block.job_id)

        # SEALED-only wave ignores retroactive auto_approve_ocr without opening new wave
        orig_which = shutil.which
        orig_find_spec = importlib.util.find_spec
        monkeypatch.setattr(
            shutil,
            "which",
            lambda name, *a, **kw: "/usr/bin/tesseract" if name == "tesseract" else orig_which(name, *a, **kw),
        )
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, *a, **kw: object() if name == "pytesseract" else orig_find_spec(name, *a, **kw),
        )
        view = svc.project_service.get_project_view("proj-gate")
        svc.project_service.commit_changeset(
            ProjectChangeSet(
                project_id="proj-gate",
                required_lease_epoch=view.lease_fence_epoch,
                wave_mutations=[
                    WaveMutation(
                        action="update",
                        wave_id=view.open_wave_id or "wave-1",
                        status="SEALED",
                    )
                ],
            )
        )
        updated = svc.update_project_settings(
            "proj-gate", ProjectSettingsPatchReq(auto_approve_ocr=True)
        )
        assert updated.open_wave_id is None
        assert updated.settings_snapshot.auto_approve_ocr is True

        # Catalog count & needs_ocr filtering works seamlessly
        cat = svc.list_evidence_catalog("proj-gate", kind="document", needs_ocr=True)
        assert cat.counts.total_docs == 1
        assert cat.counts.needs_ocr_docs == 1
        assert cat.counts.total_tables == 1
        assert len(cat.items) == 1
    finally:
        svc.close()
