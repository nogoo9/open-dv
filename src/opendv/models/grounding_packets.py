"""Work-packet, bootstrap output, MCP cluster shard, and containment diagnostic DTOs.

Intentionally excluded from `opendv.models.__init__` to respect the D16 token budget.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from opendv.models.diagnostics import StrictModel
from opendv.models.enrichment import TableRoleHint
from opendv.models.grounding_ext import (
    GlossaryExpectedType,
    GlossaryKind,
    SidecarMatchReport,
)
from opendv.models.grounding_spi import RerankColumnPacket, TableRerankResult
from opendv.models.modeling_preferences import PkContainmentOverlap
from opendv.models.sources import TableProfile


class BootstrapShardColumn(StrictModel):
    """Deduplicated signature column descriptor sent inside a bootstrap shard packet."""

    table_id: str
    table_name: str
    signature_hash: str
    sample_col_names: list[str] = Field(default_factory=list)
    sql_type: str
    nullable: bool
    is_pk: bool
    cleaned_description: str | None = None
    containment_targets: list[str] = Field(default_factory=list)
    distinct_ratio: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    observed_enum_values: list[str] = Field(default_factory=list)
    fk_neighbors: list[str] = Field(default_factory=list)


class BootstrapTermItem(StrictModel):
    """Flat glossary term item emitted via constrained JSON Schema decoding."""

    term_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    definition: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    kind: GlossaryKind | None = None
    domain_entity: str | None = None
    target_entity: str | None = None
    parent: str | None = None
    parents: list[str] = Field(default_factory=list)
    disjoint_with: list[str] = Field(default_factory=list)
    inverse_of: str | None = None
    expected_type: GlossaryExpectedType | None = None
    identifies: str | None = None
    identifier_scope: Literal["global_standard", "enterprise_sor", "local_source"] | None = None
    pii_category_hint: str | None = None
    allowed_values: list[str] = Field(default_factory=list)
    pattern: str | None = None
    validator_id: str | None = None
    played_by: str | None = None
    role: str | None = None


class BootstrapDraftOutput(StrictModel):
    """Flat-list wire output DTO keeping JSON Schema < 4,096 bytes without dict maps."""

    terms: list[BootstrapTermItem]


class GlossaryBootstrapPacket(StrictModel):
    """Deterministic cluster-sharded Mode-1/Mode-2 glossary bootstrap work packet."""

    schema_version: Literal[1] = 1
    packet_sha256: str
    shard_id: str
    total_shards: int = Field(ge=1)
    mode: Literal["cold_start", "additive_patch"]
    base_glossary_term_ids: list[str] = Field(default_factory=list)
    deduplicated_signatures: list[BootstrapShardColumn] = Field(default_factory=list)
    table_summaries: list[dict[str, str]] = Field(default_factory=list)
    containment_edges: list[PkContainmentOverlap] = Field(default_factory=list)
    doc_excerpts: list[str] = Field(default_factory=list)
    table_role_hints: list[TableRoleHint] = Field(default_factory=list)


class GlossaryBootstrapPacketBundle(StrictModel):
    """Bundle of all cluster shards emitted by `opendv ontology glossary --action emit-packet`."""

    schema_version: Literal[1] = 1
    packet_bundle_sha256: str
    shards: list[GlossaryBootstrapPacket] = Field(default_factory=list)


class MultiTableRerankBatch(StrictModel):
    """Multi-table packed rerank batch keyed by signature fan-out."""

    batch_id: str
    packets: list[RerankColumnPacket] = Field(default_factory=list)
    table_anchors_by_id: dict[str, list[str]] = Field(default_factory=dict)
    signature_fanout: dict[str, list[tuple[str, str]]] = Field(default_factory=dict)


class RerankPacketBundle(StrictModel):
    """External Mode-1 rerank input packet bundle emitted by `opendv ontology ground`."""

    schema_version: Literal[1] = 1
    request_sha256: str
    knowledge_source_sha256: str
    batches: list[MultiTableRerankBatch] = Field(default_factory=list)


class RerankResultBundle(StrictModel):
    """External Mode-1 rerank output bundle consumed by `opendv ontology ground`."""

    schema_version: Literal[1] = 1
    request_sha256: str
    knowledge_source_sha256: str
    batch_results: dict[str, TableRerankResult] = Field(default_factory=dict)


class ClusterContextShardResp(StrictModel):
    """Bounded cluster context payload returned by `scout_inspect_table_cluster`."""

    schema_version: Literal[1] = 1
    cluster_id: str
    tables: list[TableProfile] = Field(default_factory=list)
    descriptions_by_table: dict[str, dict[str, str]] = Field(default_factory=dict)
    sidecar_summary: SidecarMatchReport | None = None
    containment_overlaps: list[PkContainmentOverlap] = Field(default_factory=list)
    suppression_counts: dict[str, int] = Field(default_factory=dict)


class ContainmentDiagnostics(StrictModel):
    """Isolated suppression diagnostics for containment edge filtering."""

    schema_version: Literal[1] = 1
    suppressed_pairs: list[PkContainmentOverlap] = Field(default_factory=list)
    suppression_counts_by_reason: dict[str, int] = Field(default_factory=dict)
    pii_asymmetry_pairs: list[str] = Field(default_factory=list)
    sampled_mismatch_pairs: list[str] = Field(default_factory=list)
    target_digests_tables_capped: int = Field(default=0, ge=0)


__all__ = [
    "BootstrapDraftOutput",
    "BootstrapShardColumn",
    "BootstrapTermItem",
    "ClusterContextShardResp",
    "ContainmentDiagnostics",
    "GlossaryBootstrapPacket",
    "GlossaryBootstrapPacketBundle",
    "MultiTableRerankBatch",
    "RerankPacketBundle",
    "RerankResultBundle",
]
