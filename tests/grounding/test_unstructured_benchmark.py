"""Held-out real-document benchmark for Module 1B UnstructuredGroundingEngine."""

from __future__ import annotations

from pathlib import Path

from opendv.grounding.kernel import CompositeKnowledgeSource
from opendv.grounding.providers.fibo import FiboKnowledgeSource
from opendv.grounding.providers.glossary import GlossaryKnowledgeSource
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import SourceBlob, normalize_page_text
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models._pii_spans import find_pii_spans
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedVaultIR,
    SourceBindingSpec,
)
from opendv.models.wire_dtos_discovery import CitationResolveReq
from opendv.service import ParsingService
from opendv.service.citations import resolve_citation
from opendv.verifier._v4_unstructured import VerifierContext, verify_v4_unstructured

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CUSTODY_PDF = _REPO_ROOT / "data" / "public_am" / "am_custody_and_voting_guide.pdf"
_IRS_DOCX = _REPO_ROOT / "tests" / "parsing" / "fixtures_public" / "irs_soi_21incddocguide.docx"
_STEWARD_MD = _REPO_ROOT / "data" / "public_am" / "am_stewardship_domain_notes.md"

_BENCHMARK_GLOSSARY = """
version: 1
terms:
  stewardship_engagement_case:
    label: StewardshipEngagementCase
    kind: entity
    definition: Formal escalation case opened when an issuer breaches stewardship thresholds.
    aliases:
      - Stewardship Engagement Case
  proxy_ballot:
    label: ProxyBallot
    kind: entity
    definition: Institutional shareholder proxy voting ballot record and rationale.
    aliases:
      - Proxy Ballot
  macro_regime_signal:
    label: MacroRegimeSignal
    kind: entity
    definition: Macro yield curve stress signal used for intraday margin checks.
    aliases:
      - Macro Regime Signal
  intraday_margin_haircut_schedule:
    label: IntradayMarginHaircutSchedule
    kind: entity
    definition: Intraday collateral haircut schedule applied under stress regimes.
    aliases:
      - Intraday Margin Haircut Schedule
  compliance_breach_alert:
    label: ComplianceBreachAlert
    kind: entity
    definition: Mandate breach alert requiring escalation or committee waiver.
"""

_GOLD_CONCEPTS: dict[str, set[str]] = {
    "am_custody_and_voting_guide.pdf": {
        "asset",
        "settlement",
        "issuer",
        "account",
        "legal entity",
        "custodian",
        "cusip",
        "policy",
        "interest",
        "schedule",
    },
    "irs_soi_21incddocguide.docx": {
        "zip code",
        "income",
        "division",
        "service",
        "household",
        "claim",
        "security",
        "employment",
    },
    "am_stewardship_domain_notes.md": {
        "stewardshipengagementcase",
        "issuer",
        "policy",
        "compliancebreachalert",
        "proxyballot",
        "macroregimesignal",
        "intradaymarginhaircutschedule",
        "financialinstrument",
        "security",
        "yield",
        "schedule",
        "collateral",
        "isin",
        "exchange",
    },
}

_GOLD_TABLE_HEADERS = {"VARIABLE NAME", "DESCRIPTION", "VALUE/LINE REFERENCE", "TYPE"}


def _has_pii_or_leak(text: str) -> bool:
    return bool(REDACTED_LEAK_RE.search(text) or find_pii_spans(text))


