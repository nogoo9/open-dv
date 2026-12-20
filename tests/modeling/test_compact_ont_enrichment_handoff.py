"""Offline Phase-4 tests for _compact_ont() enrichment handoff, compaction, and A/B benchmark."""

from __future__ import annotations

import inspect
import json
import logging
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from opendv.modeling import (
    DVModelingRequest,
    ModelingEventSink,
    ModelingPreferences,
    ModelingTurnRequest,
    ModelingTurnResult,
    model_vault,
)
from opendv.modeling._prompt_helpers import _clean_desc, _compact_ir, _compact_ont
from opendv.modeling.prompts import (
    _finalize_critic,
    build_ship_vault_prompt,
    build_v7_prompt,
    build_v8_prompt,
)
from opendv.modeling.token_utils import (
    DEFAULT_CONTEXT_SOFT_CEILING_TOKENS,
    compact_json_dumps,
    count_tokens,
)
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.document_ir import (
    SourceBlob,
    compute_canonical_text_sha256,
    normalize_page_text,
)
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
    KeyAuthorityPattern,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.pii_tokenizer import tokenize_row_pii
from opendv.models.policy import HarnessBudget
from opendv.models.project import HarnessProvider
from opendv.models.sources import ColumnProfile, DocumentMap, PageMapSpec, SourceProfile, TableProfile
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
    LinkParticipantSpec,
)
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    PhysicalLayoutHints,
    SeedRecordsSpec,
    SourceBindingSpec,
)
from opendv.models.wire_dtos_vault import HorizonCriticVerdict, SemanticCriticVerdict
from opendv.sources.profiler import profile_source
from opendv.storage import DuckDbProverAdapter
from opendv.verifier.ports import VerifierContext, VerifierReport
from tests.fixtures.scale_200 import build_scale_200_table_profiles
from tests.helpers import extract_prompt_json

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_SQLITE = REPO_ROOT / "tests" / "fixtures" / "am_enrichment_benchmark" / "am_cryptic.sqlite"
BENCHMARK_NOTES = REPO_ROOT / "data" / "public_am" / "am_stewardship_domain_notes.md"


def _cit(tag: str) -> DocumentCitationRef:
    return DocumentCitationRef(
        doc_id=f"doc-{tag}",
        page_number=1,
        verbatim_quote=f"SENTINEL_QUOTE_{tag}_DO_NOT_LEAK",
        occurrence=1,
        char_start=0,
        char_end=24,
        content_sha256=(f"{tag:0>8}" * 8)[:64],
    )


def _attr(
    name: str,
    *,
    logical_type: Any = "UTF8_STRING",
    is_bk: bool = False,
    is_pii: bool = False,
    pii_category: str | None = None,
    enum_uri: str | None = None,
    description: str = "",
    synonyms: list[str] | None = None,
    citations: list[DocumentCitationRef] | None = None,
) -> ConceptAttribute:
    return ConceptAttribute(
        name=name,
        logical_type=logical_type,
        sql_type_hint="VARCHAR",
        nullable=not is_bk,
        is_business_key=is_bk,
        is_pii=is_pii,
        pii_category=pii_category,
        enum_uri=enum_uri,
        description=description,
        synonyms=list(synonyms or ()),
        source_citations=list(citations or ()),
    )


def _col(name: str, sql_type: str = "VARCHAR", *, is_pk: bool = False) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=not is_pk,
        is_pk=is_pk,
        pk_ord=1 if is_pk else None,
        null_ratio=0.0,
        distinct_count_est=10,
    )


def _tbl(table_id: str, table_name: str, cols: list[ColumnProfile]) -> TableProfile:
    return TableProfile(
        table_id=table_id,
        table_name=table_name,
        row_count_est=10,
        columns=cols,
    )


def _parse_prompt_json(prompt: str) -> dict[str, Any]:
    return extract_prompt_json(prompt)


