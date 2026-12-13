"""Shared surface-pattern specs, PII hint map, and scoring helpers (Layer-2a)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Final

from opendv.grounding.kernel.pii_core import MASKED_PII_TOKEN, has_redacted_placeholder
from opendv.grounding.providers.fibo.acronyms import (
    check_arch_type_veto,
    quantize_recall_score,
    score_candidate_shape_range,
)
from opendv.grounding.providers.fibo.closure_rules import (
    BENCHMARK_LOCALS,
    FIBO_ID_SPECS,
    FIBO_PII_MAP,
    infer_xsd_range_archetype,
    uri_local_name,
)
from opendv.grounding.structured.validators import compute_structural_patterns
from opendv.models.grounding import (
    ColumnEvidence,
    EntryKind,
    InferredValueProfile,
)
from opendv.models.grounding_spi import (
    BackendReasoningResult,
    CalibrationParams,
    KnowledgeItem,
    RecallHit,
    TableReasoningContext,
)
from opendv.models.vault_ir import DecimalType

if TYPE_CHECKING:
    from opendv.grounding.kernel import IsoCodesTable
    from opendv.grounding.providers.pack.loader import ReferencePackLoader

# Canonical pattern keys match opendv.models.domain_packs; alias map resolves legacy names.
PATTERN_KEY_ALIASES: Final[dict[str, str]] = {
    "gs1_gtin": "gtin",
    "gs1_gln": "gln",
    "e164_msisdn": "e164",
}
_REVERSE_PATTERN_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "gtin": ("gs1_gtin",),
    "gln": ("gs1_gln",),
    "e164": ("e164_msisdn",),
}

PACK_ID_SPECS: Final[dict[str, tuple[str | None, str | None, bool]]] = {
    **FIBO_ID_SPECS,
    "NationalProviderIdentifier": ("npi", "CMS_NPPES", True),
    "GlobalTradeItemNumber": ("gtin", "GS1", True),
    "GlobalLocationNumber": ("gln", "GS1", True),
    "InternationalMobileEquipmentIdentity": ("imei", "3GPP_GSMA", True),
    "InternationalMobileSubscriberIdentity": ("imsi", "ITU_E212", True),
    "MobileSubscriberISDNNumber": ("e164", "ITU_E164", True),
}

PACK_PII_MAP: Final[dict[str, str]] = {
    **FIBO_PII_MAP,
    "InternationalBankAccountIdentifier": "IBAN",
    "HumanName": "PERSON_NAME",
    "PatientName": "PERSON_NAME",
    "SubscriberName": "PERSON_NAME",
    "MedicalRecordNumber": "MEDICAL_RECORD",
    "InternationalMobileSubscriberIdentity": "DEVICE_ID",
    "MobileSubscriberISDNNumber": "PHONE",
    "ContactPoint": "CONTACT",
    "email": "EMAIL",
    "telephone": "PHONE",
    "birthDate": "DOB",
}

VERTICAL_PACK_ACRONYMS: Final[dict[str, list[str]]] = {
    "npi": ["national", "provider", "identifier"],
    "mrn": ["medical", "record", "number"],
    "loinc": ["logical", "observation", "identifiers", "names", "and", "codes"],
    "snomed": ["systematized", "nomenclature", "of", "medicine"],
    "rxnorm": ["normalized", "medication", "name"],
    "gtin": ["global", "trade", "item", "number"],
    "gln": ["global", "location", "number"],
    "sscc": ["serial", "shipping", "container", "code"],
    "bom": ["bill", "of", "materials"],
    "uom": ["unit", "of", "measure"],
    "sku": ["stock", "keeping", "unit"],
    "imei": ["international", "mobile", "equipment", "identity"],
    "imsi": ["international", "mobile", "subscriber", "identity"],
    "msisdn": ["mobile", "subscriber", "isdn", "number"],
    "iccid": ["integrated", "circuit", "card", "identifier"],
    "cdr": ["call", "detail", "record"],
    "cfs": ["customer", "facing", "service"],
    "rfs": ["resource", "facing", "service"],
    "cpe": ["customer", "premises", "equipment"],
    "esim": ["embedded", "sim"],
}

_SCHEMAORG_PREFIXES: Final[tuple[str, str]] = ("https://schema.org/", "http://schema.org/")
_SCHEMAORG_TEMPORALS: Final[frozenset[str]] = frozenset({"date", "datetime", "time"})
_SCHEMAORG_NUMERICS: Final[frozenset[str]] = frozenset({"number", "integer", "float"})


def resolve_pattern_ratio(patterns: Mapping[str, float], pattern_key: str | None) -> float:
    """Resolve structural pattern match ratio checking canonical and aliased keys."""
    if not pattern_key:
        return 0.0
    if pattern_key in patterns:
        return patterns[pattern_key]
    canon = PATTERN_KEY_ALIASES.get(pattern_key, pattern_key)
    if canon in patterns:
        return patterns[canon]
    for alias in _REVERSE_PATTERN_ALIASES.get(canon, ()):
        if alias in patterns:
            return patterns[alias]
    return 0.0


def infer_primitive_range_archetype(range_uri: str) -> tuple[str | None, bool]:
    """Infer (archetype, is_boolean) for XSD and Schema.org primitive datatype URIs."""
    if range_uri.startswith("http://www.w3.org/2001/XMLSchema#"):
        return infer_xsd_range_archetype(range_uri)
    if range_uri.startswith(_SCHEMAORG_PREFIXES):
        frag = uri_local_name(range_uri).lower()
        if frag == "boolean":
            return (None, True)
        if frag in _SCHEMAORG_TEMPORALS:
            return ("temporal", False)
        if frag in _SCHEMAORG_NUMERICS:
            return ("quantity_measure", False)
        if frag in ("text", "url"):
            return ("value_object", False)
    return (None, False)


def expand_pack_tokens(
    tokens: Sequence[str],
    acronyms: Mapping[str, Sequence[str]],
    *,
    context_tokens: set[str] | None = None,
) -> list[str]:
    """Expand acronym tokens using pack-configured acronym dictionary."""
    _ = context_tokens
    out: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low in acronyms:
            out.extend(str(x) for x in acronyms[low])
        else:
            out.append(low)
    return out


def load_pack_calibration_params(cal_path: Path) -> CalibrationParams | None:
    """Load optional empirical CalibrationParams sidecar JSON from disk."""
    if not cal_path.is_file():
        return None
    raw = json.loads(cal_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return CalibrationParams.model_validate(raw)
    upd = {
        k: v
        for k, v in raw.items()
        if k not in ("schema_version", "split_seed", "heldout_metrics")
    }
    upd["calibration_mode"] = "empirical_calibrated"
    return CalibrationParams.model_validate(upd)


def match_pack_values(
    loader: ReferencePackLoader,
    items: Mapping[str, KnowledgeItem],
    pat_map: Mapping[str, str],
    ind_map: Mapping[str, tuple[str, str]],
    iso: IsoCodesTable,
    surface_forms: Sequence[str],
    *,
    pii_tags: Sequence[str] = (),
    structural_patterns: Mapping[str, float] | None = None,
    inject_fibo_iso_country: bool = False,
) -> list[RecallHit]:
    """Match surface codes, structural patterns, and lifted individuals for a ReferencePack."""
    cln = [
        s
        for v in surface_forms
        if v is not None
        and (s := str(v).strip())
        and s != MASKED_PII_TOKEN
        and not has_redacted_placeholder(s)
    ]
    if structural_patterns is None:
        if pii_tags or not cln:
            return []
        pats: Mapping[str, float] = compute_structural_patterns(cln)
    else:
        pats = structural_patterns
    hits: dict[str, RecallHit] = {}

    def _add(eid: str, ek: EntryKind, r: float) -> None:
        if (it := items.get(eid)) is None:
            return
        sc = quantize_recall_score(r)
        if eid not in hits or sc > hits[eid].raw_score:
            hits[eid] = RecallHit(
                entry_id=eid,
                label=it.label,
                entry_kind=ek,
                raw_score=sc,
                origin_source_id=loader.pack_id,
                origin_kind="reference_standard",
            )

    for pk, uri in pat_map.items():
        if (r := resolve_pattern_ratio(pats, pk)) >= 0.50:
            _add(uri, "class", r)
    if cln and not pii_tags:
        nc = float(len(cln))
        if inject_fibo_iso_country:
            for names, uri in (
                (iso.currency_names, iso.fibo_currency_uri),
                (iso.country_names, iso.fibo_country_uri),
            ):
                ns = {n.casefold() for n in names.values()}
                if (r := sum(1 for v in cln if v.casefold() in ns) / nc) >= 0.50:
                    _add(uri, "class", r)
        for (pu, _), c in Counter(
            m for v in cln if (m := ind_map.get(v.casefold())) is not None
        ).items():
            if (r := c / nc) >= 0.50:
                _add(pu, "individual_lifted", r)
    return sorted(hits.values(), key=lambda h: (-h.raw_score, h.entry_id))[:25]


def evaluate_pack_candidates(
    loader: ReferencePackLoader,
    items: Mapping[str, KnowledgeItem],
    aligns: Callable[[str, str], bool],
    column: ColumnEvidence,
    profile: InferredValueProfile,
    candidates: Sequence[RecallHit],
    *,
    table_context: TableReasoningContext | None = None,
) -> list[BackendReasoningResult]:
    """Evaluate shape/range/inverse/disjointness constraints for Pack v2 candidate hits."""
    dl, il, sh = profile.declared_logical_type, profile.inferred_logical_type, profile.shape
    pats = sh.structural_patterns
    t = (
        "DATE32" in (dl, il)
        or "TIMESTAMP_UTC_US" in (dl, il)
        or pats.get("iso_date", 0.0) >= 0.80
        or pats.get("iso_timestamp", 0.0) >= 0.80
    )
    b = "BOOLEAN" in (dl, il)
    n = not (t or b) and (
        dl in ("INT32", "INT64")
        or isinstance(dl, DecimalType)
        or il in ("INT32", "INT64")
        or isinstance(il, DecimalType)
    )
    f = isinstance(dl, DecimalType) or isinstance(il, DecimalType)
    cat = "UTF8_STRING" in (dl, il) and not (t or b or f)
    uniq = column.is_pk or sh.distinct_ratio >= 0.95
    top_a = (
        table_context.anchor_hypotheses[0].entry_id
        if (table_context and table_context.anchor_hypotheses)
        else None
    )
    fk = table_context.fk_targets.get(column.column_name) if table_context else None
    am, res = loader.derived_indexes.ancestors_with_self, []
    for hit in candidates:
        hid = hit.entry_id
        if (item := items.get(hid)) is None:
            res.append(
                BackendReasoningResult(
                    entry_id=hid,
                    shape_range_score=-1.0,
                    hard_veto=True,
                    veto_reason="deprecated_or_unknown",
                )
            )
            continue
        sem, veto, inv, sr, notes = item.semantic_context, None, 0.0, 0.2, []
        if hit.entry_kind == "individual_lifted":
            if not cat:
                veto = "individual_lifted_non_categorical"
            elif any(uri_local_name(u) in BENCHMARK_LOCALS for u in am.get(hid, {hid})):
                sem = sem.model_copy(update={"archetype": "code_classifier"})
                sr, notes = 0.9, ["categorical_benchmark_individual"]
            else:
                sr, notes = 0.85, ["categorical_lifted_individual"]
        else:
            pb, ta = bool(item.metadata.get("is_boolean_datatype")), sem.archetype
            veto = check_arch_type_veto(ta, pb, is_num=n, is_temp=t, is_bool=b, is_float=f)
            if veto is None:
                pat_key = item.metadata.get("pattern_key")
                eff_pats = (
                    {**pats, pat_key: resolve_pattern_ratio(pats, pat_key)}
                    if isinstance(pat_key, str)
                    and pat_key not in pats
                    and resolve_pattern_ratio(pats, pat_key) > 0.0
                    else pats
                )
                sr = score_candidate_shape_range(
                    ta,
                    pb,
                    pat_key,
                    eff_pats,
                    is_temp=t,
                    is_bool=b,
                    is_num=n,
                    is_float=f,
                    is_cat=cat,
                    is_uniq=uniq,
                    decl=dl,
                    look_enum=sh.looks_like_enum,
                    dist_ratio=sh.distinct_ratio,
                    num_min=sh.numeric_min,
                )
                if item.entry_kind in ("object_property", "datatype_property"):
                    if item.metadata.get("is_functional") and uniq:
                        sr = min(1.0, sr + 0.25)
                        notes.append("functional_key_signal")
                    lk = item.neighborhood_links
                    doms, rngs = lk.get("domain", ()), lk.get("range", ())
                    hi = bool(lk.get("inverse_of"))
                    if top_a is not None:
                        md = [d for d in doms if aligns(d, top_a)]
                        if md:
                            sem = sem.model_copy(update={"domain_entity_uri": md[0]})
                        ra = any(aligns(r, top_a) for r in rngs)
                        fkr = bool(fk and any(aligns(r, fk) for r in rngs))
                        fkd = bool(fk and any(aligns(d, fk) for d in doms))
                        inv = (
                            0.3
                            if (md and (hi or fkr))
                            else (-0.4 if (not md and ra and (hi or fkd or doms)) else 0.0)
                        )
                        if any(loader.are_disjoint(d, top_a) for d in doms):
                            notes.append("disjoint_with_anchor")
        res.append(
            BackendReasoningResult(
                entry_id=hid,
                shape_range_score=-1.0 if veto else sr,
                hard_veto=veto is not None,
                veto_reason=veto,
                inverse_direction_score=inv,
                semantic_context=sem,
                support_detail=",".join(notes),
            )
        )
    return res


__all__ = [
    "PACK_ID_SPECS",
    "PACK_PII_MAP",
    "PATTERN_KEY_ALIASES",
    "VERTICAL_PACK_ACRONYMS",
    "evaluate_pack_candidates",
    "expand_pack_tokens",
    "infer_primitive_range_archetype",
    "load_pack_calibration_params",
    "match_pack_values",
    "resolve_pattern_ratio",
]
