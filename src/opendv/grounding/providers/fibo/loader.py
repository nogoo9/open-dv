"""Direct JSON FIBO Pack v2 (2.0.0) loader, derived indexes, and FiboPackQueryAdapter."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal

from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.providers.fibo.acronyms import FINANCIAL_ACRONYMS
from opendv.grounding.providers.fibo.closure_rules import (
    PACK_V2_SCHEMA_VERSION,
    verify_expected_sha,
)
from opendv.grounding.providers.pack.loader import (
    MAX_DISK_SIZE_BYTES,
    MAX_LOAD_LATENCY_MS,
    MAX_MEMORY_BYTES,
    ReferencePackLoader,
    clear_reference_pack_loader_cache,
    get_bundled_reference_pack_sha256,
    resolve_loader_cache_key,
)
from opendv.grounding.providers.pack.loader import (
    _cached_sha256_file as _cached_sha256_file,
)
from opendv.models.errors import ReferenceOntologyCorruptError
from opendv.models.grounding_spi import KnowledgeItem
from opendv.models.wire_dtos_discovery import FiboMatchSpec, FiboQueryReq, FiboQueryResp

FIBO_V2_MODULES: Final[tuple[str, ...]] = (
    "BE",
    "CAE",
    "DER",
    "FBC",
    "FND",
    "IND",
    "LOAN",
    "MD",
    "SEC",
)
_FOUR_DECIMALS: Final[Decimal] = Decimal("0.0001")


def get_bundled_fibo_pack_sha256() -> str:
    """Return SHA-256 of the bundled FIBO Pack v2 JSON, with baseline-digests fallback."""
    return get_bundled_reference_pack_sha256("fibo-core")


class FiboReferenceOntologyLoader(ReferencePackLoader):
    """Direct JSON FIBO Pack v2 (2.0.0) loader delegating to ReferencePackLoader."""

    def __init__(
        self,
        pack_path: str | Path | None = None,
        *,
        pack_bytes: bytes | None = None,
        expected_sha256: str | None = None,
        verify_integrity: bool = True,
    ) -> None:
        super().__init__(
            pack_id="fibo-core" if pack_path is None and pack_bytes is None else None,
            pack_path=pack_path,
            pack_bytes=pack_bytes,
            expected_sha256=expected_sha256,
            verify_integrity=verify_integrity,
            allow_empty_properties=False,
        )

    @classmethod
    def from_bytes(
        cls,
        raw_bytes: bytes,
        *,
        expected_sha256: str | None = None,
        verify_integrity: bool = True,
        allow_empty_properties: bool = False,
    ) -> FiboReferenceOntologyLoader:
        _ = allow_empty_properties
        return cls(
            pack_bytes=raw_bytes,
            expected_sha256=expected_sha256,
            verify_integrity=verify_integrity,
        )

    @classmethod
    def load(
        cls,
        pack_path: str | Path | None = None,
        *,
        pack_id: str | None = None,
        expected_sha256: str | None = None,
        verify_integrity: bool = True,
        allow_empty_properties: bool = False,
    ) -> FiboReferenceOntologyLoader:
        _ = (pack_id, allow_empty_properties)
        return cls(
            pack_path=pack_path,
            expected_sha256=expected_sha256,
            verify_integrity=verify_integrity,
        )


class FiboPackQueryAdapter:
    """Ask-FIBO Q&A and concept-lookup adapter atop FiboReferenceOntologyLoader + LexicalIndex."""

    def __init__(
        self,
        loader: FiboReferenceOntologyLoader | None = None,
        *,
        pack_path: Path | str | None = None,
        pack_bytes: bytes | None = None,
        expected_sha256: str | None = None,
        verify_integrity: bool = True,
        config_path: Path | str | None = None,
    ) -> None:
        if loader is not None:
            if verify_integrity and not loader.integrity_verified:
                raise ReferenceOntologyCorruptError(
                    "Unverified FiboReferenceOntologyLoader rejected when verify_integrity=True"
                )
            if expected_sha256 is not None:
                verify_expected_sha(expected_sha256, loader.pack_sha256)
            active_loader = loader
        elif pack_bytes is not None:
            active_loader = FiboReferenceOntologyLoader.from_bytes(
                pack_bytes,
                expected_sha256=expected_sha256,
                verify_integrity=verify_integrity,
            )
        else:
            active_loader = get_default_fibo_loader(
                pack_path=pack_path,
                expected_sha256=expected_sha256,
                verify_integrity=verify_integrity,
            )

        self._loader = active_loader
        self._lexical = LexicalIndex(config_path=config_path, acronyms=FINANCIAL_ACRONYMS)
        self._grounding_cutoff = Decimal(self._lexical.config.grounding_threshold)

        items: list[KnowledgeItem] = []
        deprecated_uris: set[str] = set()
        parent_map: dict[str, str | None] = {}
        classes = active_loader.get_classes()
        for uri in sorted(classes):
            entry = classes[uri]
            if entry.get("deprecated"):
                deprecated_uris.add(uri)
            sub_of = entry.get("sub_class_of", [])
            parent_map[uri] = str(sub_of[0]) if sub_of else None
            items.append(
                KnowledgeItem(
                    entry_id=uri,
                    label=str(entry.get("label", "")),
                    entry_kind="class",
                    definition=str(entry.get("definition", "")),
                    aliases=[str(s) for s in entry.get("synonyms", [])],
                    parent_ids=[str(s) for s in sub_of],
                    replaces_uris=active_loader.get_replaces_uris(uri),
                )
            )
        self._deprecated_uris = frozenset(deprecated_uris)
        self._parent_map = parent_map
        self._indexed_uris = frozenset(parent_map.keys())
        self._lexical.index_items(
            items,
            origin_source_id=active_loader.pack_id,
            origin_kind="reference_standard",
        )

    @property
    def loader(self) -> FiboReferenceOntologyLoader:
        return self._loader

    @property
    def pack_sha256(self) -> str:
        return self._loader.pack_sha256

    def lookup_concept(self, uri: str) -> dict[str, Any] | None:
        return self._loader.lookup_by_uri(uri)

    def score(self, query: str, concept_uri: str) -> Decimal | None:
        if concept_uri not in self._indexed_uris:
            return None
        return self._lexical.score(query, concept_uri)

    def query(self, req: FiboQueryReq) -> FiboQueryResp:
        detailed = self._lexical.match_detailed(
            req.query,
            top_k=req.top_k,
            entry_kinds={"class"},
            exclude_entry_ids=self._deprecated_uris,
        )
        specs: list[FiboMatchSpec] = []
        for hit, raw_bm25, exact_label_or_syn in detailed:
            entry = self._loader.lookup_by_uri(hit.entry_id) or {}
            suggested: Literal["PATH_A1", "PATH_A2"] = (
                "PATH_A1"
                if hit.raw_score >= self._grounding_cutoff and exact_label_or_syn
                else "PATH_A2"
            )
            raw_fmt = str(raw_bm25.quantize(_FOUR_DECIMALS, rounding=ROUND_HALF_EVEN))
            specs.append(
                FiboMatchSpec(
                    concept_uri=hit.entry_id,
                    label=hit.label,
                    parent_uri=self._parent_map.get(hit.entry_id),
                    normalized_score=f"{hit.raw_score:.4f}",
                    raw_bm25=raw_fmt,
                    suggested_path=suggested,
                    definition=str(entry.get("definition", "")),
                )
            )
        return FiboQueryResp(matches=specs)


@lru_cache(maxsize=8)
def _get_cached_fibo_loader(
    path_str: str,
    norm_expected_sha: str | None,
    verify: bool,
    mtime: float,
    size: int,
    baseline_path_str: str | None = None,
    baseline_mtime: float = 0.0,
) -> FiboReferenceOntologyLoader:
    _ = (mtime, size, baseline_path_str, baseline_mtime)
    return FiboReferenceOntologyLoader(
        pack_path=Path(path_str),
        expected_sha256=norm_expected_sha,
        verify_integrity=verify,
    )


def clear_fibo_loader_cache() -> None:
    _get_cached_fibo_loader.cache_clear()
    clear_reference_pack_loader_cache()


def get_default_fibo_loader(
    pack_path: str | Path | None = None,
    *,
    expected_sha256: str | None = None,
    verify_integrity: bool = True,
) -> FiboReferenceOntologyLoader:
    path_str, norm_sha, mtime, size, bpath_str, bmtime = resolve_loader_cache_key(
        "fibo-core", pack_path, expected_sha256
    )
    return _get_cached_fibo_loader(
        path_str,
        norm_sha,
        verify_integrity,
        mtime,
        size,
        bpath_str,
        bmtime,
    )


__all__ = [
    "FIBO_V2_MODULES",
    "MAX_DISK_SIZE_BYTES",
    "MAX_LOAD_LATENCY_MS",
    "MAX_MEMORY_BYTES",
    "PACK_V2_SCHEMA_VERSION",
    "FiboPackQueryAdapter",
    "FiboReferenceOntologyLoader",
    "ReferenceOntologyCorruptError",
    "clear_fibo_loader_cache",
    "get_bundled_fibo_pack_sha256",
    "get_default_fibo_loader",
]
