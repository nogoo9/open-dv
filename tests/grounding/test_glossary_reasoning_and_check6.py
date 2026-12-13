"""TDD suite for Slice 2.3: Glossary reasoning, shard memory, safe enums, clustering & Check 6."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from opendv.agents import AgentTurnRequest
from opendv.grounding.kernel._calibration_helpers import _split_tokens
from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.providers.glossary._ref_resolution import (
    canonicalize_term_items,
    to_term_id,
)
from opendv.grounding.providers.glossary.knowledge_source import GlossaryKnowledgeSource
from opendv.grounding.providers.glossary.loader import (
    load_glossary,
    validate_glossary_references,
)
from opendv.grounding.structured._desc_recall import (
    _split_desc_tokens,
    should_run_description_recall,
)
from opendv.grounding.structured.engine import ColumnGroundingEngine
from opendv.grounding.structured.steward_context import split_ident_tokens
from opendv.models._pii_spans import split_identifier_tokens
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.enrichment import ContradictionProvenance
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    ColumnEvidence,
    GroundingPolicy,
    GroundingRequest,
    InferredValueProfile,
    TableAnchorCandidate,
    TableEvidence,
)
from opendv.models.grounding_ext import GlossaryTermSpec
from opendv.models.grounding_packets import (
    BootstrapDraftOutput,
    BootstrapTermItem,
    GlossaryBootstrapPacket,
    GlossaryBootstrapPacketBundle,
)
from opendv.models.grounding_spi import (
    RecallHit,
    RerankCandidateSummary,
    RerankColumnPacket,
    TableReasoningContext,
)
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.ontology import (
    CanonicalBusinessConcept,
    ConceptTableBinding,
    GraphAOntology,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import AddRelationship
from opendv.models.project import OntologyWaiverSpec, ProjectSettingsSnapshot
from opendv.models.sources import ColumnProfile, ColumnShapeStats, SourceProfile, TableProfile
from opendv.project import ProjectService, SqliteProjectStore, SqliteRuntimeStore
from opendv.service.workflows._discovery_progress import build_shard_prompt, item_to_term_spec
from opendv.service.workflows._doc_contradictions import detect_prose_schema_contradictions
from opendv.service.workflows._doc_enrichment import build_cluster_anchor_inventories
from opendv.service.workflows._glossary_bootstrap import bootstrap_glossary_phase_a
from opendv.service.workflows._glossary_packets import build_bootstrap_packets
from opendv.service.workflows._grounding_orchestrator import _packet_signature_id
from opendv.service.workflows._grounding_reranker import (
    build_rerank_prompt,
    enforce_monotonic_packet_privacy,
    scan_rerank_fields_for_pii,
)
from opendv.sources._containment_helpers import _table_stems, matches_table_stem
from opendv.sources.clustering import cluster_tables
from opendv.sources.containment import compute_pk_containment_overlaps_with_diagnostics
from opendv.sources.profiler import profile_source_with_metadata
from tests.helpers import DeterministicMockHarness, MockTurnScript

_VALID_LEIS = [
    "5493001KJTIIGC8Y1R12",
    "7245009UXRIGIRYOBR48",
    "529900T8BM49AURSDO55",
    "213800D1EI4B9WTWWD28",
    "969500UP76J52A9OXU27",
]


# ---------------------------------------------------------------------------
# Deliverable 1: GlossaryTermSpec, Multi-Parent DAG, _reasoning.py & Calibration
# ---------------------------------------------------------------------------


def test_bootstrap_draft_output_schema_under_4096_bytes_and_term_spec_defaults() -> None:
    """BootstrapDraftOutput JSON Schema stays < 4,096 bytes and new GlossaryTermSpec fields default cleanly."""
    schema_json = json.dumps(BootstrapDraftOutput.model_json_schema())
    assert len(schema_json) < 4096, f"BootstrapDraftOutput schema too large: {len(schema_json)} B"

    minimal = GlossaryTermSpec(label="Customer", definition="Purchasing customer account.")
    assert minimal.parents == []
    assert minimal.disjoint_with == []
    assert minimal.inverse_of is None
    assert minimal.validator_id is None

    item = BootstrapTermItem(
        term_id="CorporateVIP",
        label="Corporate VIP",
        definition="High-tier corporate customer.",
        kind="entity",
        parents=["CorporateCustomer", "VIPAccount"],
        disjoint_with=["InternalVendor"],
        inverse_of="ServedByAccountTeam",
        validator_id="iso_17442_lei",
    )
    canon_items = canonicalize_term_items(
        [item],
        known_ids={
            "corporate_customer",
            "vip_account",
            "internal_vendor",
            "served_by_account_team",
        },
    )
    assert len(canon_items) == 1
    spec = item_to_term_spec(canon_items[0])
    assert spec.parents == ["corporate_customer", "vip_account"]
    assert spec.disjoint_with == ["internal_vendor"]
    assert spec.inverse_of == "served_by_account_team"
    assert spec.validator_id == "iso_17442_lei"


def test_glossary_multi_parent_diamond_dag_allowed_and_cycles_rejected() -> None:
    """Multi-parent diamond inheritance passes while multi-parent cycles, self-disjoint, and bad validator_id fail."""
    diamond_doc = {
        "version": 1,
        "terms": {
            "party": {"label": "Party", "definition": "Autonomous legal or natural person.", "kind": "entity"},
            "corporate_customer": {
                "label": "Corporate Customer",
                "definition": "B2B customer organization.",
                "kind": "entity",
                "parent": "party",
            },
            "vip_account": {
                "label": "VIP Account",
                "definition": "Priority account tier.",
                "kind": "entity",
                "parents": ["party"],
            },
            "corporate_vip": {
                "label": "Corporate VIP",
                "definition": "Enterprise customer with VIP SLA.",
                "kind": "entity",
                "parents": ["corporate_customer", "vip_account"],
            },
        },
    }
    loaded_diamond = load_glossary(glossary_text=yaml.safe_dump(diamond_doc))
    assert validate_glossary_references(loaded_diamond.document) == []
    src = GlossaryKnowledgeSource(_loaded=loaded_diamond)
    ancs = src.get_ancestors("urn:opendv:glossary:corporate_vip", max_depth=8)
    assert set(ancs) == {
        "urn:opendv:glossary:corporate_customer",
        "urn:opendv:glossary:vip_account",
        "urn:opendv:glossary:party",
    }
    assert len(ancs) == 3

    cyclic_doc = {
        "version": 1,
        "terms": {
            "node_a": {
                "label": "Node A",
                "definition": "First concept.",
                "kind": "entity",
                "parents": ["node_b", "node_c"],
            },
            "node_b": {"label": "Node B", "definition": "Second concept.", "kind": "entity"},
            "node_c": {
                "label": "Node C",
                "definition": "Third concept closing cycle.",
                "kind": "entity",
                "parents": ["node_a"],
            },
        },
    }
    with pytest.raises(OpenDVError) as exc_cycle:
        validate_glossary_references(load_glossary(glossary_text=yaml.safe_dump(cyclic_doc)).document)
    assert exc_cycle.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION
    assert "cycle" in str(exc_cycle.value).lower()

    self_disjoint_doc = {
        "version": 1,
        "terms": {
            "customer": {
                "label": "Customer",
                "definition": "Customer entity.",
                "kind": "entity",
                "disjoint_with": ["customer"],
            }
        },
    }
    with pytest.raises(OpenDVError) as exc_disj:
        validate_glossary_references(
            load_glossary(glossary_text=yaml.safe_dump(self_disjoint_doc)).document
        )
    assert exc_disj.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    bad_validator_doc = {
        "version": 1,
        "terms": {
            "lei_code": {
                "label": "LEI",
                "definition": "Legal entity identifier.",
                "kind": "identifier",
                "validator_id": "unknown_validator_999",
            }
        },
    }
    with pytest.raises(OpenDVError) as exc_val:
        validate_glossary_references(
            load_glossary(glossary_text=yaml.safe_dump(bad_validator_doc)).document
        )
    assert exc_val.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION


def test_glossary_reasoning_anchor_fk_disjoint_and_structural_validator() -> None:
    """Glossary _reasoning.py evaluates validator_id, domain_matches_anchor, identifies_anchor, fk_range_aligned, and disjoint_with_anchor (-0.7)."""
    glossary_doc = {
        "version": 1,
        "terms": {
            "customer": {
                "label": "Customer",
                "definition": "External purchasing customer.",
                "kind": "entity",
                "disjoint_with": ["vendor"],
            },
            "vendor": {
                "label": "Vendor",
                "definition": "External supplier organization.",
                "kind": "entity",
            },
            "invoice": {
                "label": "Invoice",
                "definition": "Billing invoice document.",
                "kind": "event",
                "aliases": ["invoices"],
            },
            "customer_lei": {
                "label": "Customer LEI",
                "definition": "ISO 17442 LEI identifying a customer.",
                "kind": "identifier",
                "identifies": "customer",
                "identifier_scope": "global_standard",
                "validator_id": "iso_17442_lei",
            },
            "billed_to_customer": {
                "label": "Billed To Customer",
                "definition": "Links an invoice to the billed customer.",
                "kind": "relationship",
                "domain_entity": "invoice",
                "target_entity": "customer",
                "inverse_of": "has_billed_invoice",
            },
            "has_billed_invoice": {
                "label": "Has Billed Invoice",
                "definition": "Inverse link from customer to invoice.",
                "kind": "relationship",
                "domain_entity": "customer",
                "target_entity": "invoice",
                "inverse_of": "billed_to_customer",
            },
            "vendor_rating": {
                "label": "Vendor Rating",
                "definition": "Supplier quality score.",
                "kind": "attribute",
                "domain_entity": "vendor",
                "aliases": ["party_rating"],
            },
            "customer_rating": {
                "label": "Customer Rating",
                "definition": "Customer credit tier label.",
                "kind": "attribute",
                "domain_entity": "customer",
                "aliases": ["party_rating"],
            },
        },
    }
    src = GlossaryKnowledgeSource(glossary_text=yaml.safe_dump(glossary_doc))

    # 1. Surface / structural_patterns recall via validator_id
    lei_hits = src.match_values_or_mentions(_VALID_LEIS)
    assert any(h.entry_id == "urn:opendv:glossary:customer_lei" for h in lei_hits)
    assert src.match_values_or_mentions(_VALID_LEIS, pii_tags=["SSN"]) == []

    # 2. identifies_anchor + validator_id match on customer table PK
    cust_anchor = TableAnchorCandidate(
        entry_id="urn:opendv:glossary:customer",
        label="Customer",
        archetype="entity",
        origin_kind="reference_standard",
        confidence=0.95,
        suggested_predicate="skos:exactMatch",
    )
    cust_ctx = TableReasoningContext(
        table_name="customers",
        table_id="src:customers",
        anchor_hypotheses=[cust_anchor],
    )
    lei_shape = ColumnShapeStats(
        profiled_non_null_count=5,
        distinct_ratio=1.0,
        structural_patterns={"iso_17442_lei": 1.0},
    )
    lei_col = ColumnEvidence(
        column_name="lei_num",
        data_type="CHAR(20)",
        is_pk=True,
        sample_values=_VALID_LEIS,
        precomputed_shape=lei_shape,
    )
    lei_prof = InferredValueProfile(
        observed_sample_count=5,
        non_null_count=5,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        shape=lei_shape,
    )
    cand_lei = RecallHit(
        entry_id="urn:opendv:glossary:customer_lei",
        label="Customer LEI",
        entry_kind="glossary_term",
        raw_score=0.90,
        origin_source_id="glossary",
        origin_kind="reference_standard",
    )
    res_lei = src.evaluate_structured_candidates(
        lei_col, lei_prof, [cand_lei], table_context=cust_ctx
    )
    assert len(res_lei) == 1
    assert res_lei[0].shape_range_score >= 0.90
    assert "identifies_anchor" in res_lei[0].support_detail

    # 3. FK alignment + domain_matches_anchor vs inverse direction on invoice table
    inv_anchor = TableAnchorCandidate(
        entry_id="urn:opendv:glossary:invoice",
        label="Invoice",
        archetype="event_occurrence",
        origin_kind="reference_standard",
        confidence=0.95,
        suggested_predicate="skos:exactMatch",
    )
    inv_ctx = TableReasoningContext(
        table_name="invoices",
        table_id="src:invoices",
        anchor_hypotheses=[inv_anchor],
        fk_targets={"customer_id": "urn:opendv:glossary:customer"},
    )
    fk_shape = ColumnShapeStats(profiled_non_null_count=20, distinct_ratio=0.40)
    fk_col = ColumnEvidence(
        column_name="customer_id",
        data_type="VARCHAR(32)",
        fk_ref="customers.customer_id",
        precomputed_shape=fk_shape,
    )
    fk_prof = InferredValueProfile(
        observed_sample_count=20,
        non_null_count=20,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        shape=fk_shape,
    )
    fk_cands = [
        RecallHit(
            entry_id="urn:opendv:glossary:billed_to_customer",
            label="Billed To Customer",
            entry_kind="object_property",
            raw_score=0.80,
            origin_source_id="glossary",
            origin_kind="reference_standard",
        ),
        RecallHit(
            entry_id="urn:opendv:glossary:has_billed_invoice",
            label="Has Billed Invoice",
            entry_kind="object_property",
            raw_score=0.80,
            origin_source_id="glossary",
            origin_kind="reference_standard",
        ),
    ]
    fk_eval = {
        r.entry_id: r
        for r in src.evaluate_structured_candidates(
            fk_col, fk_prof, fk_cands, table_context=inv_ctx
        )
    }
    fwd = fk_eval["urn:opendv:glossary:billed_to_customer"]
    rev = fk_eval["urn:opendv:glossary:has_billed_invoice"]
    assert "domain_matches_anchor" in fwd.support_detail
    assert "fk_range_aligned" in fwd.support_detail
    assert fwd.inverse_direction_score > 0.0
    assert rev.inverse_direction_score < 0.0

    # 4. disjoint_with_anchor (-0.7 penalty) inside ColumnGroundingEngine symbolic draft
    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="src:customers",
                table_name="customer",
                columns=[
                    ColumnEvidence(
                        column_name="customer_lei",
                        data_type="CHAR(20)",
                        is_pk=True,
                        sample_values=_VALID_LEIS,
                    ),
                    ColumnEvidence(
                        column_name="party_rating",
                        data_type="VARCHAR(16)",
                        sample_values=["A", "B", "A", "C", "B"],
                    ),
                ],
            )
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="unit_test"),
    )
    engine = ColumnGroundingEngine(src)
    draft = engine.ground_symbolic(req)
    rating_draft = next(
        d
        for d in draft.table_drafts["src:customers"].column_drafts
        if d.column.column_name == "party_rating"
    )
    by_uri = {c.entry_id: c for c in rating_draft.candidates}
    assert by_uri["urn:opendv:glossary:customer_rating"].base_anchor_score == pytest.approx(1.0)
    assert by_uri["urn:opendv:glossary:vendor_rating"].base_anchor_score == pytest.approx(-0.7)
    assert "disjoint_with_anchor" in by_uri["urn:opendv:glossary:vendor_rating"].shape_detail


def test_glossary_calibration_params_avoids_false_wide_confidence_interval_trap() -> None:
    """Glossary-sized CalibrationParams matches n_eff=5 columns cleanly without false wide_confidence_interval."""
    glossary_doc = {
        "version": 1,
        "terms": {
            "shipment": {
                "label": "Shipment",
                "definition": "Outbound logistics shipment.",
                "kind": "entity",
                "aliases": ["shipments"],
            },
            "carrier_tracking_note": {
                "label": "Carrier Tracking Note",
                "definition": "Free-text carrier dispatch note.",
                "kind": "attribute",
                "domain_entity": "shipment",
                "aliases": ["carrier_tracking_note"],
            },
        },
    }
    src = GlossaryKnowledgeSource(glossary_text=yaml.safe_dump(glossary_doc))
    assert src.calibration_params is not None
    assert src.calibration_params.c_cal < 2.0

    req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="src:shipments",
                table_name="shipments",
                columns=[
                    ColumnEvidence(
                        column_name="carrier_tracking_note",
                        data_type="VARCHAR(128)",
                        sample_values=[
                            "Left at loading dock",
                            "Received at hub",
                            "Cleared customs",
                            "Out for delivery",
                            "Signed by warehouse",
                        ],
                    )
                ],
            )
        ],
        policy=GroundingPolicy(mode="deterministic_only", skip_reason="calibration_check"),
    )
    resp = ColumnGroundingEngine(src).ground(req)
    col_res = resp.tables[0].columns[0]
    assert col_res.status == "MATCHED"
    assert col_res.review_reason != "wide_confidence_interval"


# ---------------------------------------------------------------------------
# Deliverable 2: Cross-Shard Phase-A accumulated_terms Memory
# ---------------------------------------------------------------------------


def test_build_shard_prompt_prioritizes_entity_and_code_terms_capped_at_150() -> None:
    """build_shard_prompt injects prior_minted_terms prioritizing entity & code terms up to 150 entries."""
    accumulated: dict[str, GlossaryTermSpec] = {}
    for idx in range(80):
        accumulated[f"attr_{idx:03d}"] = GlossaryTermSpec(
            label=f"Attr {idx}", definition="Attribute term.", kind="attribute"
        )
    for idx in range(60):
        accumulated[f"ent_{idx:03d}"] = GlossaryTermSpec(
            label=f"Entity {idx}", definition="Entity term.", kind="entity"
        )
    for idx in range(50):
        accumulated[f"code_{idx:03d}"] = GlossaryTermSpec(
            label=f"Code {idx}", definition="Code term.", kind="code"
        )
    for idx in range(25):
        accumulated[f"rel_{idx:03d}"] = GlossaryTermSpec(
            label=f"Rel {idx}",
            definition="Relationship term.",
            kind="relationship",
            domain_entity="ent_000",
            target_entity="ent_001",
        )

    shard = GlossaryBootstrapPacket(
        packet_sha256="0" * 64,
        shard_id="cluster_002",
        total_shards=2,
        mode="cold_start",
        table_summaries=[{"table_id": "src:orders", "table_name": "orders", "row_count_est": "50"}],
    )
    prompt = build_shard_prompt(
        shard,
        prior_feedback=None,
        repair_error=None,
        accumulated_terms=accumulated,
    )
    marker = "Shard packet JSON:\n"
    assert marker in prompt
    json_line = prompt.split(marker, 1)[1].split("\n\n", 1)[0]
    parsed = json.loads(json_line)
    prior_list = parsed["prior_minted_terms"]
    assert len(prior_list) == 150
    front_kinds = {entry["kind"] for entry in prior_list[:110]}
    assert front_kinds == {"entity", "code"}
    minted_ids = {entry["term_id"] for entry in prior_list}
    assert all(f"ent_{i:03d}" in minted_ids for i in range(60))
    assert all(f"code_{i:03d}" in minted_ids for i in range(50))


def test_bootstrap_glossary_phase_a_propagates_prior_minted_terms_across_shards(
    tmp_path: Path,
) -> None:
    """Phase-A shard 2 receives shard 1's minted terms in prior_minted_terms for cross-shard references."""
    opendv_home = tmp_path / ".opendv"
    ps = ProjectService(
        SqliteProjectStore(opendv_home),
        SqliteRuntimeStore(opendv_home),
        opendv_home=opendv_home,
    )
    ps.init_project("proj-shard-mem", "retail", ProjectSettingsSnapshot())

    tbl1 = TableProfile(
        table_id="src:customers",
        table_name="customers",
        row_count_est=100,
        cluster_id="cluster_001",
        columns=[
            ColumnProfile(
                col_name="customer_id",
                sql_type="VARCHAR(32)",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=100,
            )
        ],
    )
    tbl2 = TableProfile(
        table_id="src:orders",
        table_name="orders",
        row_count_est=250,
        cluster_id="cluster_002",
        columns=[
            ColumnProfile(
                col_name="order_id",
                sql_type="VARCHAR(32)",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=250,
            ),
            ColumnProfile(
                col_name="customer_id",
                sql_type="VARCHAR(32)",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=95,
            ),
        ],
    )
    src_prof = SourceProfile(
        source_id="src",
        schema_fingerprint="a" * 64,
        table_count=2,
        tables=[tbl1, tbl2],
    )
    packets: GlossaryBootstrapPacketBundle = build_bootstrap_packets([tbl1, tbl2])
    assert len(packets.shards) == 2

    seen_prompts: dict[str, str] = {}

    def _selector(req: AgentTurnRequest) -> MockTurnScript:
        cid = req.cluster_id or ""
        seen_prompts[cid] = req.prompt
        if cid == "cluster_001":
            return MockTurnScript(
                structured_output=BootstrapDraftOutput(
                    terms=[
                        BootstrapTermItem(
                            term_id="customer",
                            label="Customer",
                            definition="Retail buyer entity.",
                            kind="entity",
                            aliases=["customers", "customer_id"],
                        ),
                        BootstrapTermItem(
                            term_id="loyalty_tier_code",
                            label="Loyalty Tier Code",
                            definition="Customer loyalty classification code.",
                            kind="code",
                            domain_entity="customer",
                        ),
                    ]
                )
            )
        return MockTurnScript(
            structured_output=BootstrapDraftOutput(
                terms=[
                    BootstrapTermItem(
                        term_id="sales_order",
                        label="Sales Order",
                        definition="Customer purchase order.",
                        kind="event",
                        aliases=["orders", "order_id"],
                    ),
                    BootstrapTermItem(
                        term_id="placed_by_customer",
                        label="Placed By Customer",
                        definition="Associates an order with the purchasing customer.",
                        kind="relationship",
                        domain_entity="sales_order",
                        target_entity="customer",
                    ),
                ]
            )
        )

    harness = DeterministicMockHarness(provider="agy", selector=_selector)
    draft_bundle = asyncio.run(
        bootstrap_glossary_phase_a(
            ps,
            "proj-shard-mem",
            harness=harness,
            packets=packets,
            table_profiles=[tbl1, tbl2],
            source_profiles=[src_prof],
        )
    )
    assert "prior_minted_terms" not in seen_prompts["cluster_001"]
    assert "prior_minted_terms" in seen_prompts["cluster_002"]
    assert '"customer"' in seen_prompts["cluster_002"]
    assert '"loyalty_tier_code"' in seen_prompts["cluster_002"]
    assert "placed_by_customer" in draft_bundle.draft_glossary_yaml


