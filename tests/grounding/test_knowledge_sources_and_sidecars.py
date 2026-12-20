"""Consolidated FIBO, Glossary, precedence, sidecar dictionary, and containment hierarchy tests."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import pytest
from opendv.grounding import KnowledgeSource
from opendv.grounding.kernel import load_iso_codes
from opendv.grounding.kernel.pii_core import MASKED_PII_TOKEN, has_redacted_placeholder
from opendv.grounding.providers.fibo import (
    FiboKnowledgeSource,
    FiboReferenceOntologyLoader,
    get_default_fibo_loader,
)
from opendv.grounding.providers.fibo.closure_rules import FIBO_PII_MAP, uri_local_name
from opendv.grounding.structured import ColumnGroundingEngine, SymbolicGroundingDraft
from opendv.grounding.structured.steward_context import (
    build_table_anchor_query,
    clean_steward_text,
    extract_steward_table_context,
    strip_uris_and_pii,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    InferredValueProfile,
    SemanticContext,
    TableAnchorCandidate,
    TableEvidence,
)
from opendv.models.grounding_spi import (
    CalibrationParams,
    RecallHit,
    TableReasoningContext,
    TableRerankAssignment,
    TableRerankResult,
)
from opendv.models.sources import ColumnShapeStats
from opendv.sources.starter_packs import STARTER_PACK_IDS, get_starter_pack_ontology
import ast
import hashlib
import io
import os
import subprocess
import sys
import tarfile
import zipfile
from unittest.mock import MagicMock, patch
import httpx
import rdflib
from rdflib import OWL, RDF, RDFS, SKOS
from rdflib.namespace import DCTERMS
from opendv.grounding.providers.fibo import (
    get_bundled_fibo_pack_sha256,
    minimal_taxonomic_leaves,
)
from opendv.models.errors import ReferenceOntologyCorruptError
from opendv.models.events import GroundingReceipt
from opendv.models.json_hasher import dumps_jcs_bytes, sha256_jcs
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptAttribute,
    ConceptTableBinding,
    ExternalMapping,
    GraphAOntology,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.project import ProjectSettingsSnapshot, RevisionMetadata
from opendv.models.project_spi import ArtifactKind, ArtifactWriteOp
from opendv.models.wire_dtos_discovery import ProjectInitReq
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.service.bundles.zip_guard import safe_open_no_follow
from opendv.service.fibo_pack_ops import (
    check_project_drift,
    install_fibo_pack,
    load_installed_pack,
    plan_repin_with_receipt_verification,
)
from opendv.service.os_platform import verify_owner_only_permissions
from scripts.vendor_fibo import main as vendor_main
from scripts.vendor_fibo_archive import (
    ArchiveSecurityError,
    download_fibo_archive,
    ensure_fibo_source,
    safe_extract_archive,
    validate_https_url_no_ssrf,
    validate_xml_ontology_bytes,
)
from scripts.vendor_fibo_extract import (
    CMNS_AV_ABBREVIATION,
    CMNS_AV_ACRONYM,
    CMNS_AV_REPLACED_BY,
    CMNS_AV_SYNONYM,
    FIBO_BASE_URI_PREFIX,
    PROD_MODULES,
    compile_fibo_pack,
    extract_fibo_graph_v2,
    load_fibo_from_directory,
)
from scripts.vendor_fibo_verify import (
    MAX_DISK_SIZE_BYTES,
    MAX_LOAD_LATENCY_MS,
    MAX_MEMORY_BYTES,
    verify_pack,
)
from opendv.grounding.providers.glossary import (
    MAX_GLOSSARY_BYTES,
    GlossaryKnowledgeSource,
    get_example_glossary_path,
    load_glossary,
    validate_safe_regex,
)
from datetime import UTC, datetime
from opendv.grounding.kernel import CompositeKnowledgeSource, OverlayKnowledgeSource
from opendv.grounding.unstructured import UnstructuredGroundingEngine
from opendv.models.document_ir import SourceBlob
from opendv.models.grounding_ext import PinnedGlossaryRevision
from opendv.models.grounding_spi import DocumentGroundingInput
from opendv.models.project import DomainMode, ProjectSettingsPatchReq
from opendv.service import OpenDVService, ParsingService
from opendv.service.workflows._ontology_knowledge_ctx import (
    build_project_knowledge_source,
    build_reference_knowledge_source,
)
from opendv.service.workflows._receipt_verification import collect_active_glossary_digests
import sqlite3
from typing import Any
import duckdb
import openpyxl  # type: ignore[import-untyped]
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
from opendv.grounding.kernel.pii_core import (
    ensure_no_redacted_placeholder,
    sanitize_untrusted_text,
    sanitize_untrusted_text_with_count,
)
from opendv.sources._extractors import extract_databricks_uc
from opendv.sources._extractors_files import (
    extract_duckdb_or_tabular_file,
    extract_local_target_key_values,
    extract_sqlite,
)
from opendv.sources._zip_xml_guard import validate_xlsx_source
from opendv.sources.profiler import profile_source, profile_source_with_metadata
from opendv.sources.sidecar_dict import parse_sidecar_dictionaries
from opendv.models.grounding_ext import CatalogDescriptionBundle, RawDescriptionEntry
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.wire_dtos_vault import ProfileBundle
from opendv.sources.containment import (
    canonicalize_key_value,
    compute_pk_containment_overlaps,
    compute_pk_containment_overlaps_with_diagnostics,
)
from opendv.sources.grounding_adapter import (
    profile_bundle_to_grounding_request,
    source_profiles_to_grounding_request,
)

# ---------------------------------------------------------------------------
# Migrated from test_fibo_knowledge_source.py
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def fibo_source() -> FiboKnowledgeSource:
    return FiboKnowledgeSource()

def _det_policy() -> GroundingPolicy:
    return GroundingPolicy(mode="deterministic_only", skip_reason="m2.2 unit test")

def _make_synthetic_pack_bytes() -> bytes:
    base = "https://spec.edmcouncil.org/fibo/ontology"
    payload = {
        "metadata": {
            "pack_id": "fibo-synth",
            "pack_schema_version": "2.0.0",
            "version": "2.0.0-synth",
            "modules": ["BE", "FBC", "FND", "IND", "SEC"],
        },
        "classes": {
            f"{base}/BE/LegalEntities/LegalPersons/LegalEntity": {
                "uri": f"{base}/BE/LegalEntities/LegalPersons/LegalEntity",
                "label": "legal entity",
                "definition": "Autonomous legal person.",
                "module": "BE",
                "synonyms": ["Company"],
                "sub_class_of": [],
                "disjoint_with": [f"{base}/SEC/Debt/Bonds/Bond"],
                "archetype": "entity",
                "deprecated": False,
            },
            f"{base}/SEC/Debt/Bonds/Bond": {
                "uri": f"{base}/SEC/Debt/Bonds/Bond",
                "label": "bond",
                "definition": "Debt security.",
                "module": "SEC",
                "synonyms": [],
                "sub_class_of": [],
                "disjoint_with": [f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"],
                "archetype": "agreement",
                "deprecated": False,
            },
            f"{base}/SEC/Debt/Bonds/OldBond": {
                "uri": f"{base}/SEC/Debt/Bonds/OldBond",
                "label": "old bond",
                "definition": "Deprecated bond.",
                "module": "SEC",
                "synonyms": [],
                "sub_class_of": [],
                "archetype": "agreement",
                "deprecated": True,
                "replaced_by": f"{base}/SEC/Debt/Bonds/Bond",
            },
            f"{base}/FND/Places/VirtualPlaces/ElectronicMailAddress": {
                "uri": f"{base}/FND/Places/VirtualPlaces/ElectronicMailAddress",
                "label": "electronic mail address",
                "definition": "Email address.",
                "module": "FND",
                "synonyms": ["email"],
                "sub_class_of": [],
                "archetype": "value_object",
                "deprecated": False,
            },
            f"{base}/FND/Places/VirtualPlaces/CorporateEmailAddress": {
                "uri": f"{base}/FND/Places/VirtualPlaces/CorporateEmailAddress",
                "label": "corporate email address",
                "definition": "Work email address.",
                "module": "FND",
                "synonyms": [],
                "sub_class_of": [f"{base}/FND/Places/VirtualPlaces/ElectronicMailAddress"],
                "archetype": "value_object",
                "deprecated": False,
            },
            f"{base}/FND/DatesAndTimes/FinancialDates/ExplicitDate": {
                "uri": f"{base}/FND/DatesAndTimes/FinancialDates/ExplicitDate",
                "label": "explicit date",
                "definition": "Calendar date.",
                "module": "FND",
                "synonyms": [],
                "sub_class_of": [],
                "archetype": "temporal",
                "deprecated": False,
            },
            f"{base}/IND/InterestRates/InterestRates/ReferenceInterestRate": {
                "uri": f"{base}/IND/InterestRates/InterestRates/ReferenceInterestRate",
                "label": "reference interest rate",
                "definition": "Benchmark interest rate.",
                "module": "IND",
                "synonyms": [],
                "sub_class_of": [],
                "archetype": "quantity_measure",
                "deprecated": False,
            },
            f"{base}/SEC/Securities/SecuritiesIdentificationIndividuals/FinancialInstrumentGlobalIdentifier": {
                "uri": f"{base}/SEC/Securities/SecuritiesIdentificationIndividuals/FinancialInstrumentGlobalIdentifier",
                "label": "financial instrument global identifier",
                "definition": "OpenFIGI security identifier.",
                "module": "SEC",
                "synonyms": ["FIGI"],
                "sub_class_of": [],
                "identified_entity_uris": [f"{base}/SEC/Debt/Bonds/Bond"],
                "archetype": "entity",
                "deprecated": False,
            },
        },
        "properties": {
            f"{base}/SEC/Debt/Bonds/issuedBy": {
                "uri": f"{base}/SEC/Debt/Bonds/issuedBy",
                "label": "issued by",
                "definition": "Issuer of bond.",
                "module": "SEC",
                "property_type": "ObjectProperty",
                "domain": [f"{base}/SEC/Debt/Bonds/Bond"],
                "range": [f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"],
                "sub_property_of": [],
                "inverse_of": [f"{base}/BE/LegalEntities/LegalPersons/issues"],
                "is_functional": True,
                "is_inverse_functional": False,
                "deprecated": False,
            },
            f"{base}/BE/LegalEntities/LegalPersons/issues": {
                "uri": f"{base}/BE/LegalEntities/LegalPersons/issues",
                "label": "issues",
                "definition": "Issues bond.",
                "module": "BE",
                "property_type": "ObjectProperty",
                "domain": [f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"],
                "range": [f"{base}/SEC/Debt/Bonds/Bond"],
                "sub_property_of": [],
                "inverse_of": [f"{base}/SEC/Debt/Bonds/issuedBy"],
                "is_functional": False,
                "is_inverse_functional": True,
                "deprecated": False,
            },
            f"{base}/FND/DatesAndTimes/FinancialDates/hasMaturityDate": {
                "uri": f"{base}/FND/DatesAndTimes/FinancialDates/hasMaturityDate",
                "label": "has maturity date",
                "definition": "Maturity date of bond.",
                "module": "FND",
                "property_type": "ObjectProperty",
                "domain": [f"{base}/SEC/Debt/Bonds/Bond"],
                "range": [f"{base}/FND/DatesAndTimes/FinancialDates/ExplicitDate"],
                "sub_property_of": [],
                "inverse_of": [],
                "is_functional": True,
                "deprecated": False,
            },
            f"{base}/FND/Parties/Parties/hasOldProp": {
                "uri": f"{base}/FND/Parties/Parties/hasOldProp",
                "label": "has old prop",
                "definition": "Deprecated property.",
                "module": "FND",
                "property_type": "DatatypeProperty",
                "domain": [],
                "range": [],
                "sub_property_of": [],
                "deprecated": True,
            },
            f"{base}/FND/Places/VirtualPlaces/hasCorporateEmail": {
                "uri": f"{base}/FND/Places/VirtualPlaces/hasCorporateEmail",
                "label": "has corporate email",
                "definition": "Corporate email property.",
                "module": "FND",
                "property_type": "ObjectProperty",
                "domain": [f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"],
                "range": [f"{base}/FND/Places/VirtualPlaces/CorporateEmailAddress"],
                "sub_property_of": [],
                "deprecated": False,
            },
        },
        "individuals": {
            f"{base}/IND/InterestRates/USD-SOFR": {
                "uri": f"{base}/IND/InterestRates/USD-SOFR",
                "label": "USD-SOFR",
                "module": "IND",
                "aliases": ["SOFR"],
                "types": [f"{base}/IND/InterestRates/InterestRates/ReferenceInterestRate"],
                "deprecated": False,
            },
            f"{base}/SEC/Debt/Bonds/OldInd": {
                "uri": f"{base}/SEC/Debt/Bonds/OldInd",
                "label": "DEPRECATED_IND",
                "module": "SEC",
                "aliases": [],
                "types": [f"{base}/SEC/Debt/Bonds/Bond"],
                "deprecated": True,
            },
        },
    }
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")

def test_fibo_protocol_metadata_country_fallback_figi_and_starter_pack_parity(
    fibo_source: FiboKnowledgeSource, tmp_path: Path
) -> None:
    """FiboKnowledgeSource satisfies KnowledgeSource SPI, Country fallback, FIGI override & >=0.65 parity."""
    assert isinstance(fibo_source, KnowledgeSource)
    assert fibo_source.metadata.anchor_entry_kinds == frozenset({"class"})
    assert fibo_source.metadata.origin_kind == "reference_standard"
    cal_params = fibo_source.calibration_params
    assert isinstance(cal_params, CalibrationParams)
    assert cal_params.calibration_mode == "empirical_calibrated"
    assert FiboKnowledgeSource(calibration_path=tmp_path / "missing.json").calibration_params is None

    iso = load_iso_codes()
    country_item = fibo_source.get_item(iso.fibo_country_uri)
    assert country_item is not None
    assert country_item.semantic_context.archetype == "code_classifier"

    figi_uri = (
        "https://spec.edmcouncil.org/fibo/ontology/SEC/Securities/"
        "SecuritiesIdentificationIndividuals/FinancialInstrumentGlobalIdentifier"
    )
    figi_item = fibo_source.get_item(figi_uri)
    assert figi_item is not None
    assert figi_item.semantic_context.archetype == "identifier"
    assert figi_item.semantic_context.standard_authority == "OPENFIGI"

    custodian_uri = "https://spec.edmcouncil.org/fibo/ontology/SEC/Equities/EquityInstruments/Custodian"
    cust_item = fibo_source.get_item(custodian_uri)
    assert cust_item is not None
    assert cust_item.semantic_context.archetype == "party_role"
    assert cust_item.neighborhood_links["is_played_by"]
    assert fibo_source.get_ancestors(custodian_uri, max_depth=4)
    # Single-leaf party_role populates unambiguous semantic_context.played_by_uri
    func_ent_uri = (
        "https://spec.edmcouncil.org/fibo/ontology/BE/FunctionalEntities/"
        "FunctionalEntities/FunctionalEntity"
    )
    fe_item = fibo_source.get_item(func_ent_uri)
    assert fe_item is not None and fe_item.semantic_context.played_by_uri is not None

    # All 31 unique starter_packs/ URIs score >= 0.6500 on their pack label
    loader = get_default_fibo_loader()
    checked_uris: set[str] = set()
    for pid in STARTER_PACK_IDS:
        ont = get_starter_pack_ontology(pid)
        for concept in ont.concepts:
            for mapping in concept.external_mappings:
                if mapping.standard_uri in checked_uris:
                    continue
                checked_uris.add(mapping.standard_uri)
                item = fibo_source.get_item(mapping.standard_uri)
                assert item is not None
                sc = fibo_source.score(item.label, mapping.standard_uri)
                assert sc >= Decimal("0.6500"), (mapping.standard_uri, item.label, sc)
                assert loader.lookup_by_uri(mapping.standard_uri) is not None
    assert len(checked_uris) == 26

def test_fibo_pack_bytes_deprecated_replaces_and_pii_17_ancestors() -> None:
    """Verify pack_bytes loading, deprecated exclusion + replaces_uris, FIGI override, and 17-ancestor PII."""
    raw = _make_synthetic_pack_bytes()
    src = FiboKnowledgeSource(pack_bytes=raw, verify_integrity=False)
    base = "https://spec.edmcouncil.org/fibo/ontology"

    old_bond = f"{base}/SEC/Debt/Bonds/OldBond"
    bond = f"{base}/SEC/Debt/Bonds/Bond"
    old_prop = f"{base}/FND/Parties/Parties/hasOldProp"
    email_uri = f"{base}/FND/Places/VirtualPlaces/ElectronicMailAddress"
    mat_prop = f"{base}/FND/DatesAndTimes/FinancialDates/hasMaturityDate"

    assert src.get_item(old_bond) is None
    assert src.get_item(old_prop) is None
    assert src.score("old bond", old_bond) == Decimal("0.0000")
    assert all(h.entry_id != old_bond for h in src.recall_by_text("old bond", top_k=10))
    assert src.match_values_or_mentions(["DEPRECATED_IND"]) == []

    bond_item = src.get_item(bond)
    assert bond_item is not None
    assert old_bond in bond_item.replaces_uris

    email_item = src.get_item(email_uri)
    assert email_item is not None
    assert email_item.semantic_context.pii_category_hint == "EMAIL"

    corp_email_item = src.get_item(f"{base}/FND/Places/VirtualPlaces/CorporateEmailAddress")
    assert corp_email_item is not None
    assert corp_email_item.semantic_context.pii_category_hint == "EMAIL"

    corp_email_prop = src.get_item(f"{base}/FND/Places/VirtualPlaces/hasCorporateEmail")
    assert corp_email_prop is not None
    assert corp_email_prop.semantic_context.pii_category_hint == "EMAIL"

    # Reified ObjectProperty targeting ExplicitDate preserves temporal archetype
    mat_item = src.get_item(mat_prop)
    assert mat_item is not None
    assert mat_item.semantic_context.archetype == "temporal"

def test_fibo_real_pack_pii_17_ancestor_subclass_inheritance(
    fibo_source: FiboKnowledgeSource,
) -> None:
    """All real FIBO pack PII subclasses inherit pii_category_hint with zero misses."""
    base = "https://spec.edmcouncil.org/fibo/ontology"
    expected = {
        f"{base}/FND/AgentsAndPeople/Agents/TaxpayerIdentificationNumber": "TAX_ID",
        f"{base}/FND/Organizations/FormalOrganizations/EmployerIdentificationNumber": "TAX_ID",
        f"{base}/FND/Accounting/CurrencyAmount/BasicBankAccountIdentifier": "BANK_ACCOUNT",
        f"{base}/FBC/ProductsAndServices/ClientsAndAccounts/InternationalBankAccountIdentifier": "IBAN",
        f"{base}/FND/Places/Addresses/PrivateMailBoxAddress": "ADDRESS",
        f"{base}/FND/Places/Addresses/PuertoRicoAddress": "ADDRESS",
    }
    by_local = {
        uri_local_name(it.entry_id): it.semantic_context.pii_category_hint
        for it in fibo_source._items.values()
        if it.entry_kind == "class"
    }
    for uri, hint in expected.items():
        loc = uri_local_name(uri)
        assert by_local.get(loc) == hint, (loc, by_local.get(loc), hint)

    am = fibo_source._loader.derived_indexes.ancestors_with_self
    misses = [
        uri_local_name(u)
        for u, it in fibo_source._items.items()
        if it.entry_kind == "class"
        and it.semantic_context.pii_category_hint is None
        and any(uri_local_name(a) in FIBO_PII_MAP for a in am.get(u, ()))
    ]
    assert misses == []

def test_fibo_axioms_inverse_disjoint_functional_and_r5_m11_benchmark() -> None:
    """Test inverse_of, property-only disjoint_with, functional key boost, and R5-M11 individual_lifted."""
    src = FiboKnowledgeSource(pack_bytes=_make_synthetic_pack_bytes(), verify_integrity=False)
    base = "https://spec.edmcouncil.org/fibo/ontology"
    bond = f"{base}/SEC/Debt/Bonds/Bond"
    le = f"{base}/BE/LegalEntities/LegalPersons/LegalEntity"
    issued_by = f"{base}/SEC/Debt/Bonds/issuedBy"
    issues = f"{base}/BE/LegalEntities/LegalPersons/issues"
    figi = f"{base}/SEC/Securities/SecuritiesIdentificationIndividuals/FinancialInstrumentGlobalIdentifier"
    ref_rate = f"{base}/IND/InterestRates/InterestRates/ReferenceInterestRate"

    # R5-M11: Benchmark individual lifted -> code_classifier on categorical string, vetoed on numeric/date
    ind_hits = src.match_values_or_mentions(["SOFR", "USD-SOFR"])
    assert len(ind_hits) == 1
    assert ind_hits[0].entry_id == ref_rate
    assert ind_hits[0].entry_kind == "individual_lifted"

    cat_col = ColumnEvidence(column_name="rate_index", data_type="VARCHAR", sample_values=["SOFR", "USD-SOFR"])
    cat_prof = InferredValueProfile(
        observed_sample_count=2,
        non_null_count=2,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        shape=ColumnShapeStats(profiled_non_null_count=2, distinct_ratio=1.0, looks_like_enum=False),
    )
    res_cat = src.evaluate_structured_candidates(cat_col, cat_prof, ind_hits)
    assert len(res_cat) == 1
    assert res_cat[0].hard_veto is False
    assert res_cat[0].semantic_context is not None
    assert res_cat[0].semantic_context.archetype == "code_classifier"
    assert res_cat[0].shape_range_score == 0.9

    num_prof = cat_prof.model_copy(
        update={"declared_logical_type": "INT64", "inferred_logical_type": "INT64"}
    )
    res_num = src.evaluate_structured_candidates(cat_col, num_prof, ind_hits)
    assert res_num[0].hard_veto is True

    # inverse_of (+0.3 forward vs -0.4 reversed) & property disjoint_with vs identifier FK
    t_ctx = TableReasoningContext(
        table_name="bonds",
        anchor_hypotheses=[
            TableAnchorCandidate(
                entry_id=bond,
                label="bond",
                archetype="agreement",
                origin_kind="reference_standard",
                confidence=0.90,
                suggested_predicate="skos:exactMatch",
            )
        ],
        fk_targets={"issuer_id": le},
    )
    fk_col = ColumnEvidence(column_name="issuer_id", data_type="VARCHAR", is_pk=True, fk_ref="legal_entities.id")
    fk_prof = cat_prof.model_copy(
        update={"shape": ColumnShapeStats(profiled_non_null_count=10, distinct_ratio=1.0)}
    )
    hits = [
        RecallHit(entry_id=issued_by, label="issued by", entry_kind="object_property", raw_score=Decimal("0.8500"), origin_source_id="fibo-synth", origin_kind="reference_standard"),
        RecallHit(entry_id=issues, label="issues", entry_kind="object_property", raw_score=Decimal("0.8500"), origin_source_id="fibo-synth", origin_kind="reference_standard"),
        RecallHit(entry_id=figi, label="financial instrument global identifier", entry_kind="class", raw_score=Decimal("0.8000"), origin_source_id="fibo-synth", origin_kind="reference_standard"),
    ]
    eval_res = {r.entry_id: r for r in src.evaluate_structured_candidates(fk_col, fk_prof, hits, table_context=t_ctx)}
    assert eval_res[issued_by].inverse_direction_score == 0.3
    assert "functional_key_signal" in eval_res[issued_by].support_detail
    assert "disjoint_with_anchor" not in eval_res[issued_by].support_detail
    assert eval_res[issues].inverse_direction_score == -0.4
    assert "disjoint_with_anchor" in eval_res[issues].support_detail
    assert "disjoint_with_anchor" not in eval_res[figi].support_detail

def test_sec_guard_and_raw_pii_stripping_in_steward_context(fibo_source: FiboKnowledgeSource) -> None:
    """SEC expands only in filing/13f/cik tables and never when security_id/seconds/sector is present."""
    raw_note = "Contact officer@example.com or SSN 123-45-6789 regarding <MASKED_PII> and [REDACTED_EMAIL]."
    cleaned = clean_steward_text(raw_note)
    assert cleaned is not None
    assert "officer@example.com" not in cleaned
    assert "123-45-6789" not in cleaned
    assert not has_redacted_placeholder(cleaned)
    assert "[REDACTED_PII]" not in cleaned
    assert MASKED_PII_TOKEN not in cleaned

    uri_clean = strip_uris_and_pii("See https://example.com/a and urn:x:1 for 123-45-6789")
    assert "https://" not in uri_clean and "urn:" not in uri_clean and "123-45-6789" not in uri_clean

    req_13f = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="holdings_13f",
                columns=[
                    ColumnEvidence(column_name="cik", data_type="VARCHAR"),
                    ColumnEvidence(column_name="sec_code", data_type="VARCHAR"),
                ],
                steward_notes=["Quarterly 13F filing submitted to regulator"],
            )
        ],
        policy=_det_policy(),
    )
    ctx_13f = extract_steward_table_context(req_13f.tables[0], req_13f, fibo_source)
    assert ctx_13f.sec_expansion_allowed is True
    exp_13f = fibo_source.expand_query_terms(["sec", "code"], context_text=ctx_13f.context_text)
    assert "securities" in exp_13f and "commission" in exp_13f

    req_sec_id = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="securities_master",
                columns=[
                    ColumnEvidence(column_name="security_id", data_type="VARCHAR"),
                    ColumnEvidence(column_name="sec", data_type="VARCHAR"),
                ],
                steward_notes=["13f reference lookup by security_id"],
            )
        ],
        policy=_det_policy(),
    )
    ctx_sec_id = extract_steward_table_context(req_sec_id.tables[0], req_sec_id, fibo_source)
    assert ctx_sec_id.sec_expansion_allowed is False
    exp_sec_id = fibo_source.expand_query_terms(["sec"], context_text=ctx_sec_id.context_text)
    assert exp_sec_id == ["sec"]

    addr_tbl = TableEvidence(
        table_name="addresses",
        columns=[ColumnEvidence(column_name="address_id", data_type="VARCHAR")],
    )
    addr_req = GroundingRequest(tables=[addr_tbl], policy=_det_policy())
    addr_ctx = extract_steward_table_context(addr_tbl, addr_req, fibo_source)
    addr_sq, _ = build_table_anchor_query(addr_tbl, addr_ctx, fibo_source)
    assert addr_sq == "address"

def test_engine_prescreening_surrogate_and_gate_pairs_and_anchors(fibo_source: FiboKnowledgeSource) -> None:
    """Verify ETL/SCD2 pre-screen, AND-gated technical_surrogate, paired_columns, and anchor reconciliation."""
    engine = ColumnGroundingEngine(fibo_source)
    table = TableEvidence(
        table_name="bonds",
        columns=[
            ColumnEvidence(
                column_name="surrogate_id",
                data_type="BIGINT",
                is_pk=True,
                sample_values=[str(i) for i in range(1, 21)],
            ),
            ColumnEvidence(
                column_name="isin",
                data_type="VARCHAR",
                is_pk=False,
                sample_values=[
                    f"US0378331{i:02d}"
                    + str((10 - sum(
                        int(d) if p % 2 == 1 else (int(d) * 2 // 10 + int(d) * 2 % 10)
                        for p, d in enumerate(reversed("".join(
                            str(ord(c) - 55) if c.isalpha() else c for c in f"US0378331{i:02d}"
                        )))
                    ) % 10) % 10)
                    for i in range(20)
                ],
            ),
            ColumnEvidence(
                column_name="notional_amount",
                data_type="DECIMAL(18,2)",
                sample_values=[1000.0 + i for i in range(20)],
            ),
            ColumnEvidence(
                column_name="settlement_ccy",
                data_type="VARCHAR",
                sample_values=["USD", "EUR"] * 10,
            ),
            ColumnEvidence(
                column_name="effective_from",
                data_type="DATE",
                sample_values=["2026-01-01"] * 20,
            ),
            ColumnEvidence(
                column_name="effective_to",
                data_type="DATE",
                sample_values=["2027-01-01"] * 20,
            ),
            ColumnEvidence(
                column_name="applied_dts",
                data_type="TIMESTAMP",
                sample_values=["2026-01-01T00:00:00Z"] * 20,
            ),
            ColumnEvidence(
                column_name="load_end_dts",
                data_type="TIMESTAMP",
                sample_values=["2026-01-01T00:00:00Z"] * 20,
            ),
            ColumnEvidence(
                column_name="batch_id",
                data_type="BIGINT",
                sample_values=["42"] * 20,
            ),
        ],
    )
    req = GroundingRequest(tables=[table], policy=_det_policy())
    resp = engine.ground(req)
    by_col = {c.column_name: c for c in resp.tables[0].columns}

    assert by_col["surrogate_id"].no_match_category == "technical_surrogate"
    assert by_col["load_end_dts"].no_match_category == "system_audit_metadata"
    assert by_col["batch_id"].no_match_category == "system_audit_metadata"
    assert by_col["applied_dts"].no_match_category != "system_audit_metadata"
    assert by_col["effective_from"].no_match_category != "system_audit_metadata"
    assert by_col["isin"].status == "MATCHED"

    pair_kinds = {p.kind: p.columns for p in resp.tables[0].paired_columns}
    assert pair_kinds["effective_interval"] == ["effective_from", "effective_to"]
    assert pair_kinds["amount_currency"] == ["notional_amount", "settlement_ccy"]

    # Sole id PK without natural BK is NEVER technical_surrogate
    sole_tbl = TableEvidence(
        table_name="batches",
        columns=[
            ColumnEvidence(column_name="id", data_type="BIGINT", is_pk=True, sample_values=[str(i) for i in range(1, 16)]),
            ColumnEvidence(column_name="batch_id", data_type="BIGINT", is_pk=False, sample_values=[str(i) for i in range(1, 16)]),
        ],
    )
    sole_resp = engine.ground(GroundingRequest(tables=[sole_tbl], policy=_det_policy()))
    sole_cols = {c.column_name: c for c in sole_resp.tables[0].columns}
    assert sole_cols["id"].no_match_category != "technical_surrogate"
    assert sole_cols["batch_id"].no_match_category != "system_audit_metadata"

    # Ground() in agentic mode raises AGENT_NOT_CONFIGURED
    with pytest.raises(OpenDVError) as exc_info:
        engine.ground(GroundingRequest(tables=[sole_tbl], policy=GroundingPolicy(mode="agentic")))
    assert exc_info.value.error_code == ErrorCode.AGENT_NOT_CONFIGURED

def test_r5_m6_modes_bic_no_fast_path_and_hazard1_rerank_index(
    fibo_source: FiboKnowledgeSource,
) -> None:
    """Verify R5-M6 symbolic_only vs fast_path, BIC fast-path exclusion, and HAZARD-1 index alignment."""
    engine = ColumnGroundingEngine(fibo_source)
    sec_tbl = TableEvidence(
        table_name="securities",
        columns=[
            ColumnEvidence(
                column_name="cusip",
                data_type="VARCHAR",
                is_pk=True,
                sample_values=["037833100"] * 100,
            ),
        ],
    )
    notes_tbl = TableEvidence(
        table_name="notes_log",
        columns=[
            ColumnEvidence(
                column_name="swift_bic",
                data_type="VARCHAR",
                sample_values=["DEUTDEFF"] * 15,
            ),
            ColumnEvidence(
                column_name="bond_maturity_date",
                data_type="VARCHAR",
                sample_values=["2027-01-15"] * 15,
            ),
        ],
    )
    req = GroundingRequest(tables=[sec_tbl, notes_tbl], policy=GroundingPolicy(mode="agentic"))
    draft = engine.ground_symbolic(req)

    # cusip on securities fast-paths; standalone swift_bic without anchor MUST NOT fast-path
    assert "cusip" in draft.fast_path_mask["securities"]
    assert "swift_bic" not in draft.fast_path_mask["notes_log"]

    # R5-M6: finalize(..., rerank_results=None) emits symbolic_fast_path + symbolic_only
    sym_resp = engine.finalize(req, draft, rerank_results=None)
    sec_cols = {c.column_name: c for c in sym_resp.tables[0].columns}
    notes_cols = {c.column_name: c for c in sym_resp.tables[1].columns}
    assert sec_cols["cusip"].execution_mode_used == "symbolic_fast_path"
    assert notes_cols["swift_bic"].execution_mode_used == "symbolic_only"
    assert sym_resp.mode_used != "deterministic_only"

    # HAZARD-1: inject a hard_veto candidate BEFORE sent index 0 and an unsent tail candidate (-1)
    t_draft = draft.table_drafts["notes_log"]
    mat_draft = next(d for d in t_draft.column_drafts if d.column.column_name == "bond_maturity_date")
    assert mat_draft.rerank_packet is not None and len(mat_draft.rerank_packet.candidates) >= 2
    sent_cands = [c for c in mat_draft.candidates if c.rerank_index is not None and c.rerank_index >= 0]
    target_idx = 1
    chosen_cand = next(c for c in sent_cands if c.rerank_index == target_idx)

    vetoed_head = replace(
        sent_cands[0],
        entry_id="urn:vetoed:head",
        label="vetoed head",
        hard_veto=True,
        rerank_index=None,
    )
    tail_cand = replace(
        sent_cands[0],
        entry_id="urn:tail:unsent",
        label="unsent tail",
        hard_veto=False,
        rerank_index=-1,
        lex_score=0.99,
        shape_range_score=0.99,
    )
    mat_draft.candidates = [vetoed_head, *sent_cands, tail_cand]

    rerank_res = {
        "notes_log": TableRerankResult(
            assignments=[
                TableRerankAssignment(
                    column_name="bond_maturity_date",
                    selected_index=target_idx,
                    abstain=False,
                    confidence=0.92,
                )
            ]
        )
    }
    reranked_resp = engine.finalize(req, draft, rerank_results=rerank_res)
    reranked_cols = {c.column_name: c for c in reranked_resp.tables[1].columns}
    mat_res = reranked_cols["bond_maturity_date"]
    assert mat_res.execution_mode_used == "agentic_reranked"
    assert mat_res.choices[0].entry_id == chosen_cand.entry_id

# ---------------------------------------------------------------------------
# Migrated from test_fibo_pack_v2_and_sync.py
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

def _write_pack_v2_file(
    path: Path,
    *,
    deprecated_uri: str | None = None,
    replacement_uri: str | None = None,
    omit_uri: str | None = None,
) -> tuple[bytes, str]:
    base = FIBO_BASE_URI_PREFIX
    classes: dict[str, object] = {
        f"{base}FND/AgentsAndPeople/Agents/AutonomousAgent": {
            "uri": f"{base}FND/AgentsAndPeople/Agents/AutonomousAgent",
            "label": "Autonomous Agent",
            "definition": "An autonomous agent.",
            "module": "FND",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": False,
        },
        f"{base}SEC/Debt/Bonds/Bond": {
            "uri": f"{base}SEC/Debt/Bonds/Bond",
            "label": "Bond",
            "definition": "A debt security.",
            "module": "SEC",
            "synonyms": ["Debt Security"],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": False,
        },
    }
    if deprecated_uri and replacement_uri:
        classes[deprecated_uri] = {
            "uri": deprecated_uri,
            "label": "Legacy Bond",
            "definition": "Deprecated bond.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": True,
            "replaced_by": replacement_uri,
        }
    if omit_uri and omit_uri in classes:
        del classes[omit_uri]

    props: dict[str, object] = {
        f"{base}SEC/Debt/Bonds/hasMaturityDate": {
            "uri": f"{base}SEC/Debt/Bonds/hasMaturityDate",
            "label": "has maturity date",
            "definition": "Maturity date.",
            "module": "SEC",
            "property_type": "DatatypeProperty",
            "domain": [f"{base}SEC/Debt/Bonds/Bond"],
            "range": [],
            "sub_property_of": [],
            "inverse_of": [],
            "is_functional": True,
            "is_inverse_functional": False,
            "deprecated": False,
        },
        f"{base}FND/Parties/Parties/hasOldParty": {
            "uri": f"{base}FND/Parties/Parties/hasOldParty",
            "label": "has old party",
            "definition": "Deprecated party link.",
            "module": "FND",
            "property_type": "ObjectProperty",
            "domain": [],
            "range": [],
            "sub_property_of": [],
            "inverse_of": [],
            "is_functional": False,
            "is_inverse_functional": False,
            "deprecated": True,
            "replaced_by": f"{base}FND/Parties/Parties/hasParty",
        },
        f"{base}FND/Parties/Parties/hasParty": {
            "uri": f"{base}FND/Parties/Parties/hasParty",
            "label": "has party",
            "definition": "Active party link.",
            "module": "FND",
            "property_type": "ObjectProperty",
            "domain": [],
            "range": [],
            "sub_property_of": [],
            "inverse_of": [],
            "is_functional": False,
            "is_inverse_functional": False,
            "deprecated": False,
        },
    }
    raw_bytes, _, sha_full, _ = compile_fibo_pack(
        classes,  # type: ignore[arg-type]
        props,  # type: ignore[arg-type]
        individuals={
            f"{base}FND/Dates/BusinessDayConvention/ModifiedFollowing": {
                "uri": f"{base}FND/Dates/BusinessDayConvention/ModifiedFollowing",
                "label": "Modified Following",
                "module": "FND",
                "aliases": ["MF"],
                "types": [f"{base}SEC/Debt/Bonds/Bond"],
                "deprecated": False,
            }
        },
        upstream_tag="2026Q3",
        upstream_commit="2d73435a4419b66b7c9f44cb9763e35fe8ac7890",
        modules=PROD_MODULES,
    )
    path.write_bytes(raw_bytes)
    return raw_bytes, sha_full

def test_live_synced_pack_v2_schema_jcs_budgets_and_baselines() -> None:
    pack_path = (
        REPO_ROOT / "src" / "opendv" / "grounding" / "providers" / "fibo" / "fibo-core-pack.json"
    )
    assert pack_path.is_file()
    raw_bytes = pack_path.read_bytes()
    assert not raw_bytes.endswith(b"\n")
    parsed = json.loads(raw_bytes.decode("utf-8"))
    assert dumps_jcs_bytes(parsed) == raw_bytes

    baselines = json.loads(
        (REPO_ROOT / "schemas" / "v2" / "baseline-digests.json").read_text(encoding="utf-8")
    )
    fibo_meta = baselines["fibo_core_pack"]
    bundled_sha = get_bundled_fibo_pack_sha256()
    assert bundled_sha == fibo_meta["sha256"]
    assert fibo_meta["pack_schema_version"] == "2.0.0"

    v_res = verify_pack(pack_path, allow_fixture=False, require_production_counts=True)
    assert v_res.is_valid, v_res.error_message
    assert v_res.disk_size_bytes < MAX_DISK_SIZE_BYTES
    assert v_res.memory_peak_bytes < MAX_MEMORY_BYTES
    assert v_res.cold_load_ms < MAX_LOAD_LATENCY_MS
    assert v_res.class_count == fibo_meta["concept_count"]
    assert v_res.property_count == fibo_meta["property_count"]
    assert v_res.individual_count == fibo_meta["individual_count"]
    assert 0 < v_res.individual_count <= 2500

    loader = FiboReferenceOntologyLoader()
    assert loader.pack_schema_version == "2.0.0"
    assert set(PROD_MODULES).issubset(set(loader.modules))

    lei_cls = loader.lookup_by_uri(
        f"{FIBO_BASE_URI_PREFIX}BE/LegalEntities/LEIEntities/LegalEntityIdentifier"
    )
    assert lei_cls is not None
    assert lei_cls["archetype"] == "identifier"
    assert lei_cls["identified_entity_uris"]

    custodian = loader.lookup_by_uri(
        f"{FIBO_BASE_URI_PREFIX}SEC/Equities/EquityInstruments/Custodian"
    )
    assert custodian is not None
    assert custodian["archetype"] == "party_role"
    assert custodian["is_played_by"]

    # Ensure ISO Currency/Country individuals are excluded (handled by kernel/iso_codes.json)
    indivs = loader.get_individuals()
    assert not any("ISO4217" in uri or "ISO3166" in uri for uri in indivs)

def test_vendor_extract_cmns_restrictions_archetypes_and_individuals() -> None:
    g = rdflib.Graph()
    base = FIBO_BASE_URI_PREFIX
    cmns_org = "https://www.omg.org/spec/Commons/Organizations/"
    cmns_rlcmp = "https://www.omg.org/spec/Commons/RolesAndCompositions/"
    cmns_id = "https://www.omg.org/spec/Commons/Identifiers/"
    cmns_dsg = "https://www.omg.org/spec/Commons/Designators/"

    # Classes: Party -> LegalPerson -> Corporation; Role -> Custodian; Identifier -> OrgId / ELFId
    party = rdflib.URIRef(f"{cmns_org}Organization")
    legal_person = rdflib.URIRef(f"{cmns_org}LegalPerson")
    corp = rdflib.URIRef(f"{base}BE/LegalEntities/CorporateBodies/Corporation")
    role_cls = rdflib.URIRef(f"{base}FND/Parties/Roles/PartyRole")
    custodian = rdflib.URIRef(f"{base}SEC/Equities/EquityInstruments/Custodian")
    org_id = rdflib.URIRef(f"{base}BE/LegalEntities/LEIEntities/OrganizationIdentifier")
    elf_id = rdflib.URIRef(f"{base}BE/LegalEntities/LEIEntities/EntityLegalFormIdentifier")
    bdc_cls = rdflib.URIRef(f"{base}FND/DatesAndTimes/FinancialDates/BusinessDayConvention")
    exch_cls = rdflib.URIRef(f"{base}FBC/FunctionalEntities/Markets/Exchange")
    ccy_cls = rdflib.URIRef(f"{base}FND/Accounting/CurrencyAmount/Currency")
    old_bond = rdflib.URIRef(f"{base}SEC/Debt/Bonds/OldBond")
    new_bond = rdflib.URIRef(f"{base}SEC/Debt/Bonds/Bond")

    for cls_ref in (party, legal_person, corp, role_cls, custodian, org_id, elf_id, bdc_cls, exch_cls, ccy_cls, old_bond, new_bond):
        g.add((cls_ref, RDF.type, OWL.Class))
    g.add((corp, RDFS.label, rdflib.Literal("Corporation")))
    g.add((corp, CMNS_AV_SYNONYM, rdflib.Literal("Body Corporate")))
    g.add((corp, CMNS_AV_ABBREVIATION, rdflib.Literal("Corp")))
    g.add((corp, CMNS_AV_ACRONYM, rdflib.Literal("CORP")))
    g.add((legal_person, RDFS.subClassOf, party))
    g.add((corp, RDFS.subClassOf, legal_person))

    # Role isPlayedBy restriction via owl:unionOf + owl:onClass inheritance + leaf reduction
    is_played_by = rdflib.URIRef(f"{cmns_rlcmp}isPlayedBy")
    g.add((is_played_by, RDF.type, OWL.ObjectProperty))
    r_parent = rdflib.BNode()
    g.add((r_parent, RDF.type, OWL.Restriction))
    g.add((r_parent, OWL.onProperty, is_played_by))
    g.add((r_parent, OWL.someValuesFrom, party))
    g.add((role_cls, RDFS.subClassOf, r_parent))

    r_child = rdflib.BNode()
    g.add((r_child, RDF.type, OWL.Restriction))
    g.add((r_child, OWL.onProperty, is_played_by))
    union_node = rdflib.BNode()
    list_node1 = rdflib.BNode()
    list_node2 = rdflib.BNode()
    g.add((list_node1, RDF.first, corp))
    g.add((list_node1, RDF.rest, list_node2))
    g.add((list_node2, RDF.first, legal_person))
    g.add((list_node2, RDF.rest, RDF.nil))
    g.add((union_node, OWL.unionOf, list_node1))
    g.add((r_child, OWL.onClass, union_node))
    g.add((r_child, OWL.qualifiedCardinality, rdflib.Literal(1)))
    g.add((custodian, RDFS.subClassOf, role_cls))
    g.add((custodian, RDFS.subClassOf, r_child))

    # Identifier denotes/identifies + EntityLegalFormIdentifier code_classifier rule
    identifies = rdflib.URIRef(f"{cmns_id}identifies")
    denotes = rdflib.URIRef(f"{cmns_dsg}denotes")
    g.add((identifies, RDF.type, OWL.ObjectProperty))
    g.add((denotes, RDF.type, OWL.ObjectProperty))
    r_id = rdflib.BNode()
    g.add((r_id, RDF.type, OWL.Restriction))
    g.add((r_id, OWL.onProperty, identifies))
    g.add((r_id, OWL.onClass, corp))
    g.add((org_id, RDFS.subClassOf, r_id))
    g.add((elf_id, RDFS.subClassOf, org_id))

    # Symmetric disjointWith + inverseOf + functional + deprecated replacement
    g.add((corp, OWL.disjointWith, old_bond))
    has_p = rdflib.URIRef(f"{base}FBC/Products/hasParty")
    is_p_of = rdflib.URIRef(f"{base}FBC/Products/isPartyOf")
    g.add((has_p, RDF.type, OWL.ObjectProperty))
    g.add((has_p, RDF.type, OWL.FunctionalProperty))
    g.add((is_p_of, RDF.type, OWL.ObjectProperty))
    g.add((is_p_of, RDF.type, OWL.InverseFunctionalProperty))
    g.add((has_p, OWL.inverseOf, is_p_of))

    g.add((old_bond, OWL.deprecated, rdflib.Literal(True)))
    g.add((old_bond, CMNS_AV_REPLACED_BY, new_bond))
    g.add((old_bond, DCTERMS.isReplacedBy, new_bond))

    # Individuals: BusinessDayConvention (included), Currency (excluded), 360 Exchanges (capped at 350)
    bdc_ind = rdflib.URIRef(f"{base}FND/DatesAndTimes/Following")
    g.add((bdc_ind, RDF.type, OWL.NamedIndividual))
    g.add((bdc_ind, RDF.type, bdc_cls))
    g.add((bdc_ind, RDFS.label, rdflib.Literal("Following")))

    usd_ind = rdflib.URIRef(f"{base}FND/Accounting/ISO4217-CurrencyCodes/USD")
    g.add((usd_ind, RDF.type, OWL.NamedIndividual))
    g.add((usd_ind, RDF.type, ccy_cls))
    g.add((usd_ind, RDFS.label, rdflib.Literal("USD")))

    for i in range(360):
        ex_ind = rdflib.URIRef(f"{base}FBC/FunctionalEntities/Markets/EX{i:03d}")
        g.add((ex_ind, RDF.type, OWL.NamedIndividual))
        g.add((ex_ind, RDF.type, exch_cls))
        g.add((ex_ind, RDFS.label, rdflib.Literal(f"Exchange {i}")))

    classes, props, indivs = extract_fibo_graph_v2(g, modules=PROD_MODULES, include_cmns=True)
    assert str(party) in classes
    assert classes[str(party)]["label"] == "organization"
    assert set(classes[str(corp)]["synonyms"]) == {"Body Corporate", "CORP", "Corp"}
    assert classes[str(custodian)]["is_played_by"] == [str(corp)]  # leaf reduction removed party & legal_person!
    assert classes[str(custodian)]["archetype"] == "party_role"
    assert classes[str(org_id)]["archetype"] == "identifier"
    assert classes[str(org_id)]["identified_entity_uris"] == [str(corp)]
    assert classes[str(elf_id)]["archetype"] == "code_classifier"
    assert str(old_bond) in classes[str(corp)]["disjoint_with"]
    assert classes[str(old_bond)]["deprecated"] is True
    assert classes[str(old_bond)]["replaced_by"] == str(new_bond)

    assert props[str(has_p)]["is_functional"] is True
    assert props[str(is_p_of)]["is_inverse_functional"] is True
    assert str(is_p_of) in props[str(has_p)]["inverse_of"]
    assert str(has_p) in props[str(is_p_of)]["inverse_of"]

    assert str(bdc_ind) in indivs
    assert str(usd_ind) not in indivs
    ex_count = sum(1 for u in indivs if "/Markets/EX" in u)
    assert ex_count == 350

def test_archive_xml_ssrf_git_and_update_repo_gate_hardening(tmp_path: Path) -> None:
    # 1. XML pre-check rejects UTF-16 BOM, NUL, DOCTYPE, ENTITY
    for bad_xml in (
        b"\xff\xfe<rdf:RDF/>",
        b"\xfe\xff<rdf:RDF/>",
        b"\x00\x00\xfe\xff<rdf:RDF/>",
        b"<rdf:RDF>\x00</rdf:RDF>",
        b"<!DOCTYPE rdf:RDF><rdf:RDF/>",
        b"<!entity xxe 'evil'><rdf:RDF/>",
    ):
        with pytest.raises(ArchiveSecurityError):
            validate_xml_ontology_bytes(bad_xml, "evil.rdf")

    # load_fibo_from_directory triggers XML security error before rdflib parses
    bad_dir = tmp_path / "xml_bad"
    (bad_dir / "FND").mkdir(parents=True)
    (bad_dir / "FND" / "xxe.rdf").write_bytes(b"<!DOCTYPE x [<!ENTITY a '1'>]><rdf:RDF/>")
    with pytest.raises(ArchiveSecurityError):
        load_fibo_from_directory(bad_dir, allow_parse_errors=True)

    # 2. Zip directory entries (legit passes; traversal/ADS/reserved/reparse rejected)
    good_zip = tmp_path / "good_dirs.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("FND/", "")
        zf.writestr("FND/Ok.ttl", b"@prefix owl: <http://www.w3.org/2002/07/owl#> .\n")
    safe_extract_archive(good_zip, tmp_path / "out_good")
    assert (tmp_path / "out_good" / "FND" / "Ok.ttl").is_file()

    for bad_member in ("FND/sub:ads/", "FND/CON/", "FND/evil:stream.ttl", "FND/NUL.ttl"):
        bad_zip = tmp_path / f"bad_{abs(hash(bad_member))}.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr(bad_member, b"" if bad_member.endswith("/") else b"x")
        with pytest.raises(ArchiveSecurityError):
            safe_extract_archive(bad_zip, tmp_path / "out_bad")

    # 3. Tar compression ratio bomb (> 1 MB floor and > 50x)
    bomb_tar = tmp_path / "bomb.tar.gz"
    payload = b"\x00" * (1_200_000)
    with tarfile.open(bomb_tar, "w:gz") as tar:
        ti = tarfile.TarInfo(name="FND/huge.ttl")
        ti.size = len(payload)
        tar.addfile(ti, io.BytesIO(payload))
    with pytest.raises(ArchiveSecurityError, match="compression ratio"):
        safe_extract_archive(bomb_tar, tmp_path / "out_tar_bomb")

    # 4. SSRF URL + redirect checks
    for bad_url in (
        "http://spec.edmcouncil.org/fibo/prod.ttl.zip",
        "https://127.0.0.1/prod.ttl.zip",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/prod.ttl.zip",
        "https://[::1]/prod.ttl.zip",
    ):
        with pytest.raises(ArchiveSecurityError):
            validate_https_url_no_ssrf(bad_url)

    # Redirect SSRF hop blocked
    redirect_resp = httpx.Response(302, headers={"location": "https://127.0.0.1/secret"})
    with (
        patch("scripts.vendor_fibo_archive.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]),
        patch.object(httpx.Client, "stream") as mock_stream,
    ):
        mock_stream.return_value.__enter__.return_value = redirect_resp
        with pytest.raises(ArchiveSecurityError, match="SSRF"):
            download_fibo_archive("https://example.org/prod.ttl.zip", tmp_path / "dl.zip")

    # 5. Hardened git invocation flags & env
    cache = tmp_path / "git_cache"
    with patch("subprocess.run") as mock_run:
        mock_run.side_effect = [
            MagicMock(returncode=0),
            MagicMock(returncode=0, stdout="2d73435a4419b66b7c9f44cb9763e35fe8ac7890\n"),
        ]
        ensure_fibo_source(cache_dir=cache, source_mode="git")
        first_call = mock_run.call_args_list[0]
        cmd = first_call.args[0]
        assert "protocol.allow=never" in cmd
        assert "protocol.https.allow=always" in cmd
        assert any(arg.startswith("core.hooksPath=") for arg in cmd)
        assert first_call.kwargs["env"]["GIT_CONFIG_NOSYSTEM"] == "1"
        assert first_call.kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert first_call.kwargs["timeout"] == 120

    # 6. --update-repo starter-pack gate failure exits 2 with VERIFICATION_GATE_FAILED
    with patch(
        "scripts.vendor_fibo.verify_starter_packs_path_a",
        side_effect=OpenDVError("broken starter URI", error_code=ErrorCode.VERIFICATION_GATE_FAILED),
    ):
        code = vendor_main(["--update-repo", "--cache-dir", str(REPO_ROOT / ".opendv" / "cache" / "fibo")])
        assert code == 2

def test_fibo_pack_ops_install_acl_index_drift_and_r5_b1_repin(tmp_path: Path) -> None:
    # Confirm zero rdflib inside fibo_pack_ops.py
    ops_src = (REPO_ROOT / "src" / "opendv" / "service" / "fibo_pack_ops.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(ops_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(a.name != "rdflib" for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "rdflib"

    base = FIBO_BASE_URI_PREFIX
    old_cls = f"{base}SEC/Debt/Bonds/OldBond"
    new_cls = f"{base}SEC/Debt/Bonds/Bond"
    old_prop = f"{base}FND/Parties/Parties/hasOldParty"
    new_prop = f"{base}FND/Parties/Parties/hasParty"
    removed_cls = f"{base}SEC/Debt/Bonds/RemovedBond"

    src_pack = tmp_path / "fibo-2026Q3-staging.json"
    _, expected_sha = _write_pack_v2_file(
        src_pack,
        deprecated_uri=old_cls,
        replacement_uri=new_cls,
    )
    state_dir = tmp_path / "user_state"

    # Bad filename digest suffix fails closed
    bad_named = tmp_path / "fibo-2026Q3-deadbeef.json"
    bad_named.write_bytes(src_pack.read_bytes())
    with pytest.raises(ReferenceOntologyCorruptError):
        install_fibo_pack(bad_named, tag="2026Q3", state_dir=state_dir)

    # UNC / ADS / reserved names rejected with SYNTAX_INVALID_ARGUMENT
    for bad_path in ("\\\\server\\share\\pack.json", "C:\\tmp\\pack.json:stream", "CON"):
        with pytest.raises(OpenDVError) as err_exc:
            install_fibo_pack(bad_path, state_dir=state_dir)
        assert err_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

    resp = install_fibo_pack(src_pack, tag="2026Q3", state_dir=state_dir)
    assert resp.pack_sha256 == expected_sha
    assert resp.upstream_tag == "2026Q3"
    assert resp.installed_pack_path is not None
    installed_path = Path(resp.installed_pack_path)
    assert installed_path.name == f"fibo-2026Q3-{expected_sha[:8]}.json"
    assert verify_owner_only_permissions(installed_path)
    assert verify_owner_only_permissions(installed_path.parent)

    # safe_open_no_follow with stop_roots works at packs_dir
    fd = safe_open_no_follow(installed_path, os.O_RDONLY, stop_roots=(installed_path.parent,))
    os.close(fd)

    loaded_path, loaded = load_installed_pack(tag="2026Q3", state_dir=state_dir)
    assert loaded_path == installed_path
    assert loaded.pack_sha256 == expected_sha

    # Tampering packs_index.json hash triggers integrity error
    index_path = installed_path.parent / "packs_index.json"
    idx_data = json.loads(index_path.read_text(encoding="utf-8"))
    idx_data["packs"]["2026Q3"]["sha256"] = "not-a-64-hex-hash"
    index_path.write_text(json.dumps(idx_data), encoding="utf-8")
    with pytest.raises(ReferenceOntologyCorruptError):
        load_installed_pack(tag="2026Q3", state_dir=state_dir)

    # Re-install cleanly for 3-tier drift check across all 4 target_kinds
    install_fibo_pack(src_pack, tag="2026Q3", state_dir=state_dir)
    ws = tmp_path / "ws"
    opendv_home = ws / ".opendv"
    psvc = ProjectService(SqliteProjectStore(opendv_home), SqliteRuntimeStore(opendv_home))

    old_sha = "1" * 64
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="asset_management",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:concept:bond",
                concept_name="Bond",
                description="Bond",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                attributes=[
                    ConceptAttribute(
                        name="party_ref",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=True,
                        is_business_key=False,
                        is_pii=False,
                        standard_property_uri=old_prop,
                    )
                ],
                external_mappings=[
                    ExternalMapping(
                        standard_uri=old_cls,
                        reference_pack_id="fibo-core",
                        reference_pack_sha256=old_sha,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9100"),
                    ),
                    # Glossary / non-FIBO URI must be ignored by FIBO drift audit
                    ExternalMapping(
                        standard_uri="urn:opendv:glossary:custom_bond",
                        reference_pack_id="custom-glossary",
                        reference_pack_sha256="2" * 64,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9500"),
                    ),
                ],
            )
        ],
        relationships=[
            OntologyRelationship(
                relationship_uri="urn:opendv:rel:party",
                relationship_name="party",
                source_concept_uri="urn:opendv:concept:bond",
                target_concept_uri="urn:opendv:concept:bond",
                cardinality="MANY_TO_ONE",
                target_link="lnk_party",
                grain_semantics="party",
                description="party",
                standard_property_uri=old_prop,
            )
        ],
        enumerations=[
            OntologyEnumeration(
                enum_uri="urn:opendv:enum:removed",
                enumeration_name="Removed",
                target_reference_table="ref_removed",
                codes={"A": "A"},
                description="Removed enum",
                standard_uri=removed_cls,
            )
        ],
    )
    ont_payload = ont.model_dump(mode="json")
    psvc.init_project(
        "drift-proj",
        "asset_management",
        ProjectSettingsSnapshot(),
        initial_artifacts=[
            ArtifactWriteOp(
                revision_id="rev-drift-1",
                kind=ArtifactKind.ONTOLOGY,
                key="default",
                wave_id="wave-1",
                content_sha256=sha256_jcs(ont_payload),
                payload=ont_payload,
                metadata=RevisionMetadata(actor="human", reason="test drift audit"),
            )
        ],
    )

    report = check_project_drift(psvc, "drift-proj", tag="2026Q3", state_dir=state_dir)
    assert report.pack_sha256_orig == old_sha
    assert report.pack_sha256_new == expected_sha
    assert report.repin_deltas_applied == 0
    by_kind_tier = {(it.target_kind, it.tier, it.replacement_uri) for it in report.items}
    assert ("concept", "pack_sha256_mismatch", None) in by_kind_tier
    assert ("concept", "deprecated_with_replacement", new_cls) in by_kind_tier
    assert ("attribute", "deprecated_with_replacement", new_prop) in by_kind_tier
    assert ("relationship", "deprecated_with_replacement", new_prop) in by_kind_tier
    assert ("enumeration", "removed_or_split", None) in by_kind_tier
    assert not any("urn:opendv:glossary" in it.old_standard_uri for it in report.items)

    # M2 Step 8: live apply_repin=True executes 36-op repin deltas for deprecated_with_replacement items
    repin_report = check_project_drift(
        psvc, "drift-proj", tag="2026Q3", state_dir=state_dir, apply_repin=True,
    )
    assert repin_report.repin_deltas_applied == 3
    repinned_proj = psvc.get_project_view("drift-proj")
    assert repinned_proj.active_ontology_rev_id is not None
    assert repinned_proj.active_ontology_rev_id != "rev-drift-1"
    repinned_rev = psvc.get_artifact(
        "drift-proj", revision_id=repinned_proj.active_ontology_rev_id
    )
    repinned_ont = GraphAOntology.model_validate(repinned_rev.payload)
    repinned_bond = next(c for c in repinned_ont.concepts if c.concept_uri == "urn:opendv:concept:bond")
    assert {m.standard_uri for m in repinned_bond.external_mappings} == {
        new_cls,
        "urn:opendv:glossary:custom_bond",
    }
    assert repinned_bond.attributes[0].standard_property_uri == new_prop
    assert repinned_ont.relationships[0].standard_property_uri == new_prop
    assert repinned_ont.enumerations[0].standard_uri == removed_cls

    # Pre-Step-4 project with active_ontology_rev_id is None returns empty 0-item report
    psvc.init_project("empty-rev-proj", "asset_management", ProjectSettingsSnapshot())
    empty_report = check_project_drift(
        psvc, "empty-rev-proj", tag="2026Q3", state_dir=state_dir, apply_repin=True,
    )
    assert empty_report.items == []
    assert empty_report.repin_deltas_applied == 0

    # R5-B1 receipt verification helper tests
    fp = "f" * 64
    verified_rcpt = GroundingReceipt(
        target_kind="column",
        table_id="src1::bonds",
        source_column="bond_type",
        schema_fingerprint=fp,
        standard_uri=old_cls,
        reference_pack_id="fibo-core",
        reference_pack_sha256=old_sha,
        confidence=Decimal("0.9300"),
        mapping_type="skos:exactMatch",
        provenance="server_verified",
    )
    imported_rcpt = verified_rcpt.model_copy(
        update={"receipt_id": "grnd_imported1234", "provenance": "imported_unverified"}
    )
    concept_bound = CanonicalBusinessConcept(
        concept_uri="urn:opendv:concept:bond",
        concept_name="Bond",
        description="Bond",
        key_authority_tier="TIER_1_GLOBAL_STANDARD",
        table_bindings=[
            ConceptTableBinding(source_id="src1", table_id="src1::bonds", col_name="bond_type")
        ],
    )
    mapping_verified = ExternalMapping(
        standard_uri=old_cls,
        reference_pack_id="fibo-core",
        reference_pack_sha256=old_sha,
        mapping_type="skos:exactMatch",
        confidence=Decimal("0.9300"),
        grounding_receipt_id=verified_rcpt.receipt_id,
    )

    # 1. Valid server_verified receipt matching table_bindings + fingerprint preserves max confidence
    fresh, conf, rid = plan_repin_with_receipt_verification(
        concept=concept_bound,
        prior_mapping=mapping_verified,
        replacement_uri=new_cls,
        new_pack_id="fibo-core",
        new_pack_sha256=expected_sha,
        lexical_score=Decimal("0.7100"),
        receipts_by_id={verified_rcpt.receipt_id: verified_rcpt},
        table_fingerprints={"src1::bonds": fp},
    )
    assert fresh is not None and rid == fresh.receipt_id
    assert fresh.provenance == "server_verified"
    assert fresh.standard_uri == new_cls
    assert conf == Decimal("0.9300")

    # 2. imported_unverified receipt is blocked -> falls back strictly to lexical_score + None receipt
    mapping_imp = mapping_verified.model_copy(
        update={"grounding_receipt_id": imported_rcpt.receipt_id}
    )
    fresh_imp, conf_imp, rid_imp = plan_repin_with_receipt_verification(
        concept=concept_bound,
        prior_mapping=mapping_imp,
        replacement_uri=new_cls,
        new_pack_id="fibo-core",
        new_pack_sha256=expected_sha,
        lexical_score=Decimal("0.7100"),
        receipts_by_id={imported_rcpt.receipt_id: imported_rcpt},
        table_fingerprints={"src1::bonds": fp},
    )
    assert fresh_imp is None and rid_imp is None and conf_imp == Decimal("0.7100")

    # 3. Empty table_bindings (e.g. .opendv.zip document-only concept) blocks laundering!
    concept_unbound = concept_bound.model_copy(update={"table_bindings": []})
    fresh_unb, conf_unb, rid_unb = plan_repin_with_receipt_verification(
        concept=concept_unbound,
        prior_mapping=mapping_verified,
        replacement_uri=new_cls,
        new_pack_id="fibo-core",
        new_pack_sha256=expected_sha,
        lexical_score=Decimal("0.7100"),
        receipts_by_id={verified_rcpt.receipt_id: verified_rcpt},
        table_fingerprints={"src1::bonds": fp},
    )
    assert fresh_unb is None and rid_unb is None and conf_unb == Decimal("0.7100")

def _create_dir_link(link_path: Path, target_path: Path) -> None:
    """Create a directory symlink (POSIX) or unprivileged NTFS junction (Windows)."""
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        os.symlink(target_path, link_path, target_is_directory=True)

def _remove_dir_link(link_path: Path) -> None:
    if not os.path.lexists(link_path):
        return
    if sys.platform == "win32" and not link_path.is_symlink():
        os.rmdir(link_path)
    else:
        link_path.unlink()

def test_zip_guard_stop_root_junction_and_leaf_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: stop_root that is itself a junction/symlink stops cleanly; leaf/inner still rejected."""
    real_root = tmp_path / "real_root"
    leaf_dir = real_root / "sub" / "leaf_dir"
    leaf_dir.mkdir(parents=True)
    data_file = leaf_dir / "data.json"
    data_file.write_text('{"ok": true}', encoding="utf-8")
    direct_file = real_root / "direct.json"
    direct_file.write_text('{"direct": true}', encoding="utf-8")

    junc_root = tmp_path / "junc_root"
    inner_junc = real_root / "inner_junc"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.json").write_text('{"secret": true}', encoding="utf-8")

    _create_dir_link(junc_root, real_root)
    _create_dir_link(inner_junc, outside)
    try:
        # 1. stop_roots=[junc_root] allows opening descendants even though junc_root itself is a junction
        fd = safe_open_no_follow(
            junc_root / "sub" / "leaf_dir" / "data.json",
            os.O_RDONLY,
            stop_roots=(junc_root,),
        )
        os.close(fd)

        fd2 = safe_open_no_follow(
            junc_root / "direct.json",
            os.O_RDONLY,
            stop_roots=(junc_root,),
        )
        os.close(fd2)

        # 2. Without stop_roots, junc_root is rejected
        with pytest.raises(OpenDVError) as exc_no_stop:
            safe_open_no_follow(junc_root / "sub" / "leaf_dir" / "data.json", os.O_RDONLY)
        assert exc_no_stop.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

        # 3. Inner junction strictly below stop_root is still rejected
        with pytest.raises(OpenDVError) as exc_inner:
            safe_open_no_follow(
                inner_junc / "secret.json",
                os.O_RDONLY,
                stop_roots=(real_root,),
            )
        assert exc_inner.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

        # 4. Passing the junction itself as target leaf is always rejected even if in stop_roots
        with pytest.raises(OpenDVError) as exc_self_leaf:
            safe_open_no_follow(junc_root, os.O_RDONLY, stop_roots=(junc_root,))
        assert exc_self_leaf.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

        # 5. Inner junction inside stop_root is always rejected even when parent junc_root is allowed
        from tests.helpers import create_dir_link

        leaf_junc = junc_root / "nested_junc"
        nested_real = real_root / "sub"
        create_dir_link(leaf_junc, nested_real)
        try:
            with pytest.raises(OpenDVError) as exc_leaf:
                safe_open_no_follow(
                    leaf_junc / "leaf_dir" / "data.json",
                    os.O_RDONLY,
                    stop_roots=(junc_root,),
                )
            assert exc_leaf.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
        finally:
            _remove_dir_link(leaf_junc)
    finally:
        _remove_dir_link(inner_junc)
        _remove_dir_link(junc_root)