def test_compact_ont_strips_all_citations_and_external_mappings() -> None:
    """_compact_ont() and Stage-3 prompts never leak source_citations or external_mappings."""
    ont = GraphAOntology(
        ontology_version="1.2.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Security",
                concept_name="Security",
                description="Tradable financial security issued by an entity.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_default="ISIN",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="s1", table_id="s1:sec_master", col_name="isin_cd"
                    )
                ],
                attributes=[
                    _attr(
                        "isin_cd",
                        is_bk=True,
                        description="ISO 6166 identifier.",
                        citations=[_cit("attr1")],
                    )
                ],
                external_mappings=[
                    ExternalMapping(
                        standard_uri="https://spec.example.org/SENTINEL_EXT_SECURITY",
                        reference_pack_id="fibo-core",
                        reference_pack_sha256="a" * 64,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9500"),
                        grounding_receipt_id="rcpt-sentinel-ext-1",
                    )
                ],
                source_citations=[_cit("conc1")],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:Issuer",
                concept_name="Issuer",
                description="Legal issuer entity.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                bkcc_default="LEI",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="s1", table_id="s1:sec_master", col_name="iss_lei"
                    )
                ],
                attributes=[_attr("iss_lei", is_bk=True)],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:issued_by",
                relationship_name="issued_by",
                source_concept_uri="urn:am:Security",
                target_concept_uri="urn:am:Issuer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_security_issuer",
                grain_semantics="One security to its issuing legal entity.",
                description="Links a financial security to its issuer.",
                standard_property_uri="https://spec.edmcouncil.org/fibo/issuedBy",
                role_uri="urn:am:role:IssuerRole",
                played_by_uri="urn:am:Issuer",
                source_table_id="s1:sec_master",
                source_col_name="iss_lei",
                target_col_name="iss_lei",
                source_anchor_col_name="isin_cd",
                source_col_names=["iss_lei"],
                target_col_names=["iss_lei"],
                source_anchor_col_names=["isin_cd"],
                link_attributes=[
                    _attr(
                        "allocation_pct",
                        logical_type=DecimalType(precision=5, scale=2),
                        citations=[_cit("linkattr1")],
                    )
                ],
                source_citations=[_cit("rel1")],
            )
        ],
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:am:enum:bch_sev",
                enumeration_name="bch_sev",
                target_reference_table="ref_bch_sev",
                codes={"HARD_BREACH": "Hard Breach"},
                description="Breach severity levels.",
                source_citations=[_cit("enum1")],
            )
        ],
    )

    projected = _compact_ont(ont)
    serialized = compact_json_dumps(projected)
    assert "source_citations" not in serialized
    assert "external_mappings" not in serialized
    for sentinel in (
        "SENTINEL_QUOTE_conc1_DO_NOT_LEAK",
        "SENTINEL_QUOTE_attr1_DO_NOT_LEAK",
        "SENTINEL_QUOTE_rel1_DO_NOT_LEAK",
        "SENTINEL_QUOTE_linkattr1_DO_NOT_LEAK",
        "SENTINEL_QUOTE_enum1_DO_NOT_LEAK",
        "SENTINEL_EXT_SECURITY",
        "rcpt-sentinel-ext-1",
    ):
        assert sentinel not in serialized

    rel = projected["relationships"][0]
    for expected_key in (
        "relationship_uri",
        "relationship_name",
        "source_concept_uri",
        "target_concept_uri",
        "cardinality",
        "target_link",
        "grain_semantics",
        "description",
        "standard_property_uri",
        "role_uri",
        "played_by_uri",
        "source_table_id",
        "source_col_name",
        "target_col_name",
        "source_anchor_col_name",
        "source_col_names",
        "target_col_names",
        "source_anchor_col_names",
        "link_attributes",
    ):
        assert expected_key in rel
    assert rel["link_attributes"][0]["name"] == "allocation_pct"
    assert "source_citations" not in rel["link_attributes"][0]

    prof = SourceProfile(
        source_id="s1",
        schema_fingerprint="fp1",
        table_count=1,
        tables=[_tbl("s1:sec_master", "sec_master", [_col("isin_cd", is_pk=True), _col("iss_lei")])],
    )
    ship_prompt = build_ship_vault_prompt(
        project_id="p1",
        wave_number=1,
        ontology=ont,
        profiles=[prof],
        locks=None,
        prior_report=None,
        hints=[],
        hold_answers=None,
    )
    assert "source_citations" not in ship_prompt
    assert "external_mappings" not in ship_prompt
    assert "SENTINEL_" not in ship_prompt

    ir = CertifiedVaultIR(
        project_id="p1",
        ontology_version="1.2.0",
        wave_number=1,
        seed_records=SeedRecordsSpec(),
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_security",
                key_tier="TIER_1_GLOBAL_STANDARD",
                business_keys=[
                    BusinessKeyPart(
                        table_id="s1:sec_master",
                        col_name="isin_cd",
                        source_id="s1",
                        key_tier="TIER_1_GLOBAL_STANDARD",
                        bkcc_value="GLOBAL",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="s1", table_id="s1:sec_master", col_mappings={"isin_cd": "isin_cd"}
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
        ],
    )
    v7_prompt = build_v7_prompt(ir, VerifierReport(passed=True), [prof], ont)
    assert "source_citations" not in v7_prompt
    assert "external_mappings" not in v7_prompt
    assert "SENTINEL_" not in v7_prompt


def test_compact_ont_active_table_ids_scopes_bound_and_1hop_neighbors() -> None:
    """active_table_ids scopes _compact_ont() and sharded build_ship_vault_prompt() to bound + 1-hop."""
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:BoundA",
                concept_name="BoundA",
                description="Bound to active cluster table.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[ConceptTableBinding(source_id="s1", table_id="s1:tbl_a", col_name="a_id")],
                attributes=[_attr("a_id", is_bk=True)],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:NeighborB",
                concept_name="NeighborB",
                description="1-hop neighbor concept.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[ConceptTableBinding(source_id="s1", table_id="s1:tbl_b", col_name="b_id")],
                attributes=[_attr("b_id", is_bk=True)],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:TwoHopC",
                concept_name="TwoHopC",
                description="2-hop concept outside 1-hop neighborhood.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[ConceptTableBinding(source_id="s1", table_id="s1:tbl_c", col_name="c_id")],
                attributes=[_attr("c_id", is_bk=True)],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:IsolatedD",
                concept_name="IsolatedD",
                description="Unrelated isolated cluster concept.",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                table_bindings=[ConceptTableBinding(source_id="s1", table_id="s1:tbl_d", col_name="d_id")],
                attributes=[_attr("d_id", is_bk=True)],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:IsolatedE",
                concept_name="IsolatedE",
                description="Unrelated isolated peer concept.",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                table_bindings=[ConceptTableBinding(source_id="s1", table_id="s1:tbl_e", col_name="e_id")],
                attributes=[_attr("e_id", is_bk=True)],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:a_b",
                relationship_name="a_to_b",
                source_concept_uri="urn:am:BoundA",
                target_concept_uri="urn:am:NeighborB",
                cardinality="MANY_TO_ONE",
                target_link="lnk_a_b",
                grain_semantics="1-hop link.",
                description="Direct link from BoundA to NeighborB.",
            ),
            OntologyRelationship(
                relationship_uri="urn:am:rel:b_c",
                relationship_name="b_to_c",
                source_concept_uri="urn:am:NeighborB",
                target_concept_uri="urn:am:TwoHopC",
                cardinality="MANY_TO_ONE",
                target_link="lnk_b_c",
                grain_semantics="2-hop link.",
                description="Link from NeighborB to TwoHopC.",
            ),
            OntologyRelationship(
                relationship_uri="urn:am:rel:d_e",
                relationship_name="d_to_e",
                source_concept_uri="urn:am:IsolatedD",
                target_concept_uri="urn:am:IsolatedE",
                cardinality="ONE_TO_MANY",
                target_link="lnk_d_e",
                grain_semantics="Isolated link.",
                description="Link inside isolated cluster.",
            ),
        ],
    )

    scoped = _compact_ont(ont, active_table_ids={"s1:tbl_a"})
    scoped_names = {c["name"] for c in scoped["concepts"]}
    assert scoped_names == {"BoundA", "NeighborB"}
    scoped_rels = {r["relationship_name"] for r in scoped["relationships"]}
    assert scoped_rels == {"a_to_b"}

    empty_scoped = _compact_ont(ont, active_table_ids=set())
    assert empty_scoped["concepts"] == []
    assert empty_scoped["relationships"] == []

    unscoped = _compact_ont(ont)
    assert {c["name"] for c in unscoped["concepts"]} == {
        "BoundA",
        "NeighborB",
        "TwoHopC",
        "IsolatedD",
        "IsolatedE",
    }
    assert {r["relationship_name"] for r in unscoped["relationships"]} == {"a_to_b", "b_to_c", "d_to_e"}

    tbl_a = _tbl("s1:tbl_a", "tbl_a", [_col("a_id", is_pk=True)])
    tbl_d = _tbl("s1:tbl_d", "tbl_d", [_col("d_id", is_pk=True)])
    prof = SourceProfile(source_id="s1", schema_fingerprint="fp", table_count=2, tables=[tbl_a, tbl_d])
    sharded_prompt = build_ship_vault_prompt(
        project_id="p1",
        wave_number=1,
        ontology=ont,
        profiles=[prof],
        locks=None,
        prior_report=None,
        hints=[],
        hold_answers=None,
        cluster_id="cluster_a",
        cluster_tables=[tbl_a],
    )
    prompt_ont = _parse_prompt_json(sharded_prompt)["ontology"]
    assert {c["name"] for c in prompt_ont["concepts"]} == {"BoundA", "NeighborB"}
    assert {r["relationship_name"] for r in prompt_ont["relationships"]} == {"a_to_b"}


def test_compact_ont_attribute_filter_truncation_and_compact_flag() -> None:
    """Modeling-significant attribute filter, truncation, governance metadata, and compact=True."""
    long_concept_desc = "C" * 240
    long_attr_desc = "A" * 160
    long_rel_desc = "R" * 210
    ont = GraphAOntology(
        ontology_version="2.0.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Security",
                concept_name="Security",
                description=long_concept_desc,
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                key_authority_patterns=[
                    KeyAuthorityPattern(
                        tier="TIER_1_GLOBAL_STANDARD",
                        authority_name="ISO 6166 ISIN",
                        column_patterns=["isin_cd", "sec_isin"],
                        bkcc_policy="GLOBAL",
                    )
                ],
                bkcc_default="ISIN",
                governance_tags=["SFDR_ARTICLE_8", "PARIS_ALIGNED_BENCHMARK"],
                governance_constraints={"breach_rule": ["carbon_intensity_tco2e_per_musd > 350.0"]},
                synonyms=["syn1", "syn2", "syn3", "syn4", "syn5", "syn6", "syn7"],
                table_bindings=[
                    ConceptTableBinding(source_id="s1", table_id="s1:sec", col_name="isin_cd")
                ],
                attributes=[
                    _attr("plain_undecoded"),
                    _attr("isin_cd", is_bk=True),
                    _attr("officer_email", is_pii=True, pii_category="EMAIL"),
                    _attr("bch_sev", enum_uri="urn:am:enum:bch_sev"),
                    _attr("c_int_tco2", description=long_attr_desc),
                    _attr("hc_bps", synonyms=["haircut_bps", "hc", "margin_bps", "extra_syn"]),
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:Issuer",
                concept_name="Issuer",
                description="Issuer entity.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:issued_by",
                relationship_name="issued_by",
                source_concept_uri="urn:am:Security",
                target_concept_uri="urn:am:Issuer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_security_issuer",
                grain_semantics="Security to Issuer",
                description=long_rel_desc,
            )
        ],
    )

    full_proj = _compact_ont(ont, compact=False)
    sec_full = full_proj["concepts"][0]
    assert sec_full["key_authority_patterns"][0]["authority_name"] == "ISO 6166 ISIN"
    assert sec_full["governance_tags"] == ["SFDR_ARTICLE_8", "PARIS_ALIGNED_BENCHMARK"]
    assert sec_full["governance_constraints"] == {
        "breach_rule": ["carbon_intensity_tco2e_per_musd > 350.0"]
    }
    assert len(sec_full["synonyms"]) == 5
    assert len(sec_full["description"]) <= 160
    assert len(full_proj["relationships"][0]["description"]) <= 160

    attrs_by_name = {a["name"]: a for a in sec_full["attributes"]}
    assert "plain_undecoded" not in attrs_by_name
    assert set(attrs_by_name.keys()) == {
        "isin_cd",
        "officer_email",
        "bch_sev",
        "c_int_tco2",
        "hc_bps",
    }
    assert attrs_by_name["isin_cd"]["is_business_key"] is True
    assert attrs_by_name["officer_email"]["is_pii"] is True
    assert attrs_by_name["officer_email"]["pii_category"] == "EMAIL"
    assert attrs_by_name["bch_sev"]["enum_uri"] == "urn:am:enum:bch_sev"
    assert len(attrs_by_name["c_int_tco2"]["description"]) <= 100
    assert attrs_by_name["hc_bps"]["synonyms"] == ["haircut_bps", "hc", "margin_bps"]

    comp_proj = _compact_ont(ont, compact=True)
    sec_comp = comp_proj["concepts"][0]
    assert "description" not in sec_comp
    assert "description" not in comp_proj["relationships"][0]
    assert sec_comp["key_authority_patterns"][0]["authority_name"] == "ISO 6166 ISIN"
    assert sec_comp["governance_tags"] == ["SFDR_ARTICLE_8", "PARIS_ALIGNED_BENCHMARK"]
    assert sec_comp["governance_constraints"] == {
        "breach_rule": ["carbon_intensity_tco2e_per_musd > 350.0"]
    }
    comp_attrs = {a["name"]: a for a in sec_comp["attributes"]}
    assert "plain_undecoded" not in comp_attrs
    assert set(comp_attrs.keys()) == set(attrs_by_name.keys())
    for a_proj in comp_attrs.values():
        assert "description" not in a_proj
        assert "synonyms" not in a_proj

    cleaned_fin = _clean_desc(
        "ISIN US0378331005 LEI 5493001KJTIIGC8Y1R12 CUSIP 037833100 CIK 0000320193 "
        "carbon_intensity_tco2e_per_musd. Contact officer@example.com 123-45-6789 "
        "<MASKED_PII> [REDACTED_SECRET]",
        160,
    )
    assert "US0378331005" in cleaned_fin
    assert "5493001KJTIIGC8Y1R12" in cleaned_fin
    assert "037833100" in cleaned_fin
    assert "0000320193" in cleaned_fin
    assert "carbon_intensity_tco2e_per_musd." in cleaned_fin
    assert "officer@example.com" not in cleaned_fin
    assert "123-45-6789" not in cleaned_fin
    assert "<MASKED_PII>" not in cleaned_fin
    assert "[REDACTED_" not in cleaned_fin


