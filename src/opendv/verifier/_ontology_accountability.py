"""Pure Layer-2 column accountability evaluator and system-exclusion detector (WS5)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from pydantic import Field

from opendv.models.diagnostics import StrictModel, VerifierDiagnostic
from opendv.models.modeling_preferences import SURROGATE_BK_RE
from opendv.models.ontology import ColumnExclusionSpec, GraphAOntology
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.vault_ir import map_sql_to_portable_type
from opendv.models.wire_dtos_visibility import ColumnAccountabilityEntry

_EXTRA_SURROGATE_RE = re.compile(r"(?i)^(?:_id|.*_hk|hk_.*)$")
_AUDIT_COL_NAMES: frozenset[str] = frozenset(
    {
        "created_at",
        "created_dts",
        "created_ts",
        "created_date",
        "created_by",
        "created_by_id",
        "updated_at",
        "updated_dts",
        "updated_ts",
        "updated_date",
        "updated_by",
        "updated_by_id",
        "modified_at",
        "modified_dts",
        "modified_ts",
        "modified_date",
        "modified_by",
        "deleted_at",
        "deleted_dts",
        "deleted_ts",
        "deleted_date",
        "deleted_by",
        "is_deleted",
        "load_dts",
        "load_end_dts",
        "end_dts",
        "loaded_at",
        "_loaded_at",
        "ingested_at",
        "ingestion_ts",
        "rec_src",
        "record_source",
        "hash_diff",
        "row_hash",
        "is_current",
        "is_current_flag",
        "etl_batch_id",
        "etl_run_id",
        "etl_run_digest",
        "etl_load_dts",
        "etl_snapshot_ts",
        "source_row_etag",
        "batch_id",
    }
)
_RATIONALE_SURROGATE = "Detected technical surrogate key column excluded from business ontology."
_RATIONALE_AUDIT = "Detected system audit metadata column excluded from business ontology."


class ColumnAccountabilityResult(StrictModel):
    """Stage 2 source-column accountability evaluation and commit-gate verdict."""

    commit_allowed: bool
    total_columns: int = Field(ge=0)
    mapped_count: int = Field(ge=0)
    confirmed_exclusion_count: int = Field(ge=0)
    suggested_exclusion_count: int = Field(ge=0)
    unmapped_count: int = Field(ge=0)
    unmapped_columns: list[str] = Field(default_factory=list)
    unconfirmed_suggested_columns: list[str] = Field(default_factory=list)
    entries: list[ColumnAccountabilityEntry] = Field(default_factory=list)


def _derive_source_id(table_id: str, table_sources: dict[str, str]) -> str:
    if ":" in table_id:
        return table_id.split(":", 1)[0]
    return table_sources.get(table_id, "source")


def _index_ontology_mappings(
    ontology: GraphAOntology,
) -> tuple[
    dict[tuple[str, str], list[str]],
    dict[tuple[str, str], list[str]],
    dict[tuple[str, str], list[str]],
    dict[tuple[str, str], str],
    dict[str, str],
    set[tuple[str, str]],
]:
    concept_uris: dict[tuple[str, str], list[str]] = defaultdict(list)
    rel_uris: dict[tuple[str, str], list[str]] = defaultdict(list)
    enum_uris: dict[tuple[str, str], list[str]] = defaultdict(list)
    binding_sources: dict[tuple[str, str], str] = {}
    table_sources: dict[str, str] = {}
    declared_bks: set[tuple[str, str]] = set()

    for concept in ontology.concepts:
        bk_attrs = {a.name for a in concept.attributes if a.is_business_key}
        for tb in concept.table_bindings:
            key = (tb.table_id, tb.col_name)
            if concept.concept_uri not in concept_uris[key]:
                concept_uris[key].append(concept.concept_uri)
            binding_sources.setdefault(key, tb.source_id)
            table_sources.setdefault(tb.table_id, tb.source_id)
            if tb.attribute_name is None or tb.attribute_name in bk_attrs:
                declared_bks.add(key)

    for rel in ontology.relationships:
        if not rel.source_table_id:
            continue
        cols: list[str] = []
        if rel.source_col_name:
            cols.append(rel.source_col_name)
        cols.extend(rel.source_col_names)
        if rel.source_anchor_col_name:
            cols.append(rel.source_anchor_col_name)
        cols.extend(rel.source_anchor_col_names)
        cols.extend(attr.name for attr in rel.link_attributes)
        for col_name in cols:
            if not col_name:
                continue
            key = (rel.source_table_id, col_name)
            if rel.relationship_uri not in rel_uris[key]:
                rel_uris[key].append(rel.relationship_uri)

    for enum in ontology.enumerations:
        for tb in enum.source_table_bindings:
            key = (tb.table_id, tb.col_name)
            if enum.enum_uri not in enum_uris[key]:
                enum_uris[key].append(enum.enum_uri)
            binding_sources.setdefault(key, tb.source_id)
            table_sources.setdefault(tb.table_id, tb.source_id)

    for ex in ontology.column_exclusions:
        table_sources.setdefault(ex.table_id, ex.source_id)

    return concept_uris, rel_uris, enum_uris, binding_sources, table_sources, declared_bks


def _collect_declared_pii_pairs(ontology: GraphAOntology) -> set[tuple[str, str]]:
    """Collect (table_id, col_name) pairs declared is_pii=True on bound Graph A attributes."""
    declared_pii: set[tuple[str, str]] = set()
    for concept in ontology.concepts:
        pii_attrs = {a.name.lower() for a in concept.attributes if a.is_pii}
        if not pii_attrs:
            continue
        for tb in concept.table_bindings:
            attr_key = (tb.attribute_name or tb.col_name).lower()
            if attr_key in pii_attrs:
                declared_pii.add((tb.table_id, tb.col_name))
    return declared_pii


def _collect_governance_exclusions(
    candidate: GraphAOntology,
) -> tuple[set[tuple[str, str]], set[tuple[str, str]], set[str], set[str]]:
    sur_pairs: set[tuple[str, str]] = set()
    met_pairs: set[tuple[str, str]] = set()
    sur_names: set[str] = set()
    met_names: set[str] = set()

    for concept in candidate.concepts:
        bound_tables = [tb.table_id for tb in concept.table_bindings]
        for key, target_pairs, target_names in (
            ("system_surrogate_cols", sur_pairs, sur_names),
            ("system_metadata_cols", met_pairs, met_names),
        ):
            raw = concept.governance_constraints.get(key)
            if raw is None:
                continue
            items = [raw] if isinstance(raw, str) else list(raw)
            for item in items:
                text = item.strip()
                if not text:
                    continue
                if ":" in text:
                    t_part, c_part = text.rsplit(":", 1)
                    target_pairs.add((t_part, c_part))
                elif "." in text:
                    t_part, c_part = text.rsplit(".", 1)
                    target_pairs.add((t_part, c_part))
                elif bound_tables:
                    for tid in bound_tables:
                        target_pairs.add((tid, text))
                else:
                    target_names.add(text)
    return sur_pairs, met_pairs, sur_names, met_names


def _classify_column(
    cp: ColumnProfile,
    table_id: str,
    *,
    gov_sur_pairs: set[tuple[str, str]],
    gov_met_pairs: set[tuple[str, str]],
    gov_sur_names: set[str],
    gov_met_names: set[str],
) -> Literal["technical_surrogate", "system_audit_metadata"] | None:
    pair = (table_id, cp.col_name)
    if pair in gov_sur_pairs or cp.col_name in gov_sur_names:
        return "technical_surrogate"
    if pair in gov_met_pairs or cp.col_name in gov_met_names:
        return "system_audit_metadata"

    name = cp.col_name.strip()
    lower = name.lower()
    is_surrogate_attr = bool(getattr(cp, "is_surrogate_key", False))
    surrogate_kind = cp.shape_stats.surrogate_kind if cp.shape_stats is not None else "none"
    if not cp.fk_ref and (
        is_surrogate_attr
        or cp.surrogate_score >= 0.75
        or surrogate_kind in ("monotonic_int", "random_uuid_v4")
        or bool(SURROGATE_BK_RE.fullmatch(name))
        or bool(_EXTRA_SURROGATE_RE.fullmatch(name))
    ):
        return "technical_surrogate"

    if (
        not cp.is_pk
        and not cp.fk_ref
        and (
            lower in _AUDIT_COL_NAMES
            or lower.startswith(("etl_", "_etl_"))
            or lower.endswith(("_loaded_at", "_ingested_at", "_hash_diff", "_hashdiff"))
        )
    ):
        return "system_audit_metadata"
    return None


def detect_suggested_system_exclusions(
    table_profiles: Sequence[TableProfile],
    candidate: GraphAOntology,
) -> list[ColumnExclusionSpec]:
    """Detect technical surrogate and audit metadata columns not declared as business keys."""
    concept_uris, rel_uris, enum_uris, binding_sources, table_sources, declared_bks = (
        _index_ontology_mappings(candidate)
    )
    gov_sur_pairs, gov_met_pairs, gov_sur_names, gov_met_names = _collect_governance_exclusions(
        candidate
    )
    suggestions: list[ColumnExclusionSpec] = []
    seen: set[tuple[str, str]] = set()

    for tp in table_profiles:
        for cp in tp.columns:
            pair = (tp.table_id, cp.col_name)
            if pair in seen:
                continue
            seen.add(pair)
            if (
                pair in declared_bks
                or pair in concept_uris
                or pair in rel_uris
                or pair in enum_uris
            ):
                continue
            category = _classify_column(
                cp,
                tp.table_id,
                gov_sur_pairs=gov_sur_pairs,
                gov_met_pairs=gov_met_pairs,
                gov_sur_names=gov_sur_names,
                gov_met_names=gov_met_names,
            )
            if category is None:
                continue
            source_id = binding_sources.get(pair) or _derive_source_id(tp.table_id, table_sources)
            rationale = (
                _RATIONALE_SURROGATE if category == "technical_surrogate" else _RATIONALE_AUDIT
            )
            suggestions.append(
                ColumnExclusionSpec(
                    source_id=source_id,
                    table_id=tp.table_id,
                    col_name=cp.col_name,
                    category=category,
                    rationale=rationale,
                    confirmed_by="human",
                )
            )
    return suggestions


def evaluate_column_accountability(
    ontology: GraphAOntology,
    table_profiles: Sequence[TableProfile],
    suggested_exclusions: Sequence[ColumnExclusionSpec] = (),
) -> ColumnAccountabilityResult:
    """Classify profiled columns into MAPPED, CONFIRMED/SUGGESTED_EXCLUSION, or UNMAPPED."""
    if not any(tp.columns for tp in table_profiles):
        return ColumnAccountabilityResult(
            commit_allowed=True,
            total_columns=0,
            mapped_count=0,
            confirmed_exclusion_count=0,
            suggested_exclusion_count=0,
            unmapped_count=0,
        )

    concept_uris, rel_uris, enum_uris, binding_sources, table_sources, _ = (
        _index_ontology_mappings(ontology)
    )
    declared_pii = _collect_declared_pii_pairs(ontology)
    confirmed_by_triple: dict[tuple[str, str, str], ColumnExclusionSpec] = {}
    confirmed_by_pair: dict[tuple[str, str], ColumnExclusionSpec] = {}
    for ex in ontology.column_exclusions:
        confirmed_by_triple[(ex.source_id, ex.table_id, ex.col_name)] = ex
        confirmed_by_pair[(ex.table_id, ex.col_name)] = ex

    suggested_by_triple: dict[tuple[str, str, str], ColumnExclusionSpec] = {}
    suggested_by_pair: dict[tuple[str, str], ColumnExclusionSpec] = {}
    for sx in suggested_exclusions:
        suggested_by_triple[(sx.source_id, sx.table_id, sx.col_name)] = sx
        suggested_by_pair[(sx.table_id, sx.col_name)] = sx

    entries: list[ColumnAccountabilityEntry] = []
    unmapped_columns: list[str] = []
    unconfirmed_suggested_columns: list[str] = []
    mapped_count = 0
    confirmed_count = 0
    suggested_count = 0
    unmapped_count = 0
    seen: set[tuple[str, str]] = set()

    for tp in table_profiles:
        default_sid = _derive_source_id(tp.table_id, table_sources)
        for cp in tp.columns:
            pair = (tp.table_id, cp.col_name)
            if pair in seen:
                continue
            seen.add(pair)

            c_uris = concept_uris.get(pair, [])
            r_uris = rel_uris.get(pair, [])
            e_uris = enum_uris.get(pair, [])
            confirmed_ex = confirmed_by_triple.get(
                (default_sid, tp.table_id, cp.col_name)
            ) or confirmed_by_pair.get(pair)
            suggested_ex = suggested_by_triple.get(
                (default_sid, tp.table_id, cp.col_name)
            ) or suggested_by_pair.get(pair)

            source_id = (
                binding_sources.get(pair)
                or (confirmed_ex.source_id if confirmed_ex is not None else None)
                or (suggested_ex.source_id if suggested_ex is not None else None)
                or default_sid
            )

            col_logical_type = map_sql_to_portable_type(cp.sql_type)
            col_is_pii = bool(cp.pii_tags) or (pair in declared_pii)

            if c_uris or r_uris or e_uris:
                mapped_count += 1
                entries.append(
                    ColumnAccountabilityEntry(
                        source_id=source_id,
                        table_id=tp.table_id,
                        col_name=cp.col_name,
                        sql_type=cp.sql_type,
                        logical_type=col_logical_type,
                        nullable=cp.nullable,
                        is_pii=col_is_pii,
                        state="MAPPED",
                        mapped_concept_uris=list(c_uris),
                        mapped_relationship_uris=list(r_uris),
                        mapped_enum_uris=list(e_uris),
                    )
                )
            elif confirmed_ex is not None:
                confirmed_count += 1
                entries.append(
                    ColumnAccountabilityEntry(
                        source_id=source_id,
                        table_id=tp.table_id,
                        col_name=cp.col_name,
                        sql_type=cp.sql_type,
                        logical_type=col_logical_type,
                        nullable=cp.nullable,
                        is_pii=col_is_pii,
                        state="CONFIRMED_EXCLUSION",
                        exclusion=confirmed_ex,
                    )
                )
            elif suggested_ex is not None:
                suggested_count += 1
                col_ref = f"{tp.table_id}.{cp.col_name}"
                unconfirmed_suggested_columns.append(col_ref)
                sug_cat: Literal["technical_surrogate", "system_audit_metadata"] | None = (
                    suggested_ex.category
                    if suggested_ex.category in ("technical_surrogate", "system_audit_metadata")
                    else None
                )
                entries.append(
                    ColumnAccountabilityEntry(
                        source_id=source_id,
                        table_id=tp.table_id,
                        col_name=cp.col_name,
                        sql_type=cp.sql_type,
                        logical_type=col_logical_type,
                        nullable=cp.nullable,
                        is_pii=col_is_pii,
                        state="SUGGESTED_EXCLUSION",
                        suggested_category=sug_cat,
                        suggested_rationale=suggested_ex.rationale,
                    )
                )
            else:
                unmapped_count += 1
                unmapped_columns.append(f"{tp.table_id}.{cp.col_name}")
                entries.append(
                    ColumnAccountabilityEntry(
                        source_id=source_id,
                        table_id=tp.table_id,
                        col_name=cp.col_name,
                        sql_type=cp.sql_type,
                        logical_type=col_logical_type,
                        nullable=cp.nullable,
                        is_pii=col_is_pii,
                        state="UNMAPPED",
                    )
                )

    return ColumnAccountabilityResult(
        commit_allowed=(unmapped_count == 0 and suggested_count == 0),
        total_columns=len(entries),
        mapped_count=mapped_count,
        confirmed_exclusion_count=confirmed_count,
        suggested_exclusion_count=suggested_count,
        unmapped_count=unmapped_count,
        unmapped_columns=unmapped_columns,
        unconfirmed_suggested_columns=unconfirmed_suggested_columns,
        entries=entries,
    )


def evaluate_unbound_concept_attribute_diagnostics(
    ontology: GraphAOntology,
    table_profiles: Sequence[TableProfile],
) -> list[VerifierDiagnostic]:
    """Emit ONT-BIND-UNBOUND-ATTR warnings for table-backed concept attributes without bindings."""
    if not any(tp.columns for tp in table_profiles):
        return []
    diags: list[VerifierDiagnostic] = []
    for concept in ontology.concepts:
        if not concept.attributes or (
            not concept.table_bindings and (concept.source_citations or concept.mcp_evidence)
        ):
            continue
        bound_lower = {
            tb.attribute_name.lower() for tb in concept.table_bindings if tb.attribute_name
        } | {tb.col_name.lower() for tb in concept.table_bindings if tb.attribute_name is None}
        for attr in concept.attributes:
            if attr.name.lower() not in bound_lower:
                diags.append(
                    VerifierDiagnostic(
                        gate="ONT",
                        rule_id="ONT-BIND-UNBOUND-ATTR",
                        severity="WARN",
                        entity_name=f"{concept.concept_name}.{attr.name}",
                        concept_uri=concept.concept_uri,
                        message=(
                            f"Attribute '{attr.name}' on concept '{concept.concept_name}' "
                            "has no physical table_binding."
                        ),
                    )
                )
    return diags


__all__ = [
    "ColumnAccountabilityResult",
    "detect_suggested_system_exclusions",
    "evaluate_column_accountability",
    "evaluate_unbound_concept_attribute_diagnostics",
]