def test_fibo_pack_ops_rejects_junctions_and_deprecated_chain_terminals(tmp_path: Path) -> None:
    """Regression: no .resolve() before no-follow open; deprecated replacement chains return None."""
    base = FIBO_BASE_URI_PREFIX
    chain_start = f"{base}SEC/Debt/Bonds/ChainStart"
    mid_dep_dead = f"{base}SEC/Debt/Bonds/MidDepDead"
    chain_active_start = f"{base}SEC/Debt/Bonds/ChainActiveStart"
    mid_dep_live = f"{base}SEC/Debt/Bonds/MidDepLive"
    active_bond = f"{base}SEC/Debt/Bonds/Bond"
    cycle_a = f"{base}SEC/Debt/Bonds/CycleA"
    cycle_b = f"{base}SEC/Debt/Bonds/CycleB"

    classes: dict[str, object] = {
        active_bond: {
            "uri": active_bond,
            "label": "Bond",
            "definition": "Active bond.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": False,
        },
        mid_dep_dead: {
            "uri": mid_dep_dead,
            "label": "Mid Deprecated Dead",
            "definition": "Deprecated terminal.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": True,
        },
        chain_start: {
            "uri": chain_start,
            "label": "Chain Start",
            "definition": "Points to deprecated terminal.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": True,
            "replaced_by": mid_dep_dead,
        },
        mid_dep_live: {
            "uri": mid_dep_live,
            "label": "Mid Deprecated Live",
            "definition": "Points to active bond.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": True,
            "replaced_by": active_bond,
        },
        chain_active_start: {
            "uri": chain_active_start,
            "label": "Chain Active Start",
            "definition": "Multi-hop to active bond.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": True,
            "replaced_by": mid_dep_live,
        },
        cycle_a: {
            "uri": cycle_a,
            "label": "Cycle A",
            "definition": "Cycle A.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": True,
            "replaced_by": cycle_b,
        },
        cycle_b: {
            "uri": cycle_b,
            "label": "Cycle B",
            "definition": "Cycle B.",
            "module": "SEC",
            "synonyms": [],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": True,
            "replaced_by": cycle_a,
        },
    }
    props: dict[str, object] = {
        f"{base}SEC/Debt/Bonds/hasMaturityDate": {
            "uri": f"{base}SEC/Debt/Bonds/hasMaturityDate",
            "label": "has maturity date",
            "definition": "Maturity date.",
            "module": "SEC",
            "property_type": "DatatypeProperty",
            "domain": [active_bond],
            "range": [],
            "sub_property_of": [],
            "inverse_of": [],
            "is_functional": True,
            "is_inverse_functional": False,
            "deprecated": False,
        }
    }
    raw_bytes, _, sha_full, _ = compile_fibo_pack(
        classes,  # type: ignore[arg-type]
        props,  # type: ignore[arg-type]
        individuals={},
        upstream_tag="2026Q3",
        upstream_commit="2d73435a4419b66b7c9f44cb9763e35fe8ac7890",
        modules=PROD_MODULES,
    )

    real_src_dir = tmp_path / "real_src"
    real_src_dir.mkdir()
    src_pack = real_src_dir / "fibo-2026Q3-staging.json"
    src_pack.write_bytes(raw_bytes)
    junc_src_dir = tmp_path / "junc_src"
    _create_dir_link(junc_src_dir, real_src_dir)

    state_dir = tmp_path / "user_state"
    ws = tmp_path / "ws"
    opendv_home = ws / ".opendv"
    psvc = ProjectService(SqliteProjectStore(opendv_home), SqliteRuntimeStore(opendv_home))
    ont = GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="asset_management",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:concept:dead_chain",
                concept_name="DeadChain",
                description="Dead chain",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                external_mappings=[
                    ExternalMapping(
                        standard_uri=chain_start,
                        reference_pack_id="fibo-core",
                        reference_pack_sha256=sha_full,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9000"),
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:concept:live_chain",
                concept_name="LiveChain",
                description="Live chain",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                external_mappings=[
                    ExternalMapping(
                        standard_uri=chain_active_start,
                        reference_pack_id="fibo-core",
                        reference_pack_sha256=sha_full,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9000"),
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:concept:cycle_chain",
                concept_name="CycleChain",
                description="Cycle chain",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                external_mappings=[
                    ExternalMapping(
                        standard_uri=cycle_a,
                        reference_pack_id="fibo-core",
                        reference_pack_sha256=sha_full,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9000"),
                    )
                ],
            ),
        ],
    )
    ont_payload = ont.model_dump(mode="json")
    psvc.init_project(
        "chain-proj",
        "asset_management",
        ProjectSettingsSnapshot(),
        initial_artifacts=[
            ArtifactWriteOp(
                revision_id="rev-chain-1",
                kind=ArtifactKind.ONTOLOGY,
                key="default",
                wave_id="wave-1",
                content_sha256=sha256_jcs(ont_payload),
                payload=ont_payload,
                metadata=RevisionMetadata(actor="human", reason="test chain drift"),
            )
        ],
    )

    try:
        # 1. install_fibo_pack & check_project_drift(pack_file=...) must reject junction parents
        with pytest.raises(OpenDVError) as exc_inst:
            install_fibo_pack(junc_src_dir / src_pack.name, tag="2026Q3", state_dir=state_dir)
        assert exc_inst.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

        with pytest.raises(OpenDVError) as exc_drift_src:
            check_project_drift(psvc, "chain-proj", pack_file=junc_src_dir / src_pack.name)
        assert exc_drift_src.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    finally:
        _remove_dir_link(junc_src_dir)

    # 2. Install cleanly and verify replacement chain semantics
    resp = install_fibo_pack(src_pack, tag="2026Q3", state_dir=state_dir)
    installed_path = Path(resp.installed_pack_path or "")
    report = check_project_drift(psvc, "chain-proj", tag="2026Q3", state_dir=state_dir)
    by_concept = {it.target_id: (it.tier, it.replacement_uri) for it in report.items}
    assert by_concept["urn:opendv:concept:dead_chain"] == ("removed_or_split", None)
    assert by_concept["urn:opendv:concept:live_chain"] == (
        "deprecated_with_replacement",
        active_bond,
    )
    assert by_concept["urn:opendv:concept:cycle_chain"] == ("removed_or_split", None)

    # 3. load_installed_pack must reject intra-packs_dir junction masked by .resolve()
    packs_dir = installed_path.parent
    inner_junc = packs_dir / "inner_junc"
    _create_dir_link(inner_junc, packs_dir)
    index_path = packs_dir / "packs_index.json"
    idx_data = json.loads(index_path.read_text(encoding="utf-8"))
    idx_data["packs"]["2026Q3"]["pack_path"] = str(inner_junc / installed_path.name)
    index_path.write_text(json.dumps(idx_data), encoding="utf-8")
    try:
        with pytest.raises(OpenDVError) as exc_load_junc:
            load_installed_pack(tag="2026Q3", state_dir=state_dir)
        assert exc_load_junc.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION
    finally:
        _remove_dir_link(inner_junc)

    # 4. load_installed_pack must also reject lexical path escaping packs_dir
    outside_pack = tmp_path / "outside.json"
    outside_pack.write_bytes(raw_bytes)
    idx_data["packs"]["2026Q3"]["pack_path"] = str(outside_pack)
    index_path.write_text(json.dumps(idx_data), encoding="utf-8")
    with pytest.raises(OpenDVError) as exc_load_escape:
        load_installed_pack(tag="2026Q3", state_dir=state_dir)
    assert exc_load_escape.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

# ---------------------------------------------------------------------------
# Migrated from test_glossary_knowledge_source.py
# ---------------------------------------------------------------------------

def _glossary_det_policy() -> GroundingPolicy:
    return GroundingPolicy(mode='deterministic_only', skip_reason='glossary unit test')

def test_example_glossary_loads_and_covers_all_kinds() -> None:
    """Bundled example_glossary.yaml loads cleanly and maps all 10 glossary kinds."""
    src = GlossaryKnowledgeSource()
    assert isinstance(src, KnowledgeSource)
    assert get_example_glossary_path().is_file()
    cal = src.calibration_params
    assert cal is not None
    assert cal.calibration_mode == 'empirical_calibrated'
    assert cal.T == 0.5
    assert cal.s_null_base == -1.22
    assert cal.gamma_null == 0.1
    assert cal.c_cal == 1.25
    assert cal.beta_0 == -1.2
    assert cal.channel_weights == {'lex': 2.2, 'surface': 2.4, 'shape_range': 1.8, 'anchor': 1.1, 'agent': 2.0}
    assert src.pack_sha256 == src.metadata.sha256
    assert src.metadata.anchor_entry_kinds == frozenset({'glossary_term'})
    assert src.metadata.origin_kind == 'reference_standard'
    cust = src.get_item('urn:opendv:glossary:customer')
    assert cust is not None and cust.entry_kind == 'glossary_term' and (cust.semantic_context.archetype == 'entity')
    inv = src.get_item('urn:opendv:glossary:billing_invoice')
    assert inv is not None and inv.entry_kind == 'glossary_term' and (inv.semantic_context.archetype == 'event_occurrence')
    cid = src.get_item('urn:opendv:glossary:customer_id')
    assert cid is not None and cid.semantic_context.archetype == 'identifier'
    assert cid.semantic_context.identified_entity_uri == 'urn:opendv:glossary:customer'
    amt = src.get_item('urn:opendv:glossary:order_total_amount')
    assert amt is not None and amt.semantic_context.archetype == 'value_object'
    status = src.get_item('urn:opendv:glossary:subscription_status')
    assert status is not None and status.semantic_context.archetype == 'code_classifier'
    email = src.get_item('urn:opendv:glossary:customer_email')
    assert email is not None and email.semantic_context.pii_category_hint == 'EMAIL'
    rel = src.get_item('urn:opendv:glossary:billed_to_customer')
    assert rel is not None
    assert rel.entry_kind == 'object_property'
    assert rel.semantic_context.archetype is None
    assert rel.semantic_context.domain_entity_uri == 'urn:opendv:glossary:billing_invoice'
    assert rel.semantic_context.target_entity_uri == 'urn:opendv:glossary:customer'
    anchor_hits = src.recall_by_text('billed to customer', entry_kinds=src.metadata.anchor_entry_kinds)
    assert all((h.entry_id != 'urn:opendv:glossary:billed_to_customer' for h in anchor_hits))

def test_glossary_bytes_size_limit_and_yaml_anchor_alias_rejection() -> None:
    """Verify pre-read bytes loading (R5-M2), >8MB rejection, and YAML anchor/alias blocking."""
    assert MAX_GLOSSARY_BYTES == 8 * 1024 * 1024
    raw_bytes = get_example_glossary_path().read_bytes()
    src = GlossaryKnowledgeSource(glossary_bytes=raw_bytes)
    assert src.get_item('urn:opendv:glossary:customer') is not None
    oversized = b'version: 1\nterms:\n  t:\n    label: T\n    definition: ' + b'a' * (MAX_GLOSSARY_BYTES + 10)
    with pytest.raises(OpenDVError) as size_exc:
        load_glossary(glossary_bytes=oversized)
    assert size_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    yaml_with_alias = '\nversion: 1\nterms:\n  base_term: &anchor_base\n    label: Base Term\n    definition: Base definition\n  aliased_term: *anchor_base\n'
    with pytest.raises(OpenDVError) as alias_exc:
        load_glossary(glossary_text=yaml_with_alias)
    assert alias_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT
    yaml_with_lone_anchor = '\nversion: 1\nterms:\n  lone_term: &lone_anchor\n    label: Lone Term\n    definition: Lone definition\n'
    with pytest.raises(OpenDVError) as anchor_exc:
        load_glossary(glossary_text=yaml_with_lone_anchor)
    assert anchor_exc.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

def test_glossary_redos_regex_guard() -> None:
    """Pure-Python ReDoS guard rejects nested/sequential quantifiers, (?x), (?#...), lookarounds, backrefs."""
    for valid in ('^CUST-[0-9]{4,10}$', '^INV-[0-9]{4}-[0-9]{4,8}$', '^(?:USD|EUR)?$', '^(?:foo|bar)$', '^(?:[A-Z]{2})?$', '^(?:foo)+$', '[+?*]', '^[+?*]=$', '^[\\(\\[]?[A-Z]+[\\)\\]]?$', '^(?P<idx>[A-Z]{2})$', '(?i)^foo+$', '^(?i:foo)+$', '^[0-9]{1,4}-[0-9]{1,2}-[0-9]{1,2}$', '^(?:USD|EUR|GBP|CAD|JPY)$', '^USD|EUR|GBP|CAD|JPY$', '^[A-Z]{1,100}$', '^(?:USD|EUR)-([0-9]{1,4})-([0-9]{1,2})-([0-9]{1,2})$', '^(?:a|aa)(?:b|bb)(?:c|cc)$', '^(?:(?:A|B)|(?:C|D))$', '^a{1000}a{1000}a{1000}a{1000}b$'):
        compiled = validate_safe_regex(valid)
        assert compiled is not None
    assert validate_safe_regex('^CUST-[0-9]{4,10}$').fullmatch('CUST-12345') is not None
    for evil in ('^(a+)+$', '^(a*)*$', '^(a|a)+$', '^(?:[a-z]+)*$', '^(?=[a-z]+)+a$', '^(a)\\1+$', '((?:a|aa))+$', '(a?){25}a{25}$', '(a{0,1}){25}a{25}$', '((?:a)?){25}a{25}$', '(a{,25})+$', '(a+){,25}b$', '(a|aa){,25}$', '(a{,1}){25}a{25}$', '(?x)(a|aa) +$', '(?x)(a ?) {25} a{25}$', '(?x)#[\n(a|aa)+$\n#]', '(?x:a|aa)+$', '(?im-x:a|aa)+$', '(?#[)(a|aa)+$(?#])', 'a*' * 18 + 'b$', '(?:a*)' * 18 + 'b$', '.*' * 12 + 'b$', 'a?' * 25 + 'a{25}$', '(a{,})+$', '^(a{,})+$', '(a{,})+?$', '(a+){,}b$', '(a{,}){,}b$', '(a|aa){,}b$', 'a{,}' * 18 + 'b$', '(a*a*a*)$', '^.*.*.*b$', '(?:a|)' * 30 + 'b$', '(?:a|aa)' * 35 + 'b$', '(?i:a|aa)' * 35 + 'b$', '(?:a|aa|aaa)' * 20 + 'b$', '(a|aa)' * 30 + 'b$', '(a*a*)$', '(a+a+)$', '^a{0,500}a{0,500}a{0,500}a{0,500}b$', '^a*a{0,500}a{0,500}a{0,500}b$', '^a{0,64}a{0,64}a{0,64}a{0,64}b$', '^a{0,200}a{0,200}a{0,200}a{0,200}b$', 'a{,9999}a{,9999}a{,9999}a{,9999}b$', '^a*a{0,16}a{0,16}a{0,16}b$', '^a{0,2000}a{0,16}a{0,16}a{0,16}b$', '^a*(?:a|aa)(?:a|aa)(?:a|aa)a{0,16}a{0,16}a{0,16}b$', '^a*(?:a|aa|aaa|aaaa|aaaaa|aaaaaa)(?:a|aa|aaa|aaaa|aaaaa|aaaaaa)(?:a|aa|aaa|aaaa|aaaaa|aaaaaa)a{0,16}a{0,16}a{0,16}b$', '^(?:a|aa|aaa|aaaa|aaaaa|aaaaaa|aaaaaaa|aaaaaaaa|aaaaaaaaa|aaaaaaaaaa)(?:a|aa|aaa|aaaa|aaaaa|aaaaaa|aaaaaaa|aaaaaaaa|aaaaaaaaa|aaaaaaaaaa)(?:a|aa|aaa|aaaa|aaaaa|aaaaaa|aaaaaaa|aaaaaaaa|aaaaaaaaa|aaaaaaaaaa)a{0,16}a{0,16}a{0,16}a{0,16}b$', f"^a{{0,{'9' * 400}}}$", 'a' * 513, '[unclosed', '^.*a{0,15}[a-z]{990}b$', '^.*a{0,3}a{0,3}[a-z]{990}b$', '^.*(?:a|aa|aaa|aaaa)(?:a|aa|aaa|aaaa)[a-z]{990}b$', '^.*' + '(?=[a-z]{1000})' * 30 + 'b$', '^.*a{0,3}a{0,3}' + '(?=[a-z]{1000})' * 32 + 'b$', '^a{0,7}a{0,7}a{0,7}' + '(?=[a-z]{1000})' * 32 + 'b$', '^.*a{0,3}a{0,3}' + 'a' * 490 + 'b$', '^(?=a)a$', '^(?!b)a$', '^a(?<=a)$', '^a(?<!b)$', '^a(?#comment)b$', '^a{0,3}' + '(' * 100 + 'a' + ')' * 100 + '*b$', '^' + '(' * 126 + 'a' + ')' * 126 + '*b$', '^(?:' + '(' * 126 + 'aa' + ')' * 126 + ')*b$'):
        with pytest.raises(OpenDVError) as exc_info:
            validate_safe_regex(evil)
        assert exc_info.value.error_code == ErrorCode.SYNTAX_INVALID_ARGUMENT

def test_glossary_no_fibo_acronyms_or_checksums_and_surface_scoring() -> None:
    """GlossaryKnowledgeSource disables FIBO acronyms/checksums and scores allowed_values & patterns."""
    src = GlossaryKnowledgeSource()
    assert src.expand_query_terms(['nav', 'lei', 'sec']) == ['nav', 'lei', 'sec']
    status_hits = src.match_values_or_mentions(['ACTIVE', 'TRIALING', 'PAST_DUE'])
    assert any((h.entry_id == 'urn:opendv:glossary:subscription_status' for h in status_hits))
    cust_hits = src.match_values_or_mentions(['CUST-10001', 'CUST-20002'])
    assert any((h.entry_id == 'urn:opendv:glossary:customer_id' for h in cust_hits))
    col = ColumnEvidence(column_name='invoice_issued_date', data_type='BIGINT', sample_values=[10, 20])
    tbl_req = GroundingRequest(tables=[TableEvidence(table_name='billing_invoice', columns=[col])], policy=_glossary_det_policy())
    resp = ColumnGroundingEngine(src).ground(tbl_req)
    col_res = resp.tables[0].columns[0]
    assert all((c.entry_id != 'urn:opendv:glossary:invoice_issued_date' for c in col_res.choices))

def test_flat_glossary_dynamic_anchor_entry_kinds_and_engine_integration() -> None:
    """Flat glossaries without entity/event terms emit empty anchor_entry_kinds; structured glossaries emit anchors."""
    flat_yaml = '\nversion: 1\nterms:\n  order_id:\n    label: Order ID\n    definition: Enterprise order key.\n    kind: identifier\n  order_status:\n    label: Order Status\n    definition: Status of customer order.\n    kind: code\n    allowed_values:\n      - OPEN\n      - CLOSED\n'
    flat_src = GlossaryKnowledgeSource(glossary_text=flat_yaml)
    assert flat_src.metadata.anchor_entry_kinds == frozenset()
    flat_req = GroundingRequest(tables=[TableEvidence(table_name='orders', columns=[ColumnEvidence(column_name='order_id', data_type='VARCHAR', is_pk=True, sample_values=[f'ORD-{i}' for i in range(15)]), ColumnEvidence(column_name='order_status', data_type='VARCHAR', sample_values=['OPEN', 'CLOSED'] * 10)])], policy=_glossary_det_policy())
    flat_resp = ColumnGroundingEngine(flat_src).ground(flat_req)
    assert flat_resp.tables[0].inferred_table_anchors == []
    by_col = {c.column_name: c for c in flat_resp.tables[0].columns}
    assert by_col['order_status'].choices[0].entry_id == 'urn:opendv:glossary:order_status'
    struct_src = GlossaryKnowledgeSource()
    struct_req = GroundingRequest(tables=[TableEvidence(table_name='billing_invoice', columns=[ColumnEvidence(column_name='invoice_id', data_type='VARCHAR', is_pk=True, sample_values=[f'INV-2026-{i:04d}' for i in range(15)]), ColumnEvidence(column_name='order_total_amount', data_type='DECIMAL(18,2)', sample_values=[100.5 + i for i in range(15)]), ColumnEvidence(column_name='iso_currency_code', data_type='VARCHAR', sample_values=['USD', 'EUR'] * 8)])], policy=_glossary_det_policy())
    struct_resp = ColumnGroundingEngine(struct_src).ground(struct_req)
    assert struct_resp.tables[0].inferred_table_anchors
    assert struct_resp.tables[0].inferred_table_anchors[0].entry_id == 'urn:opendv:glossary:billing_invoice'
    for col_res in struct_resp.tables[0].columns:
        for ch in col_res.choices:
            assert 'edmcouncil.org/fibo' not in ch.entry_id

def _ci_glossary_yaml(*, parent_ref: str='Entity_Base', extra: str='') -> str:
    return f'version: 1\nterms:\n  category:\n    label: Category\n    definition: Product category.\n    kind: entity\n    aliases: [Categories]\n  category_name:\n    label: Category Name\n    definition: Name of a category.\n    kind: attribute\n    domain_entity: Category\n    aliases: [CategoryName]\n  entity_base:\n    label: Base\n    definition: Base entity.\n    kind: entity\n  child_entity:\n    label: Child\n    definition: Child entity.\n    kind: entity\n    parent: {parent_ref}\n{extra}'

def test_glossary_reference_case_mismatch_is_resolved() -> None:
    """A ref differing from the term id only by case validates and resolves to that term."""
    from opendv.grounding.providers.glossary import validate_glossary_references
    loaded = load_glossary(glossary_text=_ci_glossary_yaml())
    validate_glossary_references(loaded.document)
    src = GlossaryKnowledgeSource(glossary_bytes=_ci_glossary_yaml().encode('utf-8'))
    item = src.get_item('urn:opendv:glossary:category_name')
    assert item is not None
    assert item.neighborhood_links['domain'] == ['urn:opendv:glossary:category']
    child = src.get_item('urn:opendv:glossary:child_entity')
    assert child is not None and child.parent_ids == ['urn:opendv:glossary:entity_base']

def test_glossary_reference_unknown_term_still_rejected() -> None:
    from opendv.grounding.providers.glossary import validate_glossary_references
    bad = _ci_glossary_yaml().replace('domain_entity: Category', 'domain_entity: Categoryy')
    with pytest.raises(OpenDVError) as exc:
        validate_glossary_references(load_glossary(glossary_text=bad).document)
    assert exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

def test_glossary_reference_ambiguous_case_variants_rejected() -> None:
    """Two ids differing only by case make a non-exact ref ambiguous (not silently picked)."""
    from opendv.grounding.providers.glossary import validate_glossary_references
    extra = '  Category:\n    label: Category Upper\n    definition: Duplicate.\n    kind: entity\n'
    yaml_text = _ci_glossary_yaml(extra=extra).replace('domain_entity: Category', 'domain_entity: CATEGORY')
    doc = load_glossary(glossary_text=yaml_text).document
    with pytest.raises(OpenDVError) as exc:
        validate_glossary_references(doc)
    assert exc.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

def test_glossary_parent_cycle_detected_through_case_mismatched_refs() -> None:
    from opendv.grounding.providers.glossary import validate_glossary_references
    cyc = 'version: 1\nterms:\n  alpha:\n    label: A\n    definition: A.\n    kind: entity\n    parent: BETA\n  beta:\n    label: B\n    definition: B.\n    kind: entity\n    parent: Alpha\n'
    with pytest.raises(OpenDVError) as exc:
        validate_glossary_references(load_glossary(glossary_text=cyc).document)
    assert 'cycle' in exc.value.detail.lower() or 'cycle' in str(exc.value).lower()

def test_prune_keeps_audit_term_referenced_with_different_case() -> None:
    from opendv.grounding.providers.glossary import GlossaryTermSpec
    from opendv.service.workflows._glossary_bootstrap import _prune_post_llm_terms
    terms = {'created_at': GlossaryTermSpec(label='Created', definition='Audit ts.', kind='temporal'), 'order': GlossaryTermSpec(label='Order', definition='An order.', kind='entity', identifies='Created_At')}
    assert 'created_at' in _prune_post_llm_terms(terms)

def test_glossary_reference_separator_and_case_variants_resolve() -> None:
    """CamelCase refs resolve to snake_case term ids (UAT-ARB-01: CustomerDemographic)."""
    from opendv.grounding.providers.glossary._ref_resolution import resolve_term_key
    ids = ['customer_demographic', 'order_line', 'Order-Header']
    assert resolve_term_key('CustomerDemographic', ids) == 'customer_demographic'
    assert resolve_term_key('order line', ids) == 'order_line'
    assert resolve_term_key('orderheader', ids) == 'Order-Header'
    assert resolve_term_key('customer_demographic', ids) == 'customer_demographic'
    assert resolve_term_key('Customer', ids) is None
    assert resolve_term_key('ORDER_LINE', [*ids, 'orderline']) is None

def _item(term_id: str, **kw: object):
    from opendv.models.grounding_packets import BootstrapTermItem
    return BootstrapTermItem(term_id=term_id, label=term_id, definition='d', **kw)

def test_to_term_id_canonicalizes_case_and_separators() -> None:
    from opendv.grounding.providers.glossary._ref_resolution import to_term_id
    assert to_term_id('CustomerDemographic') == 'customer_demographic'
    assert to_term_id('EmployeeID') == 'employee_id'
    assert to_term_id('XMLParser') == 'xml_parser'
    assert to_term_id('order-line items') == 'order_line_items'
    assert to_term_id('already_snake') == 'already_snake'
    assert to_term_id('address2') == 'address2'

def test_canonicalize_term_items_rewrites_ids_and_local_refs() -> None:
    from opendv.grounding.providers.glossary._ref_resolution import canonicalize_term_items
    items = [_item('Category', kind='entity'), _item('CategoryName', kind='attribute', domain_entity='Category', parent='urn:opendv:glossary:base', identifies='http://example.org/x'), _item('child', kind='entity', parent='CustomerDemographic')]
    out = canonicalize_term_items(items, known_ids={'customer_demographic'})
    assert [i.term_id for i in out] == ['category', 'category_name', 'child']
    assert out[1].domain_entity == 'category'
    assert out[1].parent == 'urn:opendv:glossary:base'
    assert out[1].identifies == 'http://example.org/x'
    assert out[2].parent == 'customer_demographic'
    assert items[0].term_id == 'Category'

def test_canonicalize_term_items_rejects_collisions_and_empty_ids() -> None:
    from opendv.grounding.providers.glossary._ref_resolution import canonicalize_term_items
    with pytest.raises(ValueError, match='Duplicate term_id'):
        canonicalize_term_items([_item('OrderLine'), _item('order_line')], known_ids=())
    with pytest.raises(ValueError, match='no alphanumeric'):
        canonicalize_term_items([_item('___')], known_ids=())

def test_bootstrap_shard_validation_accepts_camelcase_refs_after_canonicalization() -> None:
    from opendv.models.grounding_packets import BootstrapDraftOutput
    from opendv.service.workflows._glossary_bootstrap import _validate_shard_terms
    out = BootstrapDraftOutput(terms=[_item('CustomerDemographic', kind='entity'), _item('birth_date', kind='temporal', domain_entity='CustomerDemographic')])
    terms = _validate_shard_terms(out, accumulated_terms={}, base_terms={})
    assert set(terms) == {'customer_demographic', 'birth_date'}
    assert terms['birth_date'].domain_entity == 'customer_demographic'

def test_glossary_expected_type_veto_and_boost_rules() -> None:
    """Verify expected_type veto and shape_range_score boost across temporal, boolean, and numeric columns."""
    import yaml
    from opendv.models.grounding import InferredValueProfile
    from opendv.models.grounding_spi import RecallHit
    from opendv.models.sources import ColumnShapeStats
    glossary_doc = {'version': 1, 'terms': {'order_date': {'label': 'Order Date', 'definition': 'Calendar date when order was placed.', 'kind': 'temporal', 'aliases': ['order_date'], 'expected_type': 'date'}, 'is_active': {'label': 'Is Active', 'definition': 'Active status flag.', 'kind': 'attribute', 'aliases': ['is_active'], 'expected_type': 'boolean'}, 'unit_count': {'label': 'Unit Count', 'definition': 'Integer quantity of units.', 'kind': 'quantity_measure', 'aliases': ['unit_count'], 'expected_type': 'integer'}, 'net_amount': {'label': 'Net Amount', 'definition': 'Decimal monetary amount.', 'kind': 'quantity_measure', 'aliases': ['net_amount'], 'expected_type': 'number'}}}
    src = GlossaryKnowledgeSource(glossary_bytes=yaml.safe_dump(glossary_doc).encode('utf-8'))
    shape = ColumnShapeStats(profiled_non_null_count=2, distinct_ratio=1.0)
    date_col = ColumnEvidence(column_name='order_date', data_type='DATE', sample_values=['2026-01-01', '2026-01-02'])
    date_prof = InferredValueProfile(observed_sample_count=2, non_null_count=2, masked_count=0, declared_logical_type='DATE32', inferred_logical_type='DATE32', type_confidence=1.0, shape=shape)
    hits_for_date = [RecallHit(entry_id='urn:opendv:glossary:missing_term', label='Missing', entry_kind='glossary_term', raw_score=0.9, origin_source_id='glossary', origin_kind='reference_standard'), RecallHit(entry_id='urn:opendv:glossary:order_date', label='Order Date', entry_kind='glossary_term', raw_score=0.9, origin_source_id='glossary', origin_kind='reference_standard'), RecallHit(entry_id='urn:opendv:glossary:unit_count', label='Unit Count', entry_kind='glossary_term', raw_score=0.7, origin_source_id='glossary', origin_kind='reference_standard')]
    eval_date = src.evaluate_structured_candidates(date_col, date_prof, hits_for_date)
    by_id_date = {r.entry_id: r for r in eval_date}
    assert 'urn:opendv:glossary:missing_term' not in by_id_date
    assert by_id_date['urn:opendv:glossary:order_date'].hard_veto is False
    assert by_id_date['urn:opendv:glossary:order_date'].shape_range_score == pytest.approx(0.9)
    assert by_id_date['urn:opendv:glossary:unit_count'].hard_veto is True
    assert by_id_date['urn:opendv:glossary:unit_count'].veto_reason == 'expected_numeric_contradicts_temporal_or_boolean'
    bool_col = ColumnEvidence(column_name='is_active', data_type='BOOLEAN', sample_values=['true', 'false'])
    bool_prof = InferredValueProfile(observed_sample_count=2, non_null_count=2, masked_count=0, declared_logical_type='BOOLEAN', inferred_logical_type='BOOLEAN', type_confidence=1.0, shape=shape)
    hits_for_bool = [RecallHit(entry_id='urn:opendv:glossary:is_active', label='Is Active', entry_kind='glossary_term', raw_score=0.9, origin_source_id='glossary', origin_kind='reference_standard'), RecallHit(entry_id='urn:opendv:glossary:net_amount', label='Net Amount', entry_kind='glossary_term', raw_score=0.7, origin_source_id='glossary', origin_kind='reference_standard')]
    eval_bool = src.evaluate_structured_candidates(bool_col, bool_prof, hits_for_bool)
    by_id_bool = {r.entry_id: r for r in eval_bool}
    assert by_id_bool['urn:opendv:glossary:is_active'].hard_veto is False
    assert by_id_bool['urn:opendv:glossary:is_active'].shape_range_score == pytest.approx(0.9)
    assert by_id_bool['urn:opendv:glossary:net_amount'].hard_veto is True
    assert by_id_bool['urn:opendv:glossary:net_amount'].veto_reason == 'expected_numeric_contradicts_temporal_or_boolean'

# ---------------------------------------------------------------------------
# Migrated from test_unified_glossary_precedence.py
# ---------------------------------------------------------------------------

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

    # Without any glossary in arbitrary/glossary mode -> empty GlossaryKnowledgeSource, never FIBO or SaaS example.
    empty_ref = build_reference_knowledge_source(svc.project_service, "prec-p")
    assert isinstance(empty_ref, GlossaryKnowledgeSource)
    assert empty_ref.glossary_labels == frozenset()
    assert empty_ref.recall_by_text("subscription", top_k=10) == []
    assert empty_ref.recall_by_text("customer", top_k=10) == []
    assert empty_ref.get_item("urn:opendv:glossary:customer") is None
    _assert_no_fibo_leakage(empty_ref)

    svc.init_project(ProjectInitReq(project_id="prec-gloss", domain_namespace="ops", domain_mode="glossary"))
    empty_gloss_ref = build_reference_knowledge_source(svc.project_service, "prec-gloss")
    assert isinstance(empty_gloss_ref, GlossaryKnowledgeSource)
    assert empty_gloss_ref.glossary_labels == frozenset()
    assert empty_gloss_ref.recall_by_text("subscription", top_k=10) == []
    assert empty_gloss_ref.get_item("urn:opendv:glossary:customer") is None
    _assert_no_fibo_leakage(empty_gloss_ref)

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

# ---------------------------------------------------------------------------
# Migrated from test_descriptions_and_sidecars.py
# ---------------------------------------------------------------------------

def test_sanitize_untrusted_text_entities_tags_sql_and_truncation_order() -> None:
    """Entities, zero-width/bidi controls, HTML tags, SQL < >, & pre-truncation placeholder stripping."""
    # HTML entity + zero-width obfuscated email and inline-tag split SSN
    obfuscated = (
        "Owner: jane&#64;example.com; zero\u200bwidth\u202e "
        "SSN 123-<span>45</span>-6789 and &#x3C;REDACTED_PII&#x3E;"
    )
    cleaned, count = sanitize_untrusted_text_with_count(obfuscated, max_len=200)
    assert "jane@example.com" not in cleaned
    assert "123-45-6789" not in cleaned
    assert "\u200b" not in cleaned
    assert "\u202e" not in cleaned
    assert "REDACTED" not in cleaned
    assert count >= 3
    assert not has_redacted_placeholder(cleaned)
    ensure_no_redacted_placeholder(cleaned, context="Test")

    # Block tags become spaces while preserving SQL comparison operators
    sql_note = (
        "<p>Net</p><br><b>Total</b> when amount < 100 and score > 0 and x<>y and a<b and c>d "
        "and x<p and y>0 and val<br and z>1 and a<tr and b>c"
    )
    sql_clean = sanitize_untrusted_text(sql_note, max_len=512)
    assert "Net Total" in sql_clean
    assert "amount < 100 and score > 0" in sql_clean
    assert "x<>y" in sql_clean
    assert "a<b and c>d" in sql_clean
    assert "x<p and y>0" in sql_clean
    assert "val<br and z>1" in sql_clean
    assert "a<tr and b>c" in sql_clean

    # Extended SQL keywords (WHEN/THEN/ELSE/WHERE/AS/CASE/SELECT/FROM) preserved verbatim
    for sql_expr in (
        "CASE WHEN x<a THEN y>0",
        "SELECT * FROM t WHERE x<a ELSE y>0",
        "x<a AS b>0",
        "x<a WHERE b>0",
        "x<p WHEN y>0",
    ):
        assert sanitize_untrusted_text(sql_expr, max_len=512) == sql_expr

    # Linear-time safety on 20,000 unclosed <REDACTED_ tokens
    import time

    t0 = time.perf_counter()
    unclosed_red = "<REDACTED_" * 20_000
    red_clean = sanitize_untrusted_text(unclosed_red)
    assert time.perf_counter() - t0 < 0.5
    assert len(red_clean) == len(unclosed_red)

    # Inline HTML tags with boolean attributes & quoted '>' inside attributes must not leak SSNs
    attr_obfuscated = (
        'Bool SSN 123-<span hidden>45</span>-6789 and '
        'Quoted SSN 987-<span title="a>b">65</span>-4321'
    )
    attr_clean, attr_count = sanitize_untrusted_text_with_count(attr_obfuscated, max_len=512)
    assert "123-45-6789" not in attr_clean
    assert "987-65-4321" not in attr_clean
    assert "<span" not in attr_clean
    assert attr_count >= 2

    # Placeholder near truncation boundary (char 510) must be stripped BEFORE truncation (no '[REDA' leak)
    boundary = ("A" * 508) + " [REDACTED_LONG_MARKER] tail"
    trunc = sanitize_untrusted_text(boundary, max_len=512)
    assert len(trunc) <= 512
    assert "[REDA" not in trunc
    assert "REDACTED" not in trunc

def _build_minimal_xlsx_bytes(
    overrides: dict[str, bytes] | None = None,
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buf = io.BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "orders"
    ws.append(["table", "column", "description"])
    ws.append(["orders", "order_id", "Primary order identifier"])
    wb.save(buf)
    wb.close()
    if not overrides:
        return buf.getvalue()

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(
        out, "w", compression=compression
    ) as zout:
        for item in zin.infolist():
            if item.filename in overrides:
                continue
            zout.writestr(item, zin.read(item.filename))
        for fname, payload in overrides.items():
            zout.writestr(fname, payload)
    return out.getvalue()

def test_zip_xml_guard_rejects_oversize_bomb_traversal_xxe_and_dimension(tmp_path: Path) -> None:
    """_zip_xml_guard rejects >10 MiB, zip-bombs, traversal, UTF-8/UTF-16 XXE, and >50k cells."""
    # 1. > 10 MiB compressed archive
    oversize_bytes = b"0" * (10 * 1024 * 1024 + 1)
    with pytest.raises(OpenDVError) as exc_sz:
        validate_xlsx_source(oversize_bytes, filename="huge.xlsx")
    assert exc_sz.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 2. > 100:1 compression ratio bomb
    bomb_payload = b"A" * (512 * 1024)
    bomb_xlsx = _build_minimal_xlsx_bytes({"xl/sharedStrings.xml": bomb_payload})
    with pytest.raises(OpenDVError) as exc_bomb:
        validate_xlsx_source(bomb_xlsx, filename="bomb.xlsx")
    assert exc_bomb.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 3. Path traversal member
    trav_buf = io.BytesIO()
    with zipfile.ZipFile(trav_buf, "w") as zf:
        zf.writestr("../evil.xml", "<x/>")
    with pytest.raises(OpenDVError) as exc_trav:
        validate_xlsx_source(trav_buf.getvalue(), filename="trav.xlsx")
    assert exc_trav.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 4. UTF-8 and UTF-16LE/BE XXE payloads
    xxe_utf8 = _build_minimal_xlsx_bytes(
        {"xl/workbook.xml": b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><workbook/>'}
    )
    with pytest.raises(OpenDVError) as exc_xxe8:
        validate_xlsx_source(xxe_utf8, filename="xxe8.xlsx")
    assert exc_xxe8.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    xxe_utf16_str = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE foo [<!ENTITY x "1">]><workbook/>'
    for enc in ("utf-16", "utf-16-le", "utf-16-be"):
        xxe_utf16 = _build_minimal_xlsx_bytes({"xl/workbook.xml": xxe_utf16_str.encode(enc)})
        with pytest.raises(OpenDVError) as exc_xxe16:
            validate_xlsx_source(xxe_utf16, filename=f"xxe_{enc}.xlsx")
        assert exc_xxe16.value.error_code == ErrorCode.ARCHIVE_SECURITY_VIOLATION

    # 5. <dimension ref="A1:XFD1048576"/> and spoofed <dimension ref="A1:A1"/> with >50k <c> cells
    huge_dim = _build_minimal_xlsx_bytes(
        {"xl/worksheets/sheet1.xml": b'<worksheet><dimension ref="A1:XFD1048576"/><sheetData/></worksheet>'}
    )
    huge_dim_path = tmp_path / "huge_dim.xlsx"
    huge_dim_path.write_bytes(huge_dim)
    with pytest.raises(OpenDVError) as exc_dim:
        profile_source("src_huge_dim", "xlsx", str(huge_dim_path))
    assert exc_dim.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    spoofed_cells = (
        b'<worksheet><dimension ref="A1:A1"/><sheetData>'
        + (b'<c r="A1"/>' * 50_005)
        + b"</sheetData></worksheet>"
    )
    spoof_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_build_minimal_xlsx_bytes()), "r") as zin, zipfile.ZipFile(
        spoof_buf, "w"
    ) as zout:
        for item in zin.infolist():
            if item.filename == "xl/worksheets/sheet1.xml":
                zout.writestr(item.filename, spoofed_cells, compress_type=zipfile.ZIP_STORED)
            else:
                zout.writestr(item, zin.read(item.filename))
    with pytest.raises(OpenDVError) as exc_cells:
        validate_xlsx_source(spoof_buf.getvalue(), filename="spoof_cells.xlsx")
    assert exc_cells.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

def test_databricks_uc_3_bulk_queries_duckdb_sqlite_parquet_comments_and_fingerprint_invariance(
    tmp_path: Path,
) -> None:
    """UC 3 bulk queries, DuckDB FKs/comments, SQLite `--` lexer, Parquet KV comments, & fingerprint invariance."""
    # 1. Databricks UC 3 bulk queries (tables, columns+tags, constraints including composite FK)
    executed: list[str] = []

    class _BulkCur:
        def __init__(self) -> None:
            self._rows: list[tuple[Any, ...]] = []

        def execute(self, sql: str) -> None:
            executed.append(sql)
            if "information_schema.tables" in sql:
                self._rows = [("customers", "Customer master table"), ("orders", "Sales orders")]
            elif "information_schema.columns" in sql:
                self._rows = [
                    ("customers", "tenant_id", "INT", "NO", "Tenant key"),
                    ("customers", "customer_id", "INT", "NO", "Customer PK"),
                    ("orders", "order_id", "INT", "NO", "Order PK"),
                    ("orders", "tenant_id", "INT", "NO", None),
                    ("orders", "customer_id", "INT", "NO", "Customer ref alice@example.com"),
                ]
            elif "information_schema.column_tags" in sql:
                self._rows = []
            elif "information_schema.table_constraints" in sql:
                self._rows = [
                    ("customers", "pk_cust", "PRIMARY KEY", "tenant_id", 1, None, None),
                    ("customers", "pk_cust", "PRIMARY KEY", "customer_id", 2, None, None),
                    ("orders", "fk_ord_cust", "FOREIGN KEY", "tenant_id", 1, "customers", "tenant_id"),
                    ("orders", "fk_ord_cust", "FOREIGN KEY", "customer_id", 2, "customers", "customer_id"),
                ]
            elif sql.startswith("SELECT count(*) FROM"):
                self._rows = [(2,)]
            elif sql.startswith("SELECT * FROM"):
                self._rows = [(1, 10)]
            else:
                self._rows = [(0, 2, 0, 2, 0, 2)]

        def fetchall(self) -> list[tuple[Any, ...]]:
            return self._rows

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._rows[0] if self._rows else None

    class _BulkConn:
        def __init__(self) -> None:
            self.cur = _BulkCur()

        def cursor(self) -> _BulkCur:
            return self.cur

    uc_tables = extract_databricks_uc(
        options={"catalog": "cat", "schema": "sch", "_connection": _BulkConn()},
        secret_refs=(),
        selected_tables=None,
        sample_limit=5,
        preview_offset=0,
        preview_limit=5,
        validate_ident_fn=lambda s: s,
        open_conn_fn=lambda **_kw: None,
    )
    assert len([s for s in executed if "information_schema.columns" in s]) == 1
    assert len([s for s in executed if "information_schema.table_constraints" in s]) == 1
    orders_uc = next(t for t in uc_tables if t.table_name == "orders")
    assert orders_uc.table_comment == "Sales orders"
    assert orders_uc.composite_fks == [(("tenant_id", "customer_id"), "customers", ("tenant_id", "customer_id"))]

    # 2. DuckDB comments + composite FK via duckdb_constraints()
    ddb_path = tmp_path / "catalog.duckdb"
    dconn = duckdb.connect(str(ddb_path))
    try:
        dconn.execute("CREATE TABLE parent (a INT, b INT, PRIMARY KEY (a, b))")
        dconn.execute(
            "CREATE TABLE child (id INT PRIMARY KEY, pa INT, pb INT, "
            "FOREIGN KEY (pa, pb) REFERENCES parent(a, b))"
        )
        dconn.execute("COMMENT ON TABLE child IS 'Child transactions table'")
        dconn.execute("COMMENT ON COLUMN child.pa IS 'Composite part A'")
        dconn.execute("INSERT INTO parent VALUES (1, 10), (2, 20)")
        dconn.execute("INSERT INTO child VALUES (100, 1, 10), (101, 2, 20)")
    finally:
        dconn.close()

    ddb_raw = extract_duckdb_or_tabular_file(
        "duckdb", str(ddb_path), None, sample_limit=5, preview_offset=0, preview_limit=5
    )
    child_raw = next(t for t in ddb_raw if t.table_name == "child")
    assert child_raw.table_comment == "Child transactions table"
    assert child_raw.composite_fks == [(("pa", "pb"), "parent", ("a", "b"))]
    pa_col = next(c for c in child_raw.columns if c.col_name == "pa")
    assert pa_col.fk_ref == "parent.a"
    assert pa_col.col_comment == "Composite part A"

    # 3. SQLite DDL `--` quote-aware lexer & composite FK
    sq_path = tmp_path / "comments.sqlite"
    sq_plain_path = tmp_path / "plain.sqlite"
    ddl_with_comments = (
        'CREATE TABLE "Order Details" ( -- Line items per order\n'
        "  order_id INTEGER NOT NULL, -- FK to orders\n"
        "  line_no INTEGER NOT NULL, -- Line sequence\n"
        "  note TEXT DEFAULT 'A--B', -- Free text note with jane@example.com\n"
        '  "col -- 1" TEXT, -- Quoted column with dashes\n'
        "  PRIMARY KEY (order_id, line_no)\n"
        ")"
    )
    ddl_plain = (
        'CREATE TABLE "Order Details" (\n'
        "  order_id INTEGER NOT NULL,\n"
        "  line_no INTEGER NOT NULL,\n"
        "  note TEXT DEFAULT 'A--B',\n"
        '  "col -- 1" TEXT,\n'
        "  PRIMARY KEY (order_id, line_no)\n"
        ")"
    )
    for p, ddl in ((sq_path, ddl_with_comments), (sq_plain_path, ddl_plain)):
        sc = sqlite3.connect(str(p))
        try:
            sc.execute(ddl)
            sc.execute('INSERT INTO "Order Details" VALUES (1, 1, \'ok\', \'x\')')
            sc.commit()
        finally:
            sc.close()

    sq_raw = extract_sqlite(str(sq_path), None, sample_limit=5, preview_offset=0, preview_limit=5)
    assert sq_raw[0].table_comment == "Line items per order"
    sq_cols = {c.col_name: c for c in sq_raw[0].columns}
    assert sq_cols["note"].col_comment == "Free text note with jane@example.com"
    assert sq_cols["col -- 1"].col_comment == "Quoted column with dashes"

    # Schema fingerprint stays byte-identical with vs without comments
    res_plain = profile_source_with_metadata("src_sq", "sqlite", str(sq_plain_path), include_catalog_comments=False)
    res_comm = profile_source_with_metadata("src_sq", "sqlite", str(sq_path), include_catalog_comments=True)
    assert res_plain.profile.schema_fingerprint == res_comm.profile.schema_fingerprint
    assert res_comm.catalog_description_bundle is not None
    note_entry = next(e for e in res_comm.catalog_description_bundle.entries if e.column_name == "note")
    assert "jane@example.com" not in note_entry.raw_text
    assert note_entry.pii_spans_stripped == 1

    # 4. Parquet Arrow + Spark KV comments (ignoring ARROW:schema/pandas)
    pq_path = tmp_path / "metrics.parquet"
    f_a = pa.field("acct_id", pa.string(), metadata={"comment": "Account identifier"})
    f_b = pa.field("amt", pa.int64())
    spark_meta = json.dumps({"fields": [{"name": "amt", "metadata": {"description": "Gross amount"}}]})
    schema = pa.schema(
        [f_a, f_b],
        metadata={
            "comment": "Account metrics parquet",
            "pandas": '{"ignore": true}',
            "org.apache.spark.sql.parquet.row.metadata": spark_meta,
        },
    )
    pq.write_table(pa.table({"acct_id": ["A1"], "amt": [10]}, schema=schema), pq_path)
    pq_raw = extract_duckdb_or_tabular_file(
        "parquet", str(pq_path), None, sample_limit=5, preview_offset=0, preview_limit=5
    )
    assert pq_raw[0].table_comment == "Account metrics parquet"
    pq_cols = {c.col_name: c for c in pq_raw[0].columns}
    assert pq_cols["acct_id"].col_comment == "Account identifier"
    assert pq_cols["amt"].col_comment == "Gross amount"

def test_extract_local_target_key_values_bounded_10k_cap(tmp_path: Path) -> None:
    """extract_local_target_key_values enforces max_keys=10,000 and sets was_capped=True at 10,001+."""
    sq_path = tmp_path / "large_keys.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute("CREATE TABLE big_codes (k1 INT NOT NULL, k2 TEXT NOT NULL, PRIMARY KEY (k1, k2))")
        sc.executemany(
            "INSERT INTO big_codes VALUES (?, ?)",
            [(i, f"C{i}") for i in range(10_005)],
        )
        sc.commit()
    finally:
        sc.close()

    res = extract_local_target_key_values(
        "sqlite", str(sq_path), "big_codes", [("k1", "k2"), ("k1",)], max_keys=10_000
    )
    vals, capped = res["k1,k2"]
    assert capped is True
    assert len(vals) == 10_000

def test_sidecar_dict_csv_xlsx_markdown_normalization_ambiguity_and_merge(tmp_path: Path) -> None:
    """sidecar_dict handles CSV/XLSX/MD, schema/space/case normalization, ambiguity, PII, & multi-file merge."""
    sq_path = tmp_path / "nw.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute(
            'CREATE TABLE "Order Details" (order_id INT PRIMARY KEY, unit_price REAL, contact_email TEXT)'
        )
        sc.execute("CREATE TABLE \"Sales.SalesOrderDetail\" (detail_id INT PRIMARY KEY, qty INT)")
        sc.execute("CREATE TABLE \"Purchasing.SalesOrderDetail\" (detail_id INT PRIMARY KEY, qty INT)")
        sc.execute('INSERT INTO "Order Details" VALUES (1, 10.5, \'a@b.com\')')
        sc.execute('INSERT INTO "Sales.SalesOrderDetail" VALUES (1, 2)')
        sc.execute('INSERT INTO "Purchasing.SalesOrderDetail" VALUES (1, 3)')
        sc.commit()
    finally:
        sc.close()

    prof = profile_source("nw", "sqlite", str(sq_path))

    # 1. CSV with UTF-8 BOM, ';' delimiter, and duplicate concatenation
    csv_bytes = (
        "\ufefftable;column;description\n"
        "[Order Details];unit_price;Line unit price\n"
        "order_details;unit_price;before tax\n"
        "Sales.SalesOrderDetail;qty;Sales order quantity\n"
        "SalesOrderDetail;qty;Ambiguous unprefixed table\n"
        "MissingTable;foo;Unmatched entry\n"
    ).encode("utf-8")

    # 2. XLSX with Cover sheet, header at row 4, vertical merged table cells, & sheet fallback
    wb = openpyxl.Workbook()
    cover = wb.active
    cover.title = "Cover"
    cover.append(["Documentation Overview"])
    sheet = wb.create_sheet("Order Details")
    sheet.append(["Title"])
    sheet.append([])
    sheet.append(["Table", "Column", "Description"])
    sheet.append(["Order Details", "contact_email", "Contact alice@example.com for order"])
    sheet.append([None, "order_id", "Merged parent order identifier"])
    sheet.merge_cells("A4:A5")
    xbuf = io.BytesIO()
    wb.save(xbuf)
    wb.close()

    # 3. Markdown with fenced code block ignored, heading fallback, escaped pipe, & later override
    md_bytes = (
        b"# Order Details\n\n"
        b"```markdown\n"
        b"| column | description |\n"
        b"| --- | --- |\n"
        b"| unit_price | Ignored inside code fence |\n"
        b"```\n\n"
        b"| `column` | `description` |\n"
        b"| :--- | :--- |\n"
        b"| `unit_price` | Overridden \\| net unit price |\n"
    )

    bundle, report = parse_sidecar_dictionaries(
        [("dict.csv", csv_bytes), ("dict.xlsx", xbuf.getvalue()), ("dict.md", md_bytes)],
        prof.tables,
    )
    assert report.ambiguous_total == 1
    assert report.unmatched_total == 1
    assert any("Duplicate sidecar entry" in w for w in report.parse_warnings)
    assert report.matched_columns == 4
    assert report.coverage_pct > 0.0

    by_key = {(e.table_id, e.column_name): e for e in bundle.entries}
    # Later Markdown sidecar overwrote earlier CSV for unit_price, unescaping \|
    assert by_key[("nw:Order Details", "unit_price")].raw_text == "Overridden | net unit price"
    # Merged XLSX cell propagated "Order Details" to order_id and stripped PII on contact_email
    assert by_key[("nw:Order Details", "order_id")].raw_text == "Merged parent order identifier"
    email_entry = by_key[("nw:Order Details", "contact_email")]
    assert "alice@example.com" not in email_entry.raw_text
    assert email_entry.pii_spans_stripped == 1
    # Schema-qualified Sales.SalesOrderDetail matched unambiguously
    assert by_key[("nw:Sales.SalesOrderDetail", "qty")].raw_text == "Sales order quantity"