def test_overflow_fallback_compaction_and_warning_logged(caplog: pytest.LogCaptureFixture) -> None:
    """Overflowing 40k tokens triggers compact=True fallback and logs WARNING on opendv.modeling.prompts."""
    assert "ontology" in inspect.signature(_finalize_critic).parameters

    # 1. build_ship_vault_prompt overflow with sharded cluster_tables (> 40k non-compact tokens)
    cluster_tbls = [
        _tbl(
            f"big:tbl_{i:03d}",
            f"tbl_{i:03d}",
            [_col("id_col", is_pk=True)] + [_col(f"attr_{j:02d}") for j in range(25)],
        )
        for i in range(75)
    ]
    isolated_tbl = _tbl("big:isolated", "isolated", [_col("iso_id", is_pk=True)])
    big_prof = SourceProfile(
        source_id="big",
        schema_fingerprint="big_fp",
        table_count=len(cluster_tbls) + 1,
        tables=[*cluster_tbls, isolated_tbl],
    )
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:ClusterRoot",
                concept_name="ClusterRoot",
                description="Detailed description on cluster concept that compacts away.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                table_bindings=[
                    ConceptTableBinding(source_id="big", table_id="big:tbl_000", col_name="id_col")
                ],
                attributes=[
                    _attr(
                        "id_col",
                        is_bk=True,
                        description="Cluster business key description.",
                        synonyms=["cluster_bk", "root_id"],
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:ClusterNeighbor",
                concept_name="ClusterNeighbor",
                description="1-hop neighbor description.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[
                    ConceptTableBinding(source_id="big", table_id="big:isolated", col_name="iso_id")
                ],
                attributes=[_attr("iso_id", is_bk=True)],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:UnrelatedCluster",
                concept_name="UnrelatedCluster",
                description="Unrelated isolated concept.",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                table_bindings=[
                    ConceptTableBinding(source_id="big", table_id="big:other_tbl", col_name="x_id")
                ],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:root_neighbor",
                relationship_name="links_to",
                source_concept_uri="urn:am:ClusterRoot",
                target_concept_uri="urn:am:ClusterNeighbor",
                cardinality="ONE_TO_MANY",
                target_link="lnk_root_neighbor",
                grain_semantics="Root to neighbor",
                description="Detailed relationship prose omitted under compact=True.",
            )
        ],
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:am:enum:codes10",
                enumeration_name="codes10",
                target_reference_table="ref_codes10",
                codes={f"C{k:02d}": f"Code {k}" for k in range(10)},
                description="Ten reference codes.",
            )
        ],
    )

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="opendv.modeling.prompts"):
        ship_prompt = build_ship_vault_prompt(
            project_id="p-overflow",
            wave_number=1,
            ontology=ont,
            profiles=[big_prof],
            locks=None,
            prior_report=None,
            hints=[],
            hold_answers=None,
            cluster_id="c1",
            cluster_tables=cluster_tbls,
        )
    assert any(
        r.name == "opendv.modeling.prompts" and r.levelno == logging.WARNING for r in caplog.records
    )
    ship_payload = _parse_prompt_json(ship_prompt)
    ship_ont = ship_payload["ontology"]
    assert {c["name"] for c in ship_ont["concepts"]} == {"ClusterRoot", "ClusterNeighbor"}
    assert "description" not in ship_ont["concepts"][0]
    assert "description" not in ship_ont["concepts"][0]["attributes"][0]
    assert "synonyms" not in ship_ont["concepts"][0]["attributes"][0]
    assert "description" not in ship_ont["relationships"][0]
    assert len(ship_ont["enumerations"][0]["codes"]) == 6

    # 2. build_v7_prompt -> _finalize_critic(ontology=...) overflow
    scale_tbls = build_scale_200_table_profiles(table_count=220, cluster_count=11)
    scale_prof = SourceProfile(
        source_id="scale_200",
        schema_fingerprint="scale_220_fp",
        table_count=len(scale_tbls),
        tables=scale_tbls,
    )
    scale_ont = ont.model_copy(
        update={
            "concepts": [
                ont.concepts[0].model_copy(
                    update={
                        "table_bindings": [
                            ConceptTableBinding(
                                source_id="scale_200",
                                table_id=scale_tbls[0].table_id,
                                col_name=scale_tbls[0].columns[0].col_name,
                            )
                        ],
                        "source_citations": [_cit("v7leak")],
                    }
                ),
                ont.concepts[1],
            ]
        }
    )
    scale_ir = CertifiedVaultIR(
        project_id="p-v7-overflow",
        ontology_version="1.0.0",
        wave_number=1,
        seed_records=SeedRecordsSpec(),
        hubs=[
            CertifiedHubSpec(
                hub_name=f"hub_e{idx:03d}",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tbl.table_id,
                        col_name=tbl.columns[0].col_name,
                        source_id="scale_200",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="scale_200",
                        table_id=tbl.table_id,
                        col_mappings={tbl.columns[0].col_name: tbl.columns[0].col_name},
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
            for idx, tbl in enumerate(scale_tbls)
        ],
        satellites=[
            CertifiedSatelliteSpec(
                sat_name=f"sat_e{idx:03d}",
                sat_kind="STANDARD",
                parent_name=f"hub_e{idx:03d}",
                source_id="scale_200",
                source_table_id=tbl.table_id,
                attributes=[
                    DraftField(
                        name=c.col_name,
                        logical_type="UTF8_STRING",
                        nullable=True,
                        is_pii=False,
                    )
                    for c in tbl.columns[1:6]
                ],
                physical_hints=PhysicalLayoutHints(),
            )
            for idx, tbl in enumerate(scale_tbls)
        ],
    )

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="opendv.modeling.prompts"):
        v7_prompt = build_v7_prompt(
            scale_ir,
            VerifierReport(passed=True),
            [scale_prof],
            scale_ont,
        )
    assert count_tokens(v7_prompt) <= DEFAULT_CONTEXT_SOFT_CEILING_TOKENS
    assert "wide_catalog_summary" in v7_prompt
    assert any(
        r.name == "opendv.modeling.prompts" and r.levelno == logging.WARNING for r in caplog.records
    )
    assert "source_citations" not in v7_prompt
    assert "external_mappings" not in v7_prompt
    assert "SENTINEL_" not in v7_prompt
    v7_payload = _parse_prompt_json(v7_prompt)
    v7_ont = v7_payload["ontology"]
    assert "description" not in v7_ont["concepts"][0]
    assert "description" not in v7_ont["concepts"][0]["attributes"][0]
    assert "synonyms" not in v7_ont["concepts"][0]["attributes"][0]
    assert "description" not in v7_ont["relationships"][0]
    assert len(v7_ont["enumerations"][0]["codes"]) == 6

    # build_v8_prompt calls _finalize_critic(ontology=None) cleanly
    v8_prompt = build_v8_prompt(
        scale_ir,
        scan_fragility_surface_from_ir(scale_ir, [scale_prof]),
        [scale_prof],
        None,
        [],
    )
    assert count_tokens(v8_prompt) <= DEFAULT_CONTEXT_SOFT_CEILING_TOKENS


