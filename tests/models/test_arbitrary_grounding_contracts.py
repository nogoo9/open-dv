"""Phase 1 Layer-1 contract tests for arbitrary-domain grounding, descriptions, and glossary DTOs."""

from __future__ import annotations

import json
from decimal import Decimal

import jsonschema
import pytest
from pydantic import ValidationError

import opendv.models as models_pkg
from opendv.models import (
    GLOSSARY_AUDIT_EVENT_TYPES,
    CachedTableSample,
    DomainMode,
    GlossaryApproveReq,
    GlossaryApproveResp,
    GlossaryBootstrapReq,
    GlossaryConfirmReq,
    GlossaryRejectReq,
    GroundingRequest,
    HttpOntologyGroundReq,
    OntologyGroundReq,
    OntologyRelationship,
    PkContainmentOverlap,
    ProfileBundle,
    ProjectInitReq,
    ProjectSettingsPatchReq,
    ProjectSettingsSnapshot,
    SourceAttachReq,
)
from opendv.models.events import GroundingReceipt
from opendv.models.grounding import (
    CandidateMapping,
    ColumnEvidence,
    ConfidenceInterval,
    GroundingPolicy,
    OriginKind,
    SemanticContext,
    TableAnchorCandidate,
    TableEvidence,
)
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryCoverageStats,
    GlossaryDocument,
    GlossaryDraftBundle,
    GlossaryPatchOp,
    GlossaryPatchProposal,
    GlossaryTermSpec,
    PinnedGlossaryRevision,
    RawDescriptionEntry,
    SidecarMatchReport,
)
from opendv.models.grounding_packets import (
    BootstrapDraftOutput,
    BootstrapShardColumn,
    BootstrapTermItem,
    ClusterContextShardResp,
    ContainmentDiagnostics,
    GlossaryBootstrapPacket,
    GlossaryBootstrapPacketBundle,
    MultiTableRerankBatch,
    RerankPacketBundle,
    RerankResultBundle,
)
from opendv.models.grounding_spi import (
    KnowledgeSourceMetadata,
    RecallHit,
    RerankCandidateSummary,
    RerankColumnPacket,
    TableRerankAssignment,
    TableRerankResult,
)
from opendv.models.sources import ColumnShapeStats


def _sample_inferred_profile() -> dict[str, object]:
    return {
        "observed_sample_count": 20,
        "non_null_count": 20,
        "masked_count": 0,
        "declared_logical_type": "UTF8_STRING",
        "inferred_logical_type": "UTF8_STRING",
        "type_confidence": 1.0,
        "pii_tags": [],
        "shape": ColumnShapeStats(
            profiled_non_null_count=20,
            distinct_ratio=0.25,
            observed_enum_values=[],
            pii_suppressed=False,
        ).model_dump(),
    }


def _coverage_stats() -> GlossaryCoverageStats:
    return GlossaryCoverageStats(
        total_tables=4,
        total_columns=24,
        anchored_tables_pct=75.0,
        covered_columns_pct=83.3,
        high_conf_fks_wired=2,
        composite_fks_wired=1,
        self_hierarchies_wired=1,
        ap12_tables_detected=1,
    )


def test_models_init_exports_and_d16_isolation() -> None:
    expected_public = (
        "DomainMode",
        "GLOSSARY_AUDIT_EVENT_TYPES",
        "GlossaryApproveReq",
        "GlossaryApproveResp",
        "GlossaryBootstrapReq",
        "GlossaryConfirmReq",
        "GlossaryRejectReq",
        "HttpOntologyGroundReq",
    )
    for name in expected_public:
        assert hasattr(models_pkg, name), f"Missing public export {name}"

    excluded_internal = (
        "GlossaryDocument",
        "GlossaryTermSpec",
        "CatalogDescriptionBundle",
        "PinnedGlossaryRevision",
        "GlossaryDraftBundle",
        "BootstrapDraftOutput",
        "BootstrapTermItem",
        "ContainmentDiagnostics",
        "ClusterContextShardResp",
        "MultiTableRerankBatch",
        "RerankPacketBundle",
        "RerankResultBundle",
        "TableRerankResult",
        "RecallHit",
    )
    for name in excluded_internal:
        assert not hasattr(models_pkg, name), f"{name} must stay excluded from models.__init__"