# ---------------------------------------------------------------------------
# Deliverable 3: Safe Non-PII observed_enum_values, distinct_ratio & fk_neighbors
# ---------------------------------------------------------------------------


def test_safe_enums_distinct_ratio_and_fk_neighbors_flow_across_bootstrap_and_rerank() -> None:
    """Non-PII observed_enum_values, distinct_ratio, and 1-hop fk_neighbors flow through packets and signatures."""
    status_shape = ColumnShapeStats(
        profiled_non_null_count=100,
        distinct_ratio=0.03,
        length_min=4,
        length_max=9,
        looks_like_enum=True,
        observed_enum_values=["CANCELLED", "PAID", "PENDING"],
        pii_suppressed=False,
    )
    fk_shape = ColumnShapeStats(
        profiled_non_null_count=100,
        distinct_ratio=0.45,
        length_min=6,
        length_max=8,
        looks_like_enum=False,
        observed_enum_values=[],
        pii_suppressed=False,
    )
    pk_shape = ColumnShapeStats(
        profiled_non_null_count=45,
        distinct_ratio=1.0,
        length_min=6,
        length_max=8,
        pii_suppressed=False,
    )

    customers_tbl = TableProfile(
        table_id="src:customers",
        table_name="customers",
        row_count_est=45,
        cluster_id="cluster_001",
        columns=[
            ColumnProfile(
                col_name="customer_id",
                sql_type="VARCHAR(16)",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=45,
                shape_stats=pk_shape,
            )
        ],
    )
    orders_tbl = TableProfile(
        table_id="src:orders",
        table_name="orders",
        row_count_est=100,
        cluster_id="cluster_001",
        columns=[
            ColumnProfile(
                col_name="order_status",
                sql_type="VARCHAR(16)",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=3,
                shape_stats=status_shape,
            ),
            ColumnProfile(
                col_name="customer_id",
                sql_type="VARCHAR(16)",
                nullable=False,
                is_pk=False,
                fk_ref="customers.customer_id",
                null_ratio=0.0,
                distinct_count_est=45,
                shape_stats=fk_shape,
            ),
        ],
    )
    overlap = PkContainmentOverlap(
        left_source_id="src",
        left_table_id="src:orders",
        left_col="customer_id",
        left_cols=["customer_id"],
        right_source_id="src",
        right_table_id="src:customers",
        right_col="customer_id",
        right_cols=["customer_id"],
        overlap_ratio=1.0,
        compared_hashes=45,
        edge_kind="foreign_key",
        confidence_tier="HIGH",
    )

    bundle = build_bootstrap_packets([customers_tbl, orders_tbl], containment_overlaps=[overlap])
    sigs_by_col = {
        col_name: sig
        for sig in bundle.shards[0].deduplicated_signatures
        for col_name in sig.sample_col_names
    }
    assert sigs_by_col["order_status"].observed_enum_values == ["CANCELLED", "PAID", "PENDING"]
    assert sigs_by_col["order_status"].distinct_ratio == pytest.approx(0.03)
    assert sigs_by_col["customer_id"].fk_neighbors

    # RerankColumnPacket & ColumnGroundingEngine preserve non-PII enums + 1-hop fk_neighbors
    glossary_doc = {
        "version": 1,
        "terms": {
            "customer": {"label": "Customer", "definition": "Buyer.", "kind": "entity"},
            "order_state_a": {
                "label": "Order Fulfillment State",
                "definition": "Fulfillment lifecycle code.",
                "kind": "code",
                "aliases": ["status_cd"],
            },
            "order_state_b": {
                "label": "Order Payment State",
                "definition": "Payment settlement lifecycle code.",
                "kind": "code",
                "aliases": ["status_cd"],
            },
        },
    }
    src = GlossaryKnowledgeSource(glossary_text=yaml.safe_dump(glossary_doc))
    g_req = GroundingRequest(
        tables=[
            TableEvidence(
                table_id="src:customers",
                table_name="customers",
                columns=[
                    ColumnEvidence(
                        column_name="customer_id",
                        data_type="VARCHAR(16)",
                        is_pk=True,
                        precomputed_shape=pk_shape,
                    )
                ],
            ),
            TableEvidence(
                table_id="src:orders",
                table_name="orders",
                containment_hints=[overlap],
                columns=[
                    ColumnEvidence(
                        column_name="status_cd",
                        data_type="VARCHAR(16)",
                        precomputed_shape=status_shape,
                    ),
                    ColumnEvidence(
                        column_name="customer_id",
                        data_type="VARCHAR(16)",
                        fk_ref="customers.customer_id",
                        precomputed_shape=fk_shape,
                    ),
                ],
            ),
        ]
    )
    draft = ColumnGroundingEngine(src).ground_symbolic(g_req)
    order_pkts = {p.column_name: p for p in draft.rerank_packets["src:orders"]}
    assert "status_cd" in order_pkts
    status_pkt = order_pkts["status_cd"]
    assert status_pkt.inferred_value_profile.shape.observed_enum_values == [
        "CANCELLED",
        "PAID",
        "PENDING",
    ]

    fk_col_draft = next(
        d
        for d in draft.table_drafts["src:orders"].column_drafts
        if d.column.column_name == "customer_id"
    )
    fk_pkt = fk_col_draft.rerank_packet or ColumnGroundingEngine(src)._assign_packet(fk_col_draft)
    assert fk_pkt.fk_neighbors

    _, user_prompt = build_rerank_prompt(
        "orders",
        [status_pkt, fk_pkt],
        anchor_labels=["Order"],
        steward_notes=[],
        nonce="fixednonce123456",
    )
    assert '"observed_enum_values":["CANCELLED","PAID","PENDING"]' in user_prompt
    assert '"fk_neighbors":' in user_prompt

    alt_shape = status_shape.model_copy(update={"observed_enum_values": ["ARCHIVED", "DRAFT"]})
    alt_pkt = status_pkt.model_copy(
        update={
            "inferred_value_profile": status_pkt.inferred_value_profile.model_copy(
                update={"shape": alt_shape}
            )
        }
    )
    alt_fk_pkt = status_pkt.model_copy(update={"fk_neighbors": ["-> customers.customer_id"]})
    assert _packet_signature_id(status_pkt, ["Order"]) != _packet_signature_id(alt_pkt, ["Order"])
    assert _packet_signature_id(status_pkt, ["Order"]) != _packet_signature_id(
        alt_fk_pkt, ["Order"]
    )