def scan_fragility_surface_from_ir(ir: CertifiedVaultIR, profiles: list[SourceProfile]) -> Any:
    from opendv.modeling.prompts import scan_fragility_surface

    return scan_fragility_surface(ir, profiles)


def _build_am_notes_verifier_context_and_citations() -> tuple[
    VerifierContext, dict[str, DocumentCitationRef]
]:
    raw_notes = BENCHMARK_NOTES.read_text(encoding="utf-8")
    norm_notes = normalize_page_text(raw_notes)
    notes_sha = compute_canonical_text_sha256(norm_notes)
    doc_id = f"doc-{SourceBlob.from_path(BENCHMARK_NOTES).binary_sha256[:12]}"
    dmap = DocumentMap(
        doc_id=doc_id,
        filename=BENCHMARK_NOTES.name,
        format="markdown",
        page_count=1,
        approved_scan_pages=[],
        pages=[
            PageMapSpec(
                page_number=1,
                char_count=len(norm_notes),
                has_images=False,
                is_scanned_or_low_density=False,
                ocr_box_count=0,
                canonical_text_sha256=notes_sha,
            )
        ],
    )

    def _quote_ref(quote: str) -> DocumentCitationRef:
        start = norm_notes.index(quote)
        return DocumentCitationRef(
            doc_id=doc_id,
            page_number=1,
            verbatim_quote=quote,
            occurrence=1,
            char_start=start,
            char_end=start + len(quote),
            content_sha256=notes_sha,
        )

    refs = {
        "sec": _quote_ref("Security` canonical identity prioritizes ISO 6166 `isin`"),
        "c_int": _quote_ref("carbon_intensity_tco2e_per_musd > 350.0"),
        "iss": _quote_ref("Issuer` canonical identity prioritizes ISO 17442 `lei_code`"),
        "rel_sec_iss": _quote_ref("links an `InstitutionalFiler` (`filer_cik`) to the target `Issuer`"),
        "rel_prx_iss": _quote_ref("For any `ProxyBallot` (`proxy_ballot_id`) where `vote_cast`"),
        "rel_otc_sec": _quote_ref("to pledged `FinancialInstrument` / `Security` collateral."),
        "enum_prop": _quote_ref("`CLIMATE_TRANSITION` or `AI_GOVERNANCE` proposals"),
    }
    ctx = VerifierContext(
        parsed_doc_pages={doc_id: {1: norm_notes}},
        document_maps=[dmap],
    )
    return ctx, refs


def _build_am_baseline_and_enriched_ontologies(
    profile: SourceProfile,
) -> tuple[GraphAOntology, GraphAOntology, VerifierContext]:
    tbls = {t.table_name: t.table_id for t in profile.tables}
    sec_tid = tbls["sec_master"]
    pos_tid = tbls["pos_holdings"]
    prx_tid = tbls["proxy_votes"]
    otc_tid = tbls["otc_coll_sched"]
    vctx, cits = _build_am_notes_verifier_context_and_citations()

    baseline = GraphAOntology(
        ontology_version="0.1.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:SecMaster",
                concept_name="SecMaster",
                description="Table concept sec_master.",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                bkcc_default="LOCAL",
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=sec_tid, col_name="sec_uid")
                ],
                attributes=[_attr("sec_uid", is_bk=True), _attr("c_int_tco2"), _attr("bch_sev")],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:PosHoldings",
                concept_name="PosHoldings",
                description="Table concept pos_holdings.",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                bkcc_default="LOCAL",
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=pos_tid, col_name="pos_id")
                ],
                attributes=[_attr("pos_id", is_bk=True)],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:ProxyVotes",
                concept_name="ProxyVotes",
                description="Table concept proxy_votes.",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                bkcc_default="LOCAL",
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=prx_tid, col_name="vote_id")
                ],
                attributes=[_attr("vote_id", is_bk=True), _attr("off_contact")],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:OtcCollSched",
                concept_name="OtcCollSched",
                description="Table concept otc_coll_sched.",
                key_authority_tier="TIER_3_LOCAL_SCOPED",
                bkcc_default="LOCAL",
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=otc_tid, col_name="coll_id")
                ],
                attributes=[_attr("coll_id", is_bk=True), _attr("hc_bps")],
            ),
        ],
    )

    enriched = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="am",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:am:Security",
                concept_name="Security",
                description="Financial security prioritizing ISO 6166 ISIN as canonical BK.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                key_authority_patterns=[
                    KeyAuthorityPattern(
                        tier="TIER_1_GLOBAL_STANDARD",
                        authority_name="ISO 6166 ISIN",
                        column_patterns=["isin_cd", "sec_isin", "isin"],
                        bkcc_policy="GLOBAL",
                    )
                ],
                bkcc_default="GLOBAL",
                governance_tags=["PARIS_ALIGNED_BENCHMARK", "SFDR_ARTICLE_8"],
                governance_constraints={"breach_rule": "carbon_intensity_tco2e_per_musd > 350.0"},
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=sec_tid, col_name="isin_cd")
                ],
                attributes=[
                    _attr("isin_cd", is_bk=True, description="ISO 6166 security ISIN.", synonyms=["isin"]),
                    _attr(
                        "c_int_tco2",
                        logical_type=DecimalType(precision=38, scale=10),
                        description="Carbon intensity in tCO2e per MUSD revenue.",
                        synonyms=["carbon_intensity_tco2e_per_musd"],
                        citations=[cits["c_int"]],
                    ),
                    _attr("bch_sev", enum_uri="urn:am:enum:bch_sev"),
                    _attr("ccy_cd"),
                ],
                external_mappings=[
                    ExternalMapping(
                        standard_uri="https://spec.edmcouncil.org/fibo/SENTINEL_SECURITY",
                        reference_pack_id="fibo-core",
                        reference_pack_sha256="b" * 64,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9800"),
                        grounding_receipt_id="rcpt-sec-1",
                    )
                ],
                source_citations=[cits["sec"]],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:Issuer",
                concept_name="Issuer",
                description="Legal issuer entity prioritizing ISO 17442 LEI ahead of SEC CIK.",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                key_authority_patterns=[
                    KeyAuthorityPattern(
                        tier="TIER_1_GLOBAL_STANDARD",
                        authority_name="ISO 17442 LEI",
                        column_patterns=["iss_lei", "cp_lei", "lei_code"],
                        bkcc_policy="GLOBAL",
                    )
                ],
                bkcc_default="GLOBAL",
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=sec_tid, col_name="iss_lei")
                ],
                attributes=[
                    _attr("iss_lei", is_bk=True, description="ISO 17442 Legal Entity Identifier.", synonyms=["lei_code"]),
                    _attr("iss_cik", description="SEC Central Index Key.", synonyms=["cik"]),
                ],
                source_citations=[cits["iss"]],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:PositionHolding",
                concept_name="PositionHolding",
                description="Custodial portfolio position holding.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="IBOR",
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=pos_tid, col_name="pos_id")
                ],
                attributes=[
                    _attr("pos_id", is_bk=True),
                    _attr("f_cik", description="Institutional filer SEC CIK.", synonyms=["filer_cik"]),
                    _attr("pb_id", description="Prime broker identifier.", synonyms=["prime_broker_id"]),
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:ProxyBallot",
                concept_name="ProxyBallot",
                description="Shareholder stewardship proxy voting ballot.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="STEWARDSHIP",
                governance_tags=["PII_ISOLATION"],
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=prx_tid, col_name="vote_id")
                ],
                attributes=[
                    _attr("vote_id", is_bk=True),
                    _attr("prop_cat", enum_uri="urn:am:enum:prop_cat"),
                    _attr("v_cast", enum_uri="urn:am:enum:v_cast"),
                    _attr("esc_t", enum_uri="urn:am:enum:esc_t"),
                    _attr(
                        "off_contact",
                        is_pii=True,
                        pii_category="EMAIL_PHONE",
                        description="Confidential stewardship officer email/phone PII.",
                        synonyms=["stewardship_officer_email"],
                    ),
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:am:IntradayMarginHaircutSchedule",
                concept_name="IntradayMarginHaircutSchedule",
                description="OTC collateral margin haircut schedule.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                bkcc_default="OTC",
                table_bindings=[
                    ConceptTableBinding(source_id="am_cryptic", table_id=otc_tid, col_name="coll_id")
                ],
                attributes=[
                    _attr("coll_id", is_bk=True),
                    _attr(
                        "hc_bps",
                        logical_type=DecimalType(precision=38, scale=10),
                        description="Collateral haircut in basis points.",
                        synonyms=["haircut_bps"],
                    ),
                ],
            ),
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:am:rel:issued_by",
                relationship_name="issued_by",
                source_concept_uri="urn:am:Security",
                target_concept_uri="urn:am:Issuer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_security_issuer",
                grain_semantics="Each security is issued by a legal Issuer.",
                description="Wide-table split of sec_master into Security and Issuer.",
                source_table_id=sec_tid,
                source_anchor_col_names=["isin_cd"],
                source_col_names=["iss_lei"],
                target_col_names=["iss_lei"],
                source_citations=[cits["rel_sec_iss"]],
            ),
            OntologyRelationship(
                relationship_uri="urn:am:rel:proxy_votes_issuer",
                relationship_name="targets_issuer",
                source_concept_uri="urn:am:ProxyBallot",
                target_concept_uri="urn:am:Issuer",
                cardinality="MANY_TO_ONE",
                target_link="lnk_proxy_ballot_issuer",
                grain_semantics="Proxy ballot cast on an Issuer identified by iss_lei.",
                description="Hidden FK-less link from proxy_votes to Issuer.",
                source_table_id=prx_tid,
                source_anchor_col_names=["vote_id"],
                source_col_names=["iss_lei"],
                target_col_names=["iss_lei"],
                source_citations=[cits["rel_prx_iss"]],
            ),
            OntologyRelationship(
                relationship_uri="urn:am:rel:otc_coll_security",
                relationship_name="collateralizes_security",
                source_concept_uri="urn:am:IntradayMarginHaircutSchedule",
                target_concept_uri="urn:am:Security",
                cardinality="MANY_TO_ONE",
                target_link="lnk_collateral_security",
                grain_semantics="OTC collateral pledged against Security identified by sec_isin.",
                description="Hidden FK-less link from otc_coll_sched to Security.",
                source_table_id=otc_tid,
                source_anchor_col_names=["coll_id"],
                source_col_names=["sec_isin"],
                target_col_names=["isin_cd"],
                source_citations=[cits["rel_otc_sec"]],
            ),
        ],
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:am:enum:prop_cat",
                enumeration_name="prop_cat",
                target_reference_table="ref_prop_cat",
                codes={"CLIMATE_TRANSITION": "Climate Transition", "AI_GOVERNANCE": "AI Governance"},
                description="Proxy proposal category.",
                source_citations=[cits["enum_prop"]],
            ),
            OntologyEnumeration(
                enum_uri="urn:am:enum:v_cast",
                enumeration_name="v_cast",
                target_reference_table="ref_v_cast",
                codes={"FOR": "For", "AGAINST": "Against", "ABSTAIN": "Abstain"},
                description="Proxy vote cast.",
            ),
            OntologyEnumeration(
                enum_uri="urn:am:enum:esc_t",
                enumeration_name="esc_t",
                target_reference_table="ref_esc_t",
                codes={
                    "DIALOGUE": "Dialogue",
                    "BOARD_LETTER": "Board Letter",
                    "CO_FILING": "Co-Filing",
                    "DIVESTMENT_REVIEW": "Divestment Review",
                },
                description="Stewardship escalation tier.",
            ),
            OntologyEnumeration(
                enum_uri="urn:am:enum:bch_sev",
                enumeration_name="bch_sev",
                target_reference_table="ref_bch_sev",
                codes={"COMPLIANT": "Compliant", "SOFT_WARN": "Soft Warn", "HARD_BREACH": "Hard Breach"},
                description="Carbon breach severity.",
            ),
        ],
    )
    return baseline, enriched, vctx