def test_zip_xml_guard_utf16_utf32_sheet_and_sparse_cell_amplification(tmp_path: Path) -> None:
    """UTF-16/UTF-32 worksheet guard bypass and sparse cell max_row*max_column amplification."""
    import os
    import time

    # 1. UTF-16 (BOM & BOM-less) and UTF-32LE <dimension> and >50k <c> cells must all reject
    huge_dim_xml = '<worksheet><dimension ref="A1:XFD1048576"/><sheetData/></worksheet>'
    for enc in ("utf-16", "utf-16-le", "utf-16-be", "utf-32-le"):
        xlsx_dim = _build_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": huge_dim_xml.encode(enc)})
        with pytest.raises(OpenDVError) as exc_d:
            validate_xlsx_source(xlsx_dim, filename=f"dim_{enc}.xlsx")
        assert exc_d.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    spoof_50k_xml = (
        '<worksheet><dimension ref="A1:A1"/><sheetData>'
        + ('<c r="A1"/>' * 50_005)
        + "</sheetData></worksheet>"
    )
    for enc in ("utf-16-le", "utf-16-be", "utf-32-le"):
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(_build_minimal_xlsx_bytes()), "r") as zin, zipfile.ZipFile(
            buf, "w"
        ) as zout:
            for item in zin.infolist():
                if item.filename == "xl/worksheets/sheet1.xml":
                    zout.writestr(
                        item.filename,
                        spoof_50k_xml.encode(enc),
                        compress_type=zipfile.ZIP_STORED,
                    )
                else:
                    zout.writestr(item, zin.read(item.filename))
        with pytest.raises(OpenDVError) as exc_c:
            validate_xlsx_source(buf.getvalue(), filename=f"cells_{enc}.xlsx")
        assert exc_c.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 2. Spoofed <dimension ref="A1:A1"/> with sparse <c r="XFD1048576"/> / <c r="AZ20000"/> rejected
    for coord in ("XFD1048576", "AZ20000"):
        sparse_xml = (
            f'<worksheet><dimension ref="A1:A1"/><sheetData>'
            f'<row r="1"><c r="A1"><v>1</v></c></row>'
            f'<row r="20000"><c r="{coord}"><v>1</v></c></row>'
            f"</sheetData></worksheet>"
        ).encode()
        sparse_xlsx = _build_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": sparse_xml})
        with pytest.raises(OpenDVError) as exc_sp:
            validate_xlsx_source(sparse_xlsx, filename=f"sparse_{coord}.xlsx")
        assert exc_sp.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 3. Valid sparse sheet within safe grid bounds (e.g. Z5000 = 130k grid cells) parses in < 100ms
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "orders"
    ws.append(["table", "column", "description"])
    ws.append(["orders", "order_id", "Primary order ID"])
    ws.cell(row=5000, column=26, value="trailing note")
    sbuf = io.BytesIO()
    wb.save(sbuf)
    wb.close()
    # Patch <dimension> to A1:C2 so dimension check mimics sparse codebook with stray cell
    patched = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(sbuf.getvalue()), "r") as zin, zipfile.ZipFile(
        patched, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b'ref="A1:Z5000"', b'ref="A1:C2"')
            zout.writestr(item.filename, data)

    sq_path = tmp_path / "sparse_ok.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute("CREATE TABLE orders (order_id INT PRIMARY KEY)")
        sc.execute("INSERT INTO orders VALUES (1)")
        sc.commit()
    finally:
        sc.close()
    prof = profile_source("sp", "sqlite", str(sq_path))

    t0 = time.perf_counter()
    bundle, report = parse_sidecar_dictionaries([("sparse.xlsx", patched.getvalue())], prof.tables)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < (1500.0 if os.environ.get("CI") else 500.0)
    assert report.matched_columns == 1
    assert bundle.entries[0].raw_text == "Primary order ID"

