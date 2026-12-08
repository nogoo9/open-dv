"""API integration tests for Stage 1 upload/OCR queue, SSE events, catalog, and settings."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import shutil
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from opendv.api.server import create_app
from opendv.models.errors import ErrorCode
from opendv.models.project import ProjectSettingsPatchReq
from opendv.models.wire_dtos_discovery import ProjectInitReq
from opendv.service.app_service import OpenDVService
from tests.helpers import InMemoryKeyringBackend

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED_PDF = REPO_ROOT / "examples" / "sample_pdfs" / "institutional_scanned_schedule_ocr_test.pdf"


def _make_app_and_service(tmp_path: Path) -> tuple[OpenDVService, Any]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    svc = OpenDVService(
        workspace_root=ws,
        state_dir=tmp_path / "state",
        keyring_backend=InMemoryKeyringBackend(),
    )
    app = create_app(svc, static_dir=tmp_path / "empty_static")
    return svc, app


def _wait_job_done(client: TestClient, project_id: str, job_id: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/projects/{project_id}/stage1/jobs")
        assert resp.status_code == 200
        for rec in resp.json()["jobs"]:
            if rec["job_id"] == job_id and rec["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                return rec
        time.sleep(0.03)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s")


def test_stage1_upload_jobs_retry_dismiss_catalog_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise /stage1/upload, 415/409 guards, /stage1/jobs, retry, /stage1/ocr, /catalog, doctor."""
    from opendv.service.workflows import _stage1_ocr_worker as worker_mod

    svc, app = _make_app_and_service(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        svc.init_project(ProjectInitReq(project_id="proj-api", domain_namespace="finance"))

        # Doctor exposes parsing_capabilities
        doc_resp = client.get("/api/v1/system/doctor")
        assert doc_resp.status_code == 200
        assert "parsing_capabilities" in doc_resp.json()
        assert isinstance(doc_resp.json()["parsing_capabilities"]["pytesseract_available"], bool)

        # Settings stage1_max_concurrency (1..8) and project auto_approve_ocr
        s_get = client.get("/api/v1/settings")
        assert s_get.status_code == 200
        bad_settings = client.put(
            "/api/v1/settings",
            json={**s_get.json(), "stage1_max_concurrency": 9},
        )
        assert bad_settings.status_code == 400
        assert bad_settings.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value
        good_settings = client.put(
            "/api/v1/settings",
            json={**s_get.json(), "stage1_max_concurrency": 3},
        )
        assert good_settings.status_code == 200
        assert good_settings.json()["stage1_max_concurrency"] == 3

        p_patch = client.patch(
            "/api/v1/projects/proj-api/settings",
            json=ProjectSettingsPatchReq(auto_approve_ocr=True).model_dump(
                mode="json", exclude_unset=True
            ),
        )
        assert p_patch.status_code == 200
        assert p_patch.json()["settings_snapshot"]["auto_approve_ocr"] is True

        # Reset auto_approve_ocr=False before uploading scanned PDF so manual OCR path is tested
        p_patch2 = client.patch(
            "/api/v1/projects/proj-api/settings",
            json=ProjectSettingsPatchReq(auto_approve_ocr=False).model_dump(
                mode="json", exclude_unset=True
            ),
        )
        assert p_patch2.status_code == 200

        # Non-multipart POST /stage1/upload -> 415 UNSUPPORTED_MEDIA_TYPE
        non_mp = client.post("/api/v1/projects/proj-api/stage1/upload", json={"bad": 1})
        assert non_mp.status_code == 415
        assert non_mp.json()["error_code"] == ErrorCode.UNSUPPORTED_MEDIA_TYPE.value

        # Active lease -> 409 PROJECT_JOB_ACTIVE
        lease = svc.project_service.claim_job_lease(
            "proj-api",
            lease_kind="active_job_lease",
            holder_run_id="run-hold-1",
            ttl_seconds=60,
            step="step4",
        )
        locked_resp = client.post(
            "/api/v1/projects/proj-api/stage1/upload",
            files={"file": ("accounts.csv", b"acct_id,name\n1,Alice\n", "text/csv")},
        )
        assert locked_resp.status_code == 409
        assert locked_resp.json()["error_code"] == ErrorCode.PROJECT_JOB_ACTIVE.value
        svc.project_service.release_job_lease(
            "proj-api", lease_key=lease.lease_key, holder_run_id="run-hold-1"
        )

        # Valid CSV upload -> 202 and completes
        up_csv = client.post(
            "/api/v1/projects/proj-api/stage1/upload",
            files={"file": ("accounts.csv", b"acct_id,name\n1,Alice\n", "text/csv")},
        )
        assert up_csv.status_code == 202
        csv_job = up_csv.json()
        csv_done = _wait_job_done(client, "proj-api", csv_job["job_id"])
        assert csv_done["status"] == "COMPLETED"
        csv_sid = csv_done["source_id"]
        assert csv_sid

        # Retrying a non-failed / upload job -> 400 SYNTAX_INVALID_ARGUMENT
        retry_up = client.post(
            f"/api/v1/projects/proj-api/stage1/jobs/{csv_job['job_id']}/retry"
        )
        assert retry_up.status_code == 400
        assert retry_up.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

        # Dismiss completed job -> 204
        del_csv = client.delete(f"/api/v1/projects/proj-api/stage1/jobs/{csv_job['job_id']}")
        assert del_csv.status_code == 204

        # Upload scanned PDF fixture
        pdf_bytes = SCANNED_PDF.read_bytes()
        up_pdf = client.post(
            "/api/v1/projects/proj-api/stage1/upload",
            files={"file": ("scanned.pdf", pdf_bytes, "application/pdf")},
            data={"kind": "pdf", "include_catalog_comments": "true"},
        )
        assert up_pdf.status_code == 202
        pdf_done = _wait_job_done(client, "proj-api", up_pdf.json()["job_id"])
        assert pdf_done["status"] == "COMPLETED"
        pdf_sid = pdf_done["source_id"]

        # GET /evidence/documents/{did}/pages?skip_unapproved=true skips unapproved scanned pages
        docs_map = client.get("/api/v1/projects/proj-api/evidence/documents/map")
        assert docs_map.status_code == 200
        pdf_map = next(d for d in docs_map.json() if d["doc_id"] == pdf_sid)
        scanned_pages = [
            p["page_number"] for p in pdf_map["pages"] if p["is_scanned_or_low_density"]
        ]
        assert scanned_pages
        p_scan = scanned_pages[0]

        pages_blocked = client.get(
            f"/api/v1/projects/proj-api/evidence/documents/{pdf_sid}/pages",
            params={"page_start": 1, "page_end": 5, "skip_unapproved": "false"},
        )
        assert pages_blocked.status_code == 422
        assert pages_blocked.json()["error_code"] == ErrorCode.UNREDACTED_SCAN_BLOCKED.value

        pages_skip = client.get(
            f"/api/v1/projects/proj-api/evidence/documents/{pdf_sid}/pages",
            params={"page_start": 1, "page_end": 5, "skip_unapproved": "true"},
        )
        assert pages_skip.status_code == 200
        by_pg = {row["page_number"]: row for row in pages_skip.json()}
        assert by_pg[1]["is_scanned"] is False and by_pg[1]["masked_text"]
        assert by_pg[p_scan]["is_scanned"] is True
        assert by_pg[p_scan]["scan_approved"] is False
        assert by_pg[p_scan]["masked_text"] == ""

        # Catalog filters & counts
        cat_all = client.get("/api/v1/projects/proj-api/evidence/catalog")
        assert cat_all.status_code == 200
        body_all = cat_all.json()
        assert body_all["counts"] == {"total_tables": 1, "total_docs": 1, "needs_ocr_docs": 1}

        cat_ocr = client.get(
            "/api/v1/projects/proj-api/evidence/catalog",
            params={"kind": "document", "needs_ocr": "true", "q": "scanned", "limit": 10, "offset": 0},
        )
        assert cat_ocr.status_code == 200
        assert len(cat_ocr.json()["items"]) == 1
        assert cat_ocr.json()["items"][0]["ocr_status"] == "NEEDS_OCR_APPROVAL"

        cat_by_src = client.get(
            "/api/v1/projects/proj-api/evidence/catalog",
            params={"source_id": csv_sid},
        )
        assert cat_by_src.status_code == 200
        assert len(cat_by_src.json()["items"]) == 1
        tbl_entry = cat_by_src.json()["items"][0]
        assert tbl_entry["entry_kind"] == "table"

        # Table entry_id from catalog must resolve directly against /evidence/tables/{tid}
        tbl_preview = client.get(
            f"/api/v1/projects/proj-api/evidence/tables/{tbl_entry['entry_id']}",
            params={"source_id": tbl_entry["source_id"], "limit": 10, "offset": 0},
        )
        assert tbl_preview.status_code == 200
        tbl_body = tbl_preview.json()
        assert tbl_body["columns"] == ["acct_id", "name"]
        assert tbl_body["rows"] == [["1", "Alice"]]

        # DRIVER_MISSING (422) when Tesseract unavailable (OS PATH boundary)
        orig_which = shutil.which
        orig_find_spec = importlib.util.find_spec
        orig_import_module = importlib.import_module

        with monkeypatch.context() as mp:
            mp.setattr(
                shutil,
                "which",
                lambda name, *a, **kw: None if name == "tesseract" else orig_which(name, *a, **kw),
            )
            miss_ocr = client.post(
                "/api/v1/projects/proj-api/stage1/ocr",
                json={
                    "source_id": pdf_sid,
                    "page_numbers": [p_scan],
                    "rationale": "Approve scanned page",
                },
            )
            assert miss_ocr.status_code == 422
            assert miss_ocr.json()["error_code"] == ErrorCode.DRIVER_MISSING.value

        # Simulate OCR failure then retry succeeding via external pytesseract/tesseract boundaries
        ocr_state = {"fail": True}

        class _FakeOutput:
            DICT = "dict"

        class _FakePyTesseract:
            Output = _FakeOutput()

            @staticmethod
            def image_to_data(_img: Any, output_type: Any = None) -> dict[str, Any]:
                if ocr_state["fail"]:
                    raise RuntimeError("transient tesseract crash")
                return {
                    "text": ["Treasury", "Bond", "Facility", "Schedule"],
                    "conf": ["95", "95", "95", "95"],
                    "left": [10, 30, 50, 70],
                    "top": [10, 10, 10, 10],
                    "width": [15, 15, 15, 15],
                    "height": [20, 20, 20, 20],
                }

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
        monkeypatch.setattr(
            importlib,
            "import_module",
            lambda name, *a, **kw: _FakePyTesseract if name == "pytesseract" else orig_import_module(name, *a, **kw),
        )

        ocr_fail_req = client.post(
            "/api/v1/projects/proj-api/stage1/ocr",
            json={"source_id": pdf_sid, "page_numbers": [p_scan], "rationale": "Run OCR page"},
        )
        assert ocr_fail_req.status_code == 202
        failed_ocr = _wait_job_done(client, "proj-api", ocr_fail_req.json()["job_id"])
        assert failed_ocr["status"] == "FAILED"
        assert failed_ocr["retryable"] is True

        ocr_state["fail"] = False
        retry_ocr = client.post(
            f"/api/v1/projects/proj-api/stage1/jobs/{failed_ocr['job_id']}/retry"
        )
        assert retry_ocr.status_code == 202
        retried_done = _wait_job_done(client, "proj-api", retry_ocr.json()["job_id"])
        assert retried_done["status"] == "COMPLETED"

        # Now hydrated page appears in skip_unapproved preview and catalog clears needs_ocr_docs
        pages_hydrated = client.get(
            f"/api/v1/projects/proj-api/evidence/documents/{pdf_sid}/pages",
            params={"page_start": 1, "page_end": 5, "skip_unapproved": "true"},
        )
        assert pages_hydrated.status_code == 200
        assert any(
            row["page_number"] == p_scan and "Treasury Bond Facility" in row["masked_text"]
            for row in pages_hydrated.json()
        )
        cat_after = client.get("/api/v1/projects/proj-api/evidence/catalog")
        assert cat_after.json()["counts"]["needs_ocr_docs"] == 0


async def _read_first_sse_frame(app: Any, path: str, headers: list[tuple[bytes, bytes]]) -> tuple[int, str, str]:
    """Read first SSE event frame from ASGI app and send http.disconnect cleanly."""
    recv_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    status_code = 0
    content_type = ""
    buf = bytearray()
    got_frame = asyncio.Event()

    async def _receive() -> dict[str, Any]:
        return await recv_q.get()

    async def _send(message: dict[str, Any]) -> None:
        nonlocal status_code, content_type
        if message["type"] == "http.response.start":
            status_code = int(message["status"])
            hdrs = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in message.get("headers") or ()
            }
            content_type = hdrs.get("content-type", "")
        elif message["type"] == "http.response.body":
            chunk = message.get("body") or b""
            buf.extend(chunk)
            if b"\n\n" in buf and not got_frame.is_set():
                got_frame.set()
                await recv_q.put({"type": "http.disconnect"})

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8420"), *headers],
        "client": ("127.0.0.1", 51234),
        "server": ("127.0.0.1", 8420),
        "app": app,
    }
    task = asyncio.create_task(app(scope, _receive, _send))
    await asyncio.wait_for(got_frame.wait(), timeout=5.0)
    await asyncio.wait_for(task, timeout=5.0)
    return status_code, content_type, buf.decode("utf-8")