def test_pii_tainted_columns_hard_strip_observed_enum_values_and_reject_leaks() -> None:
    """PII-tagged columns hard-strip observed_enum_values to [] and RerankColumnPacket rejects PII/placeholder enums."""
    pii_col = ColumnProfile(
        col_name="contact_email_type",
        sql_type="VARCHAR(32)",
        nullable=False,
        is_pk=False,
        null_ratio=0.0,
        distinct_count_est=2,
        pii_tags=["PII_COLUMN:EMAIL"],
        shape_stats=ColumnShapeStats(
            profiled_non_null_count=20,
            distinct_ratio=0.10,
            looks_like_enum=True,
            observed_enum_values=[],
            pii_suppressed=True,
        ),
    )
    tbl = TableProfile(
        table_id="src:contacts",
        table_name="contacts",
        row_count_est=20,
        cluster_id="cluster_001",
        columns=[pii_col],
    )
    bundle = build_bootstrap_packets([tbl])
    assert bundle.shards[0].deduplicated_signatures[0].observed_enum_values == []

    cand = RerankCandidateSummary(
        index=0,
        label="Contact Category",
        entry_kind="glossary_term",
        definition="Category of contact.",
        prior_score=0.70,
    )
    clean_shape_with_enums = ColumnShapeStats(
        profiled_non_null_count=20,
        distinct_ratio=0.10,
        looks_like_enum=True,
        observed_enum_values=["PERSONAL", "WORK"],
        pii_suppressed=False,
    )
    clean_profile = InferredValueProfile(
        observed_sample_count=20,
        non_null_count=20,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        pii_tags=[],
        shape=clean_shape_with_enums,
    )
    # Packet-level pii_tags with non-empty observed_enum_values MUST fail validation
    with pytest.raises(ValidationError):
        RerankColumnPacket(
            column_name="contact_email_type",
            data_type="VARCHAR(32)",
            inferred_value_profile=clean_profile,
            pii_tags=["PII_COLUMN:EMAIL"],
            candidates=[cand],
        )

    # Raw PII or redaction placeholder inside observed_enum_values MUST fail closed
    for leaked_val in ("alice@example.com", "123-45-6789", "<MASKED_PII>", "[REDACTED_EMAIL]"):
        bad_prof = clean_profile.model_copy(
            update={
                "shape": clean_shape_with_enums.model_copy(
                    update={"observed_enum_values": [leaked_val]}
                )
            }
        )
        with pytest.raises(ValidationError):
            RerankColumnPacket(
                column_name="status_code",
                data_type="VARCHAR(32)",
                inferred_value_profile=bad_prof,
                pii_tags=[],
                candidates=[cand],
            )

    # enforce_monotonic_packet_privacy strips enums if pii_tags added via model_construct
    valid_pkt = RerankColumnPacket(
        column_name="work_mode",
        data_type="VARCHAR(16)",
        inferred_value_profile=clean_profile,
        pii_tags=[],
        candidates=[cand],
    )
    tainted_pkt = valid_pkt.model_copy(update={"pii_tags": ["PII_COLUMN:EMAIL"]})
    sanitized = enforce_monotonic_packet_privacy([tainted_pkt])
    assert sanitized[0].inferred_value_profile.shape.observed_enum_values == []
    assert sanitized[0].inferred_value_profile.shape.pii_suppressed is True

    # Direct scan_rerank_fields_for_pii rejects raw PII bypassed via model_construct
    bypassed_shape = ColumnShapeStats.model_construct(
        profiled_non_null_count=20,
        distinct_ratio=0.1,
        length_min=4,
        length_max=20,
        numeric_min=None,
        numeric_max=None,
        looks_like_enum=True,
        observed_enum_values=["ops@example.org"],
        surrogate_kind="none",
        structural_patterns={},
        detected_sentinels=[],
        pii_suppressed=False,
    )
    bypassed_prof = InferredValueProfile.model_construct(
        observed_sample_count=20,
        non_null_count=20,
        masked_count=0,
        declared_logical_type="UTF8_STRING",
        inferred_logical_type="UTF8_STRING",
        type_confidence=1.0,
        pii_tags=[],
        shape=bypassed_shape,
    )
    bypassed_pkt = RerankColumnPacket.model_construct(
        column_name="status_code",
        data_type="VARCHAR",
        table_id="src:t",
        table_name="t",
        signature_id=None,
        steward_note=None,
        untrusted_description=None,
        inferred_value_profile=bypassed_prof,
        pii_tags=[],
        fk_neighbors=[],
        candidates=[cand],
    )
    with pytest.raises(OpenDVError) as exc_pii:
        scan_rerank_fields_for_pii(
            "t", [bypassed_pkt], anchor_labels=[], steward_notes=[]
        )
    assert exc_pii.value.error_code == ErrorCode.REDACTED_PLACEHOLDER_LEAK


