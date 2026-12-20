"""Phase-4 CLI tests for structured-anchored enrichment ground, project, construct, and client parity."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from typer.testing import CliRunner

from opendv.cli._client import CliClient
from opendv.cli._commands_grounding import parse_approved_scan_pages
from opendv.cli._output import CliGlobalOptions
from opendv.cli.export_contracts import build_cli_spec
from opendv.cli.main import build_cli_app
from opendv.models import (
    DocumentCitationRef,
    ErrorCode,
    OntologyConstructReq,
    OntologyGroundReq,
    ProjectInitReq,
    SourceAttachReq,
)
from opendv.models.document_ir import SourceBlob
from opendv.models.enrichment import (
    EnrichmentCitationProposal,
    EnrichmentDeltaBatch,
    EnrichmentProposedOp,
)
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    GraphAOntology,
)
from opendv.models.ontology_deltas import AddAttribute, AddConcept, SetDescription
from opendv.models.wire_dtos_vault import ProfileBundle
from opendv.service.app_service import OpenDVService
from opendv.service.workflows._doc_enrichment import stateless_doc_id
from opendv.sources.profiler import profile_source
from tests.cli._cli_test_helpers import run_loopback_api_server
from tests.helpers import DeterministicMockHarness, InMemoryKeyringBackend, MockTurnScript, write_fake_agy_wrapper

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_SQLITE = REPO_ROOT / "tests" / "fixtures" / "am_enrichment_benchmark" / "am_cryptic.sqlite"
BENCHMARK_NOTES = REPO_ROOT / "data" / "public_am" / "am_stewardship_domain_notes.md"
BENCHMARK_PDF = REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENDV_HOME", str(ws / ".opendv"))
    monkeypatch.setenv("LOCALAPPDATA", str(state_dir))
    monkeypatch.setenv("XDG_DATA_HOME", str(state_dir))
    monkeypatch.setenv("OPENDV_WORKSPACE_ROOTS", f"{ws}{os.pathsep}{REPO_ROOT}")
    monkeypatch.chdir(ws)
    return ws, state_dir


def _write_benchmark_profile(ws: Path) -> Path:
    sp = profile_source("am_cryptic", "sqlite", str(BENCHMARK_SQLITE))
    prof_path = ws / "am_profile.json"
    prof_path.write_text(ProfileBundle(profiles=[sp]).model_dump_json(indent=2), encoding="utf-8")
    return prof_path


def _copy_benchmark_docs(ws: Path) -> tuple[Path, Path]:
    notes_copy = ws / BENCHMARK_NOTES.name
    pdf_copy = ws / BENCHMARK_PDF.name
    notes_copy.write_bytes(BENCHMARK_NOTES.read_bytes())
    pdf_copy.write_bytes(BENCHMARK_PDF.read_bytes())
    return notes_copy, pdf_copy


def _write_scanned_quote_pdf(path: Path, text: str) -> None:
    """Create a 1-page scanned PDF (raster image + low-density text) triggering needs_ocr=True."""
    img_buf = io.BytesIO()
    Image.new("RGB", (400, 400), color=(240, 240, 240)).save(img_buf, format="PDF")
    img_buf.seek(0)
    bg_page = PdfReader(img_buf).pages[0]

    txt_writer = PdfWriter()
    txt_page = txt_writer.add_blank_page(width=400, height=400)
    font_ref = txt_writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    txt_page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 1 0 0 1 40 300 Tm ({escaped}) Tj ET".encode("latin-1"))
    txt_page[NameObject("/Contents")] = txt_writer._add_object(stream)

    writer = PdfWriter()
    page = writer.add_page(bg_page)
    page.merge_page(txt_page)
    out_buf = io.BytesIO()
    writer.write(out_buf)
    path.write_bytes(out_buf.getvalue())


def test_cli_subcommand_count_is_119() -> None:
    """Closed 119-subcommand CLI contract includes registry/mount/conformance/project-runs commands."""
    spec = build_cli_spec()
    assert len(spec["subcommands"]) == 119


def test_cli_ontology_ground_profile_doc_json_plain_and_scan_gating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`opendv ontology ground --profile --doc` supports scan gating, metrics, and error guards."""
    ws, state_dir = _setup_env(tmp_path, monkeypatch)
    prof_path = _write_benchmark_profile(ws)
    notes_copy, pdf_copy = _copy_benchmark_docs(ws)
    runner = CliRunner()
    app = build_cli_app()

    # 1. --profile + --doc --json skips unapproved scanned Page 4 and emits metrics
    res = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--doc",
            str(notes_copy),
            "--doc",
            str(pdf_copy),
        ],
    )
    assert res.exit_code == 0, res.stdout
    env = json.loads(res.stdout)
    assert env["ok"] is True
    data = env["data"]
    assert data["enrichment_packets"]
    metrics = data["enrichment_metrics"]
    assert metrics["docs_indexed"] == 2
    assert metrics["blocks_returned"] >= 1
    assert metrics["pages_skipped_unapproved_scan"] >= 1
    all_block_texts = "\n".join(
        b["text_sanitized"] for p in data["enrichment_packets"] for b in p["blocks"]
    )
    assert "Scan p4" not in all_block_texts

    # Plain-text output renders enrichment metrics
    res_plain = runner.invoke(
        app,
        [
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--doc",
            str(notes_copy),
            "--doc",
            str(pdf_copy),
        ],
    )
    assert res_plain.exit_code == 0, res_plain.stdout
    assert "docs_indexed=" in res_plain.stdout
    assert "blocks_returned=" in res_plain.stdout
    assert "pages_skipped_unapproved_scan=" in res_plain.stdout

    # 2. Repeatable --approved-scan-pages merges duplicate doc keys, sorts pages, and approves Page 4
    assert parse_approved_scan_pages([f"{pdf_copy.name}:4,2", f"{pdf_copy.name}:1,4"]) == {
        pdf_copy.name: [1, 2, 4]
    }
    pdf_doc_id = stateless_doc_id(SourceBlob.from_path(pdf_copy))
    for scan_args in (
        ["--approved-scan-pages", f"{pdf_copy.name}:4"],
        ["--approved-scan-pages", f"{pdf_doc_id}:4"],
        ["--approved-scan-pages", f"{pdf_copy.name}:5,2", "--approved-scan-pages", f"{pdf_copy.name}:4,2"],
    ):
        res_app = runner.invoke(
            app,
            [
                "--json",
                "ontology",
                "ground",
                "--profile",
                str(prof_path),
                "--doc",
                str(notes_copy),
                "--doc",
                str(pdf_copy),
                *scan_args,
            ],
        )
        assert res_app.exit_code == 0, res_app.stdout
        app_metrics = json.loads(res_app.stdout)["data"]["enrichment_metrics"]
        assert app_metrics["pages_skipped_unapproved_scan"] == 0

    # 3. Reject --doc combined with --emit-rerank-packets, --rerank-results, or --project, or bad scan syntax
    for bad_args in (
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--doc",
            str(notes_copy),
            "--emit-rerank-packets",
            str(ws / "rerank.json"),
        ],
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--doc",
            str(notes_copy),
            "--rerank-results",
            str(ws / "res.json"),
        ],
        [
            "--json",
            "ontology",
            "ground",
            "--project",
            "p1",
            "--doc",
            str(notes_copy),
        ],
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--doc",
            str(notes_copy),
            "--approved-scan-pages",
            "missing_colon_page",
        ],
    ):
        bad_res = runner.invoke(app, bad_args)
        assert bad_res.exit_code == 2, bad_res.stdout
        assert json.loads(bad_res.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    # Mode-1 zero SQLite / zero .opendv/ guarantee
    assert not (ws / ".opendv").exists()
    assert not list(state_dir.rglob("*.sqlite"))


def test_cli_ontology_project_enrichment_deltas_and_steward_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`opendv ontology project` supports optional --grounding, --enrichment-deltas, and --steward-control."""
    ws, state_dir = _setup_env(tmp_path, monkeypatch)
    prof_path = _write_benchmark_profile(ws)
    notes_copy, pdf_copy = _copy_benchmark_docs(ws)
    runner = CliRunner()
    app = build_cli_app()

    # 1. Validation failures: neither --grounding nor --enrichment-deltas, or --enrichment-deltas without --doc
    for bad_args in (
        ["--json", "ontology", "project", "--profile", str(prof_path)],
        [
            "--json",
            "ontology",
            "project",
            "--profile",
            str(prof_path),
            "--enrichment-deltas",
            str(ws / "deltas.json"),
        ],
        [
            "--json",
            "ontology",
            "project",
            "--profile",
            str(prof_path),
            "--doc",
            str(notes_copy),
            "--enrichment-deltas",
            str(ws / "deltas.json"),
            "--steward-control",
            "invalid_mode",
        ],
    ):
        bad_res = runner.invoke(app, bad_args)
        assert bad_res.exit_code == 2, bad_res.stdout
        assert json.loads(bad_res.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    # Prepare existing ontology + EnrichmentDeltaBatch citing real lines from notes & PDF page 4
    base_ont = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Stewardship",
                concept_name="Stewardship",
                description="",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                attributes=[
                    ConceptAttribute(
                        name="case_id",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
            )
        ],
    )
    existing_yaml = ws / "existing.yaml"
    existing_yaml.write_text(yaml.safe_dump(base_ont.model_dump(mode="json"), sort_keys=False), encoding="utf-8")

    notes_doc_id = stateless_doc_id(SourceBlob.from_path(notes_copy))
    notes_quote = "Stewardship Desk must open a formal"
    batch = EnrichmentDeltaBatch(
        ops=[
            EnrichmentProposedOp(
                op=SetDescription(
                    concept_uri="urn:am:Stewardship",
                    description="Document-grounded stewardship engagement case.",
                ),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id=notes_doc_id,
                        page_number=1,
                        verbatim_quote=notes_quote,
                    )
                ],
            ),
            EnrichmentProposedOp(
                op=AddAttribute(
                    concept_uri="urn:am:Stewardship",
                    attribute=ConceptAttribute(
                        name="escalation_tier",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                        description="Stewardship escalation tier.",
                        source_citations=[
                            DocumentCitationRef(
                                doc_id=notes_doc_id,
                                page_number=1,
                                verbatim_quote="escalation_tier",
                            )
                        ],
                    ),
                ),
            ),
        ]
    )
    deltas_path = ws / "enrichment_deltas.json"
    deltas_path.write_text(batch.model_dump_json(indent=2), encoding="utf-8")

    # 2. --enrichment-deltas WITHOUT --grounding under --steward-control structural
    out_struct = ws / "out_structural.yaml"
    res_struct = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--profile",
            str(prof_path),
            "--existing-ontology",
            str(existing_yaml),
            "--doc",
            str(notes_copy),
            "--enrichment-deltas",
            str(deltas_path),
            "--steward-control",
            "structural",
            "--out",
            str(out_struct),
        ],
    )
    assert res_struct.exit_code == 0, res_struct.stdout
    pdata = json.loads(res_struct.stdout)["data"]
    assert "suggested_delta_count" in pdata
    assert "clarification_question_count" in pdata
    assert "held_table_ids" in pdata
    enr_proj = pdata["enrichment_projection"]
    assert enr_proj is not None
    assert len(enr_proj["auto_staged_deltas"]) == 1
    assert len(enr_proj["steward_review_deltas"]) == 1
    assert enr_proj["metrics"]["citations_verified"] == 2
    assert out_struct.is_file()
    mat_struct = GraphAOntology.model_validate(yaml.safe_load(out_struct.read_text(encoding="utf-8")))
    assert mat_struct.concepts[0].description == "Document-grounded stewardship engagement case."
    assert [a.name for a in mat_struct.concepts[0].attributes] == ["case_id"]

    # 3. --steward-control all stages both buckets for Steward review (nothing auto-materialized)
    out_all = ws / "out_all.yaml"
    res_all = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--profile",
            str(prof_path),
            "--existing-ontology",
            str(existing_yaml),
            "--doc",
            str(notes_copy),
            "--enrichment-deltas",
            str(deltas_path),
            "--steward-control",
            "all",
            "--out",
            str(out_all),
        ],
    )
    assert res_all.exit_code == 0, res_all.stdout
    all_enr = json.loads(res_all.stdout)["data"]["enrichment_projection"]
    assert all_enr["auto_staged_deltas"] == []
    assert len(all_enr["steward_review_deltas"]) == 2
    mat_all = GraphAOntology.model_validate(yaml.safe_load(out_all.read_text(encoding="utf-8")))
    assert mat_all.concepts[0].description == ""

    # 4. --steward-control off materializes both LOW_DESCRIPTIVE and HIGH_STRUCTURAL into --out YAML
    out_off = ws / "out_off.yaml"
    res_off = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--profile",
            str(prof_path),
            "--existing-ontology",
            str(existing_yaml),
            "--doc",
            str(notes_copy),
            "--enrichment-deltas",
            str(deltas_path),
            "--steward-control",
            "off",
            "--out",
            str(out_off),
        ],
    )
    assert res_off.exit_code == 0, res_off.stdout
    off_enr = json.loads(res_off.stdout)["data"]["enrichment_projection"]
    assert len(off_enr["auto_staged_deltas"]) == 2
    assert off_enr["steward_review_deltas"] == []
    mat_off = GraphAOntology.model_validate(yaml.safe_load(out_off.read_text(encoding="utf-8")))
    assert mat_off.concepts[0].description == "Document-grounded stewardship engagement case."
    assert {a.name for a in mat_off.concepts[0].attributes} == {"case_id", "escalation_tier"}

    # 5. --grounding + --enrichment-deltas + --approved-scan-pages parity
    gnd_res = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--doc",
            str(notes_copy),
        ],
    )
    assert gnd_res.exit_code == 0, gnd_res.stdout
    gnd_path = ws / "grounding.json"
    gnd_path.write_text(json.dumps(json.loads(gnd_res.stdout)["data"]), encoding="utf-8")

    pdf_doc_id = stateless_doc_id(SourceBlob.from_path(pdf_copy))
    unapproved_scan_batch = EnrichmentDeltaBatch(
        ops=[
            EnrichmentProposedOp(
                op=SetDescription(concept_uri="urn:am:Stewardship", description="Scanned page claim."),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id=pdf_doc_id,
                        page_number=4,
                        verbatim_quote="Scan p4",
                    )
                ],
            )
        ]
    )
    unapproved_scan_deltas = ws / "scan_deltas_unapproved.json"
    unapproved_scan_deltas.write_text(unapproved_scan_batch.model_dump_json(), encoding="utf-8")

    res_scan_blocked = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--grounding",
            str(gnd_path),
            "--profile",
            str(prof_path),
            "--existing-ontology",
            str(existing_yaml),
            "--doc",
            str(pdf_copy),
            "--enrichment-deltas",
            str(unapproved_scan_deltas),
        ],
    )
    assert res_scan_blocked.exit_code == 0, res_scan_blocked.stdout
    blocked_enr = json.loads(res_scan_blocked.stdout)["data"]["enrichment_projection"]
    assert len(blocked_enr["rejected_claims"]) == 1
    assert blocked_enr["rejected_claims"][0]["error_code"] == ErrorCode.UNREDACTED_SCAN_BLOCKED.value

    scan_pdf = ws / "scanned_mandate.pdf"
    scan_quote = "Scanned Custody Rule 12"
    _write_scanned_quote_pdf(scan_pdf, scan_quote)
    scan_doc_id = stateless_doc_id(SourceBlob.from_path(scan_pdf))
    scan_batch = EnrichmentDeltaBatch(
        ops=[
            EnrichmentProposedOp(
                op=SetDescription(concept_uri="urn:am:Stewardship", description="Scanned page claim."),
                citation_proposals=[
                    EnrichmentCitationProposal(
                        doc_id=scan_doc_id,
                        page_number=1,
                        verbatim_quote=scan_quote,
                    )
                ],
            )
        ]
    )
    scan_deltas = ws / "scan_deltas.json"
    scan_deltas.write_text(scan_batch.model_dump_json(), encoding="utf-8")

    res_scan_custom_blocked = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--grounding",
            str(gnd_path),
            "--profile",
            str(prof_path),
            "--existing-ontology",
            str(existing_yaml),
            "--doc",
            str(scan_pdf),
            "--enrichment-deltas",
            str(scan_deltas),
        ],
    )
    assert res_scan_custom_blocked.exit_code == 0, res_scan_custom_blocked.stdout
    custom_blocked = json.loads(res_scan_custom_blocked.stdout)["data"]["enrichment_projection"]
    assert custom_blocked["rejected_claims"][0]["error_code"] == ErrorCode.UNREDACTED_SCAN_BLOCKED.value

    out_scan = ws / "out_scan.yaml"
    res_scan_ok = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--grounding",
            str(gnd_path),
            "--profile",
            str(prof_path),
            "--existing-ontology",
            str(existing_yaml),
            "--doc",
            str(scan_pdf),
            "--approved-scan-pages",
            f"{scan_pdf.name}:1",
            "--enrichment-deltas",
            str(scan_deltas),
            "--out",
            str(out_scan),
        ],
    )
    assert res_scan_ok.exit_code == 0, res_scan_ok.stdout
    ok_enr = json.loads(res_scan_ok.stdout)["data"]["enrichment_projection"]
    assert ok_enr["rejected_claims"] == []
    assert ok_enr["metrics"]["citations_verified"] == 1
    assert len(ok_enr["auto_staged_deltas"]) == 1
    mat_scan = GraphAOntology.model_validate(yaml.safe_load(out_scan.read_text(encoding="utf-8")))
    stewardship_c = next(c for c in mat_scan.concepts if c.concept_uri == "urn:am:Stewardship")
    assert stewardship_c.description == "Scanned page claim."

    assert not (ws / ".opendv").exists()
    assert not list(state_dir.rglob("*.sqlite"))


def test_cli_construct_steward_control_and_http_client_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`ontology construct --steward-control` & `ground --approved-scan-pages` match across local & HTTP."""
    ws, state_dir = _setup_env(tmp_path, monkeypatch)
    _, pdf_copy = _copy_benchmark_docs(ws)
    runner = CliRunner()
    app = build_cli_app()

    csv_path = ws / "accounts.csv"
    csv_path.write_text(
        "account_id,account_name,status\nACC1,Alpha,OPEN\nACC2,Beta,CLOSED\n",
        encoding="utf-8",
    )

    # 1. Local in-process CLI (real OpenDVService + real fake agy wrapper via OPENDV_AGY_BINARY)
    fake_agy = write_fake_agy_wrapper(
        tmp_path / "fake_bin",
        '''import json, os, sys
args = sys.argv[1:]
schema = {}
prompt = ""
for i, a in enumerate(args):
    if a == "--json-schema" and i + 1 < len(args):
        raw_arg = args[i + 1]
        if os.path.isfile(raw_arg):
            with open(raw_arg, encoding="utf-8") as fh:
                schema = json.load(fh)
        else:
            schema = json.loads(raw_arg)
    elif a.startswith("--print="):
        prompt = a[len("--print="):]
if not prompt and not sys.stdin.isatty():
    prompt = sys.stdin.read()
title = schema.get("title", "")
if "TableRerankResult" in title:
    assignments = []
    for ln in prompt.splitlines():
        s = ln.strip()
        if s.startswith("{"):
            obj = json.loads(s)
            for col_item in obj.get("columns", []):
                assignments.append({
                    "column_name": col_item["column_name"],
                    "table_id": col_item.get("table_id") or "t",
                    "signature_id": col_item.get("signature_id"),
                    "selected_index": None,
                    "abstain": True,
                    "confidence": 0.0,
                    "rationale": "Deterministic rerank abstain",
                })
    payload = {"assignments": assignments}
else:
    payload = {
        "proposed_ops": [{
            "op_type": "AddConcept",
            "concept_uri": "urn:ibor:PortfolioSleeve",
            "concept_name": "PortfolioSleeve",
            "description": "Portfolio sleeve entity.",
            "key_authority_tier": "TIER_2_ENTERPRISE_SOR",
        }],
        "clarification_questions": [],
        "staged_candidate_ids": [],
        "summary": "Done",
    }
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(payload)}}))
''',
    )
    monkeypatch.setenv("OPENDV_AGY_CLI_BIN", str(fake_agy))

    for pid in ("cli-loc-ok", "cli-loc-all"):
        assert runner.invoke(
            app, ["--json", "project", "init", "--project", pid, "--namespace", "ibor"]
        ).exit_code == 0
        assert runner.invoke(
            app, ["--json", "source", "attach", "--project", pid, "--kind", "csv", "--uri", str(csv_path)]
        ).exit_code == 0

    bad_sc = runner.invoke(
        app,
        ["--json", "ontology", "construct", "--project", "cli-loc-ok", "--steward-control", "bogus"],
    )
    assert bad_sc.exit_code == 2, bad_sc.stdout
    assert json.loads(bad_sc.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value

    for level in ("structural", "off"):
        r_local = runner.invoke(
            app,
            [
                "--json",
                "ontology",
                "construct",
                "--project",
                "cli-loc-ok",
                "--steward-control",
                level,
                "--wait",
            ],
        )
        assert r_local.exit_code == 0, r_local.stdout
        assert json.loads(r_local.stdout)["data"]["status"] == "COMPLETED"

    r_local_all = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "construct",
            "--project",
            "cli-loc-all",
            "--steward-control",
            "all",
            "--wait",
        ],
    )
    assert r_local_all.exit_code == 5, r_local_all.stdout
    assert json.loads(r_local_all.stdout)["data"]["status"] == "HOLD_CHECKPOINTED"

    # 2. Remote --api-url HTTP & CliClient parity over real OpenDVService + loopback server
    high_structural_op = AddConcept(
        concept_uri="urn:ibor:PortfolioSleeve",
        concept_name="PortfolioSleeve",
        description="Portfolio sleeve entity.",
        key_authority_tier="TIER_2_ENTERPRISE_SOR",
    )
    harness = DeterministicMockHarness(
        selector=lambda _req: MockTurnScript(
            structured_output={
                "proposed_ops": [high_structural_op.model_dump(mode="json")],
                "clarification_questions": [],
                "staged_candidate_ids": [],
                "summary": "Done.",
            }
        )
    )
    svc = OpenDVService(
        ws,
        state_dir=state_dir / "opendv-http",
        harness=harness,
        keyring_backend=InMemoryKeyringBackend(),
    )
    for pid in ("cli-http-ok", "cli-http-all"):
        svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="ibor"))
        svc.attach_source(pid, SourceAttachReq(kind="csv", uri_or_filename=str(csv_path)))

    with run_loopback_api_server(svc) as base_url:
        for level in ("structural", "off"):
            r_remote = runner.invoke(
                app,
                [
                    "--api-url",
                    base_url,
                    "--json",
                    "ontology",
                    "construct",
                    "--project",
                    "cli-http-ok",
                    "--steward-control",
                    level,
                    "--wait",
                ],
            )
            assert r_remote.exit_code == 0, r_remote.stdout
            assert json.loads(r_remote.stdout)["data"]["status"] == "COMPLETED"

        r_remote_all = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "ontology",
                "construct",
                "--project",
                "cli-http-all",
                "--steward-control",
                "all",
                "--wait",
            ],
        )
        assert r_remote_all.exit_code == 5, r_remote_all.stdout
        assert json.loads(r_remote_all.stdout)["data"]["status"] == "HOLD_CHECKPOINTED"

        r_ground_remote = runner.invoke(
            app,
            [
                "--api-url",
                base_url,
                "--json",
                "ontology",
                "ground",
                "--doc",
                pdf_copy.name,
                "--approved-scan-pages",
                f"{pdf_copy.name}:4",
            ],
        )
        assert r_ground_remote.exit_code == 0, r_ground_remote.stdout
        assert json.loads(r_ground_remote.stdout)["data"]["documents"][0]["unapproved_scan_pages"] == []

        client = CliClient(CliGlobalOptions(api_url=base_url, json_mode=True), workspace_root=ws)
        try:
            g_resp = client.ground_ontology(
                OntologyGroundReq(
                    doc_paths=[pdf_copy.name],
                    approved_scan_pages={pdf_copy.name: [4]},
                )
            )
            assert g_resp.documents[0].unapproved_scan_pages == []
        finally:
            client.close()