def test_grounding_ext_glossary_and_description_contracts() -> None:
    term = GlossaryTermSpec(
        label="Account Owner",
        definition="Customer party acting as primary owner of an account.",
        aliases=["acct_owner"],
        kind="party_role",
        domain_entity="Account",
        expected_type="string",
        played_by="Customer",
        role="OwnerRole",
    )
    doc = GlossaryDocument(version=1, terms={"account_owner": term})
    assert doc.terms["account_owner"].played_by == "Customer"
    assert doc.terms["account_owner"].role == "OwnerRole"

    for new_kind in ("party_role", "agreement", "temporal", "quantity_measure"):
        t = GlossaryTermSpec(label="T", definition="D", kind=new_kind)
        assert t.kind == new_kind

    with pytest.raises(ValidationError):
        GlossaryDocument(version=1, terms={})

    # RawDescriptionEntry character bounds: <= 512 for column, <= 1024 for table
    col_entry = RawDescriptionEntry(
        source_id="src_1",
        table_id="orders",
        column_name="order_id",
        raw_text="x" * 512,
        origin="catalog_comment",
        origin_locator="duckdb:orders.order_id",
        pii_spans_stripped=1,
    )
    assert len(col_entry.raw_text) == 512
    with pytest.raises(ValidationError):
        RawDescriptionEntry(
            source_id="src_1",
            table_id="orders",
            column_name="order_id",
            raw_text="x" * 513,
            origin="catalog_comment",
            origin_locator="duckdb:orders.order_id",
        )

    tbl_entry = RawDescriptionEntry(
        source_id="src_1",
        table_id="orders",
        column_name=None,
        raw_text="y" * 1024,
        origin="sidecar_xlsx",
        origin_locator="dict.xlsx!Tables:R2",
    )
    assert len(tbl_entry.raw_text) == 1024
    with pytest.raises(ValidationError):
        RawDescriptionEntry(
            source_id="src_1",
            table_id="orders",
            column_name=None,
            raw_text="y" * 1025,
            origin="sidecar_md",
            origin_locator="dict.md#line-4",
        )

    report = SidecarMatchReport(
        matched_tables=3,
        matched_columns=15,
        unmatched_total=2,
        ambiguous_total=1,
        unmatched_sidecar_entries=["legacy_a", "legacy_b"],
        ambiguous_table_matches=["orders"],
        parse_warnings=["duplicate row concatenated"],
        coverage_pct=88.5,
    )
    bundle = CatalogDescriptionBundle(
        bundle_sha256="a" * 64,
        entries=[col_entry, tbl_entry],
        sidecar_report=report,
    )
    assert CatalogDescriptionBundle.model_validate_json(bundle.model_dump_json()) == bundle

    with pytest.raises(ValidationError):
        SidecarMatchReport(unmatched_sidecar_entries=[f"e{i}" for i in range(101)])

    # GlossaryPatchOp discriminator checks
    op_add = GlossaryPatchOp(op="add_term", term_id="shipment", term_spec=term)
    op_alias = GlossaryPatchOp(op="add_alias", term_id="shipment", aliases=["ship_dt"])
    op_vals = GlossaryPatchOp(op="add_allowed_values", term_id="status", allowed_values=["OPEN"])
    assert op_add.op == "add_term"
    assert op_alias.aliases == ["ship_dt"]
    assert op_vals.allowed_values == ["OPEN"]

    with pytest.raises(ValidationError):
        GlossaryPatchOp(op="add_term", term_id="shipment")
    with pytest.raises(ValidationError):
        GlossaryPatchOp(op="add_alias", term_id="shipment", aliases=[])
    with pytest.raises(ValidationError):
        GlossaryPatchOp(op="add_alias", term_id="shipment", aliases=["x"], term_spec=term)
    with pytest.raises(ValidationError):
        GlossaryPatchOp(op="add_allowed_values", term_id="status", allowed_values=[])

    pinned = PinnedGlossaryRevision(
        rev_key="v0001",
        glossary_sha256="b" * 64,
        approved_by="steward",
        approved_at_utc="2026-11-28T00:00:00Z",
        yaml_text="version: 1\nterms: {}\n",
        term_count=1,
    )
    assert pinned.provenance == "local_steward_pinned"

    draft = GlossaryDraftBundle(
        draft_sha256="c" * 64,
        approval_status="PENDING_STEWARD_APPROVAL",
        source_profile_fingerprints={"src_1": "d" * 64},
        draft_glossary_yaml="version: 1\n",
        coverage_preview=_coverage_stats(),
    )
    patch = GlossaryPatchProposal(
        patch_sha256="e" * 64,
        base_glossary_sha256="b" * 64,
        approval_status="PENDING_STEWARD_APPROVAL",
        operations=[op_add, op_alias, op_vals],
        coverage_preview=_coverage_stats(),
    )
    assert GlossaryDraftBundle.model_validate_json(draft.model_dump_json()) == draft
    assert GlossaryPatchProposal.model_validate_json(patch.model_dump_json()) == patch