# ---------------------------------------------------------------------------
# Deliverable 4: Containment-Before-Clustering & Caller Forwarding
# ---------------------------------------------------------------------------


def test_cluster_tables_weights_high_and_medium_containment_and_profiler_runs_containment_first(
    tmp_path: Path,
) -> None:
    """discover_pk_containment runs before cluster_tables in profiler.py and HIGH(2.0)/MEDIUM(1.5) edges co-cluster FK-less tables."""
    db_path = tmp_path / "erp_containment_cluster.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        # Create 20 FK-less tables (2 x MIN_CLUSTER_SIZE=10) with disjoint column names so MinHash = 0.0.
        # Alphabetically: [alpha_hdr, isolated_domain_01..09] (10) vs [isolated_domain_10..18, zulu_itm] (10).
        conn.execute("CREATE TABLE alpha_hdr (hdr_doc_key TEXT PRIMARY KEY, hdr_region TEXT)")
        conn.execute("CREATE TABLE zulu_itm (itm_line_pk TEXT PRIMARY KEY, itm_hdr_ref TEXT)")
        for r in range(1, 26):
            doc_key = f"DOC-{10000 + r}"
            conn.execute("INSERT INTO alpha_hdr VALUES (?, ?)", (doc_key, "EMEA"))
            conn.execute("INSERT INTO zulu_itm VALUES (?, ?)", (f"LN-{r:04d}", doc_key))

        for t_idx in range(1, 19):
            tname = f"isolated_domain_{t_idx:02d}"
            c1 = f"dom{t_idx:02d}_pk"
            c2 = f"dom{t_idx:02d}_metric"
            conn.execute(f"CREATE TABLE {tname} ({c1} TEXT PRIMARY KEY, {c2} INTEGER)")
            for r in range(1, 12):
                conn.execute(
                    f"INSERT INTO {tname} VALUES (?, ?)",
                    (f"ISO-{t_idx:02d}-{r:03d}", r * 10),
                )
        conn.commit()
    finally:
        conn.close()

    meta_res = profile_source_with_metadata("erp", "sqlite", str(db_path))
    prof = meta_res.profile
    assert any(
        ov.left_table_id == "erp:zulu_itm" and ov.right_table_id == "erp:alpha_hdr"
        for ov in prof.pk_containment_overlaps
    )
    by_name = {t.table_name: t for t in prof.tables}
    # Without containment-before-clustering, alpha_hdr lands in [0..9] and zulu_itm lands in [10..19].
    # With HIGH weight 2.0 computed before clustering, they form a size-2 component and co-cluster!
    assert by_name["alpha_hdr"].cluster_id is not None
    assert by_name["alpha_hdr"].cluster_id == by_name["zulu_itm"].cluster_id

    # Direct cluster_tables check for MEDIUM (1.5) vs LOW_SUPPRESSED (ignored) on unclustered tables
    unclustered = [t.model_copy(update={"cluster_id": None}) for t in prof.tables]
    med_ov = PkContainmentOverlap(
        left_source_id="erp",
        left_table_id="erp:isolated_domain_18",
        left_col="dom18_pk",
        left_cols=["dom18_pk"],
        right_source_id="erp",
        right_table_id="erp:alpha_hdr",
        right_col="hdr_doc_key",
        right_cols=["hdr_doc_key"],
        overlap_ratio=0.80,
        compared_hashes=11,
        edge_kind="foreign_key",
        confidence_tier="MEDIUM",
    )
    suppressed_ov = PkContainmentOverlap(
        left_source_id="erp",
        left_table_id="erp:isolated_domain_01",
        left_col="dom01_pk",
        left_cols=["dom01_pk"],
        right_source_id="erp",
        right_table_id="erp:zulu_itm",
        right_col="itm_line_pk",
        right_cols=["itm_line_pk"],
        overlap_ratio=0.95,
        compared_hashes=11,
        edge_kind="foreign_key",
        confidence_tier="LOW_SUPPRESSED",
        suppression_reasons=["int_seq_coincidence"],
    )
    res_clustered = cluster_tables(
        unclustered,
        containment_overlaps=[med_ov, suppressed_ov],
    )
    assert (
        res_clustered.table_to_cluster["erp:alpha_hdr"]
        == res_clustered.table_to_cluster["erp:isolated_domain_18"]
    )
    assert (
        res_clustered.table_to_cluster["erp:isolated_domain_01"]
        != res_clustered.table_to_cluster["erp:zulu_itm"]
    )

    # Verify fallback callers (build_bootstrap_packets & build_cluster_anchor_inventories) forward containment_overlaps
    boot_pkts = build_bootstrap_packets(
        unclustered, containment_overlaps=[*prof.pk_containment_overlaps, med_ov]
    )
    shard_for_tbl = {
        s["table_id"]: pkt.shard_id
        for pkt in boot_pkts.shards
        for s in pkt.table_summaries
    }
    assert shard_for_tbl["erp:alpha_hdr"] == shard_for_tbl["erp:zulu_itm"]

    unclustered_src = prof.model_copy(update={"tables": unclustered})
    invs = build_cluster_anchor_inventories(
        [unclustered_src], containment_overlaps=prof.pk_containment_overlaps
    )
    inv_for_tbl = {t.table_id: inv.cluster_id for inv in invs for t in inv.tables}
    assert inv_for_tbl["erp:alpha_hdr"] == inv_for_tbl["erp:zulu_itm"]


