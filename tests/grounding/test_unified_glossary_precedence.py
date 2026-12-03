"""Regression tests for unified glossary resolution across structured and unstructured paths."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from opendv.grounding.kernel import CompositeKnowledgeSource, OverlayKnowledgeSource
from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.providers.glossary.loader import load_glossary
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models.document_ir import SourceBlob
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    TableEvidence,
)
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.project import DomainMode, ProjectSettingsPatchReq, RevisionMetadata
from opendv.models.wire_dtos_discovery import ProjectInitReq
from opendv.service import OpenDVService, ParsingService
from opendv.service.workflows._ontology_knowledge_ctx import (
    build_project_knowledge_source,
    build_reference_knowledge_source,
)
from opendv.service.workflows._receipt_verification import collect_active_glossary_digests

_PROJECT_GLOSSARY_YAML = """
version: 1
terms:
  nav_signoff:
    label: Net Asset Value Signoff
    definition: Daily custody valuation signoff workflow for fund NAV.
    aliases:
      - Custody NAV Signoff
    kind: event
"""

_PINNED_GLOSSARY_YAML = """
version: 1
terms:
  widget_batch:
    label: Widget Batch Lot
    definition: Discrete manufacturing wafer inspection batch lot identifier.
    aliases:
      - Wafer Lot
      - Batch Lot ID
    kind: entity
