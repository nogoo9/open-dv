"""Gate V6b upstream ontology anti-patterns (ONT-AP-001..005) & shared PII regexes.

Zero duckdb, sqlglot, or opendv.sources imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from opendv.models.diagnostics import AntiPatternJustification, VerifierDiagnostic
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.modeling_preferences import ModelingPreferences
from opendv.models.ontology import CanonicalBusinessConcept, GraphAOntology
from opendv.models.ontology_deltas import OntologyDelta
from opendv.models.pii_tokenizer import split_identifier_tokens
from opendv.models.policy import CEGAR_POLICY_SPECS, VALID_V6B_RULE_IDS, CegarPolicy
from opendv.models.project import OntologyWaiverSpec
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.verifier._v6b_ontology_ap_local import (
    CODE_COL_RE,
    FLOAT_SQL_RE,
    ID_GROUP_RE,
    METRIC_COL_RE,
    SEQ_COL_RE,
    SOURCE_PREFIX_RE,
    check_concept_local_antipatterns,
    classify_table_role_hint,
    index_profiles,
    is_diagnostic_waived,
    is_sensitive_col,
    waiver_id,
)
from opendv.verifier._v6b_ontology_ap_local import (
    ont_diag as _ont_diag,
)


def resolve_effective_v6b_blocking_rules(
    policy: CegarPolicy,
    modeling_preferences: ModelingPreferences | None = None,
) -> frozenset[str]:
    """Validate disabled_v6b_blocks and return effective blocking V6b rule IDs."""
    prefs = modeling_preferences or ModelingPreferences()
    disabled = list(prefs.disabled_v6b_blocks)
    unknown = sorted(set(disabled) - VALID_V6B_RULE_IDS)
    if unknown:
        raise OpenDVError(
            f"Unknown V6b rule IDs in disabled_v6b_blocks: {', '.join(unknown)}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    spec = CEGAR_POLICY_SPECS[policy]
    if policy == "strict" and disabled:
        raise OpenDVError(
            "disabled_v6b_blocks must be empty when policy='strict'.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    if spec.allow_preference_exemptions:
        return spec.blocking_v6b_rules - set(disabled)
    return spec.blocking_v6b_rules


def _is_preference_exempt(diag: VerifierDiagnostic, prefs: ModelingPreferences) -> bool:
    if (
        prefs.surrogate_key_strategy == "allow_with_bkcc_note"
        and diag.rule_id == "DV-AP-003"
        and "surrogate" in diag.message.lower()
        and "float" not in diag.message.lower()
    ):
        return True
    if prefs.low_cardinality_strategy == "keep_in_satellite" and diag.rule_id in (
        "DV-AP-004",
        "ONT-AP-002",
    ):
        return True
    if (
        prefs.link_cardinality_strategy == "allow_transactional_links"
        and diag.rule_id == "DV-AP-007"
    ):
        return True
    return bool(prefs.esat_on_mutable_links == "off" and diag.rule_id == "DV-AP-008")


def apply_v6b_governance(
    diagnostics: Sequence[VerifierDiagnostic],
    *,
    policy: CegarPolicy = "balanced",
    modeling_preferences: ModelingPreferences | None = None,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
) -> list[VerifierDiagnostic]:
    """Apply policy blocking rules, preference auto-exemptions, and waiver status."""
    prefs = modeling_preferences or ModelingPreferences()
    effective_blocking = resolve_effective_v6b_blocking_rules(policy, prefs)
    spec = CEGAR_POLICY_SPECS[policy]

    governed: list[VerifierDiagnostic] = []
    for diag in diagnostics:
        if diag.severity == "ADVISORY" and not spec.require_zero_unwaived_v6b:
            governed.append(diag)
            continue
        if spec.allow_preference_exemptions and _is_preference_exempt(diag, prefs):
            governed.append(diag.model_copy(update={"severity": "ADVISORY"}))
            continue
        if is_diagnostic_waived(
            diag,
            justifications=justifications,
            ontology_waivers=ontology_waivers,
        ):
            sev = "WARN" if diag.severity == "ADVISORY" else diag.severity
            governed.append(diag.model_copy(update={"severity": sev}))
            continue
        if diag.rule_id in effective_blocking or spec.require_zero_unwaived_v6b:
            governed.append(diag.model_copy(update={"severity": "ERROR"}))
        else:
            governed.append(diag.model_copy(update={"severity": "ADVISORY"}))
    return governed


def lint_ontology_antipatterns(
    ontology: GraphAOntology,
    profiles: Sequence[SourceProfile] = (),
    *,
    cdc_volatility_by_table: Mapping[str, Mapping[str, float]] | None = None,
    policy: CegarPolicy | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    justifications: Sequence[AntiPatternJustification] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
) -> list[VerifierDiagnostic]:
    """Detect upstream ONT-AP-001..005 smells on (GraphAOntology, SourceProfile)."""
    diags: list[VerifierDiagnostic] = []
    col_idx, tbl_idx = index_profiles(profiles)
    enum_names = {e.enumeration_name.lower() for e in ontology.enumerations}
    cdc = cdc_volatility_by_table or {}

    concept_tokens: list[tuple[CanonicalBusinessConcept, set[str]]] = []
    for c in ontology.concepts:
        toks = set(split_identifier_tokens(c.concept_name, drop_stopwords=False))
        for a in c.attributes:
            toks.update(split_identifier_tokens(a.name, drop_stopwords=False))
        for kp in c.key_authority_patterns:
            for pat in kp.column_patterns:
                toks.update(split_identifier_tokens(pat, drop_stopwords=False))
        concept_tokens.append((c, toks))
        diags.extend(
            check_concept_local_antipatterns(
                c,
                col_idx=col_idx,
                tbl_idx=tbl_idx,
                enum_names=enum_names,
                cdc=cdc,
            )
        )

    for idx, (c1, t1) in enumerate(concept_tokens):
        for c2, t2 in concept_tokens[idx + 1 :]:
            if len(t1) >= 2 and len(t2) >= 2:
                union = t1 | t2
                jaccard = len(t1 & t2) / len(union) if union else 0.0
                if jaccard >= 0.70:
                    diags.append(
                        _ont_diag(
                            "ONT-AP-001",
                            c1.concept_name,
                            c1.concept_uri,
                            f"'{c1.concept_name}' and '{c2.concept_name}' overlap {jaccard:.0%}.",
                        )
                    )

    rel_deg: dict[str, int] = {c.concept_uri: 0 for c in ontology.concepts}
    for rel in ontology.relationships:
        if rel.source_concept_uri in rel_deg:
            rel_deg[rel.source_concept_uri] += 1
        if rel.target_concept_uri in rel_deg:
            rel_deg[rel.target_concept_uri] += 1

    concept_tables: dict[str, set[str]] = {
        c.concept_uri: {tb.table_id for tb in c.table_bindings} for c in ontology.concepts
    }
    table_fks: dict[str, set[str]] = {}
    for tbl_id, tbl in tbl_idx.items():
        table_fks[tbl_id] = {
            col.fk_ref.split(".", 1)[0] for col in tbl.columns if col.fk_ref
        }

    for c in ontology.concepts:
        deg = rel_deg.get(c.concept_uri, 0)
        if deg >= 8:
            diags.append(
                _ont_diag(
                    "ONT-AP-004",
                    c.concept_name,
                    c.concept_uri,
                    f"Radial starburst: '{c.concept_name}' has {deg} relationships.",
                )
            )
        elif deg == 0 and len(ontology.concepts) >= 2:
            c_tbls = concept_tables.get(c.concept_uri, set())
            c_cols = {
                col.col_name
                for tid in c_tbls
                if tid in tbl_idx
                for col in tbl_idx[tid].columns
            }
            for other in ontology.concepts:
                if other.concept_uri == c.concept_uri:
                    continue
                o_tbls = concept_tables.get(other.concept_uri, set())
                shared_tbl = bool(c_tbls & o_tbls)
                fk_linked = any(
                    o_tid.split(":", 1)[-1] in table_fks.get(c_tid, set())
                    or o_tid in table_fks.get(c_tid, set())
                    or c_tid.split(":", 1)[-1] in table_fks.get(o_tid, set())
                    or c_tid in table_fks.get(o_tid, set())
                    for c_tid in c_tbls
                    for o_tid in o_tbls
                )
                o_cols = {
                    col.col_name
                    for tid in o_tbls
                    if tid in tbl_idx
                    for col in tbl_idx[tid].columns
                }
                containment = (
                    len(c_cols & o_cols) / min(len(c_cols), len(o_cols))
                    if c_cols and o_cols
                    else 0.0
                )
                if shared_tbl or fk_linked or containment >= 0.80:
                    diags.append(
                        _ont_diag(
                            "ONT-AP-004",
                            c.concept_name,
                            c.concept_uri,
                            f"Orphan '{c.concept_name}' (deg=0) joins with '{other.concept_name}'.",
                        )
                    )
                    break

    if policy is not None:
        return apply_v6b_governance(
            diags,
            policy=policy,
            modeling_preferences=modeling_preferences,
            justifications=justifications,
            ontology_waivers=ontology_waivers,
        )
    if modeling_preferences is not None:
        prefs = modeling_preferences
        return [
            d.model_copy(update={"severity": "ADVISORY"})
            if _is_preference_exempt(d, prefs)
            else d
            for d in diags
        ]
    return diags


def _is_structural_or_pii_op(op: OntologyDelta) -> bool:
    ot = op.op_type
    if ot in (
        "AddConcept",
        "AddAttribute",
        "AddTableBinding",
        "SetConceptKeyAuthority",
        "AddKeyAuthorityPattern",
        "SetConceptGovernanceTags",
    ):
        return True
    if op.op_type == "UpdateAttributeMetadata":
        return (
            op.is_pii is not None
            or op.is_business_key is not None
            or op.logical_type is not None
        )
    return False


def _fold_op_onto_concept(
    c: CanonicalBusinessConcept, op: OntologyDelta
) -> CanonicalBusinessConcept:
    if op.op_type == "AddAttribute":
        if any(a.name == op.attribute.name for a in c.attributes):
            return c
        return c.model_copy(update={"attributes": [*c.attributes, op.attribute]})
    if op.op_type == "AddTableBinding":
        return c.model_copy(update={"table_bindings": [*c.table_bindings, op.binding]})
    if op.op_type == "SetConceptKeyAuthority":
        upd: dict[str, object] = {"key_authority_tier": op.key_authority_tier}
        if op.bkcc_default is not None:
            upd["bkcc_default"] = op.bkcc_default
        return c.model_copy(update=upd)
    if op.op_type == "AddKeyAuthorityPattern":
        return c.model_copy(
            update={"key_authority_patterns": [*c.key_authority_patterns, op.pattern]}
        )
    if op.op_type == "SetConceptGovernanceTags":
        return c.model_copy(
            update={
                "governance_tags": list({*c.governance_tags, *op.governance_tags}),
                "governance_constraints": {
                    **c.governance_constraints,
                    **op.governance_constraints,
                },
            }
        )
    if op.op_type == "UpdateAttributeMetadata":
        new_attrs = []
        for a in c.attributes:
            if a.name != op.attribute_name:
                new_attrs.append(a)
                continue
            patch: dict[str, object] = {}
            if op.is_pii is not None:
                patch["is_pii"] = op.is_pii
            if op.is_business_key is not None:
                patch["is_business_key"] = op.is_business_key
            if op.logical_type is not None:
                patch["logical_type"] = op.logical_type
            new_attrs.append(a.model_copy(update=patch) if patch else a)
        return c.model_copy(update={"attributes": new_attrs})
    return c


def lint_local_op_antipatterns(
    ops: Sequence[OntologyDelta],
    *,
    eff_ontology: GraphAOntology,
    table_profiles: Sequence[TableProfile] = (),
    ontology_waivers: Sequence[OntologyWaiverSpec] = (),
    cdc_volatility_by_table: Mapping[str, Mapping[str, float]] | None = None,
) -> list[VerifierDiagnostic]:
    """Gate-3 synchronous local anti-pattern lint over concepts touched by ops (no ONT-AP-004)."""
    if not ops:
        return []
    col_idx: dict[tuple[str, str], ColumnProfile] = {}
    tbl_idx: dict[str, TableProfile] = {}
    for tbl in table_profiles:
        tbl_idx[tbl.table_id] = tbl
        for col in tbl.columns:
            col_idx[(tbl.table_id, col.col_name)] = col

    concepts_by_uri: dict[str, CanonicalBusinessConcept] = {
        c.concept_uri: c for c in eff_ontology.concepts
    }
    enum_names = {e.enumeration_name.lower() for e in eff_ontology.enumerations}
    touched_uris: list[str] = []
    seen_uris: set[str] = set()
    for op in ops:
        if op.op_type == "AddConcept" and op.concept_uri not in concepts_by_uri:
            concepts_by_uri[op.concept_uri] = CanonicalBusinessConcept(
                concept_uri=op.concept_uri,
                concept_name=op.concept_name,
                description=op.description,
                parent_concept_uri=op.parent_concept_uri,
                key_authority_tier=op.key_authority_tier,
                key_authority_patterns=list(op.key_authority_patterns),
                bkcc_default=op.bkcc_default,
                governance_tags=list(op.governance_tags),
                governance_constraints=dict(op.governance_constraints),
                attributes=list(op.attributes),
                synonyms=list(op.synonyms),
                external_mappings=list(op.external_mappings),
                table_bindings=list(op.table_bindings),
                source_citations=list(op.source_citations),
                mcp_evidence=list(op.mcp_evidence),
            )
        elif op.op_type == "AddEnumeration":
            enum_names.add(op.enumeration.enumeration_name.lower())
        elif isinstance(uri := getattr(op, "concept_uri", None), str) and uri in concepts_by_uri:
            concepts_by_uri[uri] = _fold_op_onto_concept(concepts_by_uri[uri], op)
        if not _is_structural_or_pii_op(op):
            continue
        uri = getattr(op, "concept_uri", None)
        if isinstance(uri, str) and uri and uri not in seen_uris:
            seen_uris.add(uri)
            touched_uris.append(uri)

    cdc = cdc_volatility_by_table or {}
    diags: list[VerifierDiagnostic] = []
    for uri in touched_uris:
        concept = concepts_by_uri.get(uri)
        if concept is None:
            continue
        diags.extend(
            check_concept_local_antipatterns(
                concept,
                col_idx=col_idx,
                tbl_idx=tbl_idx,
                enum_names=enum_names,
                cdc=cdc,
                include_small_wrapper_check=False,
            )
        )
    return [d for d in diags if not is_diagnostic_waived(d, ontology_waivers=ontology_waivers)]


__all__ = [
    "CODE_COL_RE",
    "FLOAT_SQL_RE",
    "ID_GROUP_RE",
    "METRIC_COL_RE",
    "SEQ_COL_RE",
    "SOURCE_PREFIX_RE",
    "apply_v6b_governance",
    "classify_table_role_hint",
    "index_profiles",
    "is_diagnostic_waived",
    "is_sensitive_col",
    "lint_local_op_antipatterns",
    "lint_ontology_antipatterns",
    "resolve_effective_v6b_blocking_rules",
    "waiver_id",
]
