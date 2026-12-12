"""Glossary calibration, DAG alignment, disjointness, and candidate reasoning (Layer-2a).

MUST NOT import `yaml`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final

from opendv.grounding.kernel.pii_core import MASKED_PII_TOKEN, has_redacted_placeholder
from opendv.grounding.providers.glossary._ref_resolution import (
    build_glossary_calibration_params,
    resolve_glossary_ref,
    term_uri,
)
from opendv.grounding.structured.validators import PATTERN_VALIDATORS, compute_structural_patterns
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.grounding import (
    ArchetypeKind,
    ColumnEvidence,
    EntryKind,
    InferredValueProfile,
    OriginKind,
    SemanticContext,
)
from opendv.models.grounding_ext import GlossaryKind, GlossaryTermSpec
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    KnowledgeItem,
    RecallHit,
    TableReasoningContext,
)
from opendv.models.vault_ir import DecimalType

ANCHOR_KINDS: Final[frozenset[str]] = frozenset({"entity", "event", "party_role", "agreement"})
_ARCH: Final[dict[GlossaryKind | None, ArchetypeKind | None]] = {
    None: None, "entity": "entity", "party_role": "party_role", "event": "event_occurrence",
    "agreement": "agreement", "identifier": "identifier", "attribute": "value_object",
    "code": "code_classifier", "temporal": "temporal", "quantity_measure": "quantity_measure",
    "relationship": None,
}
KIND_MAP: Final[dict[GlossaryKind | None, tuple[EntryKind, ArchetypeKind | None]]] = {
    k: ("object_property" if k == "relationship" else "glossary_term", v) for k, v in _ARCH.items()
}
_TMPS: Final[tuple[str, ...]] = ("DATE32", "TIMESTAMP_UTC_US")
_INTS: Final[tuple[str, ...]] = ("INT32", "INT64")


@dataclass(slots=True)
class GlossaryReasoningIndex:
    """Normalized items, structural rule indexes, and symmetric disjointness/inverse graphs."""

    items: dict[str, KnowledgeItem]
    patterns: dict[str, re.Pattern[str]]
    allowed_sets: dict[str, frozenset[str]]
    disjoint_map: dict[str, frozenset[str]]
    inverse_map: dict[str, str]
    validator_ids: dict[str, str]
    has_anchors: bool
    glossary_labels: frozenset[str]


def build_glossary_reasoning_index(
    terms: Mapping[str, GlossaryTermSpec], compiled_patterns: Mapping[str, re.Pattern[str]],
) -> GlossaryReasoningIndex:
    """Build glossary reasoning index."""
    items: dict[str, KnowledgeItem] = {}
    patterns: dict[str, re.Pattern[str]] = {}
    allowed_sets: dict[str, frozenset[str]] = {}
    validator_ids: dict[str, str] = {}
    disj_raw: dict[str, set[str]] = {}
    inv_raw: dict[str, str] = {}
    has_anchors = False

    def _r(ref: str | None) -> str | None:
        return resolve_glossary_ref(ref, terms)

    for tid in sorted(terms):
        sp = terms[tid]
        if sp.validator_id is not None and sp.validator_id not in PATTERN_VALIDATORS:
            raise OpenDVError(
                f"Glossary term '{tid}' has unknown validator_id '{sp.validator_id}'.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        has_anchors = has_anchors or (sp.kind in ANCHOR_KINDS)
        ek, arch = KIND_MAP[sp.kind]
        u = term_uri(tid)
        for dr in sp.disjoint_with:
            if (dj := _r(dr)) and dj != u:
                disj_raw.setdefault(u, set()).add(dj)
                disj_raw.setdefault(dj, set()).add(u)
        if iu := _r(sp.inverse_of):
            inv_raw[u] = iu
            inv_raw.setdefault(iu, u)
        raw_ps = [*([sp.parent] if sp.parent is not None else []), *sp.parents]
        pids = list(dict.fromkeys(pu for pr in raw_ps if (pu := _r(pr))))
        du = _r(sp.domain_entity) or (u if sp.kind in ANCHOR_KINDS else None)
        tu, idu, pbu = _r(sp.target_entity), _r(sp.identifies), _r(sp.played_by)
        ru = _r(sp.role) if sp.role is not None else (u if sp.kind == "party_role" else None)
        if tid in compiled_patterns:
            patterns[u] = compiled_patterns[tid]
        if sp.allowed_values:
            allowed_sets[u] = frozenset(s.casefold() for v in sp.allowed_values if (s := v.strip()))
        if sp.validator_id is not None:
            validator_ids[u] = sp.validator_id
        items[u] = KnowledgeItem(
            entry_id=u, label=sp.label, entry_kind=ek, definition=sp.definition,
            aliases=list(sp.aliases), parent_ids=pids,
            neighborhood_links={
                "domain": [du] if du else [], "target": [tu] if tu else [],
                "range": [tu] if tu else [], "is_played_by": [pbu] if pbu else [],
                "disjoint_with": [], "inverse_of": [],
                "identified_entity_uris": [idu] if idu else [],
            },
            semantic_context=SemanticContext(
                archetype=arch, identified_entity_uri=idu, domain_entity_uri=du,
                target_entity_uri=tu, role_uri=ru, played_by_uri=pbu,
                identifier_scope=sp.identifier_scope,
                pii_category_hint=None if sp.kind in ANCHOR_KINDS else sp.pii_category_hint,
            ),
            metadata={
                "term_id": tid, "kind": sp.kind, "expected_type": sp.expected_type,
                "allowed_values": list(sp.allowed_values), "pattern": sp.pattern,
                "validator_id": sp.validator_id, "played_by": sp.played_by, "role": sp.role,
                "has_surface_rule": bool(sp.allowed_values or sp.pattern or sp.validator_id),
            },
        )
    for u, ps in disj_raw.items():
        if u in items:
            items[u].neighborhood_links["disjoint_with"] = sorted(ps)
    for u, iv in inv_raw.items():
        if u in items:
            items[u].neighborhood_links["inverse_of"] = [iv]
    return GlossaryReasoningIndex(
        items=items, patterns=patterns, allowed_sets=allowed_sets,
        disjoint_map={u: frozenset(ps) for u, ps in disj_raw.items()},
        inverse_map=inv_raw, validator_ids=validator_ids, has_anchors=has_anchors,
        glossary_labels=frozenset(s.label for s in terms.values() if s.label),
    )


def _played_uris(item: KnowledgeItem | None) -> list[str]:
    if item is None or item.semantic_context.archetype != "party_role":
        return []
    out = list(item.neighborhood_links.get("is_played_by", ()))
    if item.semantic_context.played_by_uri:
        out.append(item.semantic_context.played_by_uri)
    return out


def _aligns_inner(
    items: Mapping[str, KnowledgeItem], ancestors_fn: Callable[[str, int], list[str]],
    ua: str, ub: str, visited: set[tuple[str, str]],
) -> bool:
    if ua == ub:
        return True
    if (ua, ub) in visited:
        return False
    visited.add((ua, ub))
    if ub in set(ancestors_fn(ua, 8)) or ua in set(ancestors_fn(ub, 8)):
        return True
    return any(
        _aligns_inner(items, ancestors_fn, ua, pb, visited) for pb in _played_uris(items.get(ub))
    ) or any(
        _aligns_inner(items, ancestors_fn, pa, ub, visited) for pa in _played_uris(items.get(ua))
    )


def aligns_glossary_uris(
    items: Mapping[str, KnowledgeItem], ancestors_fn: Callable[[str, int], list[str]],
    uri_a: str | None, uri_b: str | None,
) -> bool:
    """Return True if uri_a aligns with uri_b via multi-parent DAG closure or played_by."""
    return bool(uri_a and uri_b and _aligns_inner(items, ancestors_fn, uri_a, uri_b, set()))


def are_glossary_uris_disjoint(
    disjoint_map: Mapping[str, AbstractSet[str]], ancestors_fn: Callable[[str, int], list[str]],
    uri_a: str | None, uri_b: str | None,
) -> bool:
    """Return True if ancestor closures of uri_a and uri_b share a disjointness edge."""
    if not uri_a or not uri_b:
        return False
    ca = {uri_a, *ancestors_fn(uri_a, 8)}
    return bool(ca & {d for n in (uri_b, *ancestors_fn(uri_b, 8)) for d in disjoint_map.get(n, ())})


def _sdec(base: str, span: str, ratio: float, cap: str | None = None) -> Decimal:
    v = Decimal(base) + Decimal(span) * Decimal(str(round(ratio, 4)))
    out = min(Decimal(cap), v) if cap else v
    return out.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)


def _clean_strs(vals: Sequence[object]) -> list[str]:
    return [
        s for v in vals if v is not None and (s := str(v).strip())
        and s != MASKED_PII_TOKEN and not has_redacted_placeholder(s)
    ]


def match_glossary_values(
    index: GlossaryReasoningIndex, surface_forms: Sequence[str], *,
    source_id: str, origin_kind: OriginKind, pii_tags: Sequence[str] = (),
    context_hint: str | None = None, structural_patterns: Mapping[str, float] | None = None,
) -> list[RecallHit]:
    """Match surface/structural rules."""
    _ = context_hint
    if pii_tags:
        return []
    cleaned = _clean_strs(surface_forms)
    pats: Mapping[str, float] = (
        structural_patterns if structural_patterns is not None
        else (compute_structural_patterns(cleaned) if cleaned else {})
    )
    if not cleaned and not pats:
        return []
    hits: dict[str, RecallHit] = {}

    def _rec(uri: str, sc: Decimal) -> None:
        if uri not in hits or sc > hits[uri].raw_score:
            it = index.items[uri]
            hits[uri] = RecallHit(
                entry_id=uri, label=it.label, entry_kind=it.entry_kind, raw_score=sc,
                origin_source_id=source_id, origin_kind=origin_kind,
            )

    for uri, vid in index.validator_ids.items():
        r = pats.get(vid, 0.0)
        if r == 0.0 and vid not in pats and cleaned and structural_patterns is None:
            r = sum(1 for v in cleaned if PATTERN_VALIDATORS[vid](v)) / float(len(cleaned))
        if r >= 0.50:
            _rec(uri, _sdec("0.7200", "0.2600", r, "0.9800"))
    if cleaned:
        n_c = float(len(cleaned))
        for uri, alw in index.allowed_sets.items():
            if (r := sum(1 for v in cleaned if v.casefold() in alw) / n_c) >= 0.50:
                _rec(uri, _sdec("0.7200", "0.2600", r, "0.9800"))
        for uri, pat in index.patterns.items():
            if (r := sum(1 for v in cleaned if pat.fullmatch(v) is not None) / n_c) >= 0.50:
                _rec(uri, _sdec("0.6800", "0.2000", r))
    return sorted(hits.values(), key=lambda h: (-h.raw_score, h.entry_id))[:25]


def evaluate_glossary_candidates(
    index: GlossaryReasoningIndex, ancestors_fn: Callable[[str, int], list[str]],
    column: ColumnEvidence, profile: InferredValueProfile, candidates: Sequence[RecallHit], *,
    table_context: TableReasoningContext | None = None,
) -> list[BackendReasoningResult]:
    """Evaluate RecallHits."""
    dl, il, sh = profile.declared_logical_type, profile.inferred_logical_type, profile.shape
    pats = sh.structural_patterns
    tmp = (
        dl in _TMPS or il in _TMPS
        or pats.get("iso_date", 0.0) >= 0.80 or pats.get("iso_timestamp", 0.0) >= 0.80
    )
    bl = dl == "BOOLEAN" or il == "BOOLEAN"
    num = not (tmp or bl) and (
        dl in _INTS or il in _INTS or isinstance(dl, DecimalType) or isinstance(il, DecimalType)
    )
    flt = isinstance(dl, DecimalType) or isinstance(il, DecimalType)
    samples = list(sh.observed_enum_values) or _clean_strs(column.sample_values)
    top_a = (
        ah[0].entry_id
        if (table_context and (ah := table_context.anchor_hypotheses) and ah[0].confidence >= 0.65)
        else None
    )
    fk_t = table_context.fk_targets.get(column.column_name) if table_context else None

    def al(ua: str | None, ub: str | None) -> bool:
        return aligns_glossary_uris(index.items, ancestors_fn, ua, ub)

    results: list[BackendReasoningResult] = []
    for hit in candidates:
        if (item := index.items.get(hit.entry_id)) is None:
            continue
        sem, exp = item.semantic_context, item.metadata.get("expected_type")
        arch, veto, sr, inv, notes = sem.archetype, None, 0.2, 0.0, []
        if exp in ("date", "timestamp") and (num or bl):
            veto = "expected_temporal_contradicts_numeric_or_boolean"
        elif exp == "boolean" and (num or tmp):
            veto = "expected_boolean_contradicts_non_boolean"
        elif exp in ("integer", "number", "decimal") and (tmp or bl):
            veto = "expected_numeric_contradicts_temporal_or_boolean"
        elif exp == "integer" and flt:
            veto = "expected_integer_contradicts_decimal"
        elif exp is None and arch == "temporal" and (num or bl):
            veto = "temporal_archetype_contradicts_numeric_or_boolean"
        elif exp is None and arch == "quantity_measure" and (tmp or bl):
            veto = "quantity_measure_contradicts_temporal_or_boolean"

        if veto is None:
            if exp in ("date", "timestamp") and tmp:
                sr, notes = 0.9, ["expected_temporal_match"]
            elif exp == "boolean" and bl:
                sr, notes = 0.9, ["expected_boolean_match"]
            elif exp in ("integer", "number", "decimal") and num:
                sr, notes = 0.9, ["expected_numeric_match"]
            elif exp in ("number", "decimal", "integer") and (
                dl == "UTF8_STRING" and sh.numeric_min is None
            ):
                sr, notes = -0.8, ["expected_numeric_string_mismatch"]
            elif exp is None and arch == "temporal" and tmp:
                sr, notes = 0.9, ["temporal_archetype_match"]
            elif exp is None and arch == "quantity_measure" and num:
                sr, notes = 0.9, ["quantity_measure_archetype_match"]

            if (vid := index.validator_ids.get(hit.entry_id)) is not None:
                vr = (
                    sum(1 for v in samples if PATTERN_VALIDATORS[vid](v)) / float(len(samples))
                    if (not pats and samples and not profile.pii_tags) else pats.get(vid, 0.0)
                )
                if vr >= 0.50:
                    sr = max(sr, 0.95)
                    notes.append("validator_match")
                elif (samples and not profile.pii_tags) or sh.profiled_non_null_count > 0:
                    sr = min(sr, -0.8)
                    notes.append("validator_mismatch")

            if samples and not profile.pii_tags:
                n_s = float(len(samples))
                if (alw := index.allowed_sets.get(hit.entry_id)) is not None:
                    ok = sum(1 for v in samples if v.casefold() in alw) / n_s >= 0.50
                    sr = max(sr, 0.95) if ok else min(sr, -0.8)
                    notes.append("allowed_values_match" if ok else "allowed_values_mismatch")
                elif (pat := index.patterns.get(hit.entry_id)) is not None:
                    ok = sum(1 for v in samples if pat.fullmatch(v) is not None) / n_s >= 0.50
                    sr = max(sr, 0.85) if ok else min(sr, -0.8)
                    notes.append("pattern_match" if ok else "pattern_mismatch")

            is_op = item.entry_kind == "object_property"
            is_anc = item.metadata.get("kind") in ANCHOR_KINDS
            if fk_t is not None and (
                al(sem.target_entity_uri, fk_t) or al(sem.identified_entity_uri, fk_t)
                or (is_anc and al(item.entry_id, fk_t))
            ):
                sr = max(sr, 0.85)
                notes.append("fk_range_aligned")
                if is_op and (top_a is None or al(sem.domain_entity_uri, top_a)):
                    inv = 0.3
            if (
                top_a is not None and al(sem.domain_entity_uri, top_a)
                and not (fk_t and arch == "identifier" and not al(fk_t, top_a))
                and not (is_anc and not column.is_pk and fk_t is None and sh.distinct_ratio < 0.50)
            ):
                sr = min(1.0, max(sr, 0.55) + 0.15)
                notes.append("domain_matches_anchor")
                if is_op and (
                    item.neighborhood_links.get("inverse_of") or "fk_range_aligned" in notes
                ):
                    inv = max(inv, 0.3)
            if top_a is not None and al(sem.identified_entity_uri, top_a) and (
                fk_t is None or al(fk_t, top_a)
            ):
                sr = max(sr, 0.85 if (column.is_pk or sh.distinct_ratio >= 0.90) else 0.65)
                notes.append("identifies_anchor")
            if (
                is_op and top_a is not None and "domain_matches_anchor" not in notes
                and al(sem.target_entity_uri, top_a) and (
                    item.neighborhood_links.get("inverse_of")
                    or (fk_t is not None and al(sem.domain_entity_uri, fk_t))
                )
            ):
                inv = -0.4
                notes.append("inverse_direction_mismatch")
            if top_a is not None and not (fk_t is not None and "fk_range_aligned" in notes):
                owners = [u for u in (sem.domain_entity_uri, sem.identified_entity_uri) if u] or (
                    [item.entry_id] if is_anc else []
                )
                if any(
                    are_glossary_uris_disjoint(index.disjoint_map, ancestors_fn, u, top_a)
                    for u in owners
                ):
                    notes.append("disjoint_with_anchor")
                    if arch == "identifier":
                        inv = -0.7

        results.append(BackendReasoningResult(
            entry_id=hit.entry_id, shape_range_score=-1.0 if veto else sr,
            hard_veto=veto is not None, veto_reason=veto, inverse_direction_score=inv,
            semantic_context=sem, support_detail=",".join(notes) or (
                "" if veto else "glossary_term_match"
            ),
        ))
    return results


__all__ = [
    "ANCHOR_KINDS", "KIND_MAP", "GlossaryReasoningIndex", "aligns_glossary_uris",
    "are_glossary_uris_disjoint", "build_glossary_calibration_params",
    "build_glossary_reasoning_index", "evaluate_glossary_candidates",
    "match_glossary_values", "resolve_glossary_ref", "term_uri",
]
