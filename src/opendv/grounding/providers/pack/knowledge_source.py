"""Generalized Pack v2 KnowledgeSource implementing Layer-2a SPI."""

from __future__ import annotations

import re
from collections import OrderedDict, deque
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from opendv.grounding.kernel import IsoCodesTable, load_iso_codes
from opendv.grounding.kernel.char_ngram import CharNgramIndex, DenseRecallIndex, HybridRecallIndex
from opendv.grounding.kernel.lexical import LexicalIndex
from opendv.grounding.providers.fibo.acronyms import expand_financial_tokens
from opendv.grounding.providers.fibo.closure import SubclassClosureResolver
from opendv.grounding.providers.fibo.closure_rules import (
    CMNS_RANGE_ARCHETYPES,
    extract_individual_keys,
    infer_property_pii_fallback,
    verify_expected_sha,
)
from opendv.grounding.providers.fibo.closure_rules import uri_local_name as _loc
from opendv.grounding.providers.pack._scoring import (
    PACK_ID_SPECS,
    PACK_PII_MAP,
    VERTICAL_PACK_ACRONYMS,
    evaluate_pack_candidates,
    expand_pack_tokens,
    infer_primitive_range_archetype,
    load_pack_calibration_params,
    match_pack_values,
)
from opendv.grounding.providers.pack.loader import (
    ReferencePackLoader,
    get_reference_pack_loader,
)
from opendv.grounding.spi import DenseEmbedderPort
from opendv.models.errors import ReferenceOntologyCorruptError
from opendv.models.grounding import (
    ArchetypeKind,
    ColumnEvidence,
    EntryKind,
    InferredValueProfile,
    SemanticContext,
)
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    CalibrationParams,
    KnowledgeItem,
    KnowledgeSourceMetadata,
    RecallHit,
    TableReasoningContext,
)

_ZERO: Final[Decimal] = Decimal("0.0000")
_TOK_RE = re.compile(r"[A-Za-z0-9_]+")
_PACK_BUNDLE_CACHE_MAX: Final[int] = 16
_PackIndexBundle = tuple[
    SubclassClosureResolver,
    set[str],
    dict[str, KnowledgeItem],
    dict[str, str],
    dict[str, tuple[str, str]],
    LexicalIndex,
    CharNgramIndex,
]
_PACK_BUNDLE_CACHE: OrderedDict[tuple[Any, ...], _PackIndexBundle] = OrderedDict()