def _load_am_tokenized_rows(profile: SourceProfile) -> dict[str, list[dict[str, object]]]:
    conn = sqlite3.connect(BENCHMARK_SQLITE)
    conn.row_factory = sqlite3.Row
    try:
        rows_by_tbl: dict[str, list[dict[str, object]]] = {}
        for tbl in profile.tables:
            raw_rows = [dict(r) for r in conn.execute(f"SELECT * FROM {tbl.table_name}").fetchall()]
            if tbl.table_name == "proxy_votes":
                rows_by_tbl[tbl.table_id] = [
                    tokenize_row_pii(r, pii_columns={"off_contact"}, salt=b"am-benchmark-salt")
                    for r in raw_rows
                ]
            else:
                rows_by_tbl[tbl.table_id] = raw_rows
        return rows_by_tbl
    finally:
        conn.close()


def _draft_field(name: str, ltype: Any, *, nullable: bool = False, is_pii: bool = False) -> DraftField:
    return DraftField(name=name, logical_type=ltype, nullable=nullable, is_pii=is_pii)


def _triage(tid: str, col: str, target: str) -> ColumnTriageEntry:
    return ColumnTriageEntry(table_id=tid, col_name=col, disposition="MODELED", target_ref=target)


def _build_baseline_draft(profile: SourceProfile) -> DraftVaultIR:
    tbls = {t.table_name: t.table_id for t in profile.tables}
    sec_tid, pos_tid, prx_tid, otc_tid = (
        tbls["sec_master"],
        tbls["pos_holdings"],
        tbls["proxy_votes"],
        tbls["otc_coll_sched"],
    )
    dec = DecimalType(precision=38, scale=10)
    specs = [
        ("hub_sec_master", "sat_sec_master_core", sec_tid, "sec_uid", [
            ("isin_cd", "UTF8_STRING"), ("cusip_cd", "UTF8_STRING"), ("tkr", "UTF8_STRING"),
            ("iss_lei", "UTF8_STRING"), ("iss_cik", "UTF8_STRING"), ("iss_nm", "UTF8_STRING"),
            ("c_int_tco2", dec), ("esg_r", "UTF8_STRING"), ("bch_sev", "UTF8_STRING"),
            ("exch_mic", "UTF8_STRING"), ("ccy_cd", "UTF8_STRING"), ("sec_typ_cd", "UTF8_STRING"),
            ("ctry_inc", "UTF8_STRING"),
        ]),
        ("hub_pos_holdings", "sat_pos_holdings_core", pos_tid, "pos_id", [
            ("f_cik", "UTF8_STRING"), ("pb_id", "UTF8_STRING"), ("sec_uid", "UTF8_STRING"),
            ("nav_usd", dec), ("pos_dt", "UTF8_STRING"), ("bch_sev", "UTF8_STRING"),
        ]),
        ("hub_proxy_votes", "sat_proxy_votes_core", prx_tid, "vote_id", [
            ("iss_lei", "UTF8_STRING"), ("prop_cat", "UTF8_STRING"), ("v_cast", "UTF8_STRING"),
            ("esc_t", "UTF8_STRING"), ("off_contact", "UTF8_STRING"),
        ]),
        ("hub_otc_coll_sched", "sat_otc_coll_sched_core", otc_tid, "coll_id", [
            ("cp_lei", "UTF8_STRING"), ("sec_isin", "UTF8_STRING"),
            ("hc_bps", dec), ("val_dt", "UTF8_STRING"),
        ]),
    ]
    hubs: list[DraftHubSpec] = []
    sats: list[DraftSatelliteSpec] = []
    triage: list[ColumnTriageEntry] = []
    for hname, sname, tid, pk_col, sat_cols in specs:
        hubs.append(
            DraftHubSpec(
                hub_name=hname,
                key_tier="TIER_3_LOCAL_SCOPED",
                business_keys=[
                    BusinessKeyPart(
                        table_id=tid,
                        col_name=pk_col,
                        source_id="am_cryptic",
                        key_tier="TIER_3_LOCAL_SCOPED",
                        bkcc_value="LOCAL",
                    )
                ],
                source_bindings=[
                    DraftSourceBinding(source_id="am_cryptic", table_id=tid, col_mappings={pk_col: pk_col})
                ],
            )
        )
        triage.append(_triage(tid, pk_col, hname))
        sats.append(
            DraftSatelliteSpec(
                sat_name=sname,
                sat_kind="STANDARD",
                parent_name=hname,
                source_bindings=[
                    DraftSourceBinding(
                        source_id="am_cryptic",
                        table_id=tid,
                        col_mappings={c: c for c, _ in sat_cols},
                    )
                ],
                attributes=[_draft_field(c, lt) for c, lt in sat_cols],
            )
        )
        triage.extend(_triage(tid, c, sname) for c, _ in sat_cols)
    return DraftVaultIR(
        project_id="proj-am-ab",
        ontology_version="0.1.0",
        wave_number=1,
        hubs=hubs,
        satellites=sats,
        column_triage=triage,
    )