def test_zip_xml_guard_merge_cell_quoted_gt_and_linear_redos(tmp_path: Path) -> None:
    """<mergeCell> bounds, quoted '>' attribute bypasses, and O(N) unclosed-tag regex safety."""
    import time

    from opendv.sources._zip_xml_guard import (
        _CELL_COORD_RE,
        _DIMENSION_REF_RE,
        _MERGE_CELL_REF_RE,
    )

    # 1. Unbounded <mergeCell ref="A2:XFD1048576"/> must reject before openpyxl read_only=False
    merge_bomb = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<worksheet><dimension ref="A1:D3"/><sheetData>'
                b'<row r="1"><c r="A1"><v>1</v></c></row>'
                b'</sheetData><mergeCells count="1"><mergeCell ref="A2:XFD1048576"/></mergeCells></worksheet>'
            )
        }
    )
    with pytest.raises(OpenDVError) as exc_mc:
        validate_xlsx_source(merge_bomb, filename="merge_bomb.xlsx")
    assert exc_mc.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 2. Quoted '>' inside preceding XML attributes must not bypass dimension, cell, or mergeCell guards
    quoted_payloads = {
        "quoted_gt_cell.xlsx": (
            b'<worksheet><dimension ref="A1:A1"/><sheetData>'
            b'<row r="1"><c t="inlineStr" foo="a>b" r="XFD1048576"><is><t>boom</t></is></c></row>'
            b"</sheetData></worksheet>"
        ),
        "quoted_gt_dim.xlsx": (
            b'<worksheet><dimension foo="a>b" ref="A1:XFD1048576"/><sheetData/></worksheet>'
        ),
        "quoted_gt_merge.xlsx": (
            b'<worksheet><dimension ref="A1:D3"/><sheetData/>'
            b'<mergeCells><mergeCell foo="a>b" ref="A2:XFD1048576"/></mergeCells></worksheet>'
        ),
    }
    for fname, xml_payload in quoted_payloads.items():
        bomb = _build_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": xml_payload})
        with pytest.raises(OpenDVError) as exc_q:
            validate_xlsx_source(bomb, filename=fname)
        assert exc_q.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    # 3. Linear O(N) safety on 20,000 unclosed <dimension / <c / <mergeCell tokens (< 0.5s)
    t0 = time.perf_counter()
    assert _DIMENSION_REF_RE.findall("<dimension " * 20_000) == []
    assert _CELL_COORD_RE.findall("<c " * 20_000) == []
    assert _MERGE_CELL_REF_RE.findall("<mergeCell " * 20_000) == []
    assert (time.perf_counter() - t0) < 0.5

    # 4. Wide horizontal merged cell within grid limit only populates existing columns quickly
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "orders"
    ws.append(["table", "column", "description"])
    ws.append(["orders", "order_id", "Primary order ID"])
    ws.merge_cells("C2:Z2")
    wide_buf = io.BytesIO()
    wb.save(wide_buf)
    wb.close()

    sq_path = tmp_path / "wide_merge.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute("CREATE TABLE orders (order_id INT PRIMARY KEY)")
        sc.execute("INSERT INTO orders VALUES (1)")
        sc.commit()
    finally:
        sc.close()
    prof = profile_source("wm", "sqlite", str(sq_path))
    bundle, report = parse_sidecar_dictionaries([("wide.xlsx", wide_buf.getvalue())], prof.tables)
    assert report.matched_columns == 1
    assert bundle.entries[0].raw_text == "Primary order ID"

