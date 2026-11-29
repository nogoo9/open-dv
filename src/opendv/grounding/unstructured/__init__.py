"""Layer-2a Module 1B synchronous unstructured ontology grounding engine."""

from __future__ import annotations

from opendv.grounding.unstructured.engine import UnstructuredGroundingEngine
from opendv.grounding.unstructured.extract import (
    ExtractedMention,
    ExtractedTable,
    extract_document_candidates,
)

__all__ = [
    "ExtractedMention",
    "ExtractedTable",
    "UnstructuredGroundingEngine",
    "extract_document_candidates",
]