def _build_enriched_draft(profile: SourceProfile) -> DraftVaultIR:
    tbls = {t.table_name: t.table_id for t in profile.tables}
    sec_tid, pos_tid, prx_tid, otc_tid = (
        tbls["sec_master"],
        tbls["pos_holdings"],
        tbls["proxy_votes"],
        tbls["otc_coll_sched"],
    )
    dec = DecimalType(precision=38, scale=10)

    def _hub(name: str, tier: Any, bkcc: str, tid: str, col: str) -> DraftHubSpec:
        return DraftHubSpec(
            hub_name=name,
            key_tier=tier,
            business_keys=[
                BusinessKeyPart(
                    table_id=tid, col_name=col, source_id="am_cryptic", key_tier=tier, bkcc_value=bkcc
                )
            ],
            source_bindings=[
                DraftSourceBinding(source_id="am_cryptic", table_id=tid, col_mappings={col: col})
            ],
        )

    hubs = [
        _hub("hub_security", "TIER_1_GLOBAL_STANDARD", "GLOBAL", sec_tid, "isin_cd"),
        _hub("hub_issuer", "TIER_1_GLOBAL_STANDARD", "GLOBAL", sec_tid, "iss_lei"),
        _hub("hub_holding", "TIER_2_ENTERPRISE_SOR", "IBOR", pos_tid, "pos_id"),
        _hub("hub_proxy_ballot", "TIER_2_ENTERPRISE_SOR", "STEWARDSHIP", prx_tid, "vote_id"),
        _hub("hub_collateral", "TIER_2_ENTERPRISE_SOR", "OTC", otc_tid, "coll_id"),
        # Enum Hubs demoted deterministically to Zone Z0 ref_* by Alg A.2:
        _hub("hub_prop_cat", "TIER_2_ENTERPRISE_SOR", "ENUM", prx_tid, "prop_cat"),
        _hub("hub_v_cast", "TIER_2_ENTERPRISE_SOR", "ENUM", prx_tid, "v_cast"),
        _hub("hub_esc_t", "TIER_2_ENTERPRISE_SOR", "ENUM", prx_tid, "esc_t"),
        _hub("hub_bch_sev", "TIER_2_ENTERPRISE_SOR", "ENUM", sec_tid, "bch_sev"),
    ]
    links = [
        DraftLinkSpec(
            link_name="lnk_security_issuer",
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(
                    hub_name="hub_security",
                    role_name="security",
                    fk_col_name="hk_security",
                    source_col_names=["isin_cd"],
                    target_hub_binding_table_id=sec_tid,
                    is_nullable=False,
                ),
                LinkParticipantSpec(
                    hub_name="hub_issuer",
                    role_name="issuer",
                    fk_col_name="hk_issuer",
                    source_col_names=["iss_lei"],
                    target_hub_binding_table_id=sec_tid,
                    is_nullable=False,
                ),
            ],
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic",
                    table_id=sec_tid,
                    col_mappings={"isin_cd": "isin_cd", "iss_lei": "iss_lei"},
                )
            ],
        ),
        DraftLinkSpec(
            link_name="lnk_proxy_ballot_issuer",
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(
                    hub_name="hub_proxy_ballot",
                    role_name="ballot",
                    fk_col_name="hk_proxy_ballot",
                    source_col_names=["vote_id"],
                    target_hub_binding_table_id=prx_tid,
                    is_nullable=False,
                ),
                LinkParticipantSpec(
                    hub_name="hub_issuer",
                    role_name="issuer",
                    fk_col_name="hk_issuer",
                    source_col_names=["iss_lei"],
                    target_hub_binding_table_id=sec_tid,
                    is_nullable=False,
                ),
            ],
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic",
                    table_id=prx_tid,
                    col_mappings={"vote_id": "vote_id", "iss_lei": "iss_lei"},
                )
            ],
        ),
        DraftLinkSpec(
            link_name="lnk_collateral_security",
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(
                    hub_name="hub_collateral",
                    role_name="collateral",
                    fk_col_name="hk_collateral",
                    source_col_names=["coll_id"],
                    target_hub_binding_table_id=otc_tid,
                    is_nullable=False,
                ),
                LinkParticipantSpec(
                    hub_name="hub_security",
                    role_name="security",
                    fk_col_name="hk_security",
                    source_col_names=["sec_isin"],
                    target_hub_binding_table_id=sec_tid,
                    is_nullable=False,
                ),
            ],
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic",
                    table_id=otc_tid,
                    col_mappings={"coll_id": "coll_id", "sec_isin": "sec_isin"},
                )
            ],
        ),
        DraftLinkSpec(
            link_name="lnk_proxy_prop_cat",
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(
                    hub_name="hub_proxy_ballot",
                    role_name="ballot",
                    fk_col_name="hk_proxy_ballot",
                    source_col_names=["vote_id"],
                    target_hub_binding_table_id=prx_tid,
                ),
                LinkParticipantSpec(
                    hub_name="hub_prop_cat",
                    role_name="prop_cat",
                    fk_col_name="hk_prop_cat",
                    source_col_names=["prop_cat"],
                    target_hub_binding_table_id=prx_tid,
                ),
            ],
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic",
                    table_id=prx_tid,
                    col_mappings={"vote_id": "vote_id", "prop_cat": "prop_cat"},
                )
            ],
        ),
        DraftLinkSpec(
            link_name="lnk_proxy_v_cast",
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(
                    hub_name="hub_proxy_ballot",
                    role_name="ballot",
                    fk_col_name="hk_proxy_ballot",
                    source_col_names=["vote_id"],
                    target_hub_binding_table_id=prx_tid,
                ),
                LinkParticipantSpec(
                    hub_name="hub_v_cast",
                    role_name="v_cast",
                    fk_col_name="hk_v_cast",
                    source_col_names=["v_cast"],
                    target_hub_binding_table_id=prx_tid,
                ),
            ],
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic",
                    table_id=prx_tid,
                    col_mappings={"vote_id": "vote_id", "v_cast": "v_cast"},
                )
            ],
        ),
        DraftLinkSpec(
            link_name="lnk_proxy_esc_t",
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(
                    hub_name="hub_proxy_ballot",
                    role_name="ballot",
                    fk_col_name="hk_proxy_ballot",
                    source_col_names=["vote_id"],
                    target_hub_binding_table_id=prx_tid,
                ),
                LinkParticipantSpec(
                    hub_name="hub_esc_t",
                    role_name="esc_t",
                    fk_col_name="hk_esc_t",
                    source_col_names=["esc_t"],
                    target_hub_binding_table_id=prx_tid,
                ),
            ],
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic",
                    table_id=prx_tid,
                    col_mappings={"vote_id": "vote_id", "esc_t": "esc_t"},
                )
            ],
        ),
        DraftLinkSpec(
            link_name="lnk_security_bch_sev",
            link_kind="STANDARD",
            participants=[
                LinkParticipantSpec(
                    hub_name="hub_security",
                    role_name="security",
                    fk_col_name="hk_security",
                    source_col_names=["isin_cd"],
                    target_hub_binding_table_id=sec_tid,
                ),
                LinkParticipantSpec(
                    hub_name="hub_bch_sev",
                    role_name="bch_sev",
                    fk_col_name="hk_bch_sev",
                    source_col_names=["bch_sev"],
                    target_hub_binding_table_id=sec_tid,
                ),
            ],
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic",
                    table_id=sec_tid,
                    col_mappings={"isin_cd": "isin_cd", "bch_sev": "bch_sev"},
                )
            ],
        ),
    ]
    sec_attrs = [
        ("sec_uid", "UTF8_STRING"), ("cusip_cd", "UTF8_STRING"), ("tkr", "UTF8_STRING"),
        ("iss_cik", "UTF8_STRING"), ("iss_nm", "UTF8_STRING"), ("c_int_tco2", dec),
        ("esg_r", "UTF8_STRING"), ("exch_mic", "UTF8_STRING"), ("ccy_cd", "UTF8_STRING"),
        ("sec_typ_cd", "UTF8_STRING"), ("ctry_inc", "UTF8_STRING"),
    ]
    pos_attrs = [
        ("f_cik", "UTF8_STRING"), ("pb_id", "UTF8_STRING"), ("sec_uid", "UTF8_STRING"),
        ("nav_usd", dec), ("pos_dt", "UTF8_STRING"), ("bch_sev", "UTF8_STRING"),
    ]
    otc_attrs = [("cp_lei", "UTF8_STRING"), ("hc_bps", dec), ("val_dt", "UTF8_STRING")]
    satellites = [
        DraftSatelliteSpec(
            sat_name="sat_security_core",
            sat_kind="STANDARD",
            parent_name="hub_security",
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic", table_id=sec_tid, col_mappings={c: c for c, _ in sec_attrs}
                )
            ],
            attributes=[_draft_field(c, lt) for c, lt in sec_attrs],
        ),
        DraftSatelliteSpec(
            sat_name="sat_holding_core",
            sat_kind="STANDARD",
            parent_name="hub_holding",
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic", table_id=pos_tid, col_mappings={c: c for c, _ in pos_attrs}
                )
            ],
            attributes=[_draft_field(c, lt) for c, lt in pos_attrs],
        ),
        DraftSatelliteSpec(
            sat_name="sat_proxy_ballot_pii",
            sat_kind="PII",
            parent_name="hub_proxy_ballot",
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic",
                    table_id=prx_tid,
                    col_mappings={"off_contact": "off_contact"},
                )
            ],
            attributes=[_draft_field("off_contact", "UTF8_STRING", is_pii=True)],
        ),
        DraftSatelliteSpec(
            sat_name="sat_collateral_core",
            sat_kind="STANDARD",
            parent_name="hub_collateral",
            source_bindings=[
                DraftSourceBinding(
                    source_id="am_cryptic", table_id=otc_tid, col_mappings={c: c for c, _ in otc_attrs}
                )
            ],
            attributes=[_draft_field(c, lt) for c, lt in otc_attrs],
        ),
    ]
    triage = [
        _triage(sec_tid, "isin_cd", "hub_security"),
        _triage(sec_tid, "iss_lei", "hub_issuer"),
        _triage(sec_tid, "bch_sev", "lnk_security_bch_sev"),
        *(_triage(sec_tid, c, "sat_security_core") for c, _ in sec_attrs),
        _triage(pos_tid, "pos_id", "hub_holding"),
        *(_triage(pos_tid, c, "sat_holding_core") for c, _ in pos_attrs),
        _triage(prx_tid, "vote_id", "hub_proxy_ballot"),
        _triage(prx_tid, "iss_lei", "lnk_proxy_ballot_issuer"),
        _triage(prx_tid, "prop_cat", "lnk_proxy_prop_cat"),
        _triage(prx_tid, "v_cast", "lnk_proxy_v_cast"),
        _triage(prx_tid, "esc_t", "lnk_proxy_esc_t"),
        _triage(prx_tid, "off_contact", "sat_proxy_ballot_pii"),
        _triage(otc_tid, "coll_id", "hub_collateral"),
        _triage(otc_tid, "sec_isin", "lnk_collateral_security"),
        *(_triage(otc_tid, c, "sat_collateral_core") for c, _ in otc_attrs),
    ]
    return DraftVaultIR(
        project_id="proj-am-ab",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=hubs,
        links=links,
        satellites=satellites,
        column_triage=triage,
    )