@pytest.mark.asyncio
async def test_stage1_sse_events_snapshot_and_last_event_id(tmp_path: Path) -> None:
    """Verify GET /stage1/jobs/events SSE snapshot, Last-Event-ID replay, and 400 validation."""
    svc, app = _make_app_and_service(tmp_path)
    try:
        svc.init_project(ProjectInitReq(project_id="proj-sse", domain_namespace="finance"))
        rec = svc.enqueue_stage1_upload(
            "proj-sse", filename="small.csv", content=b"id,v\n1,10\n"
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            cur = svc.stage1_queue.get_job("proj-sse", rec.job_id)
            if cur is not None and cur.status == "COMPLETED":
                break
            time.sleep(0.02)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8420",
        ) as aclient:
            bad = await aclient.get(
                "/api/v1/projects/proj-sse/stage1/jobs/events",
                headers={"Last-Event-ID": "not-an-int"},
            )
            assert bad.status_code == 400
            assert bad.json()["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

        # Initial snapshot without Last-Event-ID
        status1, ctype1, raw1 = await _read_first_sse_frame(
            app, "/api/v1/projects/proj-sse/stage1/jobs/events", []
        )
        assert status1 == 200
        assert "text/event-stream" in ctype1
        assert "event: snapshot" in raw1
        data_line1 = next(ln for ln in raw1.splitlines() if ln.startswith("data: "))
        snap_payload = json.loads(data_line1.removeprefix("data: ").strip())
        assert snap_payload["snapshot"]["project_id"] == "proj-sse"

        # Delta replay from Last-Event-ID: 0 receives job_enqueued before snapshot fallback
        status2, _ctype2, raw2 = await _read_first_sse_frame(
            app,
            "/api/v1/projects/proj-sse/stage1/jobs/events",
            [(b"last-event-id", b"0")],
        )
        assert status2 == 200
        assert "event: job_enqueued" in raw2
    finally:
        await svc.shutdown_stage1_jobs()
        svc.close()