def test_bootstrap_draft_output_schema_under_4kb_without_dict_maps() -> None:
    schema = BootstrapDraftOutput.model_json_schema()
    compact = json.dumps(schema, separators=(",", ":"))
    assert len(compact) < 4096, f"BootstrapDraftOutput schema too large: {len(compact)} bytes"
    assert schema.get("additionalProperties") is False
    item_def = schema["$defs"]["BootstrapTermItem"]
    assert item_def.get("additionalProperties") is False
    assert "MapType" not in schema.get("$defs", {})

    # Ensure zero dict-map schemas (object properties with additionalProperties as a schema dict)
    for def_schema in [schema, *schema.get("$defs", {}).values()]:
        assert not isinstance(def_schema.get("additionalProperties"), dict)

    valid_payload = {
        "terms": [
            {
                "term_id": "account_owner",
                "label": "Account Owner",
                "definition": "Primary owner role.",
                "kind": "party_role",
                "played_by": "Customer",
                "role": "OwnerRole",
            }
        ]
    }
    jsonschema.validate(valid_payload, schema)
    jsonschema.validate({"terms": []}, schema)

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {
                "terms": [
                    {
                        "term_id": "x",
                        "label": "X",
                        "definition": "D",
                        "unexpected": 1,
                    }
                ]
            },
            schema,
        )

    parsed = BootstrapDraftOutput(
        terms=[BootstrapTermItem(term_id="x", label="X", definition="Def")]
    )
    assert len(parsed.terms) == 1


