"""Layer-1 DomainPack registry and de-financing query helpers.

Never re-export these symbols in `opendv.models.__init__`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence

from opendv.models._domain_pack_builtins import (
    COMMON_DOMAIN_PACK,
    ERP_SAP_DOMAIN_PACK,
    FINANCE_DOMAIN_PACK,
    AcronymContextGuardSpec,
    DomainPackSpec,
    DomainValidatorSpec,
    PairedColumnRuleSpec,
)
from opendv.models._domain_pack_verticals import (
    HEALTHCARE_DOMAIN_PACK,
    MANUFACTURING_DOMAIN_PACK,
    TELECOM_DOMAIN_PACK,
)
from opendv.models._domain_validators import DOMAIN_VALIDATOR_FUNCTIONS, is_valid_uom_code
from opendv.models.diagnostics import KeyTierEnum

BUILTIN_DOMAIN_PACK_IDS: tuple[str, ...] = (
    "common",
    "finance",
    "healthcare",
    "manufacturing",
    "telecom",
    "erp_sap",
)

_BUILTIN_PACKS: dict[str, DomainPackSpec] = {
    p.pack_id: p
    for p in (
        COMMON_DOMAIN_PACK,
        FINANCE_DOMAIN_PACK,
        HEALTHCARE_DOMAIN_PACK,
        MANUFACTURING_DOMAIN_PACK,
        TELECOM_DOMAIN_PACK,
        ERP_SAP_DOMAIN_PACK,
    )
}
_REGISTRY_PACKS: dict[str, DomainPackSpec] = dict(_BUILTIN_PACKS)
_REGISTRY_VALIDATORS: dict[str, Callable[[str], bool]] = dict(DOMAIN_VALIDATOR_FUNCTIONS)

_NON_KEY_DESCRIPTIVE_SUFFIXES: tuple[str, ...] = (
    "_name", "_label", "_desc", "_description", "_amt", "_amount", "_price", "_fee",
    "_cost", "_qty", "_pct", "_rate", "_date", "_dts", "_ts", "_at", "_flag", "_flg",
    "_status", "_notes", "_text",
)
_STD_PATTERN_MATCH_CUTOFF: float = 0.50
_SRC_PREFIX_RE = re.compile(r"^(?:hub_)?(?:sfdc|sap|erp|crm|csv|parquet|tbl)_")


def get_domain_pack(pack_id: str) -> DomainPackSpec:
    """Return registered DomainPackSpec for pack_id or raise ValueError."""
    pack = _REGISTRY_PACKS.get(pack_id)
    if pack is None:
        raise ValueError(f"Unknown domain pack: {pack_id!r}")
    return pack


def list_domain_packs(pack_ids: Sequence[str] | None = None) -> tuple[DomainPackSpec, ...]:
    """Return all registered DomainPackSpecs or those selected by pack_ids."""
    if pack_ids is None:
        return tuple(_REGISTRY_PACKS.values())
    return tuple(get_domain_pack(pid) for pid in pack_ids)


def register_domain_pack(
    pack: DomainPackSpec,
    validator_fns: Mapping[str, Callable[[str], bool]] | None = None,
) -> None:
    """Register a custom DomainPackSpec, failing closed if any validator callable is missing."""
    if pack.pack_id in BUILTIN_DOMAIN_PACK_IDS:
        raise ValueError(f"Cannot overwrite built-in domain pack: {pack.pack_id!r}")
    provided = validator_fns or {}
    resolved: dict[str, Callable[[str], bool]] = {}
    for v in pack.validators:
        fn = provided.get(v.validator_id) or _REGISTRY_VALIDATORS.get(v.validator_id)
        if fn is None or not callable(fn):
            raise ValueError(f"Missing validator callable for {v.validator_id!r}")
        resolved[v.validator_id] = fn
    _REGISTRY_PACKS[pack.pack_id] = pack
    _REGISTRY_VALIDATORS.update(resolved)


def unregister_domain_pack(pack_id: str) -> None:
    """Unregister a custom DomainPackSpec, refusing to unregister built-in packs."""
    if pack_id in BUILTIN_DOMAIN_PACK_IDS:
        raise ValueError(f"Cannot unregister built-in domain pack: {pack_id!r}")
    pack = _REGISTRY_PACKS.pop(pack_id, None)
    if pack is None:
        raise ValueError(f"Unknown domain pack: {pack_id!r}")
    still_used = {
        v.validator_id for p in _REGISTRY_PACKS.values() for v in p.validators
    } | set(DOMAIN_VALIDATOR_FUNCTIONS)
    for v in pack.validators:
        if v.validator_id not in still_used:
            _REGISTRY_VALIDATORS.pop(v.validator_id, None)


def get_domain_validators(
    pack_ids: Sequence[str] | None = None,
) -> dict[str, Callable[[str], bool]]:
    """Return validator_id -> callable mapping across active/selected packs."""
    return {
        v.validator_id: _REGISTRY_VALIDATORS[v.validator_id]
        for p in list_domain_packs(pack_ids)
        for v in p.validators
        if v.validator_id in _REGISTRY_VALIDATORS
    }


def get_foreign_role_prefixes(pack_ids: Sequence[str] | None = None) -> tuple[str, ...]:
    """Return ordered, deduplicated foreign role prefixes across packs."""
    return tuple(
        dict.fromkeys(
            pref for p in list_domain_packs(pack_ids) for pref in p.foreign_role_prefixes
        )
    )


def _singularize_stem(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        return f"{tok[:-3]}y"
    if len(tok) > 4 and tok.endswith(("ches", "shes", "xes", "zes", "sses")):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


def has_foreign_role_prefix(
    col_name: str, *, table_name: str | None = None, is_pk: bool = False,
) -> bool:
    """Return True if col_name has a foreign role prefix passing own-entity & descriptive guards."""
    if is_pk:
        return False
    low = col_name.strip().lower()
    if not low or low.endswith(_NON_KEY_DESCRIPTIVE_SUFFIXES):
        return False
    prefixes = sorted(get_foreign_role_prefixes(), key=len, reverse=True)
    matched_pref = next((pref for pref in prefixes if low.startswith(pref)), None)
    if matched_pref is None:
        return False
    if table_name:
        leaf = table_name.rsplit(":", 1)[-1].rsplit(".", 1)[-1].strip().lower()
        clean_tbl = _SRC_PREFIX_RE.sub("", leaf)
        tbl_stem = _singularize_stem(clean_tbl)
        role_stem = matched_pref.rstrip("_")
        if tbl_stem == role_stem or clean_tbl == role_stem:
            return False
    return True


def get_surrogate_prefix_exempt_keys() -> tuple[str, ...]:
    """Return validator_ids exempt from prefixed_operational_id surrogate classification."""
    return tuple(
        dict.fromkeys(
            v.validator_id
            for p in _REGISTRY_PACKS.values()
            for v in p.validators
            if v.exempt_from_surrogate_prefix
        )
    )


def get_monotonic_int_exempt_keys() -> tuple[str, ...]:
    """Return validator_ids exempt from monotonic_int surrogate classification."""
    return tuple(
        dict.fromkeys(
            v.validator_id
            for p in _REGISTRY_PACKS.values()
            for v in p.validators
            if v.exempt_from_monotonic_int
        )
    )


def get_non_pii_bk_validator_keys() -> tuple[str, ...]:
    """Return validator_ids usable as non-PII natural business keys."""
    return tuple(
        dict.fromkeys(
            v.validator_id
            for p in _REGISTRY_PACKS.values()
            for v in p.validators
            if v.is_non_pii_bk
        )
    )


def get_checksum_validator_keys() -> frozenset[str]:
    """Return validator_ids that perform check-digit validation."""
    return frozenset(
        v.validator_id
        for p in _REGISTRY_PACKS.values()
        for v in p.validators
        if v.has_check_digit
    )


def get_corroboration_required_validator_keys() -> frozenset[str]:
    """Return validator_ids requiring surface/lexical/anchor corroboration."""
    return frozenset(
        v.validator_id
        for p in _REGISTRY_PACKS.values()
        for v in p.validators
        if v.requires_surface_corroboration
    )


def get_acronym_context_guards() -> tuple[AcronymContextGuardSpec, ...]:
    """Return context-gated acronym expansion guards across registered packs."""
    return tuple(g for p in _REGISTRY_PACKS.values() for g in p.acronym_context_guards)


def _is_entity_validator(v: DomainValidatorSpec) -> bool:
    return v.is_non_pii_bk or v.validator_id == "iban"


def _col_matches_validator(low: str, parts: set[str], v: DomainValidatorSpec) -> bool:
    toks = {t.lower() for t in v.column_tokens}
    if low in toks or bool(parts & toks):
        return True
    return bool(v.column_suffixes) and low.endswith(tuple(s.lower() for s in v.column_suffixes))


def is_standard_domain_entity_id(
    col_name: str, structural_patterns: Mapping[str, float] | None = None,
) -> bool:
    """Return True if col_name or structural_patterns identify a standard entity BK."""
    low = col_name.strip().lower()
    if not low:
        return False
    parts = {p for p in re.split(r"[^a-z0-9]+", low) if p}
    packs = _REGISTRY_PACKS.values()
    if structural_patterns and any(
        _is_entity_validator(v)
        and structural_patterns.get(v.validator_id, 0.0) >= _STD_PATTERN_MATCH_CUTOFF
        for p in packs
        for v in p.validators
    ):
        return True
    std_names = {n.lower() for p in packs for n in p.standard_entity_id_names}
    if low in std_names or bool(parts & std_names):
        return True
    if any(
        _is_entity_validator(v) and _col_matches_validator(low, parts, v)
        for p in packs
        for v in p.validators
    ):
        return True
    parts_upper = {p.upper() for p in parts}
    entity_tokens = {
        t.upper()
        for p in packs
        for t in (*p.tier1_key_tokens, *p.tier2_key_tokens)
        if t.upper() != "ICD10"
    }
    return bool(parts_upper & entity_tokens)


def is_tier1_global_bk_column(
    col_name: str, structural_patterns: Mapping[str, float] | None = None,
) -> bool:
    """Return True if col_name or structural_patterns identify a TIER_1_GLOBAL_STANDARD Hub BK."""
    low = col_name.strip().lower()
    if not low:
        return False
    parts = {p for p in re.split(r"[^a-z0-9]+", low) if p}
    packs = _REGISTRY_PACKS.values()
    for p in packs:
        for v in p.validators:
            if v.key_tier == "TIER_1_GLOBAL_STANDARD" and _is_entity_validator(v):
                if (
                    structural_patterns
                    and structural_patterns.get(v.validator_id, 0.0) >= _STD_PATTERN_MATCH_CUTOFF
                ):
                    return True
                if _col_matches_validator(low, parts, v):
                    return True
    col_upper = col_name.strip().upper()
    parts_upper = {p for p in re.split(r"[^A-Z0-9]+", col_upper) if p}
    return any(
        k.upper() in parts_upper or col_upper.endswith(f"_{k.upper()}")
        for p in packs
        for k in p.tier1_key_tokens
        if k.upper() != "ICD10"
    )


def resolve_domain_key_authority(
    col_name: str, *, standard_authority: str | None = None, identifier_scope: str | None = None,
) -> tuple[KeyTierEnum, str | None, str]:
    """Resolve (key_tier, default_bkcc, authority_name) across all registered DomainPacks."""
    au = (standard_authority or "").upper()
    au_norm = re.sub(r"[^A-Z0-9]+", "_", au).strip("_")
    au_parts = {p for p in re.split(r"[^A-Z0-9]+", au) if p}
    col_upper = col_name.strip().upper()
    col_parts = {p for p in re.split(r"[^A-Z0-9]+", col_upper) if p}
    packs = tuple(_REGISTRY_PACKS.values())

    for p in packs:
        for k in p.tier1_key_tokens:
            ku = k.upper()
            if (
                ku in au_parts
                or ku == au_norm
                or ku in col_parts
                or col_upper.endswith(f"_{ku}")
                or (len(ku) >= 3 and ku in au)
            ):
                return ("TIER_1_GLOBAL_STANDARD", "GLOBAL", au or ku)

    if au_norm:
        for p in packs:
            for v in p.validators:
                if v.key_tier == "TIER_1_GLOBAL_STANDARD" and v.standard_authority:
                    va_norm = re.sub(r"[^A-Z0-9]+", "_", v.standard_authority.upper()).strip("_")
                    if au_norm == va_norm:
                        return (
                            "TIER_1_GLOBAL_STANDARD",
                            "GLOBAL",
                            au or v.standard_authority.upper(),
                        )

    for p in packs:
        for k in p.tier2_key_tokens:
            ku = k.upper()
            if (
                ku in au_parts
                or ku == au_norm
                or ku in col_parts
                or col_upper.endswith(f"_{ku}")
                or (len(ku) >= 3 and ku in au)
            ):
                return ("TIER_2_ENTERPRISE_SOR", au or ku, au or ku)

    if identifier_scope == "global_standard":
        return ("TIER_1_GLOBAL_STANDARD", "GLOBAL", au or "GLOBAL")
    if identifier_scope == "enterprise_sor":
        return ("TIER_2_ENTERPRISE_SOR", au or "SOR", au or "SOR")
    return ("TIER_3_LOCAL_SCOPED", None, au or "LOCAL")


def is_candidate_alt_bk_column(col_name: str) -> bool:
    """Return True if col_name matches DomainPack candidate_bk_suffixes or bare standard BK name."""
    low = col_name.strip().lower()
    if not low:
        return False
    return any(
        low.endswith(s.lower()) or low == s.lstrip("_").lower()
        for p in _REGISTRY_PACKS.values()
        for s in p.candidate_bk_suffixes
    )


__all__ = [
    "BUILTIN_DOMAIN_PACK_IDS",
    "COMMON_DOMAIN_PACK",
    "ERP_SAP_DOMAIN_PACK",
    "FINANCE_DOMAIN_PACK",
    "HEALTHCARE_DOMAIN_PACK",
    "MANUFACTURING_DOMAIN_PACK",
    "TELECOM_DOMAIN_PACK",
    "AcronymContextGuardSpec",
    "DomainPackSpec",
    "DomainValidatorSpec",
    "PairedColumnRuleSpec",
    "get_acronym_context_guards",
    "get_checksum_validator_keys",
    "get_corroboration_required_validator_keys",
    "get_domain_pack",
    "get_domain_validators",
    "get_foreign_role_prefixes",
    "get_monotonic_int_exempt_keys",
    "get_non_pii_bk_validator_keys",
    "get_surrogate_prefix_exempt_keys",
    "has_foreign_role_prefix",
    "is_candidate_alt_bk_column",
    "is_standard_domain_entity_id",
    "is_tier1_global_bk_column",
    "is_valid_uom_code",
    "list_domain_packs",
    "register_domain_pack",
    "resolve_domain_key_authority",
    "unregister_domain_pack",
]