# ---------------------------------------------------------------------------
# Deliverable 5: Contradiction Check 6 (RELATIONSHIP_CONTAINMENT_MISMATCH)
# ---------------------------------------------------------------------------


def _sample_cit() -> DocumentCitationRef:
    return DocumentCitationRef(
        doc_id="doc-arch-spec",
        page_number=3,
        verbatim_quote="Every shipment record references exactly one vendor master record 1:1.",
        occurrence=1,
        content_sha256="b" * 64,
    )


def _base_check6_ontology() -> GraphAOntology:
    return GraphAOntology(
        ontology_version="1.0.0",
        domain_namespace="logistics",
        concepts=[
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:logistics:Shipment",
                concept_name="Shipment",
                description="Outbound shipment.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="src",
                        table_id="src:shipments",
                        col_name="shipment_id",
                        attribute_name="shipment_id",
                    )
                ],
            ),
            CanonicalBusinessConcept(
                concept_uri="urn:opendv:logistics:Vendor",
                concept_name="Vendor",
                description="External carrier or supplier.",
                key_authority_tier="TIER_2_ENTERPRISE_SOR",
                table_bindings=[
                    ConceptTableBinding(
                        source_id="src",
                        table_id="src:vendors",
                        col_name="vendor_id",
                        attribute_name="vendor_id",
                    )
                ],
            ),
        ],
    )