def test_packet_dtos_roundtrip() -> None:
    overlap = PkContainmentOverlap(
        left_source_id="s1",
        left_table_id="orders",
        left_col="customer_id",
        right_source_id="s1",
        right_table_id="customers",
        right_col="customer_id",
        overlap_ratio=1.0,
        compared_hashes=50,
        edge_scope="intra_source",
        edge_kind="foreign_key",
        left_cols=["tenant_id", "customer_id"],
        right_cols=["tenant_id", "customer_id"],
        confidence_tier="HIGH",
    )
    shard = GlossaryBootstrapPacket(
        packet_sha256="a" * 64,
        shard_id="c0_s0",
        total_shards=1,
        mode="cold_start",
        deduplicated_signatures=[
            BootstrapShardColumn(
                table_id="orders",
                table_name="orders",
                signature_hash="sig_1",
                sample_col_names=["customer_id"],
                sql_type="INTEGER",
                nullable=False,
                is_pk=False,
                cleaned_description="Customer FK",
                containment_targets=["customers.customer_id"],
            )
        ],
        table_summaries=[{"table_id": "orders", "summary": "Order header"}],
        containment_edges=[overlap],
    )
    pkt_bundle = GlossaryBootstrapPacketBundle(packet_bundle_sha256="b" * 64, shards=[shard])
    assert GlossaryBootstrapPacketBundle.model_validate_json(pkt_bundle.model_dump_json()) == pkt_bundle

    rerank_pkt = RerankColumnPacket(
        column_name="matnr",
        data_type="VARCHAR",
        table_id="orders",
        table_name="orders",
        signature_id="sig_matnr",
        untrusted_description="Material number from ERP.",
        inferred_value_profile=_sample_inferred_profile(),  # type: ignore[arg-type]
        candidates=[
            RerankCandidateSummary(
                index=0,
                label="Material",
                entry_kind="glossary_term",
                definition="Material master item.",
                prior_score=0.58,
            )
        ],
    )
    batch = MultiTableRerankBatch(
        batch_id="b0",
        packets=[rerank_pkt],
        table_anchors_by_id={"orders": ["Order"]},
        signature_fanout={"sig_matnr": [("orders", "matnr"), ("lines", "matnr")]},
    )
    rerank_bundle = RerankPacketBundle(
        request_sha256="c" * 64,
        knowledge_source_sha256="d" * 64,
        batches=[batch],
    )
    assert RerankPacketBundle.model_validate_json(rerank_bundle.model_dump_json()) == rerank_bundle

    res_bundle = RerankResultBundle(
        request_sha256="c" * 64,
        knowledge_source_sha256="d" * 64,
        batch_results={
            "b0": TableRerankResult(
                assignments=[
                    TableRerankAssignment(
                        column_name="matnr",
                        table_id="orders",
                        table_name="orders",
                        signature_id="sig_matnr",
                        selected_index=0,
                        confidence=0.88,
                    )
                ]
            )
        },
    )
    assert RerankResultBundle.model_validate_json(res_bundle.model_dump_json()) == res_bundle

    diag = ContainmentDiagnostics(
        suppressed_pairs=[overlap],
        suppression_counts_by_reason={"int_seq_coincidence": 2},
        pii_asymmetry_pairs=["orders.email_ref->customers.email"],
        sampled_mismatch_pairs=["claims.dx_cd->d_icd_diagnoses.icd_code"],
        target_digests_tables_capped=1,
    )
    cluster_resp = ClusterContextShardResp(
        cluster_id="c0",
        descriptions_by_table={"orders": {"matnr": "Material number"}},
        sidecar_summary=SidecarMatchReport(matched_tables=1, matched_columns=1, coverage_pct=100.0),
        containment_overlaps=[overlap],
        suppression_counts={"int_seq_coincidence": 2},
    )
    assert ClusterContextShardResp.model_validate_json(cluster_resp.model_dump_json()) == cluster_resp
    assert ContainmentDiagnostics.model_validate_json(diag.model_dump_json()) == diag


