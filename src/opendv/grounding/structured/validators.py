"""Domain-neutral structural format and check-digit validators (Layer-2a)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence

from opendv.grounding.kernel import load_iso_codes
from opendv.models._domain_validators import (
    is_valid_aba_routing,
    is_valid_cusip,
    is_valid_duns,
    is_valid_e164,
    is_valid_figi,
    is_valid_gln,
    is_valid_gtin,
    is_valid_iban,
    is_valid_iccid,
    is_valid_icd10,
    is_valid_imei,
    is_valid_isin,
    is_valid_iso_date,
    is_valid_iso_timestamp,
    is_valid_lei,
    is_valid_loinc,
    is_valid_ndc,
    is_valid_npi,
    is_valid_sap_dats,
    is_valid_sedol,
    is_valid_sscc,
    is_valid_ulid,
    is_valid_uom_code,
    is_valid_uuid_v4,
    is_valid_uuid_v7,
    is_valid_vin,
)
from opendv.models.domain_packs import get_domain_validators

_BIC_RE = re.compile(r"^[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}(?:[A-Z0-9]{3})?$")
_IMSI_RE = re.compile(r"^[2-7]\d{14}$")

is_valid_e164_phone = is_valid_e164


def is_valid_imsi(value: str) -> bool:
    """Validate 15-digit ITU-T E.212 IMSI with valid MCC leading digit (2-7)."""
    return bool(_IMSI_RE.fullmatch(value.strip()))


def is_valid_swift_bic(value: str) -> bool:
    """Validate 8- or 11-char ISO 9362 SWIFT/BIC with ISO 3166-1 country check."""
    s = value.strip()
    if not _BIC_RE.fullmatch(s):
        return False
    return s[4:6] in load_iso_codes().country_alpha2


def is_valid_iso_4217_ccy(value: str) -> bool:
    """Validate 3-letter uppercase ISO 4217 currency code."""
    s = value.strip()
    return len(s) == 3 and s in load_iso_codes().currency_codes


def is_valid_iso_3166_country(value: str) -> bool:
    """Validate ISO 3166-1 alpha-2 or alpha-3 country code."""
    s = value.strip()
    if len(s) not in (2, 3):
        return False
    iso = load_iso_codes()
    return s in iso.country_alpha2 or s in iso.country_alpha3


class _AliasedValidatorMapping(Mapping[str, Callable[[str], bool]]):
    """Read-only validator mapping exposing canonical keys on iteration and resolving aliases."""

    def __init__(
        self,
        canonical: Mapping[str, Callable[[str], bool]],
        aliases: Mapping[str, str],
    ) -> None:
        self._canonical = dict(canonical)
        self._aliases = dict(aliases)

    def __getitem__(self, key: str) -> Callable[[str], bool]:
        return self._canonical[self._aliases.get(key, key)]

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        return self._aliases.get(key, key) in self._canonical

    def __iter__(self) -> Iterator[str]:
        return iter(self._canonical)

    def __len__(self) -> int:
        return len(self._canonical)


_PATTERN_ALIASES: Mapping[str, str] = {
    "gs1_gtin": "gtin",
    "gs1_gln": "gln",
    "e164_msisdn": "e164",
}

PATTERN_VALIDATORS: Mapping[str, Callable[[str], bool]] = _AliasedValidatorMapping(
    canonical={
        **get_domain_validators(),
        "swift_bic": is_valid_swift_bic,
        "iso_4217_ccy": is_valid_iso_4217_ccy,
        "iso_3166_country": is_valid_iso_3166_country,
        "imsi": is_valid_imsi,
    },
    aliases=_PATTERN_ALIASES,
)

STRUCTURAL_PATTERN_KEYS: tuple[str, ...] = tuple(PATTERN_VALIDATORS.keys())


def compute_structural_patterns(values: Sequence[str]) -> dict[str, float]:
    """Compute per-validator match ratios in [0.0, 1.0] over cleaned non-null values."""
    total = len(values)
    if total == 0:
        return {}
    active: dict[str, Callable[[str], bool]] = {
        **get_domain_validators(),
        **dict(PATTERN_VALIDATORS),
    }
    patterns: dict[str, float] = {}
    for key, validator in active.items():
        matches = sum(1 for val in values if validator(val))
        if matches > 0:
            patterns[key] = min(1.0, max(0.0, float(matches) / float(total)))
    return patterns


__all__ = [
    "PATTERN_VALIDATORS",
    "STRUCTURAL_PATTERN_KEYS",
    "compute_structural_patterns",
    "is_valid_aba_routing",
    "is_valid_cusip",
    "is_valid_duns",
    "is_valid_e164",
    "is_valid_e164_phone",
    "is_valid_figi",
    "is_valid_gln",
    "is_valid_gtin",
    "is_valid_iban",
    "is_valid_iccid",
    "is_valid_icd10",
    "is_valid_imei",
    "is_valid_imsi",
    "is_valid_isin",
    "is_valid_iso_3166_country",
    "is_valid_iso_4217_ccy",
    "is_valid_iso_date",
    "is_valid_iso_timestamp",
    "is_valid_lei",
    "is_valid_loinc",
    "is_valid_ndc",
    "is_valid_npi",
    "is_valid_sap_dats",
    "is_valid_sedol",
    "is_valid_sscc",
    "is_valid_swift_bic",
    "is_valid_ulid",
    "is_valid_uom_code",
    "is_valid_uuid_v4",
    "is_valid_uuid_v7",
    "is_valid_vin",
]