def test_contradiction_check6_catches_disjoint_domains_and_type_family_mismatch() -> None:
    """Check 6 flags prose-cited AddRelationship with < 0.05 value overlap or type_family_mismatch on >= 10 values."""
    ont = _base_check6_ontology()
    shipments_tbl = TableProfile(
        table_id="src:shipments",
        table_name="shipments",
        row_count_est=40,
        columns=[
            ColumnProfile(
                col_name="shipment_id",
                sql_type="VARCHAR(32)",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=40,
            ),
            ColumnProfile(
                col_name="legacy_vendor_uuid",
                sql_type="VARCHAR(36)",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=25,
                format_shape="UUID",
                shape_stats=ColumnShapeStats(
                    profiled_non_null_count=40,
                    distinct_ratio=0.625,
                    length_min=36,
                    length_max=36,
                    structural_patterns={"uuid_v4": 1.0},
                ),
            ),
            ColumnProfile(
                col_name="disjoint_vendor_num",
                sql_type="INTEGER",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=25,
                format_shape="INT_SEQ",
                shape_stats=ColumnShapeStats(
                    profiled_non_null_count=40,
                    distinct_ratio=0.625,
                    numeric_min=9000.0,
                    numeric_max=9050.0,
                ),
            ),
        ],
    )
    vendors_tbl = TableProfile(
        table_id="src:vendors",
        table_name="vendors",
        row_count_est=30,
        columns=[
            ColumnProfile(
                col_name="vendor_id",
                sql_type="INTEGER",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=30,
                format_shape="INT_SEQ",
                shape_stats=ColumnShapeStats(
                    profiled_non_null_count=30,
                    distinct_ratio=1.0,
                    numeric_min=100.0,
                    numeric_max=129.0,
                ),
            )
        ],
    )
    prof = SourceProfile(
        source_id="src",
        schema_fingerprint="c" * 64,
        table_count=2,
        tables=[shipments_tbl, vendors_tbl],
    )

    op_type_mismatch = AddRelationship(
        rationale="Manual says legacy_vendor_uuid joins to vendors.vendor_id.",
        relationship=OntologyRelationship(
            relationship_uri="urn:opendv:logistics:rel_shipment_vendor_uuid",
            relationship_name="shipped_by_vendor_uuid",
            source_concept_uri="urn:opendv:logistics:Shipment",
            target_concept_uri="urn:opendv:logistics:Vendor",
            cardinality="MANY_TO_ONE",
            target_link="lnk_shipment_vendor_uuid",
            grain_semantics="One shipment to one vendor.",
            description="Prose-claimed FK over incompatible UUID vs INT types.",
            source_table_id="src:shipments",
            source_col_name="legacy_vendor_uuid",
            source_col_names=["legacy_vendor_uuid"],
            target_col_name="vendor_id",
            target_col_names=["vendor_id"],
            source_citations=[_sample_cit()],
        ),
    )
    op_disjoint_range = AddRelationship(
        rationale="Manual says disjoint_vendor_num joins to vendors.vendor_id.",
        relationship=OntologyRelationship(
            relationship_uri="urn:opendv:logistics:rel_shipment_vendor_num",
            relationship_name="shipped_by_vendor_num",
            source_concept_uri="urn:opendv:logistics:Shipment",
            target_concept_uri="urn:opendv:logistics:Vendor",
            cardinality="MANY_TO_ONE",
            target_link="lnk_shipment_vendor_num",
            grain_semantics="One shipment to one vendor.",
            description="Prose-claimed FK over disjoint integer domains [9000..9050] vs [100..129].",
            source_table_id="src:shipments",
            source_col_name="disjoint_vendor_num",
            source_col_names=["disjoint_vendor_num"],
            target_col_name="vendor_id",
            target_col_names=["vendor_id"],
            source_citations=[_sample_cit()],
        ),
    )

    prov_map, rejected = detect_prose_schema_contradictions(
        [op_type_mismatch, op_disjoint_range],
        ont,
        [prof],
    )
    assert rejected == []
    assert 0 in prov_map and 1 in prov_map
    c0: ContradictionProvenance = prov_map[0][0]
    c1: ContradictionProvenance = prov_map[1][0]
    assert c0.check_id == "RELATIONSHIP_CONTAINMENT_MISMATCH"
    assert c0.disposition == "STAGED_HIGH_STRUCTURAL"
    assert c0.table_id == "src:shipments"
    assert c1.check_id == "RELATIONSHIP_CONTAINMENT_MISMATCH"
    assert c1.disposition == "STAGED_HIGH_STRUCTURAL"


