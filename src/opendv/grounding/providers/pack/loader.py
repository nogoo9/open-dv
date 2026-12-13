"""Generic Pack v2 (2.0.0) JSON loader, bundled pack registry, and LRU cache (Layer-2a)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from opendv.grounding.providers.fibo.closure import (
    PackDerivedIndexes,
    build_pack_v2_derived_indexes,
)
from opendv.grounding.providers.fibo.closure_rules import (
    PACK_V2_SCHEMA_VERSION,
    find_baseline_digests_path,
    validate_pack_v2_data,
    verify_expected_sha,
    verify_reference_pack_against_baselines,
)
from opendv.models.errors import ErrorCode, OpenDVError, ReferenceOntologyCorruptError

MAX_DISK_SIZE_BYTES: Final[int] = 4 * 1024 * 1024
MAX_MEMORY_BYTES: Final[int] = 18 * 1024 * 1024
MAX_LOAD_LATENCY_MS: Final[float] = 70.0
BUNDLED_REFERENCE_PACK_FILES: Final[dict[str, str]] = {
    "fhir-omop-core": "fhir-omop-core-pack.json",
    "isa95-gs1-core": "isa95-gs1-core-pack.json",
    "tmf-sid-core": "tmf-sid-core-pack.json",
    "schemaorg-b2b": "schemaorg-b2b-pack.json",
}
BUNDLED_REFERENCE_PACK_IDS: Final[tuple[str, ...]] = (
    "fibo-core", "fhir-omop-core", "isa95-gs1-core", "tmf-sid-core", "schemaorg-b2b",
)
_CANONICAL_BUNDLED_FILENAMES: Final[frozenset[str]] = frozenset(
    {"fibo-core-pack.json", *BUNDLED_REFERENCE_PACK_FILES.values()}
)
_PACK_FILENAME_DIGEST_RE: Final[re.Pattern[str]] = re.compile(r"^.+?-([0-9a-f]{8})\.json$")


def _copy_entity(
    data: Mapping[str, Any],
    *,
    entity_type: str | None = None,
    replaces_uris: list[str] | None = None,
) -> dict[str, Any]:
    res = copy.deepcopy(dict(data))
    if entity_type is not None:
        res["entity_type"] = entity_type
    if replaces_uris is not None:
        res["replaces_uris"] = list(replaces_uris)
    return res


def _not_found(msg: str) -> OpenDVError:
    return OpenDVError(msg, error_code=ErrorCode.RESOURCE_NOT_FOUND)


def _bundled_pack_map() -> dict[str, Path]:
    here = Path(__file__).resolve().parent
    packs_dir = here / "packs"
    mapping = {"fibo-core": here.parent / "fibo" / "fibo-core-pack.json"}
    for pid, fname in BUNDLED_REFERENCE_PACK_FILES.items():
        mapping[pid] = packs_dir / fname
    return mapping


def resolve_bundled_pack_path(pack_id: str) -> Path:
    """Resolve bundled Pack v2 JSON path for pack_id ('fibo-core' or vertical packs)."""
    if pack_id == "fibo-core":
        if env_override := os.environ.get("OPENDV_FIBO_PACK_PATH"):
            p = Path(env_override).resolve()
            if not p.is_file():
                raise _not_found(f"Configured OPENDV_FIBO_PACK_PATH not found: {env_override}")
            return p
        canonical = _bundled_pack_map()["fibo-core"]
        if canonical.is_file():
            return canonical
        raise _not_found(
            f"Default FIBO Pack v2 'fibo-core-pack.json' not found in {canonical.parent}"
        )
    if pack_id in BUNDLED_REFERENCE_PACK_FILES:
        canonical = _bundled_pack_map()[pack_id]
        if canonical.is_file():
            return canonical
        raise _not_found(f"Bundled reference pack '{pack_id}' not found at {canonical}")
    raise _not_found(f"Unknown bundled reference pack_id '{pack_id}'")


@lru_cache(maxsize=16)
def _cached_sha256_file(path_str: str, mtime: float, size: int) -> str:
    _ = (mtime, size)
    return hashlib.sha256(Path(path_str).read_bytes()).hexdigest()


def _read_baseline_pack_sha256(pack_id: str) -> str | None:
    if (baseline_path := find_baseline_digests_path()) is None:
        return None
    try:
        data = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if pack_id == "fibo-core":
        spec = data.get("fibo_core_pack")
    else:
        ref_packs = data.get("reference_packs")
        spec = ref_packs.get(pack_id) if isinstance(ref_packs, dict) else None
    sha = spec.get("sha256") if isinstance(spec, dict) else None
    return sha.strip().lower() if isinstance(sha, str) and len(sha.strip()) == 64 else None


def get_bundled_reference_pack_sha256(pack_id: str) -> str:
    """Return verified/cached SHA-256 hex digest for a bundled reference pack."""
    if pack_id not in BUNDLED_REFERENCE_PACK_IDS:
        raise _not_found(f"Unknown bundled reference pack_id '{pack_id}'")
    bundled = _bundled_pack_map()[pack_id]
    if bundled.is_file():
        st = bundled.stat()
        return _cached_sha256_file(str(bundled), st.st_mtime, st.st_size)
    if (baseline_sha := _read_baseline_pack_sha256(pack_id)) is not None:
        return baseline_sha
    raise _not_found(f"Bundled reference pack '{pack_id}' not found at {bundled}")


def get_bundled_reference_pack_digests() -> dict[str, str]:
    """Return mapping of bundled reference_pack_id -> lowercase 64-hex SHA-256."""
    digests: dict[str, str] = {}
    for pid in BUNDLED_REFERENCE_PACK_IDS:
        try:
            digests[pid] = get_bundled_reference_pack_sha256(pid)
        except OpenDVError as err:
            if err.error_code != ErrorCode.RESOURCE_NOT_FOUND:
                raise
    return digests


class ReferencePackLoader:
    """Pure-JSON Pack v2 (2.0.0) loader supporting FIBO and arbitrary reference packs."""

    def __init__(
        self,
        pack_id: str | None = None,
        pack_path: str | Path | None = None,
        *,
        pack_bytes: bytes | None = None,
        expected_sha256: str | None = None,
        verify_integrity: bool = True,
        allow_empty_properties: bool = True,
    ) -> None:
        if pack_path is not None and pack_bytes is not None:
            raise OpenDVError(
                "Specify at most one of pack_path or pack_bytes",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        resolved_path: Path | None = None
        if pack_bytes is not None:
            raw_bytes = pack_bytes
        else:
            resolved_path = (
                Path(pack_path).resolve()
                if pack_path is not None
                else resolve_bundled_pack_path(pack_id or "fibo-core")
            )
            if not resolved_path.is_file():
                raise _not_found(f"Reference ontology pack file not found: {resolved_path}")
            try:
                with resolved_path.open("rb") as fh:
                    raw_bytes = fh.read(MAX_DISK_SIZE_BYTES + 1)
            except FileNotFoundError as err:
                raise _not_found(
                    f"Reference ontology pack file not found: {resolved_path}"
                ) from err
            except OSError as err:
                raise ReferenceOntologyCorruptError(
                    f"Failed to read pack from {resolved_path}: {err}"
                ) from err

        if len(raw_bytes) > MAX_DISK_SIZE_BYTES:
            raise ReferenceOntologyCorruptError(
                f"Pack size {len(raw_bytes)} exceeds budget {MAX_DISK_SIZE_BYTES} bytes"
            )
        computed_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        computed_prefix = computed_sha256[:8]
        if verify_integrity and resolved_path is not None:
            m = _PACK_FILENAME_DIGEST_RE.match(resolved_path.name)
            if (
                m and resolved_path.name not in _CANONICAL_BUNDLED_FILENAMES
                and m.group(1) != computed_prefix
            ):
                raise ReferenceOntologyCorruptError(
                    f"Filename digest '{m.group(1)}' does not match '{computed_prefix}'"
                )
        if expected_sha256 is not None:
            verify_expected_sha(expected_sha256, computed_sha256)
        try:
            data = json.loads(raw_bytes)
        except (json.JSONDecodeError, UnicodeDecodeError) as err:
            raise ReferenceOntologyCorruptError(f"Failed to parse pack JSON: {err}") from err
        finally:
            if pack_bytes is None:
                del raw_bytes
        metadata, classes, properties, individuals = validate_pack_v2_data(
            data, allow_empty_properties=allow_empty_properties
        )
        if verify_integrity and resolved_path is not None:
            matched_id = None
            try:
                matched_id = next(
                    (
                        pid
                        for pid, bp in _bundled_pack_map().items()
                        if resolved_path == bp.resolve()
                    ),
                    None,
                )
            except OSError:
                matched_id = None
            if matched_id is not None:
                verify_reference_pack_against_baselines(
                    matched_id, resolved_path, computed_sha256,
                    len(classes), len(properties), len(individuals),
                )

        self._pack_path, self._pack_sha256, self._integrity_verified = (
            resolved_path, computed_sha256, verify_integrity
        )
        self._classes, self._properties, self._individuals, self._metadata = (
            classes, properties, individuals, metadata
        )
        subclass_map: dict[str, list[str]] = {}
        for c_uri, c_val in classes.items():
            for p_uri in c_val.get("sub_class_of", []):
                subclass_map.setdefault(p_uri, []).append(c_uri)
        self._subclass_index = subclass_map
        self._derived = build_pack_v2_derived_indexes(classes, properties, individuals)

    @classmethod
    def from_bytes(
        cls, raw_bytes: bytes, *, expected_sha256: str | None = None,
        verify_integrity: bool = True, allow_empty_properties: bool = True,
    ) -> ReferencePackLoader:
        return cls(
            pack_bytes=raw_bytes, expected_sha256=expected_sha256,
            verify_integrity=verify_integrity, allow_empty_properties=allow_empty_properties,
        )

    @classmethod
    def load(
        cls, pack_path: str | Path | None = None, *, pack_id: str | None = None,
        expected_sha256: str | None = None, verify_integrity: bool = True,
        allow_empty_properties: bool = True,
    ) -> ReferencePackLoader:
        return cls(
            pack_id=pack_id, pack_path=pack_path, expected_sha256=expected_sha256,
            verify_integrity=verify_integrity, allow_empty_properties=allow_empty_properties,
        )

    def lookup_by_uri(self, uri: str) -> dict[str, Any] | None:
        replaces = self._derived.replaces_uris.get(uri, [])
        for store, et in (
            (self._classes, "class"),
            (self._properties, "property"),
            (self._individuals, "individual"),
        ):
            if uri in store:
                return _copy_entity(store[uri], entity_type=et, replaces_uris=replaces)
        return None

    def search_candidates(self, term: str, limit: int = 10) -> list[dict[str, Any]]:
        if limit <= 0 or not term.strip():
            return []
        clean = term.strip().lower()
        tokens = clean.split()
        buckets: tuple[list[tuple[dict[str, Any], str]], ...] = ([], [], [], [])
        seen: set[str] = set()

        def _eval(entries: dict[str, dict[str, Any]], etype: str) -> None:
            for uri, data in entries.items():
                if uri in seen or data.get("deprecated"):
                    continue
                lbl = str(data.get("label", "")).lower()
                loc = uri.rsplit("/", 1)[-1].rsplit("#", 1)[-1].lower()
                syns = [str(s).lower() for s in data.get("synonyms", [])]
                if clean in (lbl, loc) or clean in syns:
                    b = 0
                elif (
                    lbl.startswith(clean) or loc.startswith(clean)
                    or any(s.startswith(clean) for s in syns)
                ):
                    b = 1
                elif len(tokens) > 1 and all(
                    w in lbl or w in loc or any(w in s for s in syns) for w in tokens
                ):
                    b = 2
                elif clean in lbl or clean in loc or any(clean in s for s in syns):
                    b = 3
                else:
                    continue
                buckets[b].append((data, etype))
                seen.add(uri)

        _eval(self._classes, "class")
        if len(buckets[0]) < limit:
            _eval(self._properties, "property")

        combined: list[tuple[float, dict[str, Any], str]] = []
        for score, bucket in zip((1.00, 0.85, 0.70, 0.50), buckets, strict=True):
            bucket.sort(key=lambda x: (
                0 if x[1] == "class" else 1, len(str(x[0].get("label", ""))),
                str(x[0].get("label", "")),
            ))
            combined.extend((score, d, et) for d, et in bucket)
        return [
            {
                **_copy_entity(
                    d, entity_type=et,
                    replaces_uris=self._derived.replaces_uris.get(str(d.get("uri", "")), []),
                ),
                "match_score": sc,
            }
            for sc, d, et in combined[:limit]
        ]

    def get_classes(self) -> dict[str, dict[str, Any]]:
        return {k: _copy_entity(v, entity_type="class") for k, v in self._classes.items()}

    def get_properties(self) -> dict[str, dict[str, Any]]:
        return {k: _copy_entity(v, entity_type="property") for k, v in self._properties.items()}

    def get_individuals(self) -> dict[str, dict[str, Any]]:
        return {k: _copy_entity(v, entity_type="individual") for k, v in self._individuals.items()}

    def get_pack_metadata(self) -> dict[str, Any]:
        return _copy_entity(self._metadata)

    def get_direct_superclasses(self, uri: str) -> list[str]:
        return list(self._classes[uri].get("sub_class_of", [])) if uri in self._classes else []

    def get_direct_subclasses(self, uri: str) -> list[str]:
        return list(self._subclass_index.get(uri, []))

    def get_direct_superproperties(self, uri: str) -> list[str]:
        return (
            list(self._properties[uri].get("sub_property_of", []))
            if uri in self._properties
            else []
        )

    def get_restriction_domains(self, prop_uri: str) -> set[str]:
        return set(self._derived.restriction_domains.get(prop_uri, ()))
    def get_restriction_ranges(self, prop_uri: str) -> set[str]:
        return set(self._derived.restriction_ranges.get(prop_uri, ()))
    def get_inverse_properties(self, prop_uri: str) -> set[str]:
        return set(self._derived.inverse_of_map.get(prop_uri, ()))
    def are_disjoint(self, uri_a: str, uri_b: str) -> bool:
        return self._derived.are_disjoint(uri_a, uri_b)
    def get_disjoint_classes(self, uri: str) -> set[str]:
        return set(self._derived.ancestor_disjoint_roots.get(uri, ()))
    def get_replaces_uris(self, uri: str) -> list[str]:
        return list(self._derived.replaces_uris.get(uri, ()))
    def get_replaced_by(self, uri: str) -> str | None:
        return self._derived.replaced_by_map.get(uri)

    @property
    def derived_indexes(self) -> PackDerivedIndexes: return self._derived
    @property
    def integrity_verified(self) -> bool: return self._integrity_verified
    @property
    def pack_sha256(self) -> str: return self._pack_sha256
    @property
    def pack_sha256_prefix(self) -> str: return self._pack_sha256[:8]
    @property
    def pack_id(self) -> str: return str(self._metadata["pack_id"])
    @property
    def version(self) -> str: return str(self._metadata["version"])
    @property
    def pack_schema_version(self) -> str: return str(self._metadata["pack_schema_version"])
    @property
    def modules(self) -> list[str]: return [str(m) for m in self._metadata.get("modules", [])]
    @property
    def class_count(self) -> int: return len(self._classes)
    @property
    def property_count(self) -> int: return len(self._properties)
    @property
    def individual_count(self) -> int: return len(self._individuals)
    @property
    def pack_path(self) -> Path | None: return self._pack_path


def resolve_loader_cache_key(
    pack_id: str | None, pack_path: str | Path | None, expected_sha256: str | None,
) -> tuple[str, str | None, float, int, str | None, float]:
    """Resolve canonical file path and cache-key stat metadata for ReferencePackLoader caching."""
    resolved_path = (
        Path(pack_path).resolve()
        if pack_path is not None
        else resolve_bundled_pack_path(pack_id or "fibo-core")
    )
    if not resolved_path.is_file():
        raise _not_found(f"Reference ontology pack file not found: {resolved_path}")
    stat = resolved_path.stat()
    baseline_path = find_baseline_digests_path()
    return (
        str(resolved_path), expected_sha256.strip().lower() if expected_sha256 else None,
        stat.st_mtime, stat.st_size, str(baseline_path) if baseline_path else None,
        baseline_path.stat().st_mtime if baseline_path else 0.0,
    )


@lru_cache(maxsize=16)
def _get_cached_reference_pack_loader(
    path_str: str, norm_expected_sha: str | None, verify: bool, allow_empty_props: bool,
    mtime: float, size: int, baseline_path_str: str | None = None, baseline_mtime: float = 0.0,
) -> ReferencePackLoader:
    _ = (mtime, size, baseline_path_str, baseline_mtime)
    return ReferencePackLoader(
        pack_path=Path(path_str), expected_sha256=norm_expected_sha,
        verify_integrity=verify, allow_empty_properties=allow_empty_props,
    )


def clear_reference_pack_loader_cache() -> None:
    """Clear cached ReferencePackLoader instances and file digest cache."""
    _get_cached_reference_pack_loader.cache_clear()
    _cached_sha256_file.cache_clear()


def get_reference_pack_loader(
    pack_id: str | None = None, pack_path: str | Path | None = None,
    *, expected_sha256: str | None = None, verify_integrity: bool = True,
    allow_empty_properties: bool = True,
) -> ReferencePackLoader:
    """Return cached ReferencePackLoader keyed by resolved path, mtime, size, and baseline."""
    path_str, norm_sha, mtime, size, bpath_str, bmtime = resolve_loader_cache_key(
        pack_id, pack_path, expected_sha256
    )
    return _get_cached_reference_pack_loader(
        path_str, norm_sha, verify_integrity, allow_empty_properties, mtime, size, bpath_str, bmtime
    )


def load_bundled_reference_pack(
    pack_id: str, *, verify_integrity: bool = True,
) -> ReferencePackLoader:
    """Load one of the BUNDLED_REFERENCE_PACK_IDS with integrity verification."""
    return get_reference_pack_loader(pack_id=pack_id, verify_integrity=verify_integrity)


__all__ = [
    "BUNDLED_REFERENCE_PACK_FILES",
    "BUNDLED_REFERENCE_PACK_IDS",
    "MAX_DISK_SIZE_BYTES",
    "MAX_LOAD_LATENCY_MS",
    "MAX_MEMORY_BYTES",
    "PACK_V2_SCHEMA_VERSION",
    "ReferencePackLoader",
    "_cached_sha256_file",
    "clear_reference_pack_loader_cache",
    "get_bundled_reference_pack_digests",
    "get_bundled_reference_pack_sha256",
    "get_reference_pack_loader",
    "load_bundled_reference_pack",
    "resolve_bundled_pack_path",
    "resolve_loader_cache_key",
]
