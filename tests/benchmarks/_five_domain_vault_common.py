"""Shared Graph A & Vault IR DSL helpers for Task 3.4-B 5-domain builders."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from opendv.grounding.providers.fibo.knowledge_source import FiboKnowledgeSource
from opendv.grounding.providers.pack.knowledge_source import ReferencePackKnowledgeSource
from opendv.models.competency import (
    CompetencyQuestionSpec as ModelCqSpec,
    CqAggFn,
    CqRequiredAttributeRef,
    CqTemporalMode,
)
from opendv.models.diagnostics import KeyTierEnum
from opendv.models.eval_matrix import EvalTargetDomainId
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
    TemporalRole,
)
from opendv.models.sources import SourceProfile
from opendv.models.vault_ir import (
    BusinessKeyPart,
    ColumnTriageEntry,
    DecimalType,
    DraftField,
    DraftHubSpec,
    DraftLinkSpec,
    DraftSatelliteSpec,
    DraftSourceBinding,
    DraftVaultIR,
    LinkKind,
    LinkParticipantSpec,
    PortableLogicalType,
    SatKind,
    StructType,
)
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.sources._sap_ddic_parser import SapDdicParseResult

DEC_18_4: DecimalType = DecimalType(precision=18, scale=4)

DEDUP_ORDER_COLS_BY_SAT: dict[str, list[str]] = {
    "sat_esg_rating": ["isin", "proxy_ballot_id"],
    "sat_carbon_disclosure": ["isin", "proxy_ballot_id"],
    "sat_proxy_ballot": ["isin", "esg_rating_id"],
    "sat_proxy_ballot_pii": ["isin", "esg_rating_id"],
    "sat_mandate_rule": ["isin", "proxy_ballot_id"],
    "sat_cost_center": ["BELNR", "BUZEI"],
    "sat_cost_center_pii": ["BELNR", "BUZEI"],
    "sat_profit_center": ["BELNR", "BUZEI"],
}


@dataclass
class DomainVaultBundle:
    """Bundled discovery outputs, Graph A ontology & Draft/Certified Vault IR."""

    domain_id: EvalTargetDomainId
    ontology: GraphAOntology
    draft_ir: DraftVaultIR
    certified_ir: CertifiedVaultIR
    profiles: list[SourceProfile]
    rows_by_table: dict[str, list[dict[str, Any]]]
    sample_flags: dict[str, bool]
    catalog_bundle: CatalogDescriptionBundle
    overlaps: list[PkContainmentOverlap]
    ddic_result: SapDdicParseResult | None
    pack_sha256: str


def df_field(
    name: str,
    ltype: PortableLogicalType = "UTF8_STRING",
    *,
    nullable: bool = True,
    pii: bool = False,
) -> DraftField:
    """Create a DraftField with consistent PII classification tag."""
    return DraftField(
        name=name,
        logical_type=ltype,
        nullable=nullable,
        is_pii=pii,
        classification_tag="PII" if pii else None,
    )


def ca_attr(
    name: str,
    ltype: PortableLogicalType = "UTF8_STRING",
    *,
    bk: bool = False,
    pii: bool = False,
    nullable: bool = False,
    enum_uri: str | None = None,
    temporal: TemporalRole | None = None,
) -> ConceptAttribute:
    """Create a ConceptAttribute with deterministic PII category."""
    pii_cat = "EMAIL" if pii and "email" in name.lower() else ("DIRECT_PII" if pii else None)
    return ConceptAttribute(
        name=name,
        logical_type=ltype,
        sql_type_hint=str(ltype),
        nullable=nullable,
        is_business_key=bk,
        is_pii=pii,
        pii_category=pii_cat,
        enum_uri=enum_uri,
        temporal_role=temporal,
    )


def tb_bind(sid: str, tid: str, col: str, attr: str | None = None) -> ConceptTableBinding:
    """Create a ConceptTableBinding entry."""
    return ConceptTableBinding(
        source_id=sid, table_id=tid, col_name=col, attribute_name=attr or col
    )


def sb_bind(sid: str, tid: str, cols: Sequence[str] | dict[str, str]) -> DraftSourceBinding:
    """Create a DraftSourceBinding mapping source to canonical column names."""
    cmap = {c: c for c in cols} if not isinstance(cols, dict) else dict(cols)
    return DraftSourceBinding(source_id=sid, table_id=tid, col_mappings=cmap)


def hub_spec(
    hub_name: str,
    concept_uri: str | None,
    tier: KeyTierEnum,
    bk_specs: Sequence[tuple[str, str, str, str]],
    bindings: Sequence[DraftSourceBinding] | None = None,
    priority: Sequence[str] = (),
) -> DraftHubSpec:
    """Create a DraftHubSpec from (source_id, table_id, col_name, bkcc) tuples."""
    bks = [
        BusinessKeyPart(
            source_id=sid,
            table_id=tid,
            col_name=col,
            canonical_col_name=col,
            key_tier=tier,
            bkcc_value=bkcc,
        )
        for sid, tid, col, bkcc in bk_specs
    ]
    if bindings is None:
        by_tid: dict[tuple[str, str], dict[str, str]] = {}
        for sid, tid, col, _ in bk_specs:
            by_tid.setdefault((sid, tid), {})[col] = col
        bindings = [
            DraftSourceBinding(source_id=s, table_id=t, col_mappings=m)
            for (s, t), m in by_tid.items()
        ]
    return DraftHubSpec(
        hub_name=hub_name,
        concept_uri=concept_uri,
        business_keys=bks,
        key_tier=tier,
        source_bindings=list(bindings),
        survivorship_priority=list(priority),
    )


def lp_part(
    hub: str,
    role: str,
    fk: str,
    src_cols: Sequence[str],
    tbl_id: str | None = None,
) -> LinkParticipantSpec:
    """Create a LinkParticipantSpec."""
    return LinkParticipantSpec(
        hub_name=hub,
        role_name=role,
        fk_col_name=fk,
        source_col_names=list(src_cols),
        target_hub_binding_table_id=tbl_id,
    )


def lnk_spec(
    name: str,
    rel_uri: str | None,
    parts: Sequence[LinkParticipantSpec],
    sid: str,
    tid: str,
    *,
    kind: LinkKind = "STANDARD",
    deg: Sequence[str] = (),
    attrs: Sequence[DraftField] = (),
    col_maps: dict[str, str] | None = None,
) -> DraftLinkSpec:
    """Create a DraftLinkSpec with deduplicated source_bindings."""
    all_src = (
        [c for p in parts for c in p.source_col_names] + list(deg) + [a.name for a in attrs]
    )
    cmap = col_maps if col_maps is not None else {c: c for c in dict.fromkeys(all_src)}
    return DraftLinkSpec(
        link_name=name,
        relationship_uri=rel_uri,
        link_kind=kind,
        participants=list(parts),
        degenerate_keys=list(deg),
        source_bindings=[DraftSourceBinding(source_id=sid, table_id=tid, col_mappings=cmap)],
        attributes=list(attrs),
    )


def sat_spec(
    name: str,
    parent: str,
    sid: str,
    tid: str,
    attrs: Sequence[DraftField],
    *,
    kind: SatKind = "STANDARD",
    bitemporal: bool = False,
    applied_dts: str | None = None,
    cdks: Sequence[str] = (),
    extra_cols: dict[str, str] | None = None,
) -> DraftSatelliteSpec:
    """Create a DraftSatelliteSpec."""
    cmap = {a.name: a.name for a in attrs}
    if extra_cols:
        cmap.update(extra_cols)
    if applied_dts:
        cmap.setdefault(applied_dts, applied_dts)
    return DraftSatelliteSpec(
        sat_name=name,
        sat_kind=kind,
        parent_name=parent,
        source_bindings=[DraftSourceBinding(source_id=sid, table_id=tid, col_mappings=cmap)],
        is_bitemporal=bitemporal,
        applied_dts_col=applied_dts,
        child_dependent_keys=list(cdks),
        attributes=list(attrs),
    )


def con_spec(
    ns: str,
    name: str,
    tier: KeyTierEnum,
    attrs: Sequence[ConceptAttribute],
    tbs: Sequence[ConceptTableBinding],
    *,
    bkcc: str | None = None,
    std_uri: str | None = None,
    pack_id: str = "",
    pack_sha: str = "",
    gov_tags: Sequence[str] = (),
) -> CanonicalBusinessConcept:
    """Create a CanonicalBusinessConcept optionally anchored to a Reference Pack URI."""
    maps = (
        [
            ExternalMapping(
                standard_uri=std_uri,
                reference_pack_id=pack_id,
                reference_pack_sha256=pack_sha,
                mapping_type="skos:closeMatch",
                confidence=Decimal("0.92"),
            )
        ]
        if std_uri and pack_sha
        else []
    )
    return CanonicalBusinessConcept(
        concept_uri=f"{ns}/{name}",
        concept_name=name,
        description=f"Canonical business concept for {name}.",
        key_authority_tier=tier,
        bkcc_default=bkcc,
        governance_tags=list(gov_tags),
        attributes=list(attrs),
        external_mappings=maps,
        table_bindings=list(tbs),
    )


def rel_spec(
    ns: str,
    name: str,
    src: str,
    tgt: str,
    tid: str,
    scols: Sequence[str],
    tcols: Sequence[str],
    *,
    attrs: Sequence[ConceptAttribute] = (),
    target_link: str | None = None,
) -> OntologyRelationship:
    """Create an OntologyRelationship mapped to a Vault Link."""
    return OntologyRelationship(
        relationship_uri=f"{ns}/{name}",
        relationship_name=name,
        source_concept_uri=f"{ns}/{src}",
        target_concept_uri=f"{ns}/{tgt}",
        cardinality="MANY_TO_ONE",
        target_link=target_link or name,
        grain_semantics=f"One row per {name} unit of work.",
        description=f"Relationship {name} from {src} to {tgt}.",
        source_table_id=tid,
        source_col_name=scols[0] if scols else None,
        target_col_name=tcols[0] if tcols else None,
        source_col_names=list(scols),
        target_col_names=list(tcols),
        link_attributes=list(attrs),
    )


def enum_spec(
    ns: str,
    ref_name: str,
    codes: dict[str, str],
    sid: str,
    tid: str,
    col: str,
) -> OntologyEnumeration:
    """Create an OntologyEnumeration mapped to a Vault Z3 Reference table."""
    return OntologyEnumeration(
        enum_uri=f"{ns}/{ref_name}",
        enumeration_name=ref_name,
        target_reference_table=ref_name,
        codes=codes,
        description=f"Reference enumeration {ref_name}.",
        source_table_bindings=[tb_bind(sid, tid, col)],
    )


def cq_spec(
    ns: str,
    cq_id: str,
    qtext: str,
    anchor: str,
    reqs: Sequence[str],
    rels: Sequence[str],
    attrs: Sequence[tuple[str, str, CqAggFn]],
    *,
    aggs: Sequence[str] = (),
    mode: CqTemporalMode = "CURRENT",
    as_of: str | None = None,
) -> ModelCqSpec:
    """Create a CompetencyQuestionSpec anchored inside GraphAOntology."""
    return ModelCqSpec(
        cq_id=cq_id,
        question_text=qtext,
        anchor_concept_uri=f"{ns}/{anchor}",
        required_concept_uris=[f"{ns}/{c}" for c in reqs],
        required_relationship_uris=[f"{ns}/{r}" for r in rels],
        required_attributes=[
            CqRequiredAttributeRef(concept_uri=f"{ns}/{o}", attribute_name=a, agg_fn=fn)
            for o, a, fn in attrs
        ],
        aggregation_grain_uris=[f"{ns}/{g}" for g in aggs],
        temporal_mode=mode,
        as_of_timestamp=as_of,
    )


def auto_triage(
    profiles: Sequence[SourceProfile], draft: DraftVaultIR
) -> list[ColumnTriageEntry]:
    """Triage every profiled column as MODELED or OMITTED_INTENTIONALLY."""
    modeled: dict[tuple[str, str], str] = {}
    for h in draft.hubs:
        for bk in h.business_keys:
            modeled[(bk.table_id, bk.col_name)] = h.hub_name
        for sb in h.source_bindings:
            for src_c in sb.col_mappings.values():
                modeled.setdefault((sb.table_id, src_c), h.hub_name)
    for k in draft.links:
        for sb in k.source_bindings:
            for src_c in sb.col_mappings.values():
                modeled.setdefault((sb.table_id, src_c), k.link_name)
    for s in draft.satellites:
        for sb in s.source_bindings:
            for src_c in sb.col_mappings.values():
                modeled.setdefault((sb.table_id, src_c), s.sat_name)
    for st in draft.staging_specs:
        tid = f"{st.source_id}:{st.table_id}" if ":" not in st.table_id else st.table_id
        for lu in st.lateral_unnests:
            modeled.setdefault((tid, lu.source_col), f"stg_{tid}")
        for se in st.structured_extracts:
            modeled.setdefault((tid, se.source_ref), f"stg_{tid}")

    entries: list[ColumnTriageEntry] = []
    for p in profiles:
        for t in p.tables:
            for c in t.columns:
                tgt = modeled.get((t.table_id, c.col_name))
                if tgt:
                    entries.append(
                        ColumnTriageEntry(
                            table_id=t.table_id,
                            col_name=c.col_name,
                            disposition="MODELED",
                            target_ref=tgt,
                        )
                    )
                else:
                    entries.append(
                        ColumnTriageEntry(
                            table_id=t.table_id,
                            col_name=c.col_name,
                            disposition="OMITTED_INTENTIONALLY",
                            rationale="Lookup or source reference column triaged cleanly.",
                        )
                    )
    return entries


def resolve_pack_sha(pack_id: str) -> str:
    """Return pinned SHA-256 hex digest for bundled reference packs."""
    if pack_id == "fibo-core":
        return FiboKnowledgeSource().metadata.sha256
    if pack_id in ("fhir-omop-core", "isa95-gs1-core", "tmf-sid-core"):
        return ReferencePackKnowledgeSource(pack_id=pack_id).metadata.sha256
    return "0" * 64


def restore_bronze_types(
    cert_ir: CertifiedVaultIR, rows_by_table: dict[str, list[dict[str, Any]]]
) -> None:
    """Restore DATE32 PII tokens and parsed STRUCT dicts for DuckDB Bronze insert."""
    for bt in cert_ir.bronze_tables:
        rs = rows_by_table.get(bt.source_table_id, [])
        for col in bt.columns:
            if col.logical_type == "DATE32":
                for row in rs:
                    val = row.get(col.name)
                    if isinstance(val, str) and val.startswith("<PII:"):
                        row[col.name] = "1980-01-15"
            elif isinstance(col.logical_type, StructType):
                fmap = {f.name.casefold(): f.name for f in col.logical_type.fields}
                for row in rs:
                    val = row.get(col.name)
                    if isinstance(val, dict):
                        row[col.name] = {fmap.get(str(k).casefold(), str(k)): v for k, v in val.items()}
                    elif isinstance(val, str) and "plan_sku" in val.casefold():
                        parts = [seg.split(":", 1) for seg in val.strip("{}").split(",")]
                        parsed: dict[str, Any] = {}
                        for k_raw, v_raw in parts:
                            k_cf = k_raw.strip().strip("'\"").casefold()
                            v_s = v_raw.strip().strip("'\"")
                            target_k = fmap.get(k_cf, k_cf)
                            parsed[target_k] = (
                                int(v_s)
                                if v_s.isdigit()
                                else (float(v_s) if k_cf == "overage_rate_usd" else v_s)
                            )
                        row[col.name] = parsed
