"""Gate V8 promoted constraint anchor validation and steering score telemetry."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from opendv.constraints import analyze_constraints
from opendv.modeling._v8_helpers import _escape_untrusted_doc_tags, extract_sanitized_citations
from opendv.models.diagnostics import (
    AntiPatternJustification,
    HorizonCriticVerdict,
    PromotedConstraintFinding,
)
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.json_hasher import sha256_jcs
from opendv.models.ontology import GraphAOntology
from opendv.models.project import HorizonAssumptionSpec, OntologyWaiverSpec
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.models.vault_signals import build_vault_signal_index
from opendv.scoring import evaluate_model_score
from opendv.verifier.ports import VerifierReport

V8_MIN_CITATION_NONWS_CHARS: Final[int] = 8


def _norm_ws(text: str) -> str:
    return " ".join(text.split())


def _non_ws_len(text: str) -> int:
    return len(re.sub(r"\s+", "", text))


def validate_v8_promoted_constraints(
    verdict: HorizonCriticVerdict,
    *,
    ir: CertifiedVaultIR,
    profiles: Sequence[SourceProfile],
    locks: EvolutionLockSpec | None,
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    ontology: GraphAOntology | None,
) -> HorizonCriticVerdict:
    """Validate promoted_constraints against active findings, sanitized citations, or ontology."""
    ir_sha = sha256_jcs(ir.model_dump(mode="json"))
    if not verdict.promoted_constraints:
        return verdict.model_copy(update={"evaluated_ir_sha256": ir_sha})

    constraints_report = analyze_constraints(
        ir,
        profiles,
        ontology=ontology,
        locks=locks,
        horizon_assumptions=horizon_assumptions,
    )
    active_finding_ids = {
        f.finding_id for f in constraints_report.findings if f.governance_status == "ACTIVE"
    }
    sanitized_citations = extract_sanitized_citations(ir, ontology)
    citations_by_doc_page: dict[tuple[str, int], list[str]] = {}
    for doc_id, page_no, quote in sanitized_citations:
        if _non_ws_len(quote) >= V8_MIN_CITATION_NONWS_CHARS:
            citations_by_doc_page.setdefault((doc_id, page_no), []).append(quote)

    concepts_by_uri = {c.concept_uri: c for c in ontology.concepts} if ontology is not None else {}
    rels_by_uri = (
        {r.relationship_uri: r for r in ontology.relationships} if ontology is not None else {}
    )
    enum_uris = {e.enum_uri for e in ontology.enumerations} if ontology is not None else set()

    valid: list[PromotedConstraintFinding] = []
    rejected = 0
    for item in verdict.promoted_constraints:
        is_valid = False
        if item.anchor_kind == "finding_id":
            is_valid = item.finding_id in active_finding_ids
        elif item.anchor_kind == "citation":
            if (
                item.citation_doc_id is not None
                and item.citation_page is not None
                and item.citation_quote is not None
            ):
                pq_norm = _norm_ws(item.citation_quote)
                if _non_ws_len(pq_norm) >= V8_MIN_CITATION_NONWS_CHARS:
                    for sq in citations_by_doc_page.get(
                        (item.citation_doc_id, item.citation_page), ()
                    ):
                        sq_norm = _norm_ws(sq)
                        sq_esc = _norm_ws(_escape_untrusted_doc_tags(sq))
                        if pq_norm in sq_norm or pq_norm in sq_esc:
                            is_valid = True
                            break
        elif item.anchor_kind == "ontology_concept":
            if item.concept_uri is not None and item.concept_uri in concepts_by_uri:
                if item.attribute_name is None:
                    is_valid = True
                else:
                    attr_names = {a.name for a in concepts_by_uri[item.concept_uri].attributes}
                    is_valid = item.attribute_name in attr_names
        elif item.anchor_kind == "ontology_relationship":
            if item.relationship_uri is not None and item.relationship_uri in rels_by_uri:
                if item.attribute_name is None:
                    is_valid = True
                else:
                    rel_attrs = {a.name for a in rels_by_uri[item.relationship_uri].link_attributes}
                    is_valid = item.attribute_name in rel_attrs
        elif item.anchor_kind == "ontology_enum":
            is_valid = item.concept_uri is not None and item.concept_uri in enum_uris

        if is_valid:
            valid.append(item)
        else:
            rejected += 1

    return verdict.model_copy(
        update={
            "promoted_constraints": valid,
            "promoted_rejected_count": verdict.promoted_rejected_count + rejected,
            "evaluated_ir_sha256": ir_sha,
        }
    )


def compute_steering_model_score(
    ir: CertifiedVaultIR,
    report: VerifierReport,
    v8_verdict: HorizonCriticVerdict,
    *,
    profiles: Sequence[SourceProfile],
    locks: EvolutionLockSpec | None,
    ontology: GraphAOntology | None,
    justifications: Sequence[AntiPatternJustification],
    ontology_waivers: Sequence[OntologyWaiverSpec],
    horizon_assumptions: Sequence[HorizonAssumptionSpec],
    run_id: str,
) -> float:
    """Compute deterministic overall Vault quality score before/after Bucket-A steering."""
    ir_sha = sha256_jcs(ir.model_dump(mode="json"))
    signal_index = build_vault_signal_index(ir, profiles, ontology, locks)
    constraints_report = analyze_constraints(
        ir,
        profiles,
        ontology=ontology,
        locks=locks,
        justifications=justifications,
        horizon_assumptions=horizon_assumptions,
        v8_run_id=run_id,
        v8_verdict=v8_verdict,
        v8_ir_sha256=ir_sha,
        verifier_diagnostics=report.all_diagnostics,
        has_symbolic_verifier=True,
        prover_matched_sha=False,
    )
    score_report = evaluate_model_score(
        ir,
        signal_index,
        constraints_report,
        report.all_diagnostics,
        prover_report=None,
        justifications=justifications,
        ontology_waivers=ontology_waivers,
        horizon_assumptions=horizon_assumptions,
        v8_summary=constraints_report.horizon_summary,
        has_symbolic_verifier=True,
    )
    return score_report.overall_score


__all__ = [
    "V8_MIN_CITATION_NONWS_CHARS",
    "compute_steering_model_score",
    "validate_v8_promoted_constraints",
]
