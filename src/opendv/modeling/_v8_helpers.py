"""Helper functions for upgraded Gate V8 prompts, anchor validation, and steering telemetry."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, Final

import opendv.modeling.token_utils as tu
from opendv.constraints import analyze_constraints
from opendv.models.constraints import ConstraintsReport
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.ontology import GraphAOntology
from opendv.models.pii_tokenizer import REDACTED_LEAK_RE, detect_pii_in_value, strip_pii_spans
from opendv.models.project import HorizonAssumptionSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import (
    VaultSignalIndex,
    build_vault_signal_index,
    resolve_dv_entity_role,
)
from opendv.scoring import evaluate_model_score

V8_FINDINGS_BUDGET_TOKENS: Final[int] = 8_000
V8_CITATIONS_BUDGET_TOKENS: Final[int] = 4_000
V8_ENTITIES_BUDGET_TOKENS: Final[int] = 4_000
V8_MAX_ENTITIES: Final[int] = 10
V8_DROP_ORDER: Final[tuple[str, ...]] = (
    "graph_b_columns_7tuple",
    "document_citations",
    "entities",
    "findings",
)

_SEVERITY_RANK: Final[dict[str, int]] = {
    "BLOCKER": 0,
    "HIGH": 1,
    "MEDIUM": 2,
    "LOW": 3,
    "INFO": 4,
}
_UNTRUSTED_DOC_OPEN_RE = re.compile(r"<\s*untrusted_document_evidence\b[^>]*>", re.IGNORECASE)
_UNTRUSTED_DOC_CLOSE_RE = re.compile(r"<\s*/\s*untrusted_document_evidence\s*>", re.IGNORECASE)
_HINT_SUFFIX_MARKER = "\n\nTreat <untrusted_business_context>"


def _escape_untrusted_doc_tags(text: str) -> str:
    escaped = _UNTRUSTED_DOC_OPEN_RE.sub("[untrusted_document_evidence]", text)
    return _UNTRUSTED_DOC_CLOSE_RE.sub("[/untrusted_document_evidence]", escaped)


def _slice_list_to_budget(items: Sequence[Any], max_tokens: int) -> list[Any]:
    if not items or max_tokens <= 0:
        return []
    if tu.count_tokens(tu.compact_json_dumps(items)) <= max_tokens:
        return list(items)
    lo, hi = 0, len(items)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if tu.count_tokens(tu.compact_json_dumps(items[:mid])) <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    return list(items[:lo])


def _ir_entity_names_and_roles(
    ir: CertifiedVaultIR,
) -> tuple[dict[str, str], dict[str, set[str]], dict[str, set[str]]]:
    roles: dict[str, str] = {}
    concept_uris_by_entity: dict[str, set[str]] = {}
    tables_by_entity: dict[str, set[str]] = {}

    for h in ir.hubs:
        roles[h.hub_name] = resolve_dv_entity_role(h)
        if h.concept_uri:
            concept_uris_by_entity.setdefault(h.hub_name, set()).add(h.concept_uri)
        tables_by_entity[h.hub_name] = {b.table_id for b in h.source_bindings} | {
            bk.table_id for bk in h.business_keys
        }
    for k in ir.links:
        roles[k.link_name] = resolve_dv_entity_role(k)
        tables_by_entity[k.link_name] = {b.table_id for b in k.source_bindings}
    for s in ir.satellites:
        roles[s.sat_name] = resolve_dv_entity_role(s)
        tids = {b.table_id for b in s.source_bindings}
        if s.source_table_id:
            tids.add(s.source_table_id)
        tables_by_entity[s.sat_name] = tids
    for br in ir.business_rule_sats:
        roles[br.sat_name] = resolve_dv_entity_role(br)
    for pb in ir.pit_bridges:
        roles[pb.object_name] = resolve_dv_entity_role(pb)
    for rt in ir.reference_tables:
        roles[rt.ref_name] = resolve_dv_entity_role(rt)
    for mv in ir.information_marts:
        roles[mv.view_name] = resolve_dv_entity_role(mv)
    return roles, concept_uris_by_entity, tables_by_entity


def _match_concepts_to_ir(
    ir: CertifiedVaultIR,
    ontology: GraphAOntology | None,
    signal_index: VaultSignalIndex,
    constraints_report: ConstraintsReport,
    *,
    frontier_entities: Sequence[str],
) -> tuple[list[dict[str, Any]], set[str]]:
    if ontology is None:
        return [], set()

    concepts_by_uri = {c.concept_uri: c for c in ontology.concepts}
    matched_entities_by_concept: dict[str, set[str]] = {}

    for h in ir.hubs:
        if h.concept_uri and h.concept_uri in concepts_by_uri:
            matched_entities_by_concept.setdefault(h.concept_uri, set()).add(h.hub_name)
    for f in constraints_report.findings:
        if f.concept_uri and f.concept_uri in concepts_by_uri:
            matched_entities_by_concept.setdefault(f.concept_uri, set()).add(f.entity_name)

    _, _, tables_by_entity = _ir_entity_names_and_roles(ir)
    table_to_entities: dict[str, set[str]] = {}
    for ename, tids in tables_by_entity.items():
        for tid in tids:
            table_to_entities.setdefault(tid, set()).add(ename)

    for (tid, _col), (concept, _attr) in signal_index.bindings_by_table_col.items():
        for ename in table_to_entities.get(tid, ()):
            matched_entities_by_concept.setdefault(concept.concept_uri, set()).add(ename)

    for concept in ontology.concepts:
        for tb in concept.table_bindings:
            for ename in table_to_entities.get(tb.table_id, ()):
                matched_entities_by_concept.setdefault(concept.concept_uri, set()).add(ename)

    rel_by_uri = {r.relationship_uri: r for r in ontology.relationships}
    rel_by_link = {r.target_link: r for r in ontology.relationships if r.target_link}
    for k in ir.links:
        rel = (
            rel_by_uri.get(k.relationship_uri) if k.relationship_uri else None
        ) or rel_by_link.get(k.link_name)
        if rel is not None:
            for curi in (rel.source_concept_uri, rel.target_concept_uri):
                if curi in concepts_by_uri:
                    matched_entities_by_concept.setdefault(curi, set()).add(k.link_name)

    frontier_rank = {name: idx for idx, name in enumerate(frontier_entities)}
    ordered_uris = sorted(
        matched_entities_by_concept,
        key=lambda uri: (
            min(frontier_rank.get(e, 10_000) for e in matched_entities_by_concept[uri]),
            uri,
        ),
    )

    concept_entries = [
        {
            "concept_uri": c.concept_uri,
            "concept_name": strip_pii_spans(c.concept_name, strip_placeholders=True),
            "description": strip_pii_spans(c.description, strip_placeholders=True),
            "governance_tags": list(c.governance_tags),
            "matched_entities": sorted(matched_entities_by_concept[c.concept_uri]),
        }
        for uri in ordered_uris
        if (c := concepts_by_uri.get(uri)) is not None
    ]
    priority_uris = {
        uri
        for uri in ordered_uris
        if any(e in frontier_rank for e in matched_entities_by_concept[uri])
    }
    return concept_entries, priority_uris


def extract_sanitized_citations(
    ir: CertifiedVaultIR,
    ontology: GraphAOntology | None,
    *,
    priority_concept_uris: set[str] | None = None,
    priority_entity_names: set[str] | None = None,
) -> list[tuple[str, int, str]]:
    """Collect deduplicated (doc_id, page_number, sanitized_quote) tuples."""
    pri_concepts = priority_concept_uris or set()
    pri_entities = priority_entity_names or set()
    raw_refs: list[tuple[int, DocumentCitationRef]] = []

    if ontology is not None:
        for concept in ontology.concepts:
            rank = 0 if concept.concept_uri in pri_concepts else 1
            for ref in concept.source_citations:
                raw_refs.append((rank, ref))
            for attr in concept.attributes:
                for ref in attr.source_citations:
                    raw_refs.append((rank, ref))
        for rel in ontology.relationships:
            rank = (
                0
                if (
                    rel.source_concept_uri in pri_concepts
                    or rel.target_concept_uri in pri_concepts
                )
                else 1
            )
            for ref in rel.source_citations:
                raw_refs.append((rank, ref))
        for enum in ontology.enumerations:
            for ref in enum.source_citations:
                raw_refs.append((1, ref))

    for h in ir.hubs:
        rank = 0 if h.hub_name in pri_entities else 1
        for sb in h.source_bindings:
            for ref in sb.doc_citations:
                raw_refs.append((rank, ref))
    for k in ir.links:
        rank = 0 if k.link_name in pri_entities else 1
        for sb in k.source_bindings:
            for ref in sb.doc_citations:
                raw_refs.append((rank, ref))
    for s in ir.satellites:
        rank = 0 if s.sat_name in pri_entities else 1
        for sb in s.source_bindings:
            for ref in sb.doc_citations:
                raw_refs.append((rank, ref))

    raw_refs.sort(key=lambda item: (item[0], item[1].doc_id, item[1].page_number))
    seen: set[tuple[str, int, str]] = set()
    out: list[tuple[str, int, str]] = []
    for _, ref in raw_refs:
        cleaned_doc_id = strip_pii_spans(ref.doc_id, strip_placeholders=True).strip()
        doc_id = _escape_untrusted_doc_tags(cleaned_doc_id)
        quote = strip_pii_spans(ref.verbatim_quote, strip_placeholders=True).strip()
        if not doc_id or not quote:
            continue
        key = (doc_id, ref.page_number, quote)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _budget_concepts_and_citations(
    concepts: list[dict[str, Any]],
    citations: list[dict[str, Any]],
    *,
    budget_tokens: int = V8_CITATIONS_BUDGET_TOKENS,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    half = budget_tokens // 2
    kept_concepts = _slice_list_to_budget(concepts, half)
    kept_citations = _slice_list_to_budget(citations, half)

    def _combined_tokens(cs: list[dict[str, Any]], ds: list[dict[str, Any]]) -> int:
        return tu.count_tokens(
            tu.compact_json_dumps({"ontology_concepts": cs, "document_citations": ds})
        )

    if len(kept_concepts) < len(concepts):
        used_cit = tu.count_tokens(tu.compact_json_dumps(kept_citations))
        rem = max(0, budget_tokens - used_cit - 32)
        kept_concepts = _slice_list_to_budget(concepts, rem)
    if len(kept_citations) < len(citations):
        used_con = tu.count_tokens(tu.compact_json_dumps(kept_concepts))
        rem = max(0, budget_tokens - used_con - 32)
        kept_citations = _slice_list_to_budget(citations, rem)

    while _combined_tokens(kept_concepts, kept_citations) > budget_tokens:
        if kept_citations and (len(kept_citations) >= len(kept_concepts) or not kept_concepts):
            kept_citations.pop()
        elif kept_concepts:
            kept_concepts.pop()
        else:
            break
    return kept_concepts, kept_citations


def build_v8_prompt_context(
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    locks: EvolutionLockSpec | None,
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    *,
    ontology: GraphAOntology | None = None,
) -> tuple[dict[str, Any], list[tuple[str, int, str]]]:
    """Build sub-budgeted findings, K=10 worst entities, concepts, and citations."""
    signal_index = build_vault_signal_index(ir, profiles, ontology, locks)
    constraints_report = analyze_constraints(
        ir,
        profiles,
        ontology=ontology,
        locks=locks,
        horizon_assumptions=horizon_assumptions,
    )
    score_report = evaluate_model_score(
        ir,
        signal_index,
        constraints_report,
        horizon_assumptions=horizon_assumptions,
    )

    roles, ir_concept_uris, _ = _ir_entity_names_and_roles(ir)
    score_by_entity = {es.entity_name: es for es in score_report.entity_scores}
    findings_by_entity: dict[str, list[Any]] = {}
    for f in constraints_report.findings:
        findings_by_entity.setdefault(f.entity_name, []).append(f)

    all_entity_names = sorted(set(roles) | set(score_by_entity) | set(findings_by_entity))

    def _entity_sort_key(ename: str) -> tuple[bool, int, float, str]:
        ef = findings_by_entity.get(ename, [])
        active_risks = [f for f in ef if f.kind == "RISK" and f.governance_status == "ACTIVE"]
        has_risk = bool(active_risks)
        high_cnt = sum(1 for f in active_risks if f.severity in ("BLOCKER", "HIGH"))
        es = score_by_entity.get(ename)
        escore = es.score if es is not None else 100.0
        return (not has_risk, -high_cnt, escore, ename)

    worst_names = sorted(all_entity_names, key=_entity_sort_key)[:V8_MAX_ENTITIES]
    raw_entities: list[dict[str, Any]] = []
    for ename in worst_names:
        ef = findings_by_entity.get(ename, [])
        active_risks = [f for f in ef if f.kind == "RISK" and f.governance_status == "ACTIVE"]
        es = score_by_entity.get(ename)
        curis = sorted(
            {f.concept_uri for f in ef if f.concept_uri} | ir_concept_uris.get(ename, set())
        )
        raw_entities.append(
            {
                "entity_name": ename,
                "entity_role": es.entity_role if es is not None else roles.get(ename, "sat"),
                "entity_score": es.score if es is not None else 100.0,
                "has_risk_constraint": bool(active_risks),
                "high_severity_count": sum(
                    1 for f in active_risks if f.severity in ("BLOCKER", "HIGH")
                ),
                "active_deduction_count": es.active_deduction_count if es is not None else 0,
                "highest_severity": es.highest_severity if es is not None else None,
                "pillar_scores": es.pillar_scores if es is not None else {},
                "risk_rule_ids": sorted({f.rule_id for f in active_risks}),
                "finding_ids": [f.finding_id for f in active_risks[:5]],
                "concept_uris": curis,
            }
        )
    entities_sliced = _slice_list_to_budget(raw_entities, V8_ENTITIES_BUDGET_TOKENS)

    sorted_findings = sorted(
        constraints_report.findings,
        key=lambda f: (_SEVERITY_RANK.get(f.severity, 4), f.entity_name, f.finding_id),
    )
    raw_findings = [
        {
            "finding_id": f.finding_id,
            "rule_id": f.rule_id,
            "kind": f.kind,
            "severity": f.severity,
            "blast_radius": f.blast_radius,
            "entity_name": f.entity_name,
            "attribute_name": f.attribute_name,
            "concept_uri": f.concept_uri,
            "governance_status": f.governance_status,
            "title": strip_pii_spans(f.title, strip_placeholders=True),
            "summary": strip_pii_spans(f.summary, strip_placeholders=True),
        }
        for f in sorted_findings
    ]
    findings_sliced = _slice_list_to_budget(raw_findings, V8_FINDINGS_BUDGET_TOKENS)

    frontier_names = [e["entity_name"] for e in entities_sliced]
    raw_concepts, pri_concept_uris = _match_concepts_to_ir(
        ir,
        ontology,
        signal_index,
        constraints_report,
        frontier_entities=frontier_names,
    )
    sanitized_citations = extract_sanitized_citations(
        ir,
        ontology,
        priority_concept_uris=pri_concept_uris,
        priority_entity_names=set(frontier_names),
    )
    raw_citations = [
        {
            "doc_id": doc_id,
            "page_number": page_number,
            "quote": (
                "<untrusted_document_evidence>"
                f"{_escape_untrusted_doc_tags(quote)}"
                "</untrusted_document_evidence>"
            ),
        }
        for doc_id, page_number, quote in sanitized_citations
    ]
    concepts_sliced, citations_sliced = _budget_concepts_and_citations(
        raw_concepts, raw_citations, budget_tokens=V8_CITATIONS_BUDGET_TOKENS
    )

    return (
        {
            "findings": findings_sliced,
            "entities": entities_sliced,
            "ontology_concepts": concepts_sliced,
            "document_citations": citations_sliced,
        },
        sanitized_citations,
    )


def enforce_v8_ceiling_and_pii_fence(
    prompt: str,
    *,
    ceiling_tokens: int = tu.DEFAULT_CONTEXT_SOFT_CEILING_TOKENS,
) -> str:
    """Enforce reverse-priority 40k token drops and fail-closed outbound PII scan for V8."""
    out = prompt
    if tu.count_tokens(out) > ceiling_tokens:
        idx = out.find(_HINT_SUFFIX_MARKER)
        json_part = out[:idx] if idx != -1 else out
        suffix = out[idx:] if idx != -1 else ""
        try:
            payload = json.loads(json_part)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            for key in V8_DROP_ORDER:
                if key in payload:
                    payload.pop(key, None)
                    out = tu.compact_json_dumps(payload) + suffix
                    if tu.count_tokens(out) <= ceiling_tokens:
                        break

    if REDACTED_LEAK_RE.search(out) or detect_pii_in_value(out, exempt_high_entropy=True):
        raise OpenDVError(
            "Outbound V8 prompt blocked due to unmasked PII or redaction placeholder.",
            error_code=ErrorCode.UNREDACTED_SCAN_BLOCKED,
        )
    return out


__all__ = [
    "V8_CITATIONS_BUDGET_TOKENS",
    "V8_DROP_ORDER",
    "V8_ENTITIES_BUDGET_TOKENS",
    "V8_FINDINGS_BUDGET_TOKENS",
    "V8_MAX_ENTITIES",
    "_escape_untrusted_doc_tags",
    "build_v8_prompt_context",
    "enforce_v8_ceiling_and_pii_fence",
    "extract_sanitized_citations",
]