def test_grounding_and_spi_extensions_and_rerank_schema() -> None:
    overlap = PkContainmentOverlap(
        left_source_id="s1",
        left_table_id="t1",
        left_col="c1",
        right_source_id="s1",
        right_table_id="t2",
        right_col="id",
        overlap_ratio=0.95,
        compared_hashes=20,
    )
    col = ColumnEvidence(
        column_name="matnr",
        data_type="VARCHAR",
        catalog_description="Material key",
        sidecar_description="ERP material identifier",
    )
    assert col.catalog_description == "Material key"
    assert col.sidecar_description == "ERP material identifier"
    with pytest.raises(ValidationError):
        ColumnEvidence(
            column_name="matnr",
            data_type="VARCHAR",
            containment_hints=[overlap],  # type: ignore[call-arg]
        )

    tbl = TableEvidence(
        table_name="orders",
        columns=[col],
        catalog_description="Orders table",
        sidecar_description="Header orders",
        containment_hints=[overlap, overlap, overlap, overlap],
    )
    assert len(tbl.containment_hints) == 4
    assert GroundingPolicy().enable_description_recall is True

    # GroundingRequest lifted to 1000 / 20000
    many_tables = [TableEvidence(table_name=f"t_{i}", columns=[col]) for i in range(60)]
    g_req = GroundingRequest(tables=many_tables)
    assert g_req.max_tables == 1000
    assert g_req.max_columns == 20000
    with pytest.raises(ValidationError):
        GroundingRequest(
            tables=[TableEvidence(table_name=f"t_{i}", columns=[]) for i in range(1001)]
        )
    with pytest.raises(ValidationError):
        GroundingRequest(
            tables=[
                TableEvidence(
                    table_name="wide",
                    columns=[ColumnEvidence(column_name=f"c_{i}", data_type="INT") for i in range(20001)],
                )
            ]
        )

    # OntologyGroundReq "auto" default and source rules
    og_auto_req = OntologyGroundReq(request=GroundingRequest(tables=[tbl]))
    assert og_auto_req.knowledge_source == "auto"
    og_auto_proj = OntologyGroundReq(project_id="proj-1")
    assert og_auto_proj.knowledge_source == "auto"
    og_glossary_proj = OntologyGroundReq(project_id="proj-1", knowledge_source="glossary")
    assert og_glossary_proj.glossary_path is None

    with pytest.raises(ValidationError):
        OntologyGroundReq(request=GroundingRequest(tables=[tbl]), knowledge_source="glossary")
    with pytest.raises(ValidationError):
        OntologyGroundReq(project_id="proj-1", knowledge_source="glossary", glossary_path="   ")
    with pytest.raises(ValidationError):
        OntologyGroundReq(project_id="proj-1", knowledge_source="fibo", glossary_path="g.yaml")
    with pytest.raises(ValidationError):
        OntologyGroundReq(
            project_id="proj-1",
            knowledge_source="auto",
            fibo_pack="fibo-v2",
            glossary_path="g.yaml",
        )

    # OriginKind across all 4 Layer-1 sites
    draft_origin: OriginKind = "draft_glossary"
    ci = ConfidenceInterval(
        point=0.7,
        lower=0.5,
        upper=0.85,
        level=0.9,
        calibration_mode="analytic_logit_normal",
    )
    cand = CandidateMapping(
        rank=1,
        entry_id="urn:g:1",
        label="Order",
        entry_kind="glossary_term",
        origin_kind=draft_origin,
        confidence=ci,
        suggested_predicate="skos:closeMatch",
        semantic_context=SemanticContext(),
    )
    anchor = TableAnchorCandidate(
        entry_id="urn:g:1",
        label="Order",
        archetype="entity",
        origin_kind=draft_origin,
        confidence=0.7,
        suggested_predicate="skos:closeMatch",
    )
    meta = KnowledgeSourceMetadata(
        source_id="draft",
        version="0.1",
        sha256="a" * 64,
        anchor_entry_kinds=frozenset({"glossary_term"}),
        origin_kind=draft_origin,
    )
    hit = RecallHit(
        entry_id="urn:g:1",
        label="Order",
        entry_kind="glossary_term",
        raw_score=Decimal("0.7000"),
        origin_source_id="draft",
        origin_kind=draft_origin,
    )
    assert cand.origin_kind == anchor.origin_kind == meta.origin_kind == hit.origin_kind == "draft_glossary"

    # TableRerankResult compact JSON schema <= 4096 with new optional properties
    rerank_schema = TableRerankResult.model_json_schema()
    compact = json.dumps(rerank_schema, separators=(",", ":"))
    assert len(compact) <= 4096, f"TableRerankResult schema too large: {len(compact)} bytes"
    for def_name in ("SelectedTableRerankAssignment", "AbstainedTableRerankAssignment"):
        defn = rerank_schema["$defs"][def_name]
        assert defn["additionalProperties"] is False
        assert defn["required"] == ["column_name", "selected_index", "abstain", "confidence"]
        for prop_name in ("table_id", "table_name", "signature_id"):
            assert prop_name in defn["properties"]

    jsonschema.validate(
        {
            "assignments": [
                {
                    "column_name": "matnr",
                    "table_id": "orders",
                    "table_name": "orders",
                    "signature_id": "sig_1",
                    "selected_index": 0,
                    "abstain": False,
                    "confidence": 0.9,
                }
            ]
        },
        rerank_schema,
    )