def test_heldout_multiformat_unstructured_benchmark_metrics(tmp_path: Path) -> None:
    pii_md = tmp_path / "pii_custody.md"
    pii_md.write_text(
        (
            "# Custodian Contact Note\n\n"
            "Contact alice.steward@example.com or 123-45-6789 regarding Issuer "
            "and Settlement Date; ABA 021000021.\n"
        ),
        encoding="utf-8",
    )

    psvc = ParsingService(allowed_roots=[_REPO_ROOT, tmp_path])
    source = CompositeKnowledgeSource(
        [GlossaryKnowledgeSource(glossary_text=_BENCHMARK_GLOSSARY), FiboKnowledgeSource()]
    )
    engine = UnstructuredGroundingEngine(source)

    fixture_paths = [_CUSTODY_PDF, _IRS_DOCX, _STEWARD_MD, pii_md]
    irs_by_doc: dict[str, object] = {}
    inputs: list[DocumentGroundingInput] = []
    for idx, fpath in enumerate(fixture_paths, start=1):
        ir = psvc.parse_document(SourceBlob.from_path(fpath), sink_class="LOCAL_HUMAN_IO", redaction="off")
        doc_id = f"bench-{idx}"
        irs_by_doc[doc_id] = ir
        inputs.append(DocumentGroundingInput(doc_id=doc_id, filename=fpath.name, parsed_ir=ir))

    results = engine.ground(inputs, max_choices=3)
    assert len(results) == 4
    by_name = {r.filename: r for r in results}

    matched_total = 0
    matched_relevant = 0
    gold_total = 0
    gold_recalled = 0
    citation_total = 0
    citation_passed = 0
    pii_leak_count = 0

    for res in results:
        ir = irs_by_doc[res.doc_id]
        page_texts = {p.page_number: p.canonical_text for p in ir.pages}  # type: ignore[attr-defined]
        observed_terms: set[str] = set()
        cits_to_verify: list[DocumentCitationRef] = []

        for m in res.mentions:
            observed_terms.add(m.surface_form.strip().lower())
            if m.choices:
                observed_terms.add(m.choices[0].label.strip().lower())
            cits_to_verify.append(m.citation)
            if res.filename in _GOLD_CONCEPTS and m.status == "MATCHED":
                matched_total += 1
                lbl = m.choices[0].label.lower() if m.choices else ""
                if (
                    m.surface_form.strip().lower() in _GOLD_CONCEPTS[res.filename]
                    or lbl in _GOLD_CONCEPTS[res.filename]
                ):
                    matched_relevant += 1
            for txt in [m.surface_form, m.citation.verbatim_quote, *m.section_heading_path]:
                if _has_pii_or_leak(txt):
                    pii_leak_count += 1

        for t in res.embedded_tables:
            cits_to_verify.append(t.citation)
            texts = [t.citation.verbatim_quote, *t.headers]
            if t.table_caption:
                texts.append(t.table_caption)
            for txt in texts:
                if _has_pii_or_leak(txt):
                    pii_leak_count += 1

        if res.filename in _GOLD_CONCEPTS:
            gold = _GOLD_CONCEPTS[res.filename]
            gold_total += len(gold)
            gold_recalled += len(gold & observed_terms)

        # Gate V4 + resolve_citation verification across every emitted citation
        for cit in cits_to_verify:
            citation_total += 1
            resp = resolve_citation(
                CitationResolveReq(
                    doc_id=cit.doc_id,
                    page_number=cit.page_number,
                    verbatim_quote=cit.verbatim_quote,
                    occurrence=cit.occurrence,
                    content_sha256=cit.content_sha256,
                ),
                parsed_pages=page_texts,
            )
            norm_page = normalize_page_text(page_texts[cit.page_number])
            assert resp.matched and resp.char_start is not None and resp.char_end is not None
            assert norm_page[resp.char_start : resp.char_end] == normalize_page_text(
                cit.verbatim_quote
            )
            citation_passed += 1

        if cits_to_verify:
            vir = CertifiedVaultIR(
                project_id="bench",
                ontology_version="1.0.0",
                wave_number=1,
                hubs=[
                    CertifiedHubSpec(
                        hub_name="hub_benchmark_concept",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        is_planned_concept=True,
                        source_bindings=[
                            SourceBindingSpec(
                                source_id=res.doc_id,
                                table_id=res.doc_id,
                                col_mappings={},
                                doc_citations=cits_to_verify,
                            )
                        ],
                    )
                ],
            )
            diags = verify_v4_unstructured(
                vir,
                VerifierContext(parsed_doc_pages={res.doc_id: page_texts}),
            )
            assert diags == [], diags

    irs_headers = {h for t in by_name[_IRS_DOCX.name].embedded_tables for h in t.headers}
    table_header_recall = len(_GOLD_TABLE_HEADERS & irs_headers) / len(_GOLD_TABLE_HEADERS)
    mention_precision = matched_relevant / max(1, matched_total)
    mention_recall = gold_recalled / max(1, gold_total)
    v4_citation_pass_rate = citation_passed / max(1, citation_total)

    assert matched_total >= 10
    assert mention_precision >= 0.80, f"precision={mention_precision:.3f}"
    assert mention_recall >= 0.70, f"recall={mention_recall:.3f}"
    assert table_header_recall >= 0.80, f"table_header_recall={table_header_recall:.3f}"
    assert v4_citation_pass_rate == 1.0
    assert pii_leak_count == 0
