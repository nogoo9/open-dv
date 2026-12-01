"""Phase 4 UAT: Mode-1 stateless ontology pipeline end-to-end with zero .opendv/ writes."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding_ext import (
    CatalogDescriptionBundle,
    GlossaryCoverageStats,
    GlossaryDraftBundle,
    RawDescriptionEntry,
)
from opendv.models.grounding_packets import (
    GlossaryBootstrapPacketBundle,
    RerankPacketBundle,
    RerankResultBundle,
)
from opendv.models.grounding_spi import TableRerankAssignment, TableRerankResult
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.wire_dtos_vault import ProfileBundle
from opendv.service.workflows.ontology_stateless import (
    approve_glossary_draft_stateless,
    emit_bootstrap_packets_stateless,
    ground_stateless,
    project_stateless,
    spec_stateless,
    validate_glossary_draft_stateless,
)


def _col(
    name: str,
    sql_type: str = "VARCHAR(32)",
    *,
    is_pk: bool = False,
    pk_ord: int | None = None,
    distinct_count_est: int = 100,
) -> ColumnProfile:
    return ColumnProfile(
        col_name=name,
        sql_type=sql_type,
        nullable=False,
        is_pk=is_pk,
        pk_ord=pk_ord,
        null_ratio=0.0,
        distinct_count_est=distinct_count_est,
        sample_values=["SHP-01", "SHP-02"],
    )


@pytest.mark.asyncio
async def test_mode1_stateless_pipeline_composite_keys_and_zero_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full Mode-1 stateless cycle: spec -> packets -> validate -> approve -> ground -> project."""
    isolated_cwd = tmp_path / "stateless_cwd"
    isolated_cwd.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(isolated_cwd)

    t_ship = TableProfile(
        table_id="t_ship",
        table_name="shipments",
        cluster_id="cluster_00",
        row_count_est=100,
        columns=[
            _col("tenant_id", is_pk=True, pk_ord=1),
            _col("shipment_id", is_pk=True, pk_ord=2),
            _col("carrier_code", distinct_count_est=15),
            _col("booking_ref", distinct_count_est=95),
        ],
    )
    t_legs = TableProfile(
        table_id="t_legs",
        table_name="shipment_legs",
        cluster_id="cluster_00",
        row_count_est=250,
        columns=[
            _col("leg_code", is_pk=True, pk_ord=1, distinct_count_est=250),
            _col("tenant_id"),
            _col("shipment_id"),
            _col("port_code", distinct_count_est=15),
            _col("vessel_voyage", distinct_count_est=200),
        ],
    )
    profile = SourceProfile(
        source_id="src_logistics",
        schema_fingerprint="1" * 64,
        table_count=2,
        tables=[t_ship, t_legs],
    )
    cat_bundle = CatalogDescriptionBundle(
        bundle_sha256="2" * 64,
        entries=[
            RawDescriptionEntry(
                source_id="src_logistics",
                table_id="t_legs",
                column_name="port_code",
                raw_text="UN/LOCODE port destination code",
                origin="catalog_comment",
                origin_locator="shipment_legs.port_code",
                pii_spans_stripped=0,
            )
        ],
    )
    composite_overlap = PkContainmentOverlap(
        left_source_id="src_logistics",
        left_table_id="t_legs",
        left_col="tenant_id",
        right_source_id="src_logistics",
        right_table_id="t_ship",
        right_col="tenant_id",
        overlap_ratio=0.98,
        compared_hashes=95,
        edge_kind="composite_fk",
        left_cols=["tenant_id", "shipment_id"],
        right_cols=["tenant_id", "shipment_id"],
        confidence_tier="HIGH",
    )
    pb = ProfileBundle(
        profiles=[profile],
        pk_containment_overlaps=[composite_overlap],
        catalog_metadata={"src_logistics": cat_bundle},
    )

    spec = spec_stateless()
    assert spec["schemas"]
    assert spec["examples"]

    pkt_bundle = emit_bootstrap_packets_stateless(pb)
    assert isinstance(pkt_bundle, GlossaryBootstrapPacketBundle)
    assert len(pkt_bundle.shards) >= 1
    assert any(
        edge.left_cols == ["tenant_id", "shipment_id"]
        for s in pkt_bundle.shards
        for edge in s.containment_edges
    )

    glossary_yaml = (
        "version: 1\n"
        "terms:\n"
        "  shipment:\n"
        "    label: Shipment\n"
        "    definition: Commercial freight order booked by a customer.\n"
        "    aliases: [shipment_id]\n"
        "    kind: entity\n"
        "  shipment_leg:\n"
        "    label: Shipment Leg\n"
        "    definition: Transportation leg routed between origin and destination hubs.\n"
        "    aliases: [leg_code, shipment_legs]\n"
        "    kind: entity\n"
        "  tenant_id:\n"
        "    label: Tenant Identifier\n"
        "    definition: Multi-tenant isolation identifier.\n"
        "    aliases: [tenant_id]\n"
        "    kind: identifier\n"
        "  carrier_code:\n"
        "    label: Carrier Code\n"
        "    definition: SCAC carrier identifier.\n"
        "    aliases: [carrier_code]\n"
        "    kind: code\n"
        "  port_code:\n"
        "    label: Port Code\n"
        "    definition: UN/LOCODE port identifier.\n"
        "    aliases: [port_code]\n"
        "    kind: code\n"
    )
    val_res = validate_glossary_draft_stateless(glossary_yaml, profile_bundle=pb)
    assert val_res["valid"] is True
    assert val_res["term_count"] == 5
    cov = GlossaryCoverageStats.model_validate(val_res["coverage_preview"])
    assert cov.composite_fks_wired >= 0

    pinned, canonical_yaml = approve_glossary_draft_stateless(
        glossary_yaml, approved_by="steward_mode1"
    )
    assert pinned.rev_key == "v0001"
    assert pinned.provenance == "local_steward_pinned"

    # Fail closed on unapproved GlossaryDraftBundle
    unapproved = GlossaryDraftBundle(
        draft_sha256=hashlib.sha256(glossary_yaml.encode("utf-8")).hexdigest(),
        approval_status="PENDING_STEWARD_APPROVAL",
        source_profile_fingerprints={"src_logistics": "1" * 64},
        draft_glossary_yaml=glossary_yaml,
        coverage_preview=cov,
        completed_cluster_shards=["cluster_00_s1"],
    )
    with pytest.raises(OpenDVError) as unapp_err:
        await ground_stateless(
            pb, glossary_bytes=unapproved.model_dump_json().encode("utf-8")
        )
    assert unapp_err.value.error_code == ErrorCode.ONT_EVO_CONTRACT_VIOLATION

    # Step 1: emit external Mode-1 rerank packets
    rerank_pkts = await ground_stateless(
        pb, glossary_bytes=canonical_yaml.encode("utf-8"), emit_rerank_packets=True
    )
    assert isinstance(rerank_pkts, RerankPacketBundle)
    assert len(rerank_pkts.batches) >= 1

    # Step 2: synthesize RerankResultBundle selecting candidate 0 for ambiguous/non-abstain cols
    batch_results: dict[str, TableRerankResult] = {}
    for batch in rerank_pkts.batches:
        assignments = [
            TableRerankAssignment(
                column_name=p.column_name,
                table_id=p.table_id,
                table_name=p.table_name,
                signature_id=p.signature_id,
                selected_index=0 if p.candidates else None,
                abstain=not bool(p.candidates),
                confidence=0.88 if p.candidates else 0.0,
                rationale="Mode-1 agent rerank pick",
            )
            for p in batch.packets
        ]
        batch_results[batch.batch_id] = TableRerankResult(assignments=assignments)
    rerank_res = RerankResultBundle(
        request_sha256=rerank_pkts.request_sha256,
        knowledge_source_sha256=rerank_pkts.knowledge_source_sha256,
        batch_results=batch_results,
    )

    grounded = await ground_stateless(
        pb, glossary_bytes=canonical_yaml.encode("utf-8"), rerank_results=rerank_res
    )
    assert len(grounded.tables) == 2

    ont, proj_res = project_stateless(
        grounded, pb, glossary_bytes=canonical_yaml.encode("utf-8")
    )
    assert proj_res.suggested_deltas
    assert len(ont.concepts) >= 1
    assert len(ont.relationships) >= 1
    assert any(
        len(rel.source_col_names) == 2 or len(rel.target_col_names) == 2
        for rel in ont.relationships
    )
    assert all(
        all(m.confidence > 0 for m in c.external_mappings)
        for c in ont.concepts
    )

    # Strict guarantee: zero .opendv/ directory created anywhere in CWD
    assert not (isolated_cwd / ".opendv").exists()