def test_zip_xml_guard_rejects_prefixed_worksheet_at_nonstandard_ooxml_path() -> None:
    """NCName namespace-prefixed worksheet tags at standard/custom paths trigger sheet guards."""
    import time

    from opendv.sources._zip_xml_guard import (
        _CELL_COORD_RE,
        _CELL_TAG_RE,
        _DIMENSION_REF_RE,
        _MERGE_CELL_REF_RE,
        _SHEET_HINT_RE,
    )

    base_xlsx = _build_minimal_xlsx_bytes()

    def _retarget_sheet_to_custom(custom_xml: bytes) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(base_xlsx), "r") as zin, zipfile.ZipFile(
            out, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                if item.filename == "xl/worksheets/sheet1.xml":
                    continue
                data = zin.read(item.filename)
                if item.filename == "xl/_rels/workbook.xml.rels":
                    data = data.replace(b"worksheets/sheet1.xml", b"custom/s1.xml")
                elif item.filename == "[Content_Types].xml":
                    data = data.replace(b"/xl/worksheets/sheet1.xml", b"/xl/custom/s1.xml")
                zout.writestr(item.filename, data)
            zout.writestr("xl/custom/s1.xml", custom_xml)
        return out.getvalue()

    for pfx in ("x", "x-1", "ns-1", "ns.1"):
        ns = f'xmlns:{pfx}="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        dim_payload = (
            f"<{pfx}:worksheet {ns}>"
            f'<{pfx}:dimension ref="A1:XFD1048576"/>'
            f"<{pfx}:sheetData/>"
            f"</{pfx}:worksheet>"
        ).encode()
        cell_payload = (
            f"<{pfx}:worksheet {ns}>"
            f'<{pfx}:dimension ref="A1:C1"/>'
            f"<{pfx}:sheetData>"
            f'<{pfx}:row r="1"><{pfx}:c r="XFD1048576"><{pfx}:is><{pfx}:t>boom</{pfx}:t></{pfx}:is></{pfx}:c></{pfx}:row>'
            f"</{pfx}:sheetData>"
            f"</{pfx}:worksheet>"
        ).encode()
        merge_payload = (
            f"<{pfx}:worksheet {ns}>"
            f'<{pfx}:dimension ref="A1:C3"/>'
            f"<{pfx}:sheetData/>"
            f'<{pfx}:mergeCells count="1"><{pfx}:mergeCell ref="A2:XFD20"/></{pfx}:mergeCells>'
            f"</{pfx}:worksheet>"
        ).encode()
        for label, payload in (("dim", dim_payload), ("cell", cell_payload), ("merge", merge_payload)):
            std_bytes = _build_minimal_xlsx_bytes({"xl/worksheets/sheet1.xml": payload})
            with pytest.raises(OpenDVError) as exc_std:
                validate_xlsx_source(std_bytes, filename=f"{pfx}_{label}_std.xlsx")
            assert exc_std.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

            with pytest.raises(OpenDVError) as exc_custom:
                validate_xlsx_source(_retarget_sheet_to_custom(payload), filename=f"{pfx}_{label}_custom.xlsx")
            assert exc_custom.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

        safe_payload = (
            f"<{pfx}:worksheet {ns}>"
            f'<{pfx}:dimension ref="A1:B2"/>'
            f'<{pfx}:sheetData><{pfx}:row r="1"><{pfx}:c r="A1"><{pfx}:v>1</{pfx}:v></{pfx}:c></{pfx}:row></{pfx}:sheetData>'
            f"</{pfx}:worksheet>"
        ).encode()
        validate_xlsx_source(_retarget_sheet_to_custom(safe_payload), filename=f"{pfx}_safe.xlsx")

    # ChartML <c:chartSpace> must not match _SHEET_HINT_RE as <c> and passes cleanly
    chart_xml = (
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        "<c:chart><c:plotArea/></c:chart>"
        "</c:chartSpace>"
    )
    assert _SHEET_HINT_RE.search(chart_xml) is None
    with_chart = _build_minimal_xlsx_bytes({"xl/charts/chart1.xml": chart_xml.encode()})
    validate_xlsx_source(with_chart, filename="with_chart.xlsx")

    # Linear-time ReDoS safety on 20,000 NCName prefix tokens (< 0.1s)
    t0 = time.perf_counter()
    for malicious in ("<x-1:" * 20_000, "<ns.1:" * 20_000):
        for pat in (_SHEET_HINT_RE, _DIMENSION_REF_RE, _CELL_TAG_RE, _CELL_COORD_RE, _MERGE_CELL_REF_RE):
            assert pat.search(malicious) is None
    assert (time.perf_counter() - t0) < 0.1