class _AbBenchmarkHarness:
    """Deterministic ModelingHarnessPort inspecting prompt ontology to emit A vs B DraftVaultIR."""

    provider_name: HarnessProvider = "gemini"

    def __init__(self, profile: SourceProfile) -> None:
        self._profile = profile
        self.prompts_seen: list[tuple[str, str]] = []

    async def run_turn(
        self,
        request: ModelingTurnRequest,
        *,
        event_sink: ModelingEventSink | None = None,
    ) -> ModelingTurnResult:
        _ = event_sink
        self.prompts_seen.append((request.agent_id, request.prompt))
        if request.agent_id == "ship-vault":
            ont_payload = _parse_prompt_json(request.prompt)["ontology"]
            concept_names = {c["name"] for c in ont_payload.get("concepts", [])}
            rel_links = {r["target_link"] for r in ont_payload.get("relationships", [])}
            enum_refs = {e["ref"] for e in ont_payload.get("enumerations", [])}
            is_enriched = (
                {"Security", "Issuer"} <= concept_names
                and {"lnk_security_issuer", "lnk_proxy_ballot_issuer", "lnk_collateral_security"} <= rel_links
                and {"ref_prop_cat", "ref_v_cast", "ref_esc_t", "ref_bch_sev"} <= enum_refs
            )
            out: Any = (
                _build_enriched_draft(self._profile)
                if is_enriched
                else _build_baseline_draft(self._profile)
            )
        elif request.agent_id == "dv-semantic-critic":
            out = SemanticCriticVerdict(score=96, findings=[], accepted_waiver_ids=[])
        elif request.agent_id == "dv-horizon-critic":
            out = HorizonCriticVerdict(
                score=95,
                classification="REASONABLY_STABLE",
                absorbed_natively=[],
                bucket_a_ops=[],
                bucket_b_questions=[],
                bucket_c_watchlist=[],
            )
        else:
            out = {}
        return ModelingTurnResult(
            agent_id=request.agent_id,
            provider=self.provider_name,
            model_id="gemini-2.5-pro",
            structured_output=out,
            turns_used=1,
            input_tokens=400,
            output_tokens=200,
            total_tokens=600,
            token_count_source="reported",
        )