def test_events_project_ontology_and_modeling_preferences_extensions() -> None:
    expected_audit_events = frozenset(
        {
            "GLOSSARY_DRAFT_GENERATED",
            "GLOSSARY_PATCH_PROPOSED",
            "GLOSSARY_PINNED",
            "GLOSSARY_DRAFT_REJECTED",
            "GLOSSARY_IMPORT_CONFIRMED",
        }
    )
    assert expected_audit_events == GLOSSARY_AUDIT_EVENT_TYPES

    receipt_default = GroundingReceipt(
        target_kind="column",
        table_id="orders",
        source_column="cust_id",
        schema_fingerprint="f" * 64,
        standard_uri="urn:g:cust",
        reference_pack_id="glossary",
        reference_pack_sha256="a" * 64,
        confidence=Decimal("0.9000"),
        mapping_type="skos:exactMatch",
    )
    assert receipt_default.knowledge_source_kind == "fibo"
    receipt_glossary = GroundingReceipt(
        target_kind="table_anchor",
        table_id="orders",
        schema_fingerprint="f" * 64,
        standard_uri="urn:g:order",
        reference_pack_id="glossary",
        reference_pack_sha256="a" * 64,
        confidence=Decimal("0.8500"),
        mapping_type="skos:closeMatch",
        knowledge_source_kind="pinned_glossary",
    )
    assert receipt_glossary.knowledge_source_kind == "pinned_glossary"
    with pytest.raises(ValidationError):
        GroundingReceipt(
            target_kind="table_anchor",
            table_id="orders",
            schema_fingerprint="f" * 64,
            standard_uri="urn:g:order",
            reference_pack_id="glossary",
            reference_pack_sha256="a" * 64,
            confidence=Decimal("0.8500"),
            mapping_type="skos:closeMatch",
            knowledge_source_kind="draft_glossary",  # type: ignore[arg-type]
        )

    # domain_mode in ProjectSettingsSnapshot and ProjectSettingsPatchReq
    snap = ProjectSettingsSnapshot()
    assert snap.domain_mode == "fibo"
    mode: DomainMode = "arbitrary"
    snap_arb = ProjectSettingsSnapshot(domain_mode=mode)
    assert snap_arb.domain_mode == "arbitrary"

    patch_ok = ProjectSettingsPatchReq.model_validate({"domain_mode": "glossary"})
    assert patch_ok.domain_mode == "glossary"
    with pytest.raises(ValidationError):
        ProjectSettingsPatchReq.model_validate({"domain_mode": None})
    with pytest.raises(ValidationError):
        ProjectSettingsPatchReq.model_validate({"domain_mode": "invalid"})

    # OntologyRelationship composite column lists
    rel = OntologyRelationship(
        relationship_uri="urn:rel:order_cust",
        relationship_name="placed_by",
        source_concept_uri="urn:c:Order",
        target_concept_uri="urn:c:Customer",
        cardinality="MANY_TO_ONE",
        target_link="lnk_order_customer",
        grain_semantics="order-customer",
        description="Composite tenant-scoped FK",
        source_table_id="orders",
        source_col_name="customer_id",
        target_col_name="customer_id",
        source_col_names=["tenant_id", "customer_id"],
        target_col_names=["tenant_id", "customer_id"],
        source_anchor_col_names=["tenant_id", "order_id"],
    )
    rel_rt = OntologyRelationship.model_validate_json(rel.model_dump_json())
    assert rel_rt == rel

    # CachedTableSample uint64 target_key_digests JSON round-trip
    sample = CachedTableSample(
        table_id="customers",
        schema_fingerprint="a" * 64,
        salt_digest="0123456789abcdef",
        rows=[],
        is_complete_table=False,
        cached_sample_rows_limit=200,
        target_key_digests={"tenant_id,customer_id": [2**63 + 12345, 2**64 - 1, 42]},
    )
    sample_rt = CachedTableSample.model_validate_json(sample.model_dump_json())
    assert sample_rt.target_key_digests == sample.target_key_digests

    # PkContainmentOverlap new optional bounds
    with pytest.raises(ValidationError):
        PkContainmentOverlap(
            left_source_id="s1",
            left_table_id="t1",
            left_col="c1",
            right_source_id="s1",
            right_table_id="t2",
            right_col="id",
            overlap_ratio=0.9,
            compared_hashes=10,
            reverse_overlap_ratio=1.1,
        )


