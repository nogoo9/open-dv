"""Deterministic Hub identity & business-key lock-in rules (`CON-HUB-001..003`)."""

from __future__ import annotations

import re
from typing import Final

from opendv.constraints._catalog import build_finding, effective_distinct_ratio
from opendv.models.constraints import ConstraintFinding, SignalSource
from opendv.models.ontology import CanonicalBusinessConcept, ConceptAttribute
from opendv.models.vault_ir import hub_canonical_bk_cols
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR
from opendv.models.vault_signals import SEQ_COL_RE, VaultSignalIndex, resolve_dv_entity_role

_EXTERNAL_KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?:^|_)(?:isin|lei|cusip|sedol|figi|sku|gtin|ean|upc|npi|vin|ssn|tin|iban|swift|bic)(?:$|_)"
)
_SURROGATE_SCORE_CUTOFF: Final[float] = 0.75
_LOW_CARD_MIN_ROWS: Final[int] = 100
_LOW_CARD_RATIO_CUTOFF: Final[float] = 0.05


def _resolve_hub_concept(
    hub: CertifiedHubSpec,
    signal_index: VaultSignalIndex,
) -> CanonicalBusinessConcept | None:
    if hub.concept_uri and hub.concept_uri in signal_index.concepts_by_uri:
        return signal_index.concepts_by_uri[hub.concept_uri]
    for bk in hub.business_keys:
        binding = signal_index.bindings_by_table_col.get((bk.table_id, bk.col_name))
        if binding is not None:
            return binding[0]
    return None


def _check_hub_key_tier(
    hub: CertifiedHubSpec,
    signal_index: VaultSignalIndex,
) -> ConstraintFinding:
    concept = _resolve_hub_concept(hub, signal_index)
    surrogate_bks = [
        bk
        for bk in hub.business_keys
        if (cp := signal_index.column_profiles.get((bk.table_id, bk.col_name))) is not None
        and cp.surrogate_score >= _SURROGATE_SCORE_CUTOFF
    ]
    ont_non_t1 = concept is not None and concept.key_authority_tier != "TIER_1_GLOBAL_STANDARD"
    ir_non_t1 = hub.key_tier != "TIER_1_GLOBAL_STANDARD" or any(
        bk.key_tier != "TIER_1_GLOBAL_STANDARD" for bk in hub.business_keys
    )
    concept_uri = concept.concept_uri if concept is not None else hub.concept_uri
    attr_name = (
        surrogate_bks[0].col_name
        if surrogate_bks
        else (hub.business_keys[0].col_name if hub.business_keys else None)
    )
    if ont_non_t1 or ir_non_t1 or surrogate_bks:
        sig_src: SignalSource = (
            "ontology" if ont_non_t1 else ("profile" if surrogate_bks else "structural")
        )
        return build_finding(
            "CON-HUB-001",
            kind="RISK",
            entity_name=hub.hub_name,
            entity_role="hub",
            attribute_name=attr_name,
            concept_uri=concept_uri,
            signal_source=sig_src,
            title=f"Hub {hub.hub_name} uses non-global or surrogate key tier",
            summary=(
                f"Hub {hub.hub_name} relies on {hub.key_tier} or surrogate-scored BK "
                f"({attr_name or 'unset'})."
            ),
            breaking_business_shape=(
                "Multi-region or merged source systems assign colliding identifiers."
            ),
            impact="Requires crosswalk SAL tables instead of unified Hub grain later.",
            recommended_action=(
                "Promote Hub BK to TIER_1_GLOBAL_STANDARD with BKCC scope or add SAL."
            ),
        )
    return build_finding(
        "CON-HUB-001",
        kind="COMMITMENT",
        entity_name=hub.hub_name,
        entity_role="hub",
        attribute_name=attr_name,
        concept_uri=concept_uri,
        signal_source="ontology" if concept is not None else "structural",
        title=f"Hub {hub.hub_name} locks TIER_1_GLOBAL_STANDARD BK grain",
        summary=(
            f"Hub {hub.hub_name} commits global standard BK "
            f"({', '.join(hub_canonical_bk_cols(hub)) or 'unset'})."
        ),
        breaking_business_shape="Replacing the canonical global business key after seal.",
        impact="Changing Hub business keys post-seal requires a new Hub or SAL crosswalk.",
        recommended_action="Confirm canonical global business key columns prior to wave seal.",
    )