def test_zip_xml_guard_rejects_uppercase_cells_and_non_c_row_children() -> None:
    """Uppercase <C/>, <ns-1:C r='XFD1048576'>, and >50k non-<c> <row> children are blocked."""
    upper_50k = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<sheetData><row r="1">' + (b"<C/>" * 50_001) + b"</row></sheetData></worksheet>"
            )
        },
        compression=zipfile.ZIP_STORED,
    )
    with pytest.raises(OpenDVError) as exc_upper_count:
        validate_xlsx_source(upper_50k, filename="upper_50k.xlsx")
    assert exc_upper_count.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    upper_coord = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<ns-1:worksheet xmlns:ns-1="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<ns-1:sheetData><ns-1:row r="1">'
                b'<ns-1:C r="XFD1048576" t="inlineStr"><ns-1:is><ns-1:t>boom</ns-1:t></ns-1:is></ns-1:C>'
                b"</ns-1:row></ns-1:sheetData></ns-1:worksheet>"
            )
        }
    )
    with pytest.raises(OpenDVError) as exc_upper_coord:
        validate_xlsx_source(upper_coord, filename="upper_coord.xlsx")
    assert exc_upper_coord.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    non_c_50k = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<sheetData><row r="1">' + (b"<x/>" * 50_001) + b"</row></sheetData></worksheet>"
            )
        },
        compression=zipfile.ZIP_STORED,
    )
    with pytest.raises(OpenDVError) as exc_non_c:
        validate_xlsx_source(non_c_50k, filename="non_c_50k.xlsx")
    assert exc_non_c.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    non_c_coord = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<ns-1:worksheet xmlns:ns-1="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<ns-1:sheetData><ns-1:row r="1">'
                b'<ns-1:x r="XFD1048576"/>'
                b"</ns-1:row></ns-1:sheetData></ns-1:worksheet>"
            )
        }
    )
    with pytest.raises(OpenDVError) as exc_non_c_coord:
        validate_xlsx_source(non_c_coord, filename="non_c_coord.xlsx")
    assert exc_non_c_coord.value.error_code == ErrorCode.ARCHIVE_SIZE_LIMIT_EXCEEDED

    safe_upper = _build_minimal_xlsx_bytes(
        {
            "xl/worksheets/sheet1.xml": (
                b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<dimension ref="A1:B2"/>'
                b'<sheetData><row r="1"><C r="A1"><v>1</v></C></row></sheetData></worksheet>'
            )
        }
    )
    validate_xlsx_source(safe_upper, filename="safe_upper.xlsx")