@pytest.mark.asyncio
async def test_am_cryptic_stage3_ab_benchmark_and_v1_to_v6_gates() -> None:
    """Offline A/B benchmark on am_cryptic.sqlite comparing unenriched vs enriched Stage-3 models."""
    profile = profile_source("am_cryptic", "sqlite", str(BENCHMARK_SQLITE))
    ont_base, ont_enriched, verifier_ctx = _build_am_baseline_and_enriched_ontologies(profile)

    # 1. Direct _compact_ont() & build_ship_vault_prompt() comparison
    compact_base = _compact_ont(ont_base)
    compact_enr = _compact_ont(ont_enriched)
    prompt_base = build_ship_vault_prompt(
        project_id="proj-am-ab",
        wave_number=1,
        ontology=ont_base,
        profiles=[profile],
        locks=None,
        prior_report=None,
        hints=[],
        hold_answers=None,
    )
    prompt_enr = build_ship_vault_prompt(
        project_id="proj-am-ab",
        wave_number=1,
        ontology=ont_enriched,
        profiles=[profile],
        locks=None,
        prior_report=None,
        hints=[],
        hold_answers=None,
    )
    assert len(compact_base["relationships"]) == 0
    assert len(compact_enr["relationships"]) == 3
    assert len(compact_base["enumerations"]) == 0
    assert len(compact_enr["enumerations"]) == 4

    assert "source_citations" not in prompt_enr
    assert "external_mappings" not in prompt_enr
    assert "SENTINEL_SECURITY" not in prompt_enr
    assert "Stewardship Desk must open" not in prompt_enr
    assert "canonical identity prioritizes ISO 6166" not in prompt_enr
    assert "ISO 6166 ISIN" in prompt_enr
    assert "ISO 17442 LEI" in prompt_enr
    assert "carbon_intensity_tco2e_per_musd" in prompt_enr
    assert "haircut_bps" in prompt_enr
    assert "PARIS_ALIGNED_BENCHMARK" in prompt_enr
    assert "lnk_security_issuer" in prompt_enr
    assert "lnk_proxy_ballot_issuer" in prompt_enr
    assert "lnk_collateral_security" in prompt_enr
    assert "ref_prop_cat" in prompt_enr
    assert "ISO 6166 ISIN" not in prompt_base

    # 2. Run Baseline A vs Enriched B through model_vault + Gates V1-V6 (DuckDbProverAdapter)
    rows = _load_am_tokenized_rows(profile)
    sample_flags = {t.table_id: True for t in profile.tables}
    prover = DuckDbProverAdapter()

    harness_a = _AbBenchmarkHarness(profile)
    res_a = await model_vault(
        DVModelingRequest(
            run_id="run-am-baseline",
            project_id="proj-am-ab",
            ontology=ont_base,
            profiles=[profile],
            policy="fast",
            harness=harness_a,
            prover=prover,
            source_rows_by_table=rows,
            table_sample_flags=sample_flags,
            real_row_proving=True,
            modeling_preferences=ModelingPreferences(clarify_mode="auto"),
        )
    )
    assert res_a.certified_ir is not None
    assert res_a.verifier_report is not None
    assert res_a.verifier_report.v1_v6_fail_count == 0
    a_hub_bks = {h.hub_name: [b.col_name for b in h.business_keys] for h in res_a.certified_ir.hubs}
    assert "hub_issuer" not in a_hub_bks
    assert "isin_cd" not in [col for bks in a_hub_bks.values() for col in bks]
    assert "iss_lei" not in [col for bks in a_hub_bks.values() for col in bks]
    assert res_a.certified_ir.links == []
    assert res_a.certified_ir.reference_tables == []

    harness_b = _AbBenchmarkHarness(profile)
    res_b = await model_vault(
        DVModelingRequest(
            run_id="run-am-enriched",
            project_id="proj-am-ab",
            ontology=ont_enriched,
            profiles=[profile],
            policy="balanced",
            harness=harness_b,
            prover=prover,
            verifier_ctx=verifier_ctx,
            source_rows_by_table=rows,
            table_sample_flags=sample_flags,
            real_row_proving=True,
            modeling_preferences=ModelingPreferences(clarify_mode="auto"),
            budget=HarnessBudget(max_turns=6, max_tokens=200_000, timeout_seconds=300),
        )
    )
    assert res_b.status == "CERTIFIED"
    assert res_b.certified_ir is not None
    assert res_b.verifier_report is not None
    assert res_b.verifier_report.v1_v6_fail_count == 0
    assert res_b.verifier_report.v6b_fail_count == 0

    b_ir = res_b.certified_ir
    b_hub_bks = {h.hub_name: [b.col_name for b in h.business_keys] for h in b_ir.hubs}
    assert b_hub_bks["hub_security"] == ["isin_cd"]
    assert b_hub_bks["hub_issuer"] == ["iss_lei"]
    assert {h.hub_name: h.key_tier for h in b_ir.hubs}["hub_security"] == "TIER_1_GLOBAL_STANDARD"
    assert {h.hub_name: h.key_tier for h in b_ir.hubs}["hub_issuer"] == "TIER_1_GLOBAL_STANDARD"

    b_links = {lnk.link_name: {p.hub_name for p in lnk.participants} for lnk in b_ir.links}
    assert b_links["lnk_security_issuer"] == {"hub_security", "hub_issuer"}
    assert b_links["lnk_proxy_ballot_issuer"] == {"hub_proxy_ballot", "hub_issuer"}
    assert b_links["lnk_collateral_security"] == {"hub_collateral", "hub_security"}

    pii_sats = {s.sat_name: s for s in b_ir.satellites if s.sat_kind == "PII"}
    assert "sat_proxy_ballot_pii" in pii_sats
    assert {a.name for a in pii_sats["sat_proxy_ballot_pii"].attributes} == {"off_contact"}

    ref_names = {r.ref_name for r in b_ir.reference_tables}
    assert {"ref_prop_cat", "ref_v_cast", "ref_esc_t", "ref_bch_sev"} <= ref_names

    # Both @ship-vault and @dv-semantic-critic prompts remain leak-free
    assert any(aid == "dv-semantic-critic" for aid, _ in harness_b.prompts_seen)
    for aid, seen_prompt in harness_b.prompts_seen:
        assert "source_citations" not in seen_prompt
        assert "external_mappings" not in seen_prompt
        assert "SENTINEL_SECURITY" not in seen_prompt
        if aid in ("ship-vault", "dv-semantic-critic"):
            assert "canonical identity prioritizes ISO 6166" not in seen_prompt


def test_compact_ir_exposes_critic_governance_bridges_refs_and_bkcc() -> None:
    from opendv.models.vault_ir import BridgeHopSpec, LinkParticipantSpec
    from opendv.models.vault_ir_certified import (
        CertifiedHubSpec,
        CertifiedLinkSpec,
        CertifiedVaultIR,
        PhysicalLayoutHints,
        PitBridgeSpec,
        RefTableSpec,
        SourceBindingSpec,
    )

    ir = CertifiedVaultIR(
        project_id="proj-compact-ir",
        ontology_version="1.0.0",
        wave_number=1,
        hubs=[
            CertifiedHubSpec(
                hub_name="hub_account",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="tbl-acct",
                        col_name="acct_no",
                        source_id="erp",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="ERP_GLOBAL",
                        bkcc_col="src_region",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="erp", table_id="tbl-acct", col_mappings={"acct_no": "acct_no"}
                    )
                ],
                survivorship_priority=["erp", "crm"],
                physical_hints=PhysicalLayoutHints(),
            ),
            CertifiedHubSpec(
                hub_name="hub_customer",
                key_tier="TIER_2_ENTERPRISE_SOR",
                business_keys=[
                    BusinessKeyPart(
                        table_id="tbl-cust",
                        col_name="cust_no",
                        source_id="crm",
                        key_tier="TIER_2_ENTERPRISE_SOR",
                        bkcc_value="CRM_CORE",
                    )
                ],
                source_bindings=[
                    SourceBindingSpec(
                        source_id="crm", table_id="tbl-cust", col_mappings={"cust_no": "cust_no"}
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            ),
        ],
        links=[
            CertifiedLinkSpec(
                link_name="lnk_account_customer",
                link_kind="HIERARCHICAL",
                participants=[
                    LinkParticipantSpec(
                        hub_name="hub_account",
                        role_name="child_account",
                        fk_col_name="hk_account",
                        source_col_names=["acct_no"],
                        is_nullable=False,
                        bkcc_value="ERP_GLOBAL",
                    ),
                    LinkParticipantSpec(
                        hub_name="hub_customer",
                        role_name="beneficial_owner",
                        fk_col_name="hk_customer",
                        source_col_names=["cust_no"],
                        is_nullable=True,
                        bkcc_col="owner_bkcc_col",
                    ),
                ],
                driving_hub="hub_account",
                degenerate_keys=["line_seq_no"],
                attributes=[
                    DraftField(
                        name="allocation_note",
                        logical_type="UTF8_STRING",
                        nullable=True,
                        is_pii=False,
                    )
                ],
                physical_hints=PhysicalLayoutHints(),
            )
        ],
        reference_tables=[
            RefTableSpec(
                ref_name="ref_status",
                enum_uri="urn:opendv:enum:Status",
                code_col="status_cd",
                label_col="status_nm",
                codes={"A": "Active", "I": "Inactive"},
            )
        ],
        pit_bridges=[
            PitBridgeSpec(
                object_name="pit_account_daily",
                object_kind="PIT",
                root_hub="hub_account",
                target_satellites_or_links=["sat_account_erp"],
                grain_cols=["snapshot_dts"],
            ),
            PitBridgeSpec(
                object_name="brg_account_customer",
                object_kind="BRIDGE",
                root_hub="hub_account",
                target_satellites_or_links=["hub_customer"],
                grain_cols=[],
                hops=[
                    BridgeHopSpec(
                        link_name="lnk_account_customer",
                        from_fk_col="hk_account",
                        to_fk_col="hk_customer",
                    )
                ],
            ),
        ],
    )

    for comp_mode in (False, True):
        snap = _compact_ir(ir, comp=comp_mode)
        hub_acct = snap["hubs"][0]
        assert hub_acct["bkcc"] == ["ERP_GLOBAL", "col:src_region"]
        assert hub_acct["survivorship_priority"] == ["erp", "crm"]

        lnk = snap["links"][0]
        assert lnk["driving_hub"] == "hub_account"
        assert lnk["degenerate_keys"] == ["line_seq_no"]
        assert lnk["attrs"] == ["allocation_note"]
        assert lnk["participant_details"] == [
            {"hub": "hub_account", "role": "child_account", "nullable": False, "bkcc": "ERP_GLOBAL"},
            {"hub": "hub_customer", "role": "beneficial_owner", "nullable": True, "bkcc": "col:owner_bkcc_col"},
        ]

        assert snap["reference_tables"] == [
            {
                "ref_name": "ref_status",
                "enum_uri": "urn:opendv:enum:Status",
                "code_col": "status_cd",
                "label_col": "status_nm",
                "code_count": 2,
            }
        ]
        assert snap["pit_bridges"] == [
            {
                "object_name": "pit_account_daily",
                "kind": "PIT",
                "root_hub": "hub_account",
                "targets": ["sat_account_erp"],
                "grain_cols": ["snapshot_dts"],
            },
            {
                "object_name": "brg_account_customer",
                "kind": "BRIDGE",
                "root_hub": "hub_account",
                "targets": ["hub_customer"],
                "hops": [{"link_name": "lnk_account_customer", "from_fk_col": "hk_account", "to_fk_col": "hk_customer"}],
            },
        ]