def test_cli_mode1_ontology_docs_query_terms_waivers_and_spec_enrichment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mode-1 `ontology docs`, `--query-terms`, `--ontology-waivers`, and `spec --part enrichment`."""
    ws, _ = _setup_env(tmp_path, monkeypatch)
    runner = CliRunner()
    app = build_cli_app()

    # 1. `ontology spec --part enrichment` exposes Phase-1 DTO schemas cleanly
    r_spec = runner.invoke(app, ["--json", "ontology", "spec", "--part", "enrichment"])
    assert r_spec.exit_code == 0, r_spec.stdout
    schemas = json.loads(r_spec.stdout)["data"]["schemas"]
    assert {
        "EnrichmentDeltaBatch",
        "StructuredEnrichmentPacket",
        "EnrichmentProjectionResult",
        "DocumentBrowseResp",
    }.issubset(schemas)

    # 2. `ontology docs {sections, search, read}` via `--doc` and cached `--ir` (with --redact PII segmentation)
    note = ws / "notes.md"
    note.write_text(
        "# Telemetry Rules\n\nSpindle vibration alerts trigger at 4.5 mm/s. "
        "Reported by Alice alice@example.com for shift lead.\n",
        encoding="utf-8",
    )
    ir_path = ws / "notes_ir.json"
    r_parse = runner.invoke(
        app, ["--json", "parse", "extract", str(note), "--redact", "--out", str(ir_path)]
    )
    assert r_parse.exit_code == 0, r_parse.stdout

    r_sec = runner.invoke(app, ["--json", "ontology", "docs", "sections", "--doc", str(note)])
    assert r_sec.exit_code == 0, r_sec.stdout
    sec_data = json.loads(r_sec.stdout)["data"]
    assert sec_data["sections"]
    sec_key = sec_data["sections"][0]["section_key"]

    r_search = runner.invoke(
        app,
        ["--json", "ontology", "docs", "search", "--ir", str(ir_path), "--query", "spindle vibration"],
    )
    assert r_search.exit_code == 0, r_search.stdout
    hits = json.loads(r_search.stdout)["data"]["hits"]
    assert hits
    assert "alice@example.com" not in hits[0]["text_sanitized"]
    assert "<MASKED_PII>" not in hits[0]["text_sanitized"]

    r_read = runner.invoke(
        app,
        ["--json", "ontology", "docs", "read", "--ir", str(ir_path), "--section", sec_key],
    )
    assert r_read.exit_code == 0, r_read.stdout
    assert json.loads(r_read.stdout)["data"]["hits"]

    # Cursor, --api-url, and mutually exclusive --doc/--ir guards
    r_bad_cursor = runner.invoke(
        app, ["--json", "ontology", "docs", "sections", "--doc", str(note), "--cursor", "-1"]
    )
    assert r_bad_cursor.exit_code != 0
    r_remote = runner.invoke(
        app,
        ["--api-url", "http://127.0.0.1:9999", "--json", "ontology", "docs", "sections", "--doc", str(note)],
    )
    assert r_remote.exit_code != 0
    r_both = runner.invoke(
        app,
        ["--json", "ontology", "docs", "sections", "--doc", str(note), "--ir", str(ir_path)],
    )
    assert r_both.exit_code != 0

    # 3. `ontology ground --query-terms` validation + execution
    prof_path = _write_benchmark_profile(ws)
    r_qt = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--doc",
            str(note),
            "--query-terms",
            "spindle vibration",
        ],
    )
    assert r_qt.exit_code == 0, r_qt.stdout
    r_qt_bad = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "ground",
            "--profile",
            str(prof_path),
            "--emit-rerank-packets",
            str(ws / "pkts.json"),
            "--query-terms",
            "bad",
        ],
    )
    assert r_qt_bad.exit_code != 0

    # 4. `ontology project --ontology-waivers` rejects bare lists
    bad_waivers = ws / "bad_waivers.yaml"
    bad_waivers.write_text("- waiver_id: w1\n  rule_id: ONT-AP-003\n", encoding="utf-8")
    enr_batch_path = ws / "enr_batch.json"
    enr_batch_path.write_text(EnrichmentDeltaBatch().model_dump_json(), encoding="utf-8")
    r_bad_w = runner.invoke(
        app,
        [
            "--json",
            "ontology",
            "project",
            "--profile",
            str(prof_path),
            "--doc",
            str(note),
            "--enrichment-deltas",
            str(enr_batch_path),
            "--ontology-waivers",
            str(bad_waivers),
        ],
    )
    assert r_bad_w.exit_code != 0
    assert json.loads(r_bad_w.stdout)["error_code"] == ErrorCode.SYNTAX_INVALID_ARGUMENT.value