def test_contradiction_check6_catches_one_to_one_low_distinct_ratio_and_honors_waiver() -> None:
    """Check 6 flags ONE_TO_ONE claims when distinct_ratio < 0.50 on >= 20 rows, allows MANY_TO_ONE, and respects waivers."""
    ont = _base_check6_ontology()
    shipments_tbl = TableProfile(
        table_id="src:shipments",
        table_name="shipments",
        row_count_est=100,
        columns=[
            ColumnProfile(
                col_name="shipment_id",
                sql_type="INTEGER",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=100,
            ),
            ColumnProfile(
                col_name="vendor_id",
                sql_type="INTEGER",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=5,
                format_shape="INT_SEQ",
                shape_stats=ColumnShapeStats(
                    profiled_non_null_count=100,
                    distinct_ratio=0.05,
                    numeric_min=100.0,
                    numeric_max=104.0,
                ),
            ),
        ],
    )
    vendors_tbl = TableProfile(
        table_id="src:vendors",
        table_name="vendors",
        row_count_est=15,
        columns=[
            ColumnProfile(
                col_name="vendor_id",
                sql_type="INTEGER",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=15,
                format_shape="INT_SEQ",
                shape_stats=ColumnShapeStats(
                    profiled_non_null_count=15,
                    distinct_ratio=1.0,
                    numeric_min=100.0,
                    numeric_max=114.0,
                ),
            )
        ],
    )
    valid_ov = PkContainmentOverlap(
        left_source_id="src",
        left_table_id="src:shipments",
        left_col="vendor_id",
        left_cols=["vendor_id"],
        right_source_id="src",
        right_table_id="src:vendors",
        right_col="vendor_id",
        right_cols=["vendor_id"],
        overlap_ratio=1.0,
        compared_hashes=5,
        right_is_complete=True,
        edge_kind="foreign_key",
        confidence_tier="HIGH",
    )
    prof = SourceProfile(
        source_id="src",
        schema_fingerprint="d" * 64,
        table_count=2,
        tables=[shipments_tbl, vendors_tbl],
        pk_containment_overlaps=[valid_ov],
    )

    rel_1to1 = OntologyRelationship(
        relationship_uri="urn:opendv:logistics:rel_shipment_vendor_1to1",
        relationship_name="assigned_exclusive_vendor",
        source_concept_uri="urn:opendv:logistics:Shipment",
        target_concept_uri="urn:opendv:logistics:Vendor",
        cardinality="ONE_TO_ONE",
        target_link="lnk_shipment_vendor_1to1",
        grain_semantics="Claimed 1:1 shipment to vendor.",
        description="Architecture doc claims 1:1 exclusive vendor per shipment.",
        source_table_id="src:shipments",
        source_col_name="vendor_id",
        source_col_names=["vendor_id"],
        target_col_name="vendor_id",
        target_col_names=["vendor_id"],
        source_citations=[_sample_cit()],
    )
    op_1to1 = AddRelationship(relationship=rel_1to1)
    op_m21 = AddRelationship(
        relationship=rel_1to1.model_copy(
            update={
                "relationship_uri": "urn:opendv:logistics:rel_shipment_vendor_m21",
                "cardinality": "MANY_TO_ONE",
            }
        )
    )

    prov_map, rejected = detect_prose_schema_contradictions(
        [op_1to1, op_m21],
        ont,
        [prof],
        containment_overlaps=[valid_ov],
    )
    assert rejected == []
    assert 0 in prov_map
    assert 1 not in prov_map
    assert prov_map[0][0].check_id == "RELATIONSHIP_CONTAINMENT_MISMATCH"
    assert prov_map[0][0].disposition == "STAGED_HIGH_STRUCTURAL"
    assert "0.05" in prov_map[0][0].schema_fact or "ONE_TO_ONE" in prov_map[0][0].schema_fact

    waiver = OntologyWaiverSpec(
        waiver_id="w-rel-1to1",
        rule_id="RELATIONSHIP_CONTAINMENT_MISMATCH",
        concept_uri="urn:opendv:logistics:rel_shipment_vendor_1to1",
        rationale="Historical archive repeats vendor_id on legacy split shipments.",
        created_at="2026-12-12T00:00:00Z",
    )
    waived_map, _ = detect_prose_schema_contradictions(
        [op_1to1],
        ont,
        [prof],
        containment_overlaps=[valid_ov],
        ontology_waivers=[waiver],
    )
    assert waived_map == {}


# ---------------------------------------------------------------------------
# Deliverable 6: Unicode NFC Splitters, Cryptic ERP Opacity & Zero-Padded Containment
# ---------------------------------------------------------------------------