class ReferencePackKnowledgeSource:
    """Synchronous Pack v2 KnowledgeSource supporting arbitrary vertical and custom packs."""

    def __init__(
        self,
        loader: ReferencePackLoader | None = None,
        *,
        pack_id: str | None = None,
        pack_path: Path | str | None = None,
        pack_bytes: bytes | None = None,
        expected_sha256: str | None = None,
        verify_integrity: bool = True,
        calibration_path: Path | str | None = None,
        config_path: Path | str | None = None,
        acronyms: Mapping[str, Sequence[str]] | None = None,
        conditional_acronyms: (
            Mapping[str, tuple[Sequence[str], AbstractSet[str], AbstractSet[str]]] | None
        ) = None,
        type_priority: Sequence[str] = (),
        inject_fibo_iso_country: bool = False,
        dense_embedder: DenseEmbedderPort | None = None,
    ) -> None:
        if loader is not None:
            if verify_integrity and not loader.integrity_verified:
                raise ReferenceOntologyCorruptError("Unverified ReferencePackLoader")
            if expected_sha256 is not None:
                verify_expected_sha(expected_sha256, loader.pack_sha256)
            self._loader = loader
        elif pack_bytes is not None:
            self._loader = ReferencePackLoader.from_bytes(
                pack_bytes, expected_sha256=expected_sha256, verify_integrity=verify_integrity
            )
        else:
            self._loader = get_reference_pack_loader(
                pack_id=pack_id, pack_path=pack_path,
                expected_sha256=expected_sha256, verify_integrity=verify_integrity,
            )

        ldr = self._loader
        if calibration_path is not None:
            self._cal = Path(calibration_path)
        else:
            base_dir = (
                ldr.pack_path.parent
                if ldr.pack_path is not None
                else Path(__file__).resolve().parent / "packs"
            )
            self._cal = base_dir / f"{ldr.pack_id}_calibration.json"

        self._iso: IsoCodesTable = load_iso_codes()
        self._inject_fibo_iso_country = inject_fibo_iso_country
        self._type_priority = tuple(type_priority)
        self._cond_acronyms = dict(conditional_acronyms or {})
        self._acronyms: dict[str, Sequence[str]] = (
            dict(acronyms or {})
            if "sec" in self._cond_acronyms
            else {**VERTICAL_PACK_ACRONYMS, **(acronyms or {})}
        )

        cache_key = (
            ldr.pack_sha256,
            ldr.pack_id,
            str(Path(config_path).resolve()) if config_path is not None else "",
            self._inject_fibo_iso_country,
            self._type_priority,
            tuple(sorted((k, tuple(v)) for k, v in self._acronyms.items())),
            tuple(
                sorted(
                    (k, (tuple(v[0]), tuple(sorted(v[1])), tuple(sorted(v[2]))))
                    for k, v in self._cond_acronyms.items()
                )
            ),
        )
        cached = _PACK_BUNDLE_CACHE.get(cache_key)
        if cached is not None:
            _PACK_BUNDLE_CACHE.move_to_end(cache_key)
            (
                self._closure,
                self._func,
                self._items,
                self._pat,
                self._ind,
                self._lex,
                ng_idx,
            ) = cached
        else:
            self._closure = SubclassClosureResolver(ldr)
            cls, props = ldr.get_classes(), ldr.get_properties()
            self._func = {
                u
                for u, p in props.items()
                if not p.get("deprecated")
                and (p.get("is_functional") or p.get("is_inverse_functional"))
            } | {
                a["property_uri"]
                for c in cls.values()
                if not c.get("deprecated")
                for a in (c.get("associated_properties") or ())
                if a.get("max_card") == 1 and isinstance(a.get("property_uri"), str)
            }
            self._items = {}
            self._pat = {}
            self._build_items(cls, props)
            self._ind = {}
            self._build_inds(ldr.get_individuals())
            item_list = list(self._items.values())
            self._lex = LexicalIndex(
                config_path=config_path,
                acronyms=self._acronyms,
                conditional_acronyms=self._cond_acronyms or None,
            )
            self._lex.index_items(
                item_list,
                origin_source_id=ldr.pack_id,
                origin_kind="reference_standard",
            )
            ng_idx = CharNgramIndex()
            ng_idx.index_items(
                item_list,
                origin_source_id=ldr.pack_id,
                origin_kind="reference_standard",
            )
            if len(_PACK_BUNDLE_CACHE) >= _PACK_BUNDLE_CACHE_MAX:
                _PACK_BUNDLE_CACHE.popitem(last=False)
            _PACK_BUNDLE_CACHE[cache_key] = (
                self._closure,
                self._func,
                self._items,
                self._pat,
                self._ind,
                self._lex,
                ng_idx,
            )

        dense_idx: DenseRecallIndex | None = None
        if dense_embedder is not None:
            dense_idx = DenseRecallIndex(dense_embedder)
            dense_idx.index_items(
                list(self._items.values()),
                origin_source_id=ldr.pack_id,
                origin_kind="reference_standard",
            )
        self._hybrid = HybridRecallIndex(self._lex, ng_idx, dense_index=dense_idx)

    def _pii(self, uris: Sequence[str]) -> str | None:
        ldr = self._loader
        for u in uris:
            vis, q = {u}, deque([(u, 0)])
            while q:
                curr, d = q.popleft()
                if (ln := _loc(curr)) in PACK_PII_MAP:
                    return PACK_PII_MAP[ln]
                if d < 12:
                    for pid in sorted(ldr.get_direct_superclasses(curr)):
                        if pid not in vis:
                            vis.add(pid)
                            q.append((pid, d + 1))
        return None

    def _rk(self, ru: str) -> tuple[str | None, bool]:
        if ru.startswith(
            ("http://www.w3.org/2001/XMLSchema#", "https://schema.org/", "http://schema.org/")
        ):
            prim = infer_primitive_range_archetype(ru)
            if prim != (None, False):
                return prim
        it = self._items.get(ru)
        if it is not None:
            return (it.semantic_context.archetype, False)
        return (CMNS_RANGE_ARCHETYPES.get(_loc(ru)), False)

    def _build_items(
        self, cls: Mapping[str, Mapping[str, Any]], props: Mapping[str, Mapping[str, Any]]
    ) -> None:
        ldr, clo, iso, items = self._loader, self._closure, self._iso, self._items

        def _put(
            eid: str, lbl: str, ek: EntryKind, src: Mapping[str, Any], pkey: str,
            links: dict[str, list[str]], meta: dict[str, Any], **skw: Any,
        ) -> None:
            items[eid] = KnowledgeItem(
                entry_id=eid, label=lbl, entry_kind=ek, definition=str(src.get("definition", "")),
                aliases=[str(s) for s in src.get("synonyms", ())],
                parent_ids=[str(s) for s in src.get(pkey, ())],
                neighborhood_links=links, replaces_uris=ldr.get_replaces_uris(eid),
                semantic_context=SemanticContext(**skw), metadata=meta,
            )

        for uri, c in sorted(cls.items()):
            if c.get("deprecated"):
                continue
            loc, ra = _loc(uri), c.get("archetype")
            arch: ArchetypeKind | None = (
                "identifier" if loc == "FinancialInstrumentGlobalIdentifier"
                else (ra if isinstance(ra, str) else None)  # type: ignore[assignment]
            )
            pk, auth, ig = PACK_ID_SPECS.get(loc, (None, None, False))
            if self._inject_fibo_iso_country:
                if uri == iso.fibo_currency_uri:
                    pk, auth = "iso_4217_ccy", "ISO_4217"
                elif uri == iso.fibo_country_uri:
                    pk, auth = "iso_3166_country", "ISO_3166"
            if pk:
                self._pat[pk] = uri
            pl = clo.resolve_role_players(uri, reduce_leaves=True) if arch == "party_role" else []
            ids = clo.resolve_identified_entities(uri, reduce_leaves=True) or [
                str(u) for u in c.get("identified_entity_uris", ()) if u
            ]
            _put(
                uri, str(c.get("label", "")), "class", c, "sub_class_of",
                {"disjoint_with": sorted(ldr.get_disjoint_classes(uri)),
                 "is_played_by": pl, "identified_entity_uris": ids},
                {"module": c.get("module", ""), "has_surface_rule": bool(pk), "pattern_key": pk},
                archetype=arch, identified_entity_uri=ids[0] if len(ids) == 1 else None,
                played_by_uri=pl[0] if len(pl) == 1 else None,
                identifier_scope="global_standard" if ig else None, standard_authority=auth,
                pii_category_hint=(
                    None if arch in ("entity", "agreement", "event_occurrence", "party_role")
                    else self._pii([uri])
                ),
            )
        if self._inject_fibo_iso_country and (cu := iso.fibo_country_uri) not in items:
            self._pat["iso_3166_country"] = cu
            _put(
                cu, "country", "class",
                {"definition": "Sovereign country (ISO 3166-1).",
                 "synonyms": ["country code", "iso country", "nation"]},
                "sub_class_of", {},
                {"module": "CMNS", "has_surface_rule": True, "pattern_key": "iso_3166_country"},
                archetype="code_classifier", identifier_scope="global_standard",
                standard_authority="ISO_3166",
            )
        for uri, p in sorted(props.items()):
            if p.get("deprecated"):
                continue
            pt = p.get("property_type")
            doms = sorted(set(p.get("domain", ())) | ldr.get_restriction_domains(uri))
            rngs = sorted(set(p.get("range", ())) | ldr.get_restriction_ranges(uri))
            pa: ArchetypeKind | None = None
            te = rf = pp = id_ent = None
            ib = False
            for ru in rngs:
                rk, rb = self._rk(ru)
                ib = ib or rb
                if rk in (
                    "temporal", "quantity_measure", "code_classifier", "value_object", "identifier"
                ):
                    pa = rk  # type: ignore[assignment]
                    break
                if pt == "ObjectProperty" and rk in (
                    "entity", "agreement", "event_occurrence", "party_role"
                ):
                    te = ru
                    if rk == "party_role":
                        pa, rf = "party_role", ru
                        if (ri := items.get(ru)) is not None:
                            pp = ri.semantic_context.played_by_uri
                    break
            if (
                pt != "ObjectProperty" and p.get("is_inverse_functional")
                and not ib and pa in (None, "value_object", "quantity_measure")
            ):
                pa, id_ent = "identifier", (doms[0] if doms else None)
            pii = self._pii(rngs) or infer_property_pii_fallback(uri)
            _put(
                uri, str(p.get("label", "") or _loc(uri)),
                "object_property" if pt == "ObjectProperty" else "datatype_property",
                p, "sub_property_of",
                {"domain": doms, "range": rngs,
                 "inverse_of": sorted(ldr.get_inverse_properties(uri))},
                {"module": p.get("module", ""), "is_functional": uri in self._func,
                 "is_boolean_datatype": ib},
                archetype=pa, identified_entity_uri=id_ent,
                domain_entity_uri=doms[0] if doms else None, target_entity_uri=te,
                role_uri=rf, played_by_uri=pp, pii_category_hint=pii,
            )

    def _build_inds(self, inds: Mapping[str, Mapping[str, Any]]) -> None:
        ancs = self._loader.derived_indexes.ancestors_with_self
        for iu, ind in sorted(inds.items()):
            if ind.get("deprecated"):
                continue
            ts = [str(t) for t in ind.get("types", ()) if t]
            par = next(
                (t for pr in self._type_priority for t in ts
                 if t in self._items and any(_loc(a) == pr for a in ancs.get(t, {t}))),
                next((t for t in ts if t in self._items), None),
            )
            if par is None:
                continue
            plbl = self._items[par].label
            for rk in extract_individual_keys(iu, ind):
                if nk := rk.strip().casefold():
                    self._ind.setdefault(nk, (par, plbl))

    @property
    def metadata(self) -> KnowledgeSourceMetadata:
        return KnowledgeSourceMetadata(
            source_id=self._loader.pack_id, version=self._loader.version,
            sha256=self._loader.pack_sha256, anchor_entry_kinds=frozenset({"class"}),
            origin_kind="reference_standard",
        )

    @property
    def calibration_params(self) -> CalibrationParams | None:
        return load_pack_calibration_params(self._cal)

    def expand_query_terms(
        self, tokens: Sequence[str], *, context_text: str | None = None,
    ) -> list[str]:
        ct = {t.lower() for t in _TOK_RE.findall(context_text)} if context_text else None
        expanded = (
            expand_financial_tokens(tokens, context_tokens=ct)
            if "sec" in self._cond_acronyms
            else expand_pack_tokens(tokens, self._acronyms, context_tokens=ct)
        )
        return list(dict.fromkeys(t for t in expanded if t))

    def recall_by_text(
        self, query: str, *, entry_kinds: AbstractSet[str] | None = None, top_k: int = 25,
    ) -> list[RecallHit]:
        return self._hybrid.recall_by_text(query, entry_kinds=entry_kinds, top_k=top_k)

    def match_values_or_mentions(
        self, surface_forms: Sequence[str], *, pii_tags: Sequence[str] = (),
        context_hint: str | None = None, structural_patterns: Mapping[str, float] | None = None,
    ) -> list[RecallHit]:
        _ = context_hint
        return match_pack_values(
            self._loader, self._items, self._pat, self._ind, self._iso, surface_forms,
            pii_tags=pii_tags, structural_patterns=structural_patterns,
            inject_fibo_iso_country=self._inject_fibo_iso_country,
        )

    def get_item(self, entry_id: str) -> KnowledgeItem | None:
        return self._items.get(entry_id)

    def get_ancestors(self, entry_id: str, *, max_depth: int = 8) -> list[str]:
        if max_depth <= 0 or entry_id not in self._items:
            return []
        vis: set[str] = {entry_id}
        ancs: list[str] = []
        q: deque[tuple[str, int]] = deque([(entry_id, 0)])
        while q and len(ancs) < max_depth:
            curr, d = q.popleft()
            if (it := self._items.get(curr)) is None:
                continue
            for pid in it.parent_ids:
                if pid not in vis:
                    vis.add(pid)
                    ancs.append(pid)
                    if len(ancs) >= max_depth:
                        return ancs
                    if d + 1 < max_depth:
                        q.append((pid, d + 1))
        return ancs

    def _aligns(self, ua: str, ub: str) -> bool:
        am = self._loader.derived_indexes.ancestors_with_self
        if ua == ub or ub in am.get(ua, ()) or ua in am.get(ub, ()):
            return True
        ib = self._items.get(ub)
        return bool(
            ib and ib.semantic_context.archetype == "party_role"
            and any(self._aligns(ua, p) for p in ib.neighborhood_links.get("is_played_by", ()))
        )

    def evaluate_structured_candidates(
        self, column: ColumnEvidence, profile: InferredValueProfile,
        candidates: Sequence[RecallHit], *, table_context: TableReasoningContext | None = None,
    ) -> list[BackendReasoningResult]:
        return evaluate_pack_candidates(
            self._loader, self._items, self._aligns, column, profile, candidates,
            table_context=table_context,
        )

    def score(self, query: str, entry_id: str) -> Decimal:
        return _ZERO if entry_id not in self._items else self._lex.score(query, entry_id)

    @property
    def has_dense_embedder(self) -> bool:
        """Return True when a DenseEmbedderPort is attached to this pack source."""
        return self._hybrid.has_dense_embedder

    def dense_score(self, query: str, entry_id: str) -> float | None:
        """Return dense cosine score for entry_id, or None when dense_embedder is unset."""
        return None if entry_id not in self._items else self._hybrid.dense_score(query, entry_id)

    def vocabulary_terms(self) -> tuple[str, ...]:
        return self._lex.vocabulary_terms(entry_kinds=frozenset({"class"}))


__all__ = ["ReferencePackKnowledgeSource"]