def test_sidecar_unmatched_column_and_blank_sanitized_description(tmp_path: Path) -> None:
    """Missing column on a matched table increments unmatched_total; empty cleaned text is skipped."""
    sq_path = tmp_path / "orders.sqlite"
    sc = sqlite3.connect(str(sq_path))
    try:
        sc.execute("CREATE TABLE orders (order_id INT PRIMARY KEY, amount REAL)")
        sc.execute("INSERT INTO orders VALUES (1, 10.5)")
        sc.commit()
    finally:
        sc.close()
    prof = profile_source("ord", "sqlite", str(sq_path))

    csv_bytes = (
        b"table_name,column_name,description\n"
        b"orders,order_id,Primary identifier for customer order\n"
        b"orders,nonexistent_col,Column absent from profiled table\n"
        b'orders,amount,"<b>   </b>"\n'
    )
    bundle, report = parse_sidecar_dictionaries([("dict.csv", csv_bytes)], prof.tables)
    assert report.matched_columns == 1
    assert report.unmatched_total == 1
    assert any("orders.nonexistent_col" in s for s in report.unmatched_sidecar_entries)
    assert [(e.column_name, e.raw_text) for e in bundle.entries] == [
        ("order_id", "Primary identifier for customer order")
    ]

# ---------------------------------------------------------------------------
# Migrated from test_containment_v2_and_hierarchies.py
# ---------------------------------------------------------------------------

def test_local_target_key_digests_nullable_fk_small_lookup_and_10k_cap(tmp_path: Path) -> None:
    """Post-TableProfile target_key_digests, 85%-NULL real FK, small lookup, & >10k cap diagnostics."""
    # 1. SQLite with >200 rows so is_complete_table=False, 85%-NULL real FK, small lookup, & >10k cap
    db_path = tmp_path / "containment.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE employees (emp_id INT PRIMARY KEY, emp_name TEXT)")
        conn.executemany("INSERT INTO employees VALUES (?, ?)", [(i, f"Emp {i}") for i in range(1, 301)])

        conn.execute("CREATE TABLE shippers (shipper_id INT PRIMARY KEY, company TEXT)")
        conn.executemany("INSERT INTO shippers VALUES (?, ?)", [(1, "Fast"), (2, "Air"), (3, "Sea")])

        conn.execute(
            "CREATE TABLE orders (order_id INT PRIMARY KEY, sales_rep_id INT, ship_via INT, "
            "seq_num INT, priority_level INT)"
        )
        order_rows = []
        for i in range(1, 221):
            rep = (i % 10) + 250 if i % 7 == 0 else None  # ~85% NULL, targets tail IDs 250..259 beyond 200-row sample!
            ship = (i % 3) + 1
            order_rows.append((i, rep, ship, i, (i % 5) + 1))
        conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", order_rows)
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata(
        "erp",
        "sqlite",
        str(db_path),
        proving_sample_rows=200,
        pii_salt="containment-salt-v2",
    )
    plain = profile_source("erp", "sqlite", str(db_path))
    assert res.profile.schema_fingerprint == plain.schema_fingerprint

    # Incomplete employees table got local target_key_digests; complete shippers did not
    assert "erp:employees" in res.table_target_key_digests
    assert "emp_id" in res.table_target_key_digests["erp:employees"]
    assert "erp:shippers" not in res.table_target_key_digests

    ov_pairs = {
        (o.left_table_id, o.left_col, o.right_table_id, o.right_col): o
        for o in res.profile.pk_containment_overlaps
    }
    # 85%-NULL sales_rep_id hits tail emp_ids via target_key_digests with overlap_ratio == 1.0
    assert ("erp:orders", "sales_rep_id", "erp:employees", "emp_id") in ov_pairs
    assert ov_pairs[("erp:orders", "sales_rep_id", "erp:employees", "emp_id")].overlap_ratio == 1.0
    # Small lookup shippers (<=25 rows) matched via ship_via
    assert ("erp:orders", "ship_via", "erp:shippers", "shipper_id") in ov_pairs
    # Integer coincidence traps (seq_num, priority_level) isolated strictly to ContainmentDiagnostics
    assert ("erp:orders", "seq_num", "erp:employees", "emp_id") not in ov_pairs
    assert ("erp:orders", "priority_level", "erp:employees", "emp_id") not in ov_pairs
    assert res.containment_diagnostics is not None
    assert res.containment_diagnostics.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 1

    # 2. >10k lookup table capping increments target_digests_tables_capped & sampled_mismatch
    cap_db = tmp_path / "capped.sqlite"
    cc = sqlite3.connect(str(cap_db))
    try:
        cc.execute("CREATE TABLE d_icd_diagnoses (icd_code TEXT PRIMARY KEY, descr TEXT)")
        cc.executemany(
            "INSERT INTO d_icd_diagnoses VALUES (?, ?)",
            [(f"ICD_{i:05d}", "Diagnosis") for i in range(10_050)],
        )
        cc.execute("CREATE TABLE visits (visit_id INT PRIMARY KEY, icd_code TEXT)")
        cc.executemany(
            "INSERT INTO visits VALUES (?, ?)",
            [(i, f"ICD_{10_010 + (i % 10):05d}") for i in range(1, 20)],
        )
        cc.commit()
    finally:
        cc.close()

    cap_res = profile_source_with_metadata(
        "ehr", "sqlite", str(cap_db), proving_sample_rows=200, pii_salt="cap-salt"
    )
    assert cap_res.containment_diagnostics is not None
    assert cap_res.containment_diagnostics.target_digests_tables_capped >= 1
    assert any("visits.icd_code" in p for p in cap_res.containment_diagnostics.sampled_mismatch_pairs)

def test_self_hierarchy_vs_identity_alias_and_composite_fk_arities(tmp_path: Path) -> None:
    """Self-table hierarchies (6-manager & 9-row), identity_alias_copy suppression, & composite FKs (arity 2..3)."""
    # 1. Single-table SQLite with 9-row Employees.ReportsTo -> triggers containment at >= 1 table!
    nw_emp = tmp_path / "employees_only.sqlite"
    ec = sqlite3.connect(str(nw_emp))
    try:
        ec.execute("CREATE TABLE Employees (EmployeeID INT PRIMARY KEY, ReportsTo INT, AliasID INT)")
        rows = [(i, (1 if i <= 5 else 2) if i > 1 else None, i) for i in range(1, 10)]
        ec.executemany("INSERT INTO Employees VALUES (?, ?, ?)", rows)
        ec.commit()
    finally:
        ec.close()

    emp_res = profile_source_with_metadata("nw", "sqlite", str(nw_emp))
    assert len(emp_res.profile.tables) == 1
    self_ovs = {
        o.left_col: o for o in emp_res.profile.pk_containment_overlaps if o.edge_kind == "self_table_hierarchy"
    }
    assert "ReportsTo" in self_ovs
    assert "AliasID" not in self_ovs
    assert emp_res.containment_diagnostics is not None
    assert emp_res.containment_diagnostics.suppression_counts_by_reason.get("identity_alias_copy", 0) >= 1

    # 2. Composite FK (arity 2 and 3) without declared FK constraints
    comp_db = tmp_path / "composite_nofk.sqlite"
    cc = sqlite3.connect(str(comp_db))
    try:
        cc.execute("CREATE TABLE customers (tenant_id INT, customer_id INT, name TEXT, PRIMARY KEY (tenant_id, customer_id))")
        cc.execute("CREATE TABLE inventory (w_id INT, i_id INT, d_id INT, qty INT, PRIMARY KEY (w_id, i_id, d_id))")
        cc.execute("CREATE TABLE orders (order_id INT PRIMARY KEY, cust_tenant_id INT, cust_id INT, w_id INT, i_id INT, d_id INT)")
        cc.executemany("INSERT INTO customers VALUES (?, ?, ?)", [(1, i, f"C{i}") for i in range(1, 12)])
        cc.executemany("INSERT INTO inventory VALUES (?, ?, ?, ?)", [(1, i, 2026, 5) for i in range(1, 12)])
        cc.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)",
            [(i, 1, (i % 10) + 1, 1, (i % 10) + 1, 2026) for i in range(1, 20)],
        )
        cc.commit()
    finally:
        cc.close()

    comp_res = profile_source_with_metadata("erp", "sqlite", str(comp_db))
    comp_ovs = [o for o in comp_res.profile.pk_containment_overlaps if o.edge_kind == "composite_fk"]
    assert any(
        o.right_table_id == "erp:customers"
        and o.left_cols == ["cust_tenant_id", "cust_id"]
        and o.right_cols == ["tenant_id", "customer_id"]
        for o in comp_ovs
    )
    assert any(
        o.right_table_id == "erp:inventory"
        and o.left_cols == ["w_id", "i_id", "d_id"]
        and o.right_cols == ["w_id", "i_id", "d_id"]
        for o in comp_ovs
    )

def test_numeric_normalization_sentinels_pii_asymmetry_and_int_seq_traps() -> None:
    """Float-only integral normalization, CanonicalSentinels, pii_asymmetry, & int_seq_coincidence."""
    assert canonicalize_key_value("101.0", sql_type="DOUBLE", format_shape="DECIMAL", is_pk=False) == "101"
    assert canonicalize_key_value("0101", sql_type="VARCHAR", format_shape="INT_SEQ", is_pk=False) == "0101"
    for sentinel in ("UNKNOWN", "-1", "0", "N/A"):
        assert canonicalize_key_value(sentinel, sql_type="VARCHAR", format_shape="MIXED", is_pk=False) is None
    assert canonicalize_key_value("0.0", sql_type="DOUBLE", format_shape="DECIMAL", is_pk=False) is None

    prof = SourceProfile(
        source_id="s",
        schema_fingerprint="fp",
        table_count=3,
        tables=[
            TableProfile(
                table_id="s:users",
                table_name="users",
                row_count_est=10,
                columns=[
                    ColumnProfile(col_name="id", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=10, format_shape="INT_SEQ", surrogate_score=1.0),
                    ColumnProfile(col_name="email", sql_type="VARCHAR", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=10, pii_tags=["EMAIL"]),
                ],
            ),
            TableProfile(
                table_id="s:codes",
                table_name="codes",
                row_count_est=10,
                columns=[
                    ColumnProfile(col_name="code_int", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=10),
                ],
            ),
            TableProfile(
                table_id="s:events",
                table_name="events",
                row_count_est=10,
                columns=[
                    ColumnProfile(col_name="event_id", sql_type="INTEGER", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=10),
                    ColumnProfile(col_name="priority_level", sql_type="INTEGER", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=5, format_shape="INT_SEQ"),
                    ColumnProfile(col_name="ref_float", sql_type="DOUBLE", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=6, format_shape="DECIMAL"),
                    ColumnProfile(col_name="contact_ref", sql_type="VARCHAR", nullable=False, is_pk=False, null_ratio=0.0, distinct_count_est=6),
                ],
            ),
        ],
    )
    rows = {
        "s:users": [{"id": i, "email": f"u{i}@example.com"} for i in range(1, 11)],
        "s:codes": [{"code_int": 100 + i} for i in range(1, 11)],
        "s:events": [
            {
                "event_id": i,
                "priority_level": (i % 5) + 1,
                "ref_float": float(100 + (i % 6) + 1),
                "contact_ref": f"u{i}@example.com" if i <= 6 else "UNKNOWN",
            }
            for i in range(1, 11)
        ],
    }
    ovs, diag = compute_pk_containment_overlaps_with_diagnostics([prof], rows)
    pairs = {(o.left_table_id, o.left_col, o.right_table_id, o.right_col) for o in ovs}
    # DOUBLE ref_float (101.0) matches INTEGER code_int (101)
    assert ("s:events", "ref_float", "s:codes", "code_int") in pairs
    # priority_level (1..5) -> users.id (<=50) suppressed as int_seq_coincidence
    assert ("s:events", "priority_level", "s:users", "id") not in pairs
    assert diag.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 1
    # pii_asymmetry isolated to ContainmentDiagnostics
    assert ("s:events", "contact_ref", "s:users", "email") not in pairs
    assert "s:events.contact_ref->s:users.email" in diag.pii_asymmetry_pairs
    # Pure wrapper matches
    assert compute_pk_containment_overlaps([prof], rows) == ovs

def test_grounding_adapter_caps_descriptions_and_top3_containment_hints() -> None:
    """grounding_adapter lifts defaults to 1000/20000, injects descriptions & top-3 TableEvidence hints."""
    prof = SourceProfile(
        source_id="erp",
        schema_fingerprint="fp",
        table_count=1,
        tables=[
            TableProfile(
                table_id="erp:orders",
                table_name="orders",
                row_count_est=10,
                columns=[ColumnProfile(col_name="order_id", sql_type="INT", nullable=False, is_pk=True, null_ratio=0.0, distinct_count_est=10)],
            )
        ],
        pk_containment_overlaps=[
            # 4 overlaps + 1 LOW_SUPPRESSED -> TableEvidence gets top 3 non-suppressed only
            {
                "left_source_id": "erp",
                "left_table_id": "erp:orders",
                "left_col": f"c{i}",
                "right_source_id": "erp",
                "right_table_id": f"erp:t{i}",
                "right_col": "id",
                "overlap_ratio": ratio,
                "compared_hashes": 10,
                "confidence_tier": tier,
            }
            for i, (ratio, tier) in enumerate(
                [(0.72, "MEDIUM"), (0.98, "HIGH"), (0.85, "MEDIUM"), (0.91, "HIGH"), (0.99, "LOW_SUPPRESSED")]
            )
        ],  # type: ignore[list-item]
    )
    bundle_meta = CatalogDescriptionBundle(
        bundle_sha256="a" * 64,
        entries=[
            RawDescriptionEntry(
                source_id="erp",
                table_id="erp:orders",
                column_name=None,
                raw_text="Catalog orders table",
                origin="catalog_comment",
                origin_locator="catalog:orders",
            ),
            RawDescriptionEntry(
                source_id="erp",
                table_id="erp:orders",
                column_name="order_id",
                raw_text="Sidecar order id",
                origin="sidecar_csv",
                origin_locator="dict.csv:row=1",
            ),
        ],
    )
    req = source_profiles_to_grounding_request([prof], catalog_metadata={"erp": bundle_meta})
    assert req.max_tables == 1000
    assert req.max_columns == 20000
    tbl_ev = req.tables[0]
    assert tbl_ev.catalog_description == "Catalog orders table"
    assert tbl_ev.columns[0].sidecar_description == "Sidecar order id"
    assert len(tbl_ev.containment_hints) == 3
    assert [h.overlap_ratio for h in tbl_ev.containment_hints] == [0.98, 0.91, 0.85]

    p_bundle = ProfileBundle(
        profiles=[prof],
        pk_containment_overlaps=list(prof.pk_containment_overlaps),
        catalog_metadata={"erp": bundle_meta},
    )
    req_from_bundle = profile_bundle_to_grounding_request(p_bundle)
    assert req_from_bundle.tables[0].containment_hints == tbl_ev.containment_hints

def test_grounding_adapter_preserves_composite_fks_ahead_of_lookups() -> None:
    """Composite FKs are never evicted from TableEvidence.containment_hints[:3] by 1-col lookups."""
    prof = SourceProfile(
        source_id="erp",
        schema_fingerprint="fp",
        table_count=1,
        tables=[
            TableProfile(
                table_id="erp:order_items",
                table_name="order_items",
                row_count_est=20,
                columns=[
                    ColumnProfile(
                        col_name="item_id",
                        sql_type="INT",
                        nullable=False,
                        is_pk=True,
                        null_ratio=0.0,
                        distinct_count_est=20,
                    )
                ],
            )
        ],
        pk_containment_overlaps=[
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "status_code",
                "left_cols": ["status_code"],
                "right_source_id": "erp",
                "right_table_id": "erp:a_statuses",
                "right_col": "code",
                "right_cols": ["code"],
                "overlap_ratio": 1.0,
                "compared_hashes": 5,
                "edge_kind": "lookup",
                "confidence_tier": "HIGH",
            },
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "region_code",
                "left_cols": ["region_code"],
                "right_source_id": "erp",
                "right_table_id": "erp:b_regions",
                "right_col": "code",
                "right_cols": ["code"],
                "overlap_ratio": 1.0,
                "compared_hashes": 5,
                "edge_kind": "lookup",
                "confidence_tier": "HIGH",
            },
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "parent_item_id",
                "left_cols": ["parent_item_id"],
                "right_source_id": "erp",
                "right_table_id": "erp:order_items",
                "right_col": "item_id",
                "right_cols": ["item_id"],
                "overlap_ratio": 1.0,
                "compared_hashes": 5,
                "edge_kind": "self_table_hierarchy",
                "confidence_tier": "HIGH",
            },
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "customer_id",
                "left_cols": ["tenant_id", "customer_id"],
                "right_source_id": "erp",
                "right_table_id": "erp:customers",
                "right_col": "customer_id",
                "right_cols": ["tenant_id", "customer_id"],
                "overlap_ratio": 0.92,
                "compared_hashes": 10,
                "edge_kind": "composite_fk",
                "confidence_tier": "MEDIUM",
            },
            {
                "left_source_id": "erp",
                "left_table_id": "erp:order_items",
                "left_col": "product_id",
                "left_cols": ["tenant_id", "product_id"],
                "right_source_id": "erp",
                "right_table_id": "erp:products",
                "right_col": "product_id",
                "right_cols": ["tenant_id", "product_id"],
                "overlap_ratio": 1.0,
                "compared_hashes": 10,
                "edge_kind": "composite_fk",
                "confidence_tier": "HIGH",
            },
        ],  # type: ignore[list-item]
    )
    req = source_profiles_to_grounding_request([prof])
    hints = req.tables[0].containment_hints
    assert len(hints) == 3
    comp_targets = {h.right_table_id for h in hints if h.edge_kind == "composite_fk"}
    assert comp_targets == {"erp:customers", "erp:products"}

def test_real_sqlite_4table_schema_zero_int_seq_and_self_hierarchy_false_positives(
    tmp_path: Path,
) -> None:
    """4-table SQLite E2E: real self-hierarchy + composite FKs pass; seq_num/priority_level/tenant_id traps suppressed."""
    db_path = tmp_path / "four_table.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE employees (emp_id INT PRIMARY KEY, supervisor_id INT, name TEXT)")
        conn.executemany(
            "INSERT INTO employees VALUES (?, ?, ?)",
            [(i, (1 if i <= 5 else 2) if i > 1 else None, f"E{i}") for i in range(1, 11)],
        )
        conn.execute(
            "CREATE TABLE customers (tenant_id INT, customer_id INT, name TEXT, "
            "PRIMARY KEY (tenant_id, customer_id))"
        )
        conn.executemany(
            "INSERT INTO customers VALUES (?, ?, ?)",
            [(t, cid, f"C{t}_{cid}") for t in (1, 2) for cid in range(1, 6)],
        )
        conn.execute(
            "CREATE TABLE products (tenant_id INT, product_id INT, title TEXT, "
            "PRIMARY KEY (tenant_id, product_id))"
        )
        conn.executemany(
            "INSERT INTO products VALUES (?, ?, ?)",
            [(t, pid, f"P{t}_{pid}") for t in (1, 2) for pid in range(1, 6)],
        )
        conn.execute(
            "CREATE TABLE order_items (item_id INT PRIMARY KEY, tenant_id INT, customer_id INT, "
            "product_id INT, seq_num INT, priority_level INT)"
        )
        conn.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?)",
            [(i, (i % 2) + 1, (i % 5) + 1, ((i + 1) % 5) + 1, i, (i % 5) + 1) for i in range(1, 21)],
        )
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("erp", "sqlite", str(db_path))
    edges = {
        (o.left_table_id, tuple(o.left_cols), o.right_table_id, tuple(o.right_cols), o.edge_kind)
        for o in res.profile.pk_containment_overlaps
    }
    assert edges == {
        (
            "erp:employees",
            ("supervisor_id",),
            "erp:employees",
            ("emp_id",),
            "self_table_hierarchy",
        ),
        (
            "erp:order_items",
            ("tenant_id", "customer_id"),
            "erp:customers",
            ("tenant_id", "customer_id"),
            "composite_fk",
        ),
        (
            "erp:order_items",
            ("tenant_id", "product_id"),
            "erp:products",
            ("tenant_id", "product_id"),
            "composite_fk",
        ),
    }
    assert res.containment_diagnostics is not None
    assert res.containment_diagnostics.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 1
    assert res.containment_diagnostics.suppression_counts_by_reason.get("identity_alias_copy", 0) >= 1