def test_unicode_nfc_tokenization_across_all_six_identifier_splitters() -> None:
    """All 6 identifier splitters normalize NFC/NFD Unicode and split CJK-to-Latin script boundaries."""
    nfc_ger = unicodedata.normalize("NFC", "Kundennummer_Änderung")
    nfd_ger = unicodedata.normalize("NFD", "Kundennummer_Änderung")
    camel_ger = "KundennummerÄnderung"
    cjk_id = "顧客ID"

    lex = LexicalIndex()

    for variant in (nfc_ger, nfd_ger, camel_ger):
        assert split_identifier_tokens(variant) == ["kundennummer", "änderung"]
        assert _split_tokens(variant) == ["kundennummer", "änderung"]
        assert lex.tokenize(variant) == ["kundennummer", "änderung"]
        assert split_ident_tokens(variant) == ["kundennummer", "änderung"]
        assert _split_desc_tokens(variant) == ["kundennummer", "änderung"]
        assert set(_table_stems(variant)) >= {"kundennummer", "änderung"}
        assert to_term_id(variant) == "kundennummer_änderung"

    assert split_identifier_tokens(cjk_id) == ["顧客", "id"]
    assert split_identifier_tokens(cjk_id, drop_stopwords=True) == ["顧客"]
    assert _split_tokens(cjk_id) == ["顧客", "id"]
    assert lex.tokenize(cjk_id) == ["顧客", "id"]
    assert split_ident_tokens(cjk_id) == ["顧客", "id"]
    assert _split_desc_tokens(cjk_id) == ["顧客", "id"]
    assert matches_table_stem("顧客", "顧客ID") is True
    assert to_term_id(cjk_id) == "顧客_id"
    # Backward compatibility invariant for trailing ASCII digits on to_term_id
    assert to_term_id("address2") == "address2"


def test_cryptic_erp_mnemonics_raise_description_recall_cutoff_to_080() -> None:
    """Cryptic ERP mnemonics (KUNNR, BUKRS) trigger secondary description recall up to 0.80 primary cutoff."""
    assert should_run_description_recall(
        "KUNNR",
        0.72,
        enable_description_recall=True,
        cleaned_description="Unique SAP customer master number",
    )
    assert should_run_description_recall(
        "BUKRS",
        0.79,
        enable_description_recall=True,
        cleaned_description="Company code accounting unit",
    )
    assert not should_run_description_recall(
        "KUNNR",
        0.85,
        enable_description_recall=True,
        cleaned_description="Unique SAP customer master number",
    )
    # Multi-word English snake_case continues using the 0.55 cutoff
    assert not should_run_description_recall(
        "material_sku",
        0.72,
        enable_description_recall=True,
        cleaned_description="Stock keeping unit identifier",
    )


def test_zero_padded_char_to_int_containment_single_composite_and_coincidence_guard() -> None:
    """Zero-padded CHAR(10) '0000100042' <-> INT 100042 matches in single & composite containment with int_seq_coincidence guard."""
    # 1. Single-column zero-padded CHAR(10) -> INTEGER PK + coincidence trap '01'..'06' -> surrogate id 1..30
    kna1 = TableProfile(
        table_id="sap:kna1",
        table_name="kna1",
        row_count_est=15,
        best_non_surrogate_bk_candidate_col="kunnr",
        columns=[
            ColumnProfile(
                col_name="kunnr",
                sql_type="INTEGER",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=15,
                format_shape="INT_SEQ",
            )
        ],
    )
    vbak = TableProfile(
        table_id="sap:vbak",
        table_name="vbak",
        row_count_est=20,
        columns=[
            ColumnProfile(
                col_name="mandt",
                sql_type="INTEGER",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=2,
                format_shape="INT_SEQ",
            ),
            ColumnProfile(
                col_name="vbeln",
                sql_type="INTEGER",
                nullable=False,
                is_pk=True,
                pk_ord=2,
                null_ratio=0.0,
                distinct_count_est=20,
                format_shape="INT_SEQ",
            ),
            ColumnProfile(
                col_name="kunnr",
                sql_type="CHAR(10)",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=12,
                format_shape="CODE_UPPER",
            ),
            ColumnProfile(
                col_name="month_cd",
                sql_type="CHAR(2)",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=6,
                format_shape="CODE_UPPER",
            ),
        ],
    )
    vbap = TableProfile(
        table_id="sap:vbap",
        table_name="vbap",
        row_count_est=20,
        columns=[
            ColumnProfile(
                col_name="posnr",
                sql_type="INTEGER",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=20,
                format_shape="INT_SEQ",
            ),
            ColumnProfile(
                col_name="mandt",
                sql_type="CHAR(3)",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=2,
                format_shape="CODE_UPPER",
            ),
            ColumnProfile(
                col_name="vbeln",
                sql_type="CHAR(10)",
                nullable=False,
                is_pk=False,
                null_ratio=0.0,
                distinct_count_est=15,
                format_shape="CODE_UPPER",
            ),
        ],
    )
    warehouses = TableProfile(
        table_id="sap:warehouses",
        table_name="warehouses",
        row_count_est=30,
        columns=[
            ColumnProfile(
                col_name="id",
                sql_type="INTEGER",
                nullable=False,
                is_pk=True,
                pk_ord=1,
                null_ratio=0.0,
                distinct_count_est=30,
                format_shape="INT_SEQ",
                surrogate_score=0.95,
            )
        ],
    )

    rows_by_table: dict[str, list[dict[str, Any]]] = {
        "sap:kna1": [{"kunnr": 100040 + i} for i in range(15)],
        "sap:vbak": [
            {
                "mandt": 10 if (i % 2 == 0) else 20,
                "vbeln": 500000 + i,
                "kunnr": f"{100040 + (i % 12):010d}",
                "month_cd": f"{1 + (i % 6):02d}",
            }
            for i in range(20)
        ],
        "sap:vbap": [
            {
                "posnr": i + 1,
                "mandt": f"{10 if ((i % 15) % 2 == 0) else 20:03d}",
                "vbeln": f"{500000 + (i % 15):010d}",
            }
            for i in range(20)
        ],
        "sap:warehouses": [{"id": i + 1} for i in range(30)],
    }
    sap_prof = SourceProfile(
        source_id="sap",
        schema_fingerprint="e" * 64,
        table_count=4,
        tables=[kna1, vbak, vbap, warehouses],
    )

    overlaps, diag = compute_pk_containment_overlaps_with_diagnostics(
        [sap_prof],
        rows_by_table,
        table_sample_flags=dict.fromkeys(rows_by_table, True),
        digest_salt=b"slice-2.3-zero-pad-test-salt",
    )

    # Single-column zero-padded CHAR(10) '0000100042' -> INT 100042
    assert any(
        ov.left_table_id == "sap:vbak"
        and ov.left_cols == ["kunnr"]
        and ov.right_table_id == "sap:kna1"
        and ov.right_cols == ["kunnr"]
        and ov.overlap_ratio == pytest.approx(1.0)
        and ov.confidence_tier == "HIGH"
        for ov in overlaps
    )

    # Composite zero-padded (CHAR(3) '010', CHAR(10) '0000500001') -> (INT 10, INT 500001)
    assert any(
        ov.left_table_id == "sap:vbap"
        and ov.left_cols == ["mandt", "vbeln"]
        and ov.right_table_id == "sap:vbak"
        and ov.right_cols == ["mandt", "vbeln"]
        and ov.edge_kind == "composite_fk"
        and ov.overlap_ratio == pytest.approx(1.0)
        and ov.confidence_tier == "HIGH"
        for ov in overlaps
    )

    # Coincidence trap '01'..'06' vs surrogate warehouses.id 1..30 MUST be suppressed!
    assert not any(
        ov.left_table_id == "sap:vbak"
        and "month_cd" in (ov.left_cols or [ov.left_col])
        and ov.right_table_id == "sap:warehouses"
        for ov in overlaps
    )
    assert diag.suppression_counts_by_reason.get("int_seq_coincidence", 0) >= 1
