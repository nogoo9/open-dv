"""Mock-free TDD suite for Slice 2.2: Generalized LinkML/OWL/SKOS Pack Compiler & Runtime."""

from __future__ import annotations

import hashlib
import json
import time
from decimal import Decimal
from pathlib import Path

import jsonschema
import pytest

from opendv.grounding.providers.fibo import (
    FiboKnowledgeSource,
    FiboReferenceOntologyLoader,
    get_bundled_fibo_pack_sha256,
    get_default_fibo_loader,
)
from opendv.grounding.providers.fibo.closure_rules import validate_pack_v2_data
from opendv.grounding.providers.pack import (
    BUNDLED_REFERENCE_PACK_IDS,
    ReferencePackKnowledgeSource,
    ReferencePackLoader,
    clear_reference_pack_loader_cache,
    get_bundled_reference_pack_sha256,
    get_reference_pack_loader,
)
from opendv.grounding.structured import ColumnGroundingEngine
from opendv.grounding.structured.validators import (
    PATTERN_VALIDATORS,
    compute_structural_patterns,
    is_valid_e164_phone,
    is_valid_gln,
    is_valid_gtin,
    is_valid_imei,
    is_valid_imsi,
    is_valid_npi,
)
from opendv.models.errors import ErrorCode, OpenDVError, ReferenceOntologyCorruptError
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    OntologyGroundReq,
    TableEvidence,
)
from opendv.models.json_hasher import dumps_jcs_bytes
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    ExternalMapping,
)
from opendv.models.project import ProjectSettingsPatchReq, ProjectSettingsSnapshot
from opendv.models.wire_dtos_discovery import ProjectInitReq
from opendv.service import OpenDVService
from opendv.service._mcp_receipt_helpers import mint_receipts_for_response
from opendv.service.reference_pack_ops import (
    install_reference_pack,
    load_installed_reference_pack,
)
from opendv.service.workflows._ontology_knowledge_ctx import build_reference_knowledge_source
from opendv.service.workflows._receipt_verification import (
    verify_grounding_receipt_binding,
    verify_pack_digest,
)
from scripts.vendor_pack import (
    compile_ontology_sources_to_pack,
    main as vendor_pack_main,
    verify_compiled_pack,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BASELINE_DIGESTS_PATH = REPO_ROOT / "schemas" / "v2" / "baseline-digests.json"
BASELINE_SCHEMA_PATH = REPO_ROOT / "schemas" / "v2" / "baseline-digests.schema.json"
GOLDEN_AM_BUNDLE_PATH = REPO_ROOT / "tests" / "golden_v2" / "am_core_bundle.core.opendv.zip"


def _det_policy() -> GroundingPolicy:
    return GroundingPolicy(mode="deterministic_only", skip_reason="slice 2.2 deterministic test")


# ---------------------------------------------------------------------------
# 1. Domain-Neutral Vertical Check-Digit & Format Validators
# ---------------------------------------------------------------------------


def test_vertical_structural_pattern_validators_positive_and_adversarial() -> None:
    """CMS NPI, GS1 GTIN/GLN, 3GPP IMEI, ITU-T IMSI, and E.164 validators enforce checksums."""
    # CMS 10-digit NPI with 80840 Luhn prefix: 1234567893 is the official CMS valid sample
    assert is_valid_npi("1234567893") is True
    assert is_valid_npi("1245319599") is True
    assert is_valid_npi("1234567890") is False  # bad Luhn check digit
    assert is_valid_npi("123456789") is False
    assert is_valid_npi("ABCDEFGHIJ") is False

    # GS1 GTIN-8, GTIN-12 (UPC), GTIN-13 (EAN), GTIN-14
    assert is_valid_gtin("00012345600012") is True  # GTIN-14
    assert is_valid_gtin("4006381333931") is True  # GTIN-13
    assert is_valid_gtin("036000291452") is True  # GTIN-12
    assert is_valid_gtin("96385074") is True  # GTIN-8
    assert is_valid_gtin("00012345600019") is False  # bad GS1 Mod-10 digit
    assert is_valid_gtin("12345") is False

    # GS1 13-digit GLN
    assert is_valid_gln("0614141000005") is True
    assert is_valid_gln("0614141000001") is False
    assert is_valid_gln("00012345600012") is False  # 14 digits, not 13

    # 3GPP 15-digit IMEI (Luhn Mod-10)
    assert is_valid_imei("490154203237518") is True
    assert is_valid_imei("356938035643809") is True
    assert is_valid_imei("490154203237510") is False  # bad Luhn check digit
    assert is_valid_imei("49015420323751") is False

    # ITU-T E.212 15-digit IMSI and E.164 MSISDN
    assert is_valid_imsi("310150123456789") is True
    assert is_valid_imsi("999150123456789") is False
    assert is_valid_e164_phone("+14155552671") is True
    assert is_valid_e164_phone("4155552671") is False  # missing '+'

    for key in ("npi", "gs1_gtin", "gs1_gln", "imei", "imsi", "e164_msisdn"):
        assert key in PATTERN_VALIDATORS

    pats = compute_structural_patterns(["1234567893", "1245319599"])
    assert pats["npi"] == 1.0


# ---------------------------------------------------------------------------
# 2. Multi-Frontend Pack Compiler: OWL/RDFS/Schema.org, Pure SKOS, LinkML
# ---------------------------------------------------------------------------


def test_compile_owl_schemaorg_rdfs_frontend_to_jcs_pack_v2(tmp_path: Path) -> None:
    """OWL + Schema.org rdfs:Class / rdf:Property / domainIncludes / supersededBy compile to JCS."""
    ttl = """\
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix schema: <https://schema.org/> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

schema:Intangible a rdfs:Class ;
    rdfs:label "Intangible" ;
    rdfs:comment "A utility class that serves as the umbrella for intangible things." .

schema:Order a rdfs:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Order" ;
    skos:altLabel "Purchase Order", "Sales Order" ;
    rdfs:comment "An order is a confirmation of a transaction." ;
    owl:disjointWith schema:Person .

schema:OrderItem a owl:Class ;
    rdfs:subClassOf schema:Intangible ;
    rdfs:label "Order Item" ;
    skos:altLabel "Order Line" ;
    skos:definition "An order item is a line of an order." .

schema:Person a rdfs:Class ;
    rdfs:label "Person" ;
    rdfs:comment "A person (alive, dead, undead, or fictional)." .

schema:OldOrderProp a rdf:Property ;
    rdfs:label "merchant" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Person ;
    schema:supersededBy schema:seller .

schema:seller a rdf:Property ;
    rdfs:label "seller" ;
    skos:altLabel "vendor" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Person ;
    rdfs:comment "An entity which offers the services or goods." .

schema:orderedItem a rdf:Property ;
    rdfs:label "orderedItem" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:OrderItem .

schema:orderNumber a rdf:Property, owl:InverseFunctionalProperty ;
    rdfs:label "orderNumber" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes schema:Text ;
    rdfs:comment "The identifier of the transaction." .

schema:orderDate a rdf:Property ;
    rdfs:label "orderDate" ;
    schema:domainIncludes schema:Order ;
    schema:rangeIncludes xsd:date .
"""
    src_file = tmp_path / "b2b_fixture.ttl"
    src_file.write_text(ttl, encoding="utf-8")

    raw_bytes, pack_data, sha256_full, _ = compile_ontology_sources_to_pack(
        [src_file],
        pack_id="test-schemaorg-fixture",
        source_format="owl",
        compiled_at="2026-12-01T00:00:00Z",
    )

    assert raw_bytes == dumps_jcs_bytes(pack_data)
    assert hashlib.sha256(raw_bytes).hexdigest() == sha256_full

    meta, classes, properties, _ = validate_pack_v2_data(pack_data)
    assert meta["pack_id"] == "test-schemaorg-fixture"
    assert meta["pack_schema_version"] == "2.0.0"

    order_cls = classes["https://schema.org/Order"]
    assert order_cls["label"] == "Order"
    assert "Purchase Order" in order_cls["synonyms"]
    assert "https://schema.org/Intangible" in order_cls["sub_class_of"]
    assert "https://schema.org/Person" in order_cls["disjoint_with"]
    assert order_cls["archetype"] == "agreement"

    ordered_item_prop = properties["https://schema.org/orderedItem"]
    assert ordered_item_prop["property_type"] == "ObjectProperty"
    assert ordered_item_prop["domain"] == ["https://schema.org/Order"]
    assert ordered_item_prop["range"] == ["https://schema.org/OrderItem"]

    order_date_prop = properties["https://schema.org/orderDate"]
    assert order_date_prop["property_type"] == "DatatypeProperty"
    assert order_date_prop["domain"] == ["https://schema.org/Order"]

    old_prop = properties["https://schema.org/OldOrderProp"]
    assert old_prop["deprecated"] is True
    assert old_prop["replaced_by"] == "https://schema.org/seller"

    # Verify CLI & budget gate
    out_pack = tmp_path / "test-schemaorg-pack.json"
    rc = vendor_pack_main(
        [
            "--source",
            str(src_file),
            "--format",
            "owl",
            "--pack-id",
            "test-schemaorg-fixture",
            "--out",
            str(out_pack),
        ]
    )
    assert rc == 0
    ver = verify_compiled_pack(out_pack, expected_pack_id="test-schemaorg-fixture")
    assert ver.is_valid is True, ver.error_message

    loader = ReferencePackLoader.from_bytes(raw_bytes, expected_sha256=sha256_full)
    assert loader.are_disjoint("https://schema.org/Order", "https://schema.org/Person") is True
    assert loader.get_replaces_uris("https://schema.org/seller") == [
        "https://schema.org/OldOrderProp"
    ]


def test_compile_pure_skos_taxonomy_with_empty_properties(tmp_path: Path) -> None:
    """Pure SKOS skos:Concept / skos:broader / inverse skos:narrower / notation compiles cleanly."""
    skos_ttl = """\
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix ex: <https://example.org/clinical/taxonomy/> .

ex:ClinicalFinding a skos:Concept ;
    skos:prefLabel "Clinical Finding"@en ;
    skos:definition "Observation or diagnosis recorded during patient care."@en ;
    skos:narrower ex:EndocrineDisorder .

ex:EndocrineDisorder a skos:Concept ;
    skos:prefLabel "Endocrine Disorder"@en ;
    skos:altLabel "Metabolic Endocrine Condition"@en ;
    skos:scopeNote "Includes diabetes mellitus and thyroid disorders."@en .

ex:Type2DiabetesMellitus a skos:Concept ;
    skos:broader ex:EndocrineDisorder ;
    skos:prefLabel "Type 2 Diabetes Mellitus"@en ;
    skos:altLabel "T2DM"@en, "Adult-onset diabetes"@en ;
    skos:hiddenLabel "NIDDM"@en ;
    skos:notation "E11.9" ;
    skos:definition "Non-insulin-dependent diabetes mellitus without complications."@en .
"""
    src_file = tmp_path / "clinical_skos.ttl"
    src_file.write_text(skos_ttl, encoding="utf-8")

    raw_bytes, pack_data, sha256_full, _ = compile_ontology_sources_to_pack(
        [src_file],
        pack_id="clinical-skos-test",
        source_format="skos",
    )

    assert raw_bytes == dumps_jcs_bytes(pack_data)
    assert pack_data["properties"] == {}

    # validate_pack_v2_data permits empty properties on pure SKOS taxonomies
    meta, classes, properties, _ = validate_pack_v2_data(pack_data)
    assert meta["pack_id"] == "clinical-skos-test"
    assert properties == {}
    assert len(classes) == 3

    # Inverse skos:narrower normalized into sub_class_of alongside skos:broader
    endo = classes["https://example.org/clinical/taxonomy/EndocrineDisorder"]
    assert endo["sub_class_of"] == ["https://example.org/clinical/taxonomy/ClinicalFinding"]
    assert "Includes diabetes mellitus" in endo["definition"]

    t2dm = classes["https://example.org/clinical/taxonomy/Type2DiabetesMellitus"]
    assert t2dm["sub_class_of"] == ["https://example.org/clinical/taxonomy/EndocrineDisorder"]
    assert "E11.9" in t2dm["synonyms"]
    assert "T2DM" in t2dm["synonyms"]
    assert "NIDDM" in t2dm["synonyms"]

    # Runtime ReferencePackKnowledgeSource loads pure SKOS pack and traverses 2-hop ancestors
    ks = ReferencePackKnowledgeSource(pack_bytes=raw_bytes, expected_sha256=sha256_full)
    ancs = ks.get_ancestors("https://example.org/clinical/taxonomy/Type2DiabetesMellitus")
    assert ancs == [
        "https://example.org/clinical/taxonomy/EndocrineDisorder",
        "https://example.org/clinical/taxonomy/ClinicalFinding",
    ]
    hits = ks.recall_by_text("E11.9")
    assert hits and hits[0].entry_id.endswith("Type2DiabetesMellitus")


def test_compile_linkml_yaml_schema_with_identifiers_slots_and_enums(tmp_path: Path) -> None:
    """LinkML YAML classes (is_a/mixins/disjoint_with), identifier slots, and enums compile."""
    linkml_yaml = """\
id: https://example.org/mfg/schema
name: mfg_core
prefixes:
  linkml: https://w3id.org/linkml/
  mfg: https://example.org/mfg/
default_prefix: mfg
default_range: string

types:
  string:
    uri: http://www.w3.org/2001/XMLSchema#string
  decimal:
    uri: http://www.w3.org/2001/XMLSchema#decimal
  date:
    uri: http://www.w3.org/2001/XMLSchema#date

classes:
  TraceableResource:
    mixin: true
    description: Mixin for traceable shop-floor resources.

  Equipment:
    description: Physical production machine or work center.
    aliases:
      - Work Center

  MaterialDefinition:
    is_a: TraceableResource
    disjoint_with:
      - Equipment
    description: Master definition of a manufactured or procured material.
    aliases:
      - Item Master
    slots:
      - gtin

  MaterialLot:
    is_a: TraceableResource
    description: Uniquely identified batch or lot of material.
    aliases:
      - Production Batch
    slots:
      - lot_id
      - material_ref
      - lot_status
    attributes:
      net_quantity:
        range: decimal
        required: true
        multivalued: false
        description: Net measured quantity in the lot.
      expiration_date:
        range: date
        description: Lot shelf-life expiration date.

slots:
  gtin:
    identifier: true
    required: true
    multivalued: false
    description: GS1 Global Trade Item Number identifying the material definition.
    aliases:
      - EAN
  lot_id:
    identifier: true
    required: true
    description: Unique lot business key.
  material_ref:
    range: MaterialDefinition
    required: true
    multivalued: false
    inverse: has_material_lot
    description: Reference to the MaterialDefinition for this lot.
  has_material_lot:
    domain: MaterialDefinition
    range: MaterialLot
    multivalued: true
    description: Lots produced under this material definition.
  lot_status:
    range: LotStatusEnum
    required: true
    description: Quality disposition status of the material lot.

enums:
  LotStatusEnum:
    description: Lifecycle quality status of a material lot.
    permissible_values:
      AVAILABLE:
        description: Released and available for consumption.
      QUARANTINE:
        description: Held pending quality inspection.
      SCRAPPED:
        description: Rejected and scrapped.
"""
    src_file = tmp_path / "mfg_linkml.yaml"
    src_file.write_text(linkml_yaml, encoding="utf-8")

    raw_bytes, pack_data, sha256_full, _ = compile_ontology_sources_to_pack(
        [src_file],
        pack_id="mfg-linkml-test",
        source_format="linkml",
    )

    assert raw_bytes == dumps_jcs_bytes(pack_data)
    _, classes, properties, individuals = validate_pack_v2_data(pack_data)

    mat_def = classes["https://example.org/mfg/MaterialDefinition"]
    assert "https://example.org/mfg/TraceableResource" in mat_def["sub_class_of"]
    assert "https://example.org/mfg/Equipment" in mat_def["disjoint_with"]
    assert "https://example.org/mfg/MaterialDefinition" in (
        classes["https://example.org/mfg/Equipment"]["disjoint_with"]
    )

    # Enum -> code_classifier class + permissible_values -> individuals
    enum_cls = classes["https://example.org/mfg/LotStatusEnum"]
    assert enum_cls["archetype"] == "code_classifier"
    ind_labels = {ind["label"] for ind in individuals.values()}
    assert {"AVAILABLE", "QUARANTINE", "SCRAPPED"}.issubset(ind_labels)

    # Slot semantics: identifier -> functional + inverse_functional, required -> min_card=1, inverse
    gtin_prop = properties["https://example.org/mfg/gtin"]
    assert gtin_prop["is_functional"] is True
    assert gtin_prop["is_inverse_functional"] is True

    mat_ref = properties["https://example.org/mfg/material_ref"]
    assert mat_ref["property_type"] == "ObjectProperty"
    assert mat_ref["is_functional"] is True
    assert "https://example.org/mfg/has_material_lot" in mat_ref["inverse_of"]

    lot_cls = classes["https://example.org/mfg/MaterialLot"]
    assoc_by_prop = {a["property_uri"]: a for a in lot_cls["associated_properties"]}
    assert assoc_by_prop["https://example.org/mfg/net_quantity"]["min_card"] == 1
    assert assoc_by_prop["https://example.org/mfg/material_ref"]["min_card"] == 1

    # End-to-end KnowledgeSource check on compiled LinkML pack
    ks = ReferencePackKnowledgeSource(pack_bytes=raw_bytes, expected_sha256=sha256_full)
    lifted = ks.match_values_or_mentions(["AVAILABLE", "QUARANTINE", "AVAILABLE", "SCRAPPED"])
    assert any(
        h.entry_id == "https://example.org/mfg/LotStatusEnum"
        and h.entry_kind == "individual_lifted"
        for h in lifted
    )


# ---------------------------------------------------------------------------
# 3. Four Bundled Vertical Core Packs: Baselines, <70ms Latency & Grounding
# ---------------------------------------------------------------------------


def test_baseline_digests_schema_validates_fibo_and_four_bundled_reference_packs() -> None:
    """baseline-digests.json validates against schema with fibo_core_pack intact + 4 vertical packs."""
    baselines = json.loads(BASELINE_DIGESTS_PATH.read_text(encoding="utf-8"))
    schema = json.loads(BASELINE_SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=baselines, schema=schema)

    # fibo_core_pack untouched
    assert baselines["fibo_core_pack"]["sha256"] == get_bundled_fibo_pack_sha256()
    assert baselines["fibo_core_pack"]["concept_count"] == 2240
    assert baselines["fibo_core_pack"]["property_count"] == 767
    assert baselines["fibo_core_pack"]["individual_count"] == 942

    ref_packs = baselines["reference_packs"]
    expected_ids = ("fhir-omop-core", "isa95-gs1-core", "tmf-sid-core", "schemaorg-b2b")
    for pack_id in expected_ids:
        assert pack_id in BUNDLED_REFERENCE_PACK_IDS
        assert pack_id in ref_packs, f"Missing '{pack_id}' in baseline-digests.json"
        spec = ref_packs[pack_id]
        pack_file = REPO_ROOT / spec["path"]
        assert pack_file.is_file(), f"Missing bundled pack file: {pack_file}"
        raw = pack_file.read_bytes()
        assert len(raw) < 4 * 1024 * 1024
        assert hashlib.sha256(raw).hexdigest() == spec["sha256"]
        assert get_bundled_reference_pack_sha256(pack_id) == spec["sha256"]
        assert dumps_jcs_bytes(json.loads(raw)) == raw


@pytest.mark.parametrize(
    "pack_id",
    ["fhir-omop-core", "isa95-gs1-core", "tmf-sid-core", "schemaorg-b2b"],
)
def test_bundled_vertical_packs_cold_load_under_70ms_and_reject_tamper(
    pack_id: str,
    tmp_path: Path,
) -> None:
    """Each bundled vertical pack cold-loads in < 70 ms and fails closed on byte tampering."""
    clear_reference_pack_loader_cache()
    t0 = time.perf_counter()
    loader = get_reference_pack_loader(pack_id=pack_id)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 70.0, f"{pack_id} cold load took {elapsed_ms:.2f} ms (>= 70 ms)"
    assert loader.pack_id == pack_id
    assert loader.class_count >= 20

    ks = ReferencePackKnowledgeSource(loader=loader)
    assert ks.metadata.source_id == pack_id
    assert ks.metadata.sha256 == loader.pack_sha256
    assert ks.metadata.origin_kind == "reference_standard"

    # Tamper detection fails closed with ReferenceOntologyCorruptError
    assert loader.pack_path is not None
    tampered_bytes = loader.pack_path.read_bytes() + b" "
    tampered_path = tmp_path / f"{pack_id}-{loader.pack_sha256_prefix}.json"
    tampered_path.write_bytes(tampered_bytes)
    with pytest.raises(ReferenceOntologyCorruptError) as exc_info:
        ReferencePackLoader(pack_path=tampered_path, verify_integrity=True)
    assert exc_info.value.error_code == ErrorCode.REFERENCE_PACK_INTEGRITY_FAILURE


def test_grounding_across_four_vertical_packs_clinical_mfg_telecom_b2b() -> None:
    """ColumnGroundingEngine grounds clinical, manufacturing, telecom, and B2B tables cleanly."""
    # 1. Clinical (fhir-omop-core): Patient + NPI
    fhir_ks = ReferencePackKnowledgeSource(pack_id="fhir-omop-core")
    fhir_req = GroundingRequest(
        policy=_det_policy(),
        tables=[
            TableEvidence(
                table_name="patients",
                steward_notes=["Clinical patient demographics and attending provider NPI"],
                columns=[
                    ColumnEvidence(
                        column_name="patient_id",
                        data_type="VARCHAR",
                        is_pk=True,
                        nullable=False,
                        sample_values=["PAT-10001", "PAT-10002", "PAT-10003", "PAT-10004"],
                    ),
                    ColumnEvidence(
                        column_name="provider_npi",
                        data_type="VARCHAR",
                        nullable=False,
                        sample_values=["1234567893", "1245319599", "1234567893", "1245319599"],
                    ),
                    ColumnEvidence(
                        column_name="birth_date",
                        data_type="DATE",
                        sample_values=["1980-04-12", "1975-11-30", "1992-07-19", "1968-01-05"],
                    ),
                ],
            )
        ],
    )
    fhir_resp = ColumnGroundingEngine(fhir_ks).ground(fhir_req)
    assert fhir_resp.knowledge_source_id == "fhir-omop-core"
    fhir_tbl = fhir_resp.tables[0]
    assert any("patient" in a.label.lower() for a in fhir_tbl.inferred_table_anchors)
    npi_col = next(c for c in fhir_tbl.columns if c.column_name == "provider_npi")
    assert npi_col.choices, "Expected NPI candidates from fhir-omop-core"
    assert npi_col.choices[0].semantic_context.archetype == "identifier"
    assert (
        "npi" in npi_col.choices[0].label.lower()
        or "provider" in npi_col.choices[0].label.lower()
    )

    # 2. Manufacturing (isa95-gs1-core): MaterialLot + GTIN
    mfg_ks = ReferencePackKnowledgeSource(pack_id="isa95-gs1-core")
    mfg_req = GroundingRequest(
        policy=_det_policy(),
        tables=[
            TableEvidence(
                table_name="material_lots",
                steward_notes=["ISA-95 shop-floor material lot inventory with GS1 GTIN"],
                columns=[
                    ColumnEvidence(
                        column_name="lot_number",
                        data_type="VARCHAR",
                        is_pk=True,
                        nullable=False,
                        sample_values=["LOT-2026-01", "LOT-2026-02", "LOT-2026-03", "LOT-2026-04"],
                    ),
                    ColumnEvidence(
                        column_name="gtin",
                        data_type="VARCHAR",
                        nullable=False,
                        sample_values=[
                            "00012345600012",
                            "04006381333931",
                            "00012345600012",
                            "04006381333931",
                        ],
                    ),
                ],
            )
        ],
    )
    mfg_resp = ColumnGroundingEngine(mfg_ks).ground(mfg_req)
    mfg_tbl = mfg_resp.tables[0]
    assert any("lot" in a.label.lower() for a in mfg_tbl.inferred_table_anchors)
    gtin_col = next(c for c in mfg_tbl.columns if c.column_name == "gtin")
    assert gtin_col.choices, "Expected GTIN candidates from isa95-gs1-core"
    assert gtin_col.choices[0].semantic_context.archetype == "identifier"
    assert (
        "trade item" in gtin_col.choices[0].label.lower()
        or "gtin" in gtin_col.choices[0].label.lower()
    )

    # 3. Telecom (tmf-sid-core): Subscriber + IMEI
    tmf_ks = ReferencePackKnowledgeSource(pack_id="tmf-sid-core")
    tmf_req = GroundingRequest(
        policy=_det_policy(),
        tables=[
            TableEvidence(
                table_name="subscribers",
                steward_notes=["Mobile network subscribers and handset IMEI equipment"],
                columns=[
                    ColumnEvidence(
                        column_name="subscriber_id",
                        data_type="VARCHAR",
                        is_pk=True,
                        nullable=False,
                        sample_values=["SUB-9001", "SUB-9002", "SUB-9003", "SUB-9004"],
                    ),
                    ColumnEvidence(
                        column_name="device_imei",
                        data_type="VARCHAR",
                        nullable=False,
                        sample_values=[
                            "490154203237518",
                            "356938035643809",
                            "490154203237518",
                            "356938035643809",
                        ],
                    ),
                ],
            )
        ],
    )
    tmf_resp = ColumnGroundingEngine(tmf_ks).ground(tmf_req)
    tmf_tbl = tmf_resp.tables[0]
    assert any("subscriber" in a.label.lower() for a in tmf_tbl.inferred_table_anchors)
    imei_col = next(c for c in tmf_tbl.columns if c.column_name == "device_imei")
    assert imei_col.choices, "Expected IMEI candidates from tmf-sid-core"
    assert imei_col.choices[0].semantic_context.archetype == "identifier"
    assert (
        "equipment" in imei_col.choices[0].label.lower()
        or "imei" in imei_col.choices[0].label.lower()
    )

    # 4. B2B Commerce (schemaorg-b2b): Order + OrderItem
    b2b_ks = ReferencePackKnowledgeSource(pack_id="schemaorg-b2b")
    b2b_req = GroundingRequest(
        policy=_det_policy(),
        tables=[
            TableEvidence(
                table_name="orders",
                steward_notes=["B2B customer sales orders"],
                columns=[
                    ColumnEvidence(
                        column_name="order_number",
                        data_type="VARCHAR",
                        is_pk=True,
                        nullable=False,
                        sample_values=["ORD-5001", "ORD-5002", "ORD-5003", "ORD-5004"],
                    ),
                    ColumnEvidence(
                        column_name="order_date",
                        data_type="DATE",
                        sample_values=["2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04"],
                    ),
                ],
            ),
            TableEvidence(
                table_name="order_items",
                steward_notes=["Order line items linked to B2B orders"],
                columns=[
                    ColumnEvidence(
                        column_name="order_item_number",
                        data_type="VARCHAR",
                        is_pk=True,
                        nullable=False,
                        sample_values=["OI-1", "OI-2", "OI-3", "OI-4"],
                    ),
                    ColumnEvidence(
                        column_name="order_quantity",
                        data_type="INTEGER",
                        sample_values=[10, 25, 5, 100],
                    ),
                ],
            ),
        ],
    )
    b2b_resp = ColumnGroundingEngine(b2b_ks).ground(b2b_req)
    assert any("order" in a.label.lower() for a in b2b_resp.tables[0].inferred_table_anchors)
    assert any("order" in a.label.lower() for a in b2b_resp.tables[1].inferred_table_anchors)


# ---------------------------------------------------------------------------
# 4. Project Wiring, Custom Pack Install, Server-Verified Receipts & FIBO Parity
# ---------------------------------------------------------------------------


def test_project_reference_pack_wiring_receipt_minting_and_install_ops(tmp_path: Path) -> None:
    """Projects configured with reference_pack_id mint & verify server_verified receipts."""
    ws = tmp_path / "ws"
    state_dir = tmp_path / "state"
    ws.mkdir()
    svc = OpenDVService(workspace_root=ws, state_dir=state_dir)

    proj = svc.init_project(
        ProjectInitReq(
            project_id="clinical-vault",
            domain_namespace="clinical",
            domain_mode="fibo",
        ),
        settings_patch=ProjectSettingsPatchReq(reference_pack_id="fhir-omop-core"),
    )
    assert proj.settings_snapshot.reference_pack_id == "fhir-omop-core"

    # OntologyGroundReq supports reference_pack
    og_req = OntologyGroundReq(project_id="clinical-vault", reference_pack="fhir-omop-core")
    assert og_req.reference_pack == "fhir-omop-core"

    ref_ks = build_reference_knowledge_source(svc.project_service, "clinical-vault")
    assert ref_ks.metadata.source_id == "fhir-omop-core"
    assert ref_ks.metadata.sha256 == get_bundled_reference_pack_sha256("fhir-omop-core")

    req = GroundingRequest(
        policy=_det_policy(),
        tables=[
            TableEvidence(
                table_name="patients",
                table_id="src1:patients",
                steward_notes=["Clinical patient master table"],
                columns=[
                    ColumnEvidence(
                        column_name="provider_npi",
                        data_type="VARCHAR",
                        nullable=False,
                        sample_values=["1234567893", "1245319599", "1234567893", "1245319599"],
                    )
                ],
            )
        ],
    )
    raw_resp = ColumnGroundingEngine(ref_ks).ground(req)
    schema_fp = "f" * 64
    minted_resp, receipts_by_id = mint_receipts_for_response(
        svc.project_service,
        "clinical-vault",
        "run-slice22-1",
        raw_resp,
        source=ref_ks,
        table_id_map={"src1:patients": "src1:patients", "patients": "src1:patients"},
        table_fp_map={"src1:patients": schema_fp},
    )
    assert receipts_by_id, "Expected server_verified receipts for fhir-omop-core"
    rcpt: GroundingReceipt = next(iter(receipts_by_id.values()))
    assert rcpt.provenance == "server_verified"
    assert rcpt.reference_pack_id == "fhir-omop-core"
    assert rcpt.reference_pack_sha256 == get_bundled_reference_pack_sha256("fhir-omop-core")
    assert rcpt.knowledge_source_kind == "reference_pack"
    assert verify_pack_digest(rcpt) is True

    # Verify GroundingReceipt binding passes on exact digest and fails closed on wrong digest
    concept = CanonicalBusinessConcept(
        concept_uri="urn:opendv:clinical:Patient",
        concept_name="Patient",
        description="Clinical patient entity.",
        key_authority_tier="TIER_1_GLOBAL_STANDARD",
        table_bindings=[
            ConceptTableBinding(
                source_id="src1",
                table_id="src1:patients",
                col_name="provider_npi",
            )
        ],
    )
    mapping = ExternalMapping(
        standard_uri=rcpt.standard_uri,
        reference_pack_id=rcpt.reference_pack_id,
        reference_pack_sha256=rcpt.reference_pack_sha256,
        mapping_type="skos:exactMatch"
        if rcpt.mapping_type == "skos:exactMatch"
        else "skos:closeMatch",
        confidence=rcpt.confidence,
        grounding_receipt_id=rcpt.receipt_id,
    )
    verify_grounding_receipt_binding(
        mapping,
        concept,
        actor="human",
        receipts_by_id=receipts_by_id,
        table_fp_map={"src1:patients": schema_fp},
    )

    forged_rcpt = rcpt.model_copy(update={"reference_pack_sha256": "0" * 64})
    assert verify_pack_digest(forged_rcpt) is False

    # Install custom compiled pack into state_dir and load back verified
    skos_file = tmp_path / "custom.ttl"
    skos_file.write_text(
        "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n"
        "<https://example.org/c/Asset> a skos:Concept ; skos:prefLabel 'Asset' .\n",
        encoding="utf-8",
    )
    pack_bytes, _, pack_sha, _ = compile_ontology_sources_to_pack(
        [skos_file],
        pack_id="custom-enterprise-pack",
        source_format="skos",
    )
    custom_pack_file = tmp_path / "custom-enterprise-pack.json"
    custom_pack_file.write_bytes(pack_bytes)

    sync_resp = install_reference_pack(
        custom_pack_file,
        pack_id="custom-enterprise-pack",
        tag="v1.0.0",
        state_dir=state_dir,
    )
    assert sync_resp.pack_sha256 == pack_sha
    _, installed_loader = load_installed_reference_pack(
        "custom-enterprise-pack",
        tag="v1.0.0",
        state_dir=state_dir,
    )
    assert installed_loader.pack_id == "custom-enterprise-pack"
    assert installed_loader.pack_sha256 == pack_sha


def test_fibo_knowledge_source_and_golden_bundle_backward_compatibility(tmp_path: Path) -> None:
    """Delegated FiboKnowledgeSource & ProjectSettingsSnapshot preserve 100% FIBO & bundle parity."""
    snap_default = ProjectSettingsSnapshot()
    assert snap_default.domain_mode == "fibo"
    assert snap_default.reference_pack_id is None

    fibo_loader = get_default_fibo_loader()
    fibo_ks = FiboKnowledgeSource(loader=fibo_loader)
    assert fibo_ks.metadata.source_id == "fibo-core"
    assert fibo_ks.metadata.sha256 == get_bundled_fibo_pack_sha256()
    assert fibo_ks.calibration_params is not None
    assert fibo_ks.calibration_params.calibration_mode == "empirical_calibrated"

    # LEI structural pattern + FIBO class recall parity
    req = GroundingRequest(
        policy=_det_policy(),
        tables=[
            TableEvidence(
                table_name="counterparties",
                steward_notes=["Legal entity counterparty master"],
                columns=[
                    ColumnEvidence(
                        column_name="lei",
                        data_type="VARCHAR",
                        is_pk=True,
                        nullable=False,
                        sample_values=[
                            "5493001KJTIIGC8Y1R12",
                            "5493001KJTIIGC8Y1R12",
                        ],
                    )
                ],
            )
        ],
    )
    resp = ColumnGroundingEngine(fibo_ks).ground(req)
    lei_col = resp.tables[0].columns[0]
    assert lei_col.status == "MATCHED"
    assert lei_col.choices[0].entry_id.endswith("LegalEntityIdentifier")

    # FiboReferenceOntologyLoader still rejects empty properties={} on FIBO packs
    empty_prop_fibo = dumps_jcs_bytes(
        {
            "metadata": {
                "pack_id": "fibo-core",
                "pack_schema_version": "2.0.0",
                "version": "2.0.0",
            },
            "classes": {
                "https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntity": {
                    "uri": "https://spec.edmcouncil.org/fibo/ontology/BE/LegalEntity",
                    "label": "legal entity",
                }
            },
            "properties": {},
            "individuals": {},
        }
    )
    with pytest.raises(ReferenceOntologyCorruptError):
        FiboReferenceOntologyLoader.from_bytes(empty_prop_fibo, verify_integrity=False)

    # Golden bundle am_core_bundle.core.opendv.zip imports cleanly with 0 unverified FIBO receipts
    if GOLDEN_AM_BUNDLE_PATH.is_file():
        svc = OpenDVService(workspace_root=tmp_path / "ws_gold", state_dir=tmp_path / "st_gold")
        report = svc.import_bundle(GOLDEN_AM_BUNDLE_PATH, enforce_workspace_containment=False)
        assert not [r for r in report.unverified_receipt_ids if r.startswith("grnd_")]