"""


def _make_service(tmp_path: Path) -> OpenDVService:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return OpenDVService(ws, state_dir=tmp_path / "state")


def _pin_glossary(
    svc: OpenDVService,
    project_id: str,
    yaml_text: str,
    *,
    rev_key: str | None = None,
    provenance: str = "local_steward_pinned",
) -> PinnedGlossaryRevision:
    from opendv.service._glossary_store import (
        list_pinned_glossary_envelopes,
        next_pinned_glossary_key,
        save_pinned_glossary,
    )

    existing_pins = list_pinned_glossary_envelopes(svc.project_service, project_id)
    next_key, parent_rev_id, parent_sha = next_pinned_glossary_key(existing_pins)
    loaded = load_glossary(glossary_text=yaml_text)
    pin = PinnedGlossaryRevision(
        rev_key=rev_key or next_key,
        glossary_sha256=loaded.sha256,
        parent_sha256=parent_sha,
        approved_by="steward",
        approved_at_utc=datetime.now(tz=UTC).isoformat(),
        provenance=provenance,  # type: ignore[arg-type]
        yaml_text=yaml_text,
        term_count=len(loaded.document.terms),
    )
    save_pinned_glossary(
        svc.project_service,
        project_id,
        pin,
        parent_rev_id=parent_rev_id,
        metadata=RevisionMetadata(actor="human", reason="test_pin"),
    )
    return pin


def _assert_no_fibo_leakage(src: OverlayKnowledgeSource | GlossaryKnowledgeSource | object) -> None:
    hits = src.recall_by_text("legal entity identifier", top_k=10)  # type: ignore[attr-defined]
    assert all(not h.entry_id.startswith("https://spec.edmcouncil.org/fibo") for h in hits)
    sample_fibo = FiboKnowledgeSource().recall_by_text("legal entity identifier", top_k=1)[0].entry_id
    assert src.get_item(sample_fibo) is None  # type: ignore[attr-defined]


def test_pinned_glossary_precedence_and_project_glossary_fallback(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.init_project(ProjectInitReq(project_id="prec-p", domain_namespace="ops", domain_mode="arbitrary"))

    # Without any glossary in arbitrary mode -> empty GlossaryKnowledgeSource, never FIBO.
    empty_ref = build_reference_knowledge_source(svc.project_service, "prec-p")
    assert isinstance(empty_ref, GlossaryKnowledgeSource)
    _assert_no_fibo_leakage(empty_ref)

    # Set project_glossary -> fallback resolves it.
    svc.update_project_settings(
        "prec-p",
        ProjectSettingsPatchReq(glossary_yaml=_PROJECT_GLOSSARY_YAML),
    )
    fallback_ref = build_reference_knowledge_source(svc.project_service, "prec-p")
    assert isinstance(fallback_ref, GlossaryKnowledgeSource)
    assert fallback_ref.get_item("urn:opendv:glossary:nav_signoff") is not None
    assert fallback_ref.get_item("urn:opendv:glossary:widget_batch") is None

    # Pin pinned_glossary -> overrides project_glossary in both ref and project overlay.
    _pin_glossary(svc, "prec-p", _PINNED_GLOSSARY_YAML)
    pinned_ref = build_reference_knowledge_source(svc.project_service, "prec-p")
    assert isinstance(pinned_ref, GlossaryKnowledgeSource)
    assert pinned_ref.get_item("urn:opendv:glossary:widget_batch") is not None
    assert pinned_ref.get_item("urn:opendv:glossary:nav_signoff") is None

    proj_overlay = build_project_knowledge_source(svc.project_service, "prec-p")
    assert isinstance(proj_overlay, OverlayKnowledgeSource)
    assert proj_overlay.get_item("urn:opendv:glossary:widget_batch") is not None
    assert proj_overlay.get_item("urn:opendv:glossary:nav_signoff") is None
    _assert_no_fibo_leakage(proj_overlay)


def test_domain_mode_arbitrary_and_glossary_never_compose_fibo_structured_or_unstructured(
    tmp_path: Path,
) -> None:
    md_file = tmp_path / "notes.md"
    md_file.write_text(
        "# Manufacturing Guide\n\nLegal Entity Identifier and Widget Batch Lot tracking.\n",
        encoding="utf-8",
    )
    ir = ParsingService(workspace_root=tmp_path).parse_document(
        SourceBlob.from_path(md_file),
        sink_class="LOCAL_HUMAN_IO",
        redaction="off",
    )
    doc_in = DocumentGroundingInput(doc_id="doc-1", filename="notes.md", parsed_ir=ir)
    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="wafer_lots",
                columns=[
                    ColumnEvidence(
                        column_name="legal_entity_identifier",
                        data_type="VARCHAR(64)",
                        sample_values=["5493001KJTIIGC8Y1R12"],
                    ),
                    ColumnEvidence(
                        column_name="wafer_lot",
                        data_type="VARCHAR(64)",
                        sample_values=["LOT-001", "LOT-002"],
                    ),
                ],
            )
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="unit test"),
    )

    for idx, mode in enumerate(("arbitrary", "glossary")):
        pid = f"mode-{mode}-{idx}"
        svc = _make_service(tmp_path / pid)
        dmode: DomainMode = mode  # type: ignore[assignment]
        svc.init_project(ProjectInitReq(project_id=pid, domain_namespace="mfg", domain_mode=dmode))
        svc.update_project_settings(pid, ProjectSettingsPatchReq(glossary_yaml=_PROJECT_GLOSSARY_YAML))
        _pin_glossary(svc, pid, _PINNED_GLOSSARY_YAML)

        ref_src = build_reference_knowledge_source(svc.project_service, pid)
        assert isinstance(ref_src, GlossaryKnowledgeSource)
        _assert_no_fibo_leakage(ref_src)

        proj_src = build_project_knowledge_source(svc.project_service, pid)
        _assert_no_fibo_leakage(proj_src)

        col_engine = ColumnGroundingEngine(proj_src)
        col_resp = col_engine.finalize(req, col_engine.ground_symbolic(req))
        for tbl in col_resp.tables:
            for col in tbl.columns:
                for ch in col.choices:
                    assert "edmcouncil.org/fibo" not in ch.entry_id

        doc_results = UnstructuredGroundingEngine(proj_src).ground([doc_in], max_choices=5)
        assert len(doc_results) == 1
        for m in doc_results[0].mentions:
            for ch in m.choices:
                assert "edmcouncil.org/fibo" not in ch.entry_id


def test_domain_mode_fibo_composites_active_glossary_and_fibo(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.init_project(ProjectInitReq(project_id="fibo-p", domain_namespace="fin", domain_mode="fibo"))

    # Default FIBO without glossary -> FiboKnowledgeSource
    bare_ref = build_reference_knowledge_source(svc.project_service, "fibo-p")
    assert isinstance(bare_ref, FiboKnowledgeSource)
    fibo_uri = bare_ref.recall_by_text("legal entity identifier", top_k=1)[0].entry_id

    # With project_glossary -> CompositeKnowledgeSource([gloss, fibo])
    svc.update_project_settings(
        "fibo-p",
        ProjectSettingsPatchReq(glossary_yaml=_PROJECT_GLOSSARY_YAML),
    )
    comp_proj = build_reference_knowledge_source(svc.project_service, "fibo-p")
    assert isinstance(comp_proj, CompositeKnowledgeSource)
    assert comp_proj.get_item("urn:opendv:glossary:nav_signoff") is not None
    assert comp_proj.get_item(fibo_uri) is not None

    # Pin pinned_glossary -> CompositeKnowledgeSource([pinned_gloss, fibo]) overriding project_glossary
    _pin_glossary(svc, "fibo-p", _PINNED_GLOSSARY_YAML)
    comp_pinned = build_reference_knowledge_source(svc.project_service, "fibo-p")
    assert isinstance(comp_pinned, CompositeKnowledgeSource)
    assert comp_pinned.get_item("urn:opendv:glossary:widget_batch") is not None
    assert comp_pinned.get_item("urn:opendv:glossary:nav_signoff") is None
    assert comp_pinned.get_item(fibo_uri) is not None


def test_collect_active_glossary_digests_precedence_and_provenance(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    svc.init_project(ProjectInitReq(project_id="dig-p", domain_namespace="fin", domain_mode="fibo"))

    assert collect_active_glossary_digests(svc.project_service, "dig-p") == frozenset()

    proj_sha = load_glossary(glossary_text=_PROJECT_GLOSSARY_YAML).sha256.lower()
    svc.update_project_settings("dig-p", ProjectSettingsPatchReq(glossary_yaml=_PROJECT_GLOSSARY_YAML))
    assert collect_active_glossary_digests(svc.project_service, "dig-p") == frozenset({proj_sha})

    # Unverified imported pin supersedes earlier settings pin on the same timeline
    _pin_glossary(
        svc,
        "dig-p",
        _PINNED_GLOSSARY_YAML,
        provenance="imported_unverified",
    )
    assert collect_active_glossary_digests(svc.project_service, "dig-p") == frozenset()

    # Confirmed local pin supersedes prior revision
    pin_sha = _pin_glossary(
        svc,
        "dig-p",
        _PINNED_GLOSSARY_YAML,
        provenance="local_steward_pinned",
    ).glossary_sha256.lower()
    assert collect_active_glossary_digests(svc.project_service, "dig-p") == frozenset({pin_sha})
    hist = collect_active_glossary_digests(svc.project_service, "dig-p", include_historical=True)
    assert hist == frozenset({pin_sha, proj_sha})


def test_has_pinned_glossary_workflow_distinguishes_settings_supplement_from_bootstrap_pin(
    tmp_path: Path,
) -> None:
    from opendv.service._project_glossary import has_pinned_glossary_workflow

    svc = _make_service(tmp_path)
    svc.init_project(ProjectInitReq(project_id="fibo-s", domain_namespace="fin", domain_mode="fibo"))
    assert has_pinned_glossary_workflow(svc.project_service, "fibo-s", domain_mode="fibo") is False

    # Settings glossary supplement on FIBO mode must not force Phase-B grounding reranker
    svc.update_project_settings(
        "fibo-s", ProjectSettingsPatchReq(glossary_yaml=_PROJECT_GLOSSARY_YAML)
    )
    assert has_pinned_glossary_workflow(svc.project_service, "fibo-s", domain_mode="fibo") is False
    # Arbitrary/glossary domain mode still runs Phase-B grounding when active glossary exists
    assert (
        has_pinned_glossary_workflow(svc.project_service, "fibo-s", domain_mode="arbitrary")
        is True
    )
    # Clearing glossary disables workflow trigger across all modes
    svc.update_project_settings("fibo-s", ProjectSettingsPatchReq(glossary_yaml=None))
    assert (
        has_pinned_glossary_workflow(svc.project_service, "fibo-s", domain_mode="arbitrary")
        is False
    )
    # Formal steward pin triggers Phase-B workflow even in FIBO mode
    _pin_glossary(svc, "fibo-s", _PINNED_GLOSSARY_YAML, provenance="local_steward_pinned")
    assert has_pinned_glossary_workflow(svc.project_service, "fibo-s", domain_mode="fibo") is True
