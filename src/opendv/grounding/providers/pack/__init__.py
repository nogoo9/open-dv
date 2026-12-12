"""Generalized zero-rdflib Reference Pack v2 loader and KnowledgeSource runtime (Layer-2a)."""

from __future__ import annotations

from opendv.grounding.providers.pack._scoring import (
    PACK_ID_SPECS,
    PACK_PII_MAP,
    VERTICAL_PACK_ACRONYMS,
    infer_primitive_range_archetype,
    resolve_pattern_ratio,
)
from opendv.grounding.providers.pack.knowledge_source import ReferencePackKnowledgeSource
from opendv.grounding.providers.pack.loader import (
    BUNDLED_REFERENCE_PACK_FILES,
    BUNDLED_REFERENCE_PACK_IDS,
    MAX_DISK_SIZE_BYTES,
    MAX_LOAD_LATENCY_MS,
    MAX_MEMORY_BYTES,
    ReferencePackLoader,
    clear_reference_pack_loader_cache,
    get_bundled_reference_pack_digests,
    get_bundled_reference_pack_sha256,
    get_reference_pack_loader,
    load_bundled_reference_pack,
    resolve_bundled_pack_path,
)

__all__ = [
    "BUNDLED_REFERENCE_PACK_FILES",
    "BUNDLED_REFERENCE_PACK_IDS",
    "MAX_DISK_SIZE_BYTES",
    "MAX_LOAD_LATENCY_MS",
    "MAX_MEMORY_BYTES",
    "PACK_ID_SPECS",
    "PACK_PII_MAP",
    "VERTICAL_PACK_ACRONYMS",
    "ReferencePackKnowledgeSource",
    "ReferencePackLoader",
    "clear_reference_pack_loader_cache",
    "get_bundled_reference_pack_digests",
    "get_bundled_reference_pack_sha256",
    "get_reference_pack_loader",
    "infer_primitive_range_archetype",
    "load_bundled_reference_pack",
    "resolve_bundled_pack_path",
    "resolve_pattern_ratio",
]