def test_wire_dtos_http_edge_and_glossary_endpoints() -> None:
    pb = ProfileBundle(
        catalog_metadata={
            "src_1": CatalogDescriptionBundle(bundle_sha256="a" * 64),
        },
        containment_diagnostics=ContainmentDiagnostics(target_digests_tables_capped=2),
    )
    assert ProfileBundle.model_validate_json(pb.model_dump_json()) == pb

    init_req = ProjectInitReq(project_id="proj-1", domain_namespace="erp_sales")
    assert init_req.domain_mode == "fibo"
    assert ProjectInitReq(
        project_id="proj-1", domain_namespace="erp_sales", domain_mode="arbitrary"
    ).domain_mode == "arbitrary"

    attach_req = SourceAttachReq(kind="sqlite", uri_or_filename="db.sqlite")
    assert attach_req.sidecar_paths == []
    assert attach_req.include_catalog_comments is False

    # HttpOntologyGroundReq: allows GroundingRequest with max_tables=1000 when actual <= 50/500
    col = ColumnEvidence(column_name="c", data_type="VARCHAR")
    small_req = GroundingRequest(
        tables=[TableEvidence(table_name=f"t_{i}", columns=[col]) for i in range(50)]
    )
    assert small_req.max_tables == 1000
    http_ok = HttpOntologyGroundReq(request=small_req)
    assert http_ok.knowledge_source == "auto"

    too_many_tables = GroundingRequest(
        tables=[TableEvidence(table_name=f"t_{i}", columns=[col]) for i in range(51)]
    )
    with pytest.raises(ValidationError):
        HttpOntologyGroundReq(request=too_many_tables)

    too_many_cols = GroundingRequest(
        tables=[
            TableEvidence(
                table_name="wide",
                columns=[ColumnEvidence(column_name=f"c_{i}", data_type="INT") for i in range(501)],
            )
        ]
    )
    with pytest.raises(ValidationError):
        HttpOntologyGroundReq(request=too_many_cols)

    with pytest.raises(ValidationError):
        HttpOntologyGroundReq(request=small_req, knowledge_source="glossary")
    with pytest.raises(ValidationError):
        HttpOntologyGroundReq(project_id="proj-1", knowledge_source="fibo", glossary_path="g.yaml")

    assert GlossaryBootstrapReq().mode == "cold_start"
    approve_req = GlossaryApproveReq(
        expected_draft_sha256="a" * 64,
        approved_by="steward",
    )
    assert approve_req.approve_patch is False
    with pytest.raises(ValidationError):
        GlossaryApproveReq(expected_draft_sha256="short", approved_by="steward")
    with pytest.raises(ValidationError):
        GlossaryApproveReq(expected_draft_sha256="a" * 64, approved_by="   ")

    approve_resp = GlossaryApproveResp(
        pinned_revision=PinnedGlossaryRevision(
            rev_key="v0001",
            glossary_sha256="a" * 64,
            approved_by="steward",
            approved_at_utc="2026-11-28T00:00:00Z",
            yaml_text="version: 1\nterms: {}\n",
            term_count=1,
        ),
        resumed_run_id="run_123",
    )
    assert approve_resp.resumed_run_id == "run_123"

    reject_req = GlossaryRejectReq(expected_draft_sha256="a" * 64, feedback="Add customer key")
    assert reject_req.feedback == "Add customer key"
    with pytest.raises(ValidationError):
        GlossaryRejectReq(expected_draft_sha256="a" * 64, feedback="   abc   ")

    confirm_req = GlossaryConfirmReq(expected_glossary_sha256="b" * 64, confirmed_by="steward")
    assert confirm_req.confirmed_by == "steward"
    with pytest.raises(ValidationError):
        GlossaryConfirmReq(expected_glossary_sha256="b" * 64, confirmed_by="   ")