def test_stem_sharing_non_fk_measure_and_version_cols_suppressed_while_shipvia_passes(
    tmp_path: Path,
) -> None:
    """Stem-sharing non-FK INT_SEQ measures/versions suppressed; Orders.ShipVia & composite_fk pass."""
    db_path = tmp_path / "stem_measure_trap.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE Orders (OrderID INT PRIMARY KEY, ShipVia INT)")
        conn.executemany("INSERT INTO Orders VALUES (?, ?)", [(i, (i % 3) + 1) for i in range(1, 21)])
        conn.execute("CREATE TABLE Shippers (ShipperID INT PRIMARY KEY, CompanyName TEXT)")
        conn.executemany(
            "INSERT INTO Shippers VALUES (?, ?)", [(1, "Speedy"), (2, "United"), (3, "Federal")]
        )
        conn.execute("CREATE TABLE products (product_id INT PRIMARY KEY)")
        conn.executemany("INSERT INTO products VALUES (?)", [(i,) for i in range(1, 21)])
        conn.execute("CREATE TABLE customers (customer_id INT PRIMARY KEY)")
        conn.executemany("INSERT INTO customers VALUES (?)", [(i,) for i in range(1, 21)])
        conn.execute(
            "CREATE TABLE order_items (item_id INT PRIMARY KEY, order_qty INT, "
            "product_rating INT, customer_tier INT)"
        )
        conn.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?)",
            [(i, (i % 5) + 1, (i % 5) + 1, (i % 3) + 1) for i in range(1, 21)],
        )
        conn.execute(
            "CREATE TABLE d_icd_diagnoses (icd_code TEXT, icd_version INT, "
            "PRIMARY KEY (icd_code, icd_version))"
        )
        conn.executemany(
            "INSERT INTO d_icd_diagnoses VALUES (?, ?)",
            [(f"ICD_{i}", 9 if i <= 5 else 10) for i in range(1, 11)],
        )
        conn.execute(
            "CREATE TABLE diagnoses_icd (hadm_id INT PRIMARY KEY, icd_code TEXT, icd_version INT)"
        )
        conn.executemany(
            "INSERT INTO diagnoses_icd VALUES (?, ?, ?)",
            [(i, f"ICD_{((i - 1) % 10) + 1}", 9 if ((i - 1) % 10) + 1 <= 5 else 10) for i in range(1, 21)],
        )
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("erp", "sqlite", str(db_path))
    pairs = {
        (o.left_table_id, tuple(o.left_cols), o.right_table_id, tuple(o.right_cols), o.edge_kind)
        for o in res.profile.pk_containment_overlaps
    }
    assert ("erp:Orders", ("ShipVia",), "erp:Shippers", ("ShipperID",), "lookup") in pairs
    assert (
        "erp:diagnoses_icd",
        ("icd_code", "icd_version"),
        "erp:d_icd_diagnoses",
        ("icd_code", "icd_version"),
        "composite_fk",
    ) in pairs
    assert ("erp:order_items", ("order_qty",), "erp:Orders", ("OrderID",), "lookup") not in pairs
    assert (
        "erp:order_items",
        ("product_rating",),
        "erp:products",
        ("product_id",),
        "lookup",
    ) not in pairs
    assert (
        "erp:order_items",
        ("customer_tier",),
        "erp:customers",
        ("customer_id",),
        "lookup",
    ) not in pairs
    assert (
        "erp:d_icd_diagnoses",
        ("icd_version",),
        "erp:diagnoses_icd",
        ("hadm_id",),
        "lookup",
    ) not in pairs
    assert res.containment_diagnostics is not None
    assert res.containment_diagnostics.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 4

def test_composite_fk_suppresses_trailing_measure_rating_tier_while_preserving_exact_composite_pks(
    tmp_path: Path,
) -> None:
    """Multi-tenant composite-PK schema suppresses (tenant_id, order_qty/product_rating/customer_tier) FKs."""
    db_path = tmp_path / "multi_tenant_composite.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE orders (tenant_id INT, order_id INT, PRIMARY KEY (tenant_id, order_id))"
        )
        conn.execute(
            "CREATE TABLE products (tenant_id INT, product_id INT, PRIMARY KEY (tenant_id, product_id))"
        )
        conn.execute(
            "CREATE TABLE customers (tenant_id INT, customer_id INT, PRIMARY KEY (tenant_id, customer_id))"
        )
        for tbl in ("orders", "products", "customers"):
            conn.executemany(
                f"INSERT INTO {tbl} VALUES (?, ?)",
                [(t, k) for t in (1, 2) for k in range(1, 21)],
            )
        conn.execute(
            "CREATE TABLE order_items ("
            "item_id INT PRIMARY KEY, tenant_id INT, order_id INT, customer_id INT, "
            "product_id INT, order_qty INT, order_units INT, product_rating INT, customer_tier INT)"
        )
        conn.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    i,
                    1 if i <= 20 else 2,
                    ((i - 1) % 20) + 1,
                    ((i - 1) % 20) + 1,
                    ((i - 1) % 20) + 1,
                    ((i - 1) % 5) + 1,
                    ((i - 1) % 5) + 1,
                    ((i - 1) % 5) + 1,
                    ((i - 1) % 3) + 1,
                )
                for i in range(1, 41)
            ],
        )
        conn.execute(
            "CREATE TABLE d_icd_diagnoses (icd_code TEXT, icd_version INT, "
            "PRIMARY KEY (icd_code, icd_version))"
        )
        conn.executemany(
            "INSERT INTO d_icd_diagnoses VALUES (?, ?)",
            [(f"ICD_{i}", 9 if i <= 5 else 10) for i in range(1, 11)],
        )
        conn.execute(
            "CREATE TABLE diagnoses_icd (hadm_id INT PRIMARY KEY, icd_code TEXT, icd_version INT)"
        )
        conn.executemany(
            "INSERT INTO diagnoses_icd VALUES (?, ?, ?)",
            [(i, f"ICD_{((i - 1) % 10) + 1}", 9 if ((i - 1) % 10) + 1 <= 5 else 10) for i in range(1, 21)],
        )
        conn.execute(
            "CREATE TABLE diagnoses_icd_camel (hadm_id INT PRIMARY KEY, icd_code TEXT, ICDVersion INT)"
        )
        conn.executemany(
            "INSERT INTO diagnoses_icd_camel VALUES (?, ?, ?)",
            [(i, f"ICD_{((i - 1) % 10) + 1}", 9 if ((i - 1) % 10) + 1 <= 5 else 10) for i in range(1, 21)],
        )
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("erp", "sqlite", str(db_path))
    comp_edges = {
        (o.left_table_id, tuple(o.left_cols), o.right_table_id, tuple(o.right_cols), o.confidence_tier)
        for o in res.profile.pk_containment_overlaps
        if o.edge_kind == "composite_fk"
    }
    assert ("erp:order_items", ("tenant_id", "order_id"), "erp:orders", ("tenant_id", "order_id"), "HIGH") in comp_edges
    assert ("erp:order_items", ("tenant_id", "product_id"), "erp:products", ("tenant_id", "product_id"), "HIGH") in comp_edges
    assert ("erp:order_items", ("tenant_id", "customer_id"), "erp:customers", ("tenant_id", "customer_id"), "HIGH") in comp_edges
    assert ("erp:diagnoses_icd", ("icd_code", "icd_version"), "erp:d_icd_diagnoses", ("icd_code", "icd_version"), "HIGH") in comp_edges
    assert ("erp:diagnoses_icd_camel", ("icd_code", "ICDVersion"), "erp:d_icd_diagnoses", ("icd_code", "icd_version"), "HIGH") in comp_edges

    comp_pairs = {(l_t, l_c, r_t, r_c) for (l_t, l_c, r_t, r_c, _) in comp_edges}
    assert ("erp:order_items", ("tenant_id", "order_qty"), "erp:orders", ("tenant_id", "order_id")) not in comp_pairs
    assert ("erp:order_items", ("tenant_id", "order_units"), "erp:orders", ("tenant_id", "order_id")) not in comp_pairs
    assert ("erp:order_items", ("tenant_id", "product_rating"), "erp:products", ("tenant_id", "product_id")) not in comp_pairs
    assert ("erp:order_items", ("tenant_id", "customer_tier"), "erp:customers", ("tenant_id", "customer_id")) not in comp_pairs

def test_composite_fk_tpcds_shared_semantic_tokens_and_high_ratio_trap_guard(
    tmp_path: Path,
) -> None:
    """Bug #2 regression: shared-token trailing INT_SEQ FKs emit when ratio < 0.95; traps suppressed."""
    db_path = tmp_path / "tpcds_like.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE store_sales (ss_item_sk INT, ss_ticket_number INT, "
            "PRIMARY KEY (ss_item_sk, ss_ticket_number))"
        )
        # 20 distinct (item_sk, ticket_number) pairs across 40 sales rows
        sales_rows = [(((i - 1) % 5) + 1, 5001 + ((i - 1) // 2)) for i in range(1, 21)]
        conn.executemany("INSERT INTO store_sales VALUES (?, ?)", sales_rows)

        conn.execute(
            "CREATE TABLE store_returns (sr_return_sk INT PRIMARY KEY, "
            "sr_item_sk INT, sr_ticket_number INT)"
        )
        # 12 return rows referencing 6 distinct ticket numbers (l_ratio = 6/12 = 0.50 < 0.95)
        ret_rows = [
            (i, sales_rows[(i - 1) % 6][0], sales_rows[(i - 1) % 6][1])
            for i in range(1, 13)
        ]
        conn.executemany("INSERT INTO store_returns VALUES (?, ?, ?)", ret_rows)

        # High-ratio (>= 0.95) coincidence trap sharing semantic tokens ("ticket", "number")
        conn.execute(
            "CREATE TABLE coincidence_high_ratio (b_pk INT PRIMARY KEY, "
            "b_item_sk INT, b_ticket_number INT)"
        )
        # 10 rows with 10 distinct ticket_numbers -> l_ratio = 1.0 >= 0.95
        distinct_sales = sales_rows[::2]
        trap_rows = [(i, distinct_sales[i - 1][0], distinct_sales[i - 1][1]) for i in range(1, 11)]
        conn.executemany("INSERT INTO coincidence_high_ratio VALUES (?, ?, ?)", trap_rows)

        # Unrelated trailing INT_SEQ with FK suffix (_no) and ratio < 0.95
        conn.execute(
            "CREATE TABLE unrelated_suffix (u_pk INT PRIMARY KEY, "
            "u_item_sk INT, sr_batch_no INT)"
        )
        unrel_rows = [
            (i, sales_rows[(i - 1) % 6][0], sales_rows[(i - 1) % 6][1])
            for i in range(1, 13)
        ]
        conn.executemany("INSERT INTO unrelated_suffix VALUES (?, ?, ?)", unrel_rows)
        conn.commit()
    finally:
        conn.close()

    res = profile_source_with_metadata("s", "sqlite", str(db_path))
    comp_edges = {
        (o.left_table_id, tuple(o.left_cols), o.right_table_id, tuple(o.right_cols), o.confidence_tier)
        for o in res.profile.pk_containment_overlaps
        if o.edge_kind == "composite_fk"
    }
    assert (
        "s:store_returns",
        ("sr_item_sk", "sr_ticket_number"),
        "s:store_sales",
        ("ss_item_sk", "ss_ticket_number"),
        "HIGH",
    ) in comp_edges

    comp_pairs = {(l_t, l_c, r_t, r_c) for (l_t, l_c, r_t, r_c, _) in comp_edges}
    assert (
        "s:coincidence_high_ratio",
        ("b_item_sk", "b_ticket_number"),
        "s:store_sales",
        ("ss_item_sk", "ss_ticket_number"),
    ) not in comp_pairs
    assert (
        "s:unrelated_suffix",
        ("u_item_sk", "sr_batch_no"),
        "s:store_sales",
        ("ss_item_sk", "ss_ticket_number"),
    ) not in comp_pairs


def _fibo_sync_test_pack_dict(*, deprecated_bond: bool, keep_yield: bool) -> dict[str, Any]:
    fibo_base = "https://spec.edmcouncil.org/fibo/ontology"
    bond_uri = f"{fibo_base}/SEC/Debt/Bonds/Bond"
    acct_uri = f"{fibo_base}/FBC/Accounts/Account"
    yield_uri = f"{fibo_base}/IND/InterestRates/InterestRates/InterestRate"
    classes: dict[str, Any] = {
        bond_uri: {
            "uri": bond_uri,
            "label": "Bond",
            "definition": "A negotiable debt security obligation.",
            "module": "SEC",
            "synonyms": ["bond", "bond_id"],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": deprecated_bond,
            "replaced_by": acct_uri if deprecated_bond else None,
        },
        acct_uri: {
            "uri": acct_uri,
            "label": "Account",
            "definition": "Financial account entity.",
            "module": "FBC",
            "synonyms": ["account"],
            "sub_class_of": [],
            "archetype": "entity",
            "deprecated": False,
            "replaced_by": None,
        },
    }
    if keep_yield:
        classes[yield_uri] = {
            "uri": yield_uri,
            "label": "Interest Rate",
            "definition": "Rate of return or yield percentage.",
            "module": "IND",
            "synonyms": ["yield", "interest_rate"],
            "sub_class_of": [],
            "archetype": "attribute",
            "deprecated": False,
            "replaced_by": None,
        }
    return {
        "metadata": {
            "pack_id": "fibo-live-sync-v2",
            "pack_schema_version": "2.0.0",
            "version": "2.0.0-uat",
            "modules": ["BE", "FBC", "FND", "IND", "SEC"],
        },
        "classes": classes,
        "properties": {
            f"{fibo_base}/SEC/Debt/Bonds/hasMaturityDate": {
                "uri": f"{fibo_base}/SEC/Debt/Bonds/hasMaturityDate",
                "label": "maturity date",
                "definition": "Contractual date on which principal repayment is due.",
                "module": "SEC",
                "synonyms": ["maturity_date", "mat_dt"],
                "property_type": "DatatypeProperty",
                "domain": [bond_uri],
                "range": ["xsd:date"],
                "sub_property_of": [],
                "inverse_of": [],
                "is_functional": True,
                "is_inverse_functional": False,
                "deprecated": False,
            }
        },
        "relations": [],
        "individuals": {},
    }


def test_fibo_sync_drift_and_repin_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline demotion: Pure-JSON `fibo-sync` repins Wave-1 project (0 rdflib, 0 LLM) + validates."""
    import shutil

    from opendv.models import OntologyCommitReq, SourceAttachReq
    from opendv.models.ontology import ColumnExclusionSpec
    from opendv.models.ontology_deltas import AddConcept
    from opendv.models.wire_dtos_visibility import OntologyAccountabilityPreviewReq
    from tests.cli._cli_test_helpers import run_loopback_api_server
    from tests.parity._v2_parity_helpers import setup_isolated_env, snapshot_dir_mtimes

    env = setup_isolated_env(tmp_path, monkeypatch, preserve_live_auth=False)
    pre_mtimes = snapshot_dir_mtimes(env.host_local_opendv)
    public_am = Path(__file__).resolve().parents[2] / "data" / "public_am"
    am_dir = env.ws / "public_am"
    am_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(public_am / "am_sec_treasury_ibor.sqlite", am_dir / "am_sec_treasury_ibor.sqlite")
    svc = env.make_service()
    try:
        pack_v1 = env.ws / "pack_v1.json"
        pack_v1.write_bytes(
            json.dumps(
                _fibo_sync_test_pack_dict(deprecated_bond=False, keep_yield=True),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        )
        sub_env = env.subprocess_env()
        install_v1 = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from opendv.cli.main import main; "
                    "rc = main(); assert 'rdflib' not in sys.modules; raise SystemExit(rc)"
                ),
                "--json",
                "ontology",
                "fibo-sync",
                "--pack-file",
                str(pack_v1),
                "--tag",
                "v2026q1",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(env.ws),
            env=sub_env,
            check=False,
        )
        assert install_v1.returncode == 0, install_v1.stderr or install_v1.stdout
        sha_v1 = json.loads(install_v1.stdout)["data"]["pack_sha256"]

        proj = svc.init_project(
            ProjectInitReq(project_id="offline-fibo-sync", domain_namespace="asset_management")
        )
        src_sum = svc.attach_source(
            proj.project_id,
            SourceAttachReq(
                kind="sqlite",
                uri_or_filename="public_am/am_sec_treasury_ibor.sqlite",
                selected_tables=["securities", "yield_curves"],
            ),
        )
        fibo_base = "https://spec.edmcouncil.org/fibo/ontology"
        bond_uri = f"{fibo_base}/SEC/Debt/Bonds/Bond"
        acct_uri = f"{fibo_base}/FBC/Accounts/Account"
        yield_uri = f"{fibo_base}/IND/InterestRates/InterestRates/InterestRate"
        ops = [
            AddConcept(
                concept_uri="urn:opendv:asset_management:bond",
                concept_name="Bond",
                description="Debt security",
                key_authority_tier="TIER_1_GLOBAL_STANDARD",
                external_mappings=[
                    ExternalMapping(
                        standard_uri=bond_uri,
                        reference_pack_id="fibo-live-sync-v2",
                        reference_pack_sha256=sha_v1,
                        mapping_type="skos:exactMatch",
                        confidence=Decimal("0.9100"),
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id=src_sum.source_id,
                        table_id=f"{src_sum.source_id}:securities",
                        col_name="cusip",
                    )
                ],
                attributes=[
                    ConceptAttribute(
                        name="cusip",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
            ),
            AddConcept(
                concept_uri="urn:opendv:asset_management:yield",
                concept_name="Yield",
                description="Interest rate return",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                external_mappings=[
                    ExternalMapping(
                        standard_uri=yield_uri,
                        reference_pack_id="fibo-live-sync-v2",
                        reference_pack_sha256=sha_v1,
                        mapping_type="skos:closeMatch",
                        confidence=Decimal("0.8500"),
                    )
                ],
                table_bindings=[
                    ConceptTableBinding(
                        source_id=src_sum.source_id,
                        table_id=f"{src_sum.source_id}:yield_curves",
                        col_name="curve_id",
                    )
                ],
                attributes=[
                    ConceptAttribute(
                        name="curve_id",
                        logical_type="UTF8_STRING",
                        sql_type_hint="VARCHAR",
                        nullable=False,
                        is_business_key=True,
                        is_pii=False,
                    )
                ],
            ),
        ]
        prev = svc.preview_ontology_accountability(
            proj.project_id,
            OntologyAccountabilityPreviewReq(
                base_revision_id=proj.active_ontology_rev_id, operations=ops
            ),
        )
        exclusions = [
            ColumnExclusionSpec(
                source_id=e.source_id,
                table_id=e.table_id,
                col_name=e.col_name,
                category=e.suggested_category or "user_excluded",
                rationale=e.suggested_rationale or "Excluded for offline FIBO drift audit.",
                confirmed_by="human",
            )
            for e in prev.entries
            if e.state in ("UNMAPPED", "SUGGESTED_EXCLUSION")
        ]
        svc.commit_ontology(
            proj.project_id,
            OntologyCommitReq(
                operations=ops,
                base_revision_id=proj.active_ontology_rev_id,
                confirmed_exclusions=exclusions,
                rationale="Seed committed Wave-1 Bond + Yield concepts for FIBO drift audit.",
            ),
        )

        pack_v2 = env.ws / "pack_v2.json"
        pack_v2.write_bytes(
            json.dumps(
                _fibo_sync_test_pack_dict(deprecated_bond=True, keep_yield=False),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        )
        repin_proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from opendv.cli.main import main; "
                    "rc = main(); assert 'rdflib' not in sys.modules; raise SystemExit(rc)"
                ),
                "--json",
                "ontology",
                "fibo-sync",
                "--pack-file",
                str(pack_v2),
                "--tag",
                "v2026q2",
                "--check-project",
                proj.project_id,
                "--apply-repin",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(env.ws),
            env=sub_env,
            check=False,
        )
        assert repin_proc.returncode == 0, repin_proc.stderr or repin_proc.stdout
        data = json.loads(repin_proc.stdout)["data"]
        report = data["drift_report"]
        tiers = {item["tier"] for item in report["items"]}
        assert "deprecated_with_replacement" in tiers
        assert "removed_or_split" in tiers
        assert report["repin_deltas_applied"] >= 1

        bundle = svc.get_ontology_bundle(proj.project_id)
        by_name = {c.concept_name: c for c in bundle.ontology.concepts}
        assert by_name["Bond"].external_mappings[0].standard_uri == acct_uri
        assert by_name["Yield"].external_mappings[0].standard_uri == yield_uri

        repinned_yaml_path = env.ws / "repinned_ont.yaml"
        yaml_text, _ = svc.export_ontology(proj.project_id, fmt="yaml")
        repinned_yaml_path.write_text(yaml_text, encoding="utf-8")
        with run_loopback_api_server(svc) as base_url:
            val_proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import sys; from opendv.cli.main import main; "
                        "rc = main(); assert 'rdflib' not in sys.modules; raise SystemExit(rc)"
                    ),
                    "--json",
                    "--api-url",
                    base_url,
                    "ontology",
                    "validate",
                    "--project",
                    proj.project_id,
                    "--yaml",
                    str(repinned_yaml_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(env.ws),
                env={**sub_env, "OPENDV_WORKSPACE_ROOTS": str(env.ws)},
                check=False,
            )
        assert val_proc.returncode == 0, val_proc.stderr or val_proc.stdout
        val_env = json.loads(val_proc.stdout)
        assert val_env["ok"] is True
        assert val_env["data"]["valid"] is True
    finally:
        svc.close()

    assert snapshot_dir_mtimes(env.host_local_opendv) == pre_mtimes
