"""Layer-2a Module 1B unstructured grounding & structured-anchored block retrieval."""

from __future__ import annotations

from opendv.grounding.unstructured._anchors import (
    AnchorQueryBundle,
    build_cluster_anchor_queries,
)
from opendv.grounding.unstructured._browse import (
    BlockScorerFn,
    browse_document_index,
    list_index_sections,
    read_index_section,
    search_index_blocks,
)
from opendv.grounding.unstructured._retriever import (
    DocumentBlockIndex,
    retrieve_for_cluster,
)
from opendv.grounding.unstructured.engine import UnstructuredGroundingEngine
from opendv.grounding.unstructured.extract import (
    ExtractedMention,
    ExtractedTable,
    extract_document_candidates,
)
from opendv.models.enrichment import DocumentBrowseResp

__all__ = [
    "AnchorQueryBundle",
    "BlockScorerFn",
    "DocumentBlockIndex",
    "DocumentBrowseResp",
    "ExtractedMention",
    "ExtractedTable",
    "UnstructuredGroundingEngine",
    "browse_document_index",
    "build_cluster_anchor_queries",
    "extract_document_candidates",
    "list_index_sections",
    "read_index_section",
    "retrieve_for_cluster",
    "search_index_blocks",
]
