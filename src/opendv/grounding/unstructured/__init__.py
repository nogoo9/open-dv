"""Layer-2a Module 1B unstructured grounding & structured-anchored block retrieval."""

from __future__ import annotations

from opendv.grounding.unstructured._anchors import (
    AnchorQueryBundle,
    build_cluster_anchor_queries,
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

__all__ = [
    "AnchorQueryBundle",
    "DocumentBlockIndex",
    "ExtractedMention",
    "ExtractedTable",
    "UnstructuredGroundingEngine",
    "build_cluster_anchor_queries",
    "extract_document_candidates",
    "retrieve_for_cluster",
]