def _check_demoted_natural_keys(
    ir: CertifiedVaultIR,
    signal_index: VaultSignalIndex,
) -> list[ConstraintFinding]:
    hub_bk_cols = {
        col.lower()
        for h in ir.hubs
        for col in (*(bk.col_name for bk in h.business_keys), *hub_canonical_bk_cols(h))
    }
    findings: list[ConstraintFinding] = []
    for sat in ir.satellites:
        role = resolve_dv_entity_role(sat)
        for attr in sat.attributes:
            if attr.name.lower() in hub_bk_cols:
                continue
            binding = signal_index.bindings_by_table_col.get((sat.source_table_id, attr.name))
            ont_concept: CanonicalBusinessConcept | None = binding[0] if binding else None
            ont_attr: ConceptAttribute | None = binding[1] if binding else None
            is_ont_bk = bool(ont_attr is not None and ont_attr.is_business_key)
            is_ext_key = sat.sat_kind != "PII" and bool(_EXTERNAL_KEY_RE.search(attr.name))
            if not (is_ont_bk or is_ext_key):
                continue
            sig_src: SignalSource = "ontology" if is_ont_bk else "lexical"
            findings.append(
                build_finding(
                    "CON-HUB-002",
                    kind="RISK",
                    entity_name=sat.sat_name,
                    entity_role=role,
                    attribute_name=attr.name,
                    concept_uri=ont_concept.concept_uri if ont_concept is not None else None,
                    signal_source=sig_src,
                    title=f"Demoted natural key '{attr.name}' in {sat.sat_name}",
                    summary=(
                        f"Standard identifier '{attr.name}' resides in {sat.sat_name} "
                        "without Hub BK promotion."
                    ),
                    breaking_business_shape=(
                        "Downstream feeds join only on the external identifier instead of Hub BK."
                    ),
                    impact="Forces costly Satellite lookup joins in downstream marts.",
                    recommended_action=(
                        "Promote the natural key to a Hub BK or connect via a SAME_AS Link."
                    ),
                )
            )
    return findings


def _check_weak_dependent_hub(
    hub: CertifiedHubSpec,
    signal_index: VaultSignalIndex,
    hierarchical_hubs: frozenset[str],
) -> ConstraintFinding | None:
    if len(hub_canonical_bk_cols(hub)) >= 2 or hub.hub_name in hierarchical_hubs:
        return None
    for bk in hub.business_keys:
        is_seq = bool(SEQ_COL_RE.search(bk.col_name))
        tp = signal_index.table_profiles.get(bk.table_id)
        cp = signal_index.column_profiles.get((bk.table_id, bk.col_name))
        ratio = effective_distinct_ratio(cp, tp)
        is_low_card = bool(
            tp is not None
            and tp.row_count_est >= _LOW_CARD_MIN_ROWS
            and ratio is not None
            and ratio <= _LOW_CARD_RATIO_CUTOFF
        )
        if not (is_seq or is_low_card):
            continue
        binding = signal_index.bindings_by_table_col.get((bk.table_id, bk.col_name))
        sig_src: SignalSource = "profile" if is_low_card else "lexical"
        return build_finding(
            "CON-HUB-003",
            kind="RISK",
            entity_name=hub.hub_name,
            entity_role="hub",
            attribute_name=bk.col_name,
            concept_uri=binding[0].concept_uri if binding is not None else hub.concept_uri,
            signal_source=sig_src,
            title=f"Weak dependent Hub {hub.hub_name} keyed on '{bk.col_name}'",
            summary=(
                f"Hub {hub.hub_name} models sequence or low-cardinality column '{bk.col_name}' "
                "as a standalone Hub without a composite parent."
            ),
            breaking_business_shape=(
                "Sequence or code values repeat across parent entities in multi-source loads."
            ),
            impact="Corrupts Hub uniqueness or forces irreversible Hub rekeying.",
            recommended_action=(
                "Demote to a Multi-Active Satellite CDK or compose with the parent Hub BK."
            ),
        )
    return None


def evaluate_hub_rules(
    ir: CertifiedVaultIR,
    signal_index: VaultSignalIndex,
) -> list[ConstraintFinding]:
    """Evaluate CON-HUB-001..003 across all Hubs and Satellites in CertifiedVaultIR."""
    hierarchical_hubs = frozenset(
        p.hub_name
        for lnk in ir.links
        if lnk.link_kind == "HIERARCHICAL"
        for p in lnk.participants
    )
    findings: list[ConstraintFinding] = []
    for hub in ir.hubs:
        if hub.is_planned_concept:
            continue
        findings.append(_check_hub_key_tier(hub, signal_index))
        weak_finding = _check_weak_dependent_hub(hub, signal_index, hierarchical_hubs)
        if weak_finding is not None:
            findings.append(weak_finding)
    findings.extend(_check_demoted_natural_keys(ir, signal_index))
    return findings
