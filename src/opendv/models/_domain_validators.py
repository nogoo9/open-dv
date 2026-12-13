"""Pure-stdlib domain structural format and check-digit validators (Layer-1)."""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Mapping

from opendv.models._domain_iso_codes import (
    ISO_3166_ALPHA2,
    ISO_3166_ALPHA3,
    ISO_4217_CURRENCY_CODES,
    UNECE_UCUM_UNIT_CODES,
)
from opendv.models._pii_spans import is_valid_aba_routing as _pii_aba_routing

_CUSIP_SYMBOL_MAP: dict[str, int] = {"*": 36, "@": 37, "#": 38}
_SEDOL_WEIGHTS: tuple[int, ...] = (1, 3, 1, 7, 3, 9)
_VIN_WEIGHTS: tuple[int, ...] = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
_VIN_TRANSLIT: dict[str, int] = {
    "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8,
    "J": 1, "K": 2, "L": 3, "M": 4, "N": 5, "P": 7, "R": 9,
    "S": 2, "T": 3, "U": 4, "V": 5, "W": 6, "X": 7, "Y": 8, "Z": 9,
}

_LEI_RE = re.compile(r"^[A-Z0-9]{18}\d{2}$")
_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")
_CUSIP_RE = re.compile(r"^[A-Z0-9*@#]{8}\d$")
_SEDOL_RE = re.compile(r"^[BCDFGHJKLMNPQRSTVWXYZ0-9]{6}\d$")
_IBAN_RE = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$")
_BIC_RE = re.compile(r"^[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}(?:[A-Z0-9]{3})?$")
_FIGI_RE = re.compile(r"^BBG[B-DF-HJ-NP-TV-Z0-9]{8}\d$")
_UUID_V4_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$"
)
_UUID_V7_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-7[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$"
)
_ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{25}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_NPI_RE = re.compile(r"^[12]\d{9}$")
_ICD10_RE = re.compile(r"^[A-Z]\d[0-9AB]\.[A-Z0-9]{1,4}$")
_LOINC_RE = re.compile(r"^([1-9]\d{0,6})-(\d)$")
_NDC_RE = re.compile(
    r"^(?:\d{4}-\d{4}-\d{2}|\d{5}-\d{3}-\d{2}|\d{5}-\d{4}-\d{1}|\d{5}-\d{4}-\d{2})$"
)
_VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
_DUNS_RE = re.compile(r"^\d{2}-\d{3}-\d{4}$")
_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_IMEI_RE = re.compile(r"^\d{15}$")
_IMSI_RE = re.compile(r"^[2-79]\d{14}$")
_ICCID_RE = re.compile(r"^89\d{17,18}$")
_SAP_DATS_RE = re.compile(r"^\d{8}$")


def _luhn_mod10_ok(digits: str) -> bool:
    """Return True if digit string (len >= 2) passes Luhn Mod-10."""
    if len(digits) < 2 or not digits.isdigit():
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        val = int(ch)
        if idx % 2 == 1:
            doubled = val * 2
            total += doubled - 9 if doubled > 9 else doubled
        else:
            total += val
    return total % 10 == 0


def _gs1_mod10_ok(digits: str) -> bool:
    """Return True if non-zero digit string passes GS1 Mod-10 (weights 3,1 from right)."""
    if len(digits) < 2 or not digits.isdigit() or int(digits) == 0:
        return False
    total = sum(
        int(ch) * (3 if idx % 2 == 0 else 1)
        for idx, ch in enumerate(reversed(digits[:-1]))
    )
    return ((10 - (total % 10)) % 10) == int(digits[-1])


def _expand_alnum_digits(text: str) -> str:
    """Expand A-Z to 10-35 string digits while keeping ASCII digits unchanged."""
    return "".join(ch if ch.isdigit() else str(ord(ch) - 55) for ch in text)


def _mod97_alnum(text: str) -> int:
    """Compute ISO 7064 Mod-97 remainder over alnum text."""
    return int(_expand_alnum_digits(text)) % 97


def _mod10_alnum_check(body: str, check_char: str) -> bool:
    """Validate CUSIP/FIGI double-add-double Mod-10 check digit."""
    total = 0
    for idx, ch in enumerate(body):
        val = (
            int(ch)
            if ch.isdigit()
            else (_CUSIP_SYMBOL_MAP[ch] if ch in _CUSIP_SYMBOL_MAP else ord(ch) - 55)
        )
        if idx % 2 == 1:
            val *= 2
        total += (val // 10) + (val % 10)
    return ((10 - (total % 10)) % 10) == int(check_char)


def is_valid_uom_code(value: str) -> bool:
    """Validate canonical UCUM / UNECE Rec 20 unit code."""
    return value.strip() in UNECE_UCUM_UNIT_CODES


def is_valid_lei(value: str) -> bool:
    """Validate ISO 17442 LEI."""
    s = value.strip()
    return bool(_LEI_RE.fullmatch(s)) and _mod97_alnum(s) == 1


def is_valid_isin(value: str) -> bool:
    """Validate ISO 6166 ISIN."""
    s = value.strip()
    return bool(_ISIN_RE.fullmatch(s)) and _luhn_mod10_ok(_expand_alnum_digits(s))


def is_valid_cusip(value: str) -> bool:
    """Validate 9-char CUSIP."""
    s = value.strip()
    return bool(_CUSIP_RE.fullmatch(s)) and _mod10_alnum_check(s[:-1], s[-1])


def is_valid_sedol(value: str) -> bool:
    """Validate 7-char SEDOL."""
    s = value.strip()
    if not _SEDOL_RE.fullmatch(s):
        return False
    total = sum(
        w * (int(c) if c.isdigit() else ord(c) - 55)
        for w, c in zip(_SEDOL_WEIGHTS, s[:-1], strict=True)
    )
    return ((10 - (total % 10)) % 10) == int(s[-1])


def is_valid_iban(value: str) -> bool:
    """Validate IBAN via Mod 97-10."""
    s = "".join(value.split())
    return bool(_IBAN_RE.fullmatch(s)) and _mod97_alnum(s[4:] + s[:4]) == 1


def is_valid_aba_routing(value: str) -> bool:
    """Validate 9-digit US ABA routing number."""
    return _pii_aba_routing(value.strip())


def is_valid_swift_bic(value: str) -> bool:
    """Validate 8/11-char ISO 9362 SWIFT/BIC."""
    s = value.strip()
    return bool(_BIC_RE.fullmatch(s)) and s[4:6] in ISO_3166_ALPHA2


def is_valid_figi(value: str) -> bool:
    """Validate 12-char OpenFIGI."""
    s = value.strip()
    return bool(_FIGI_RE.fullmatch(s)) and _mod10_alnum_check(s[:-1], s[-1])


def is_valid_iso_4217_ccy(value: str) -> bool:
    """Validate ISO 4217 currency code."""
    s = value.strip()
    return len(s) == 3 and s in ISO_4217_CURRENCY_CODES


def is_valid_iso_3166_country(value: str) -> bool:
    """Validate ISO 3166-1 country code."""
    s = value.strip()
    return (len(s) == 2 and s in ISO_3166_ALPHA2) or (len(s) == 3 and s in ISO_3166_ALPHA3)


def is_valid_uuid_v4(value: str) -> bool:
    """Validate RFC 4122 UUID v4."""
    return bool(_UUID_V4_RE.fullmatch(value.strip()))


def is_valid_uuid_v7(value: str) -> bool:
    """Validate RFC 9562 UUID v7."""
    return bool(_UUID_V7_RE.fullmatch(value.strip()))


def is_valid_ulid(value: str) -> bool:
    """Validate 26-char Crockford Base32 ULID."""
    return bool(_ULID_RE.fullmatch(value.strip()))


def is_valid_iso_date(value: str) -> bool:
    """Validate strict YYYY-MM-DD date."""
    s = value.strip()
    if not _ISO_DATE_RE.fullmatch(s):
        return False
    try:
        datetime.date.fromisoformat(s)
        return True
    except ValueError:
        return False


def is_valid_iso_timestamp(value: str) -> bool:
    """Validate ISO-8601 date-time timestamp."""
    s = value.strip()
    if not _ISO_TIMESTAMP_RE.fullmatch(s):
        return False
    try:
        datetime.datetime.fromisoformat(s)
        return True
    except ValueError:
        return False


def is_valid_npi(value: str) -> bool:
    """Validate 10-digit CMS NPI via 80840 Luhn Mod-10."""
    s = value.strip()
    return bool(_NPI_RE.fullmatch(s)) and _luhn_mod10_ok("80840" + s)


def is_valid_icd10(value: str) -> bool:
    """Validate dotted WHO ICD-10 code."""
    return bool(_ICD10_RE.fullmatch(value.strip()))


def is_valid_loinc(value: str) -> bool:
    """Validate Regenstrief LOINC via Luhn Mod-10."""
    s = value.strip()
    m = _LOINC_RE.fullmatch(s)
    return bool(m and _luhn_mod10_ok(f"{m.group(1)}{m.group(2)}"))


def is_valid_ndc(value: str) -> bool:
    """Validate 3-segment FDA NDC."""
    s = value.strip()
    return bool(_NDC_RE.fullmatch(s)) and any(ch not in ("0", "-") for ch in s)


def is_valid_gtin(value: str) -> bool:
    """Validate 8/12/13/14-digit GS1 GTIN."""
    s = value.strip()
    return len(s) in (8, 12, 13, 14) and _gs1_mod10_ok(s)


def is_valid_gln(value: str) -> bool:
    """Validate 13-digit GS1 GLN."""
    s = value.strip()
    return len(s) == 13 and _gs1_mod10_ok(s)


def is_valid_sscc(value: str) -> bool:
    """Validate 18-digit GS1 SSCC."""
    s = value.strip()
    return len(s) == 18 and _gs1_mod10_ok(s)


def is_valid_vin(value: str) -> bool:
    """Validate 17-char ISO 3779 VIN."""
    s = value.strip()
    if not _VIN_RE.fullmatch(s):
        return False
    total = sum(
        w * (int(c) if c.isdigit() else _VIN_TRANSLIT[c])
        for w, c in zip(_VIN_WEIGHTS, s, strict=True)
    )
    rem = total % 11
    expected = "X" if rem == 10 else str(rem)
    return s[8] == expected


def is_valid_duns(value: str) -> bool:
    """Validate 9-digit hyphenated D-U-N-S."""
    s = value.strip()
    return bool(_DUNS_RE.fullmatch(s)) and s != "00-000-0000"


def is_valid_e164(value: str) -> bool:
    """Validate ITU-T E.164 phone number."""
    return bool(_E164_RE.fullmatch(value.strip()))


def is_valid_imei(value: str) -> bool:
    """Validate 15-digit 3GPP IMEI."""
    s = value.strip()
    return bool(_IMEI_RE.fullmatch(s)) and int(s) > 0 and _luhn_mod10_ok(s)


def is_valid_imsi(value: str) -> bool:
    """Validate 15-digit ITU-T E.212 IMSI."""
    return bool(_IMSI_RE.fullmatch(value.strip()))


def is_valid_iccid(value: str) -> bool:
    """Validate 19-20-digit ITU-T E.118 ICCID."""
    s = value.strip()
    return bool(_ICCID_RE.fullmatch(s)) and _luhn_mod10_ok(s)


def is_valid_sap_dats(value: str) -> bool:
    """Validate 8-digit SAP ABAP DATS YYYYMMDD."""
    s = value.strip()
    if not _SAP_DATS_RE.fullmatch(s):
        return False
    if s == "99991231":
        return True
    yr = int(s[:4])
    if not (1900 <= yr <= 2199):
        return False
    try:
        datetime.date(yr, int(s[4:6]), int(s[6:8]))
        return True
    except ValueError:
        return False


DOMAIN_VALIDATOR_FUNCTIONS: Mapping[str, Callable[[str], bool]] = {
    "iso_17442_lei": is_valid_lei, "iso_6166_isin": is_valid_isin,
    "cusip": is_valid_cusip, "sedol": is_valid_sedol,
    "iban": is_valid_iban, "aba_routing": is_valid_aba_routing,
    "swift_bic": is_valid_swift_bic, "figi": is_valid_figi,
    "iso_4217_ccy": is_valid_iso_4217_ccy, "iso_3166_country": is_valid_iso_3166_country,
    "uuid_v4": is_valid_uuid_v4, "iso_date": is_valid_iso_date,
    "iso_timestamp": is_valid_iso_timestamp, "uuid_v7": is_valid_uuid_v7,
    "ulid": is_valid_ulid, "npi": is_valid_npi,
    "icd10": is_valid_icd10, "loinc": is_valid_loinc,
    "ndc": is_valid_ndc, "gtin": is_valid_gtin,
    "gln": is_valid_gln, "sscc": is_valid_sscc,
    "vin": is_valid_vin, "duns": is_valid_duns,
    "e164": is_valid_e164, "imei": is_valid_imei,
    "imsi": is_valid_imsi, "iccid": is_valid_iccid,
    "sap_dats": is_valid_sap_dats,
}

__all__ = [
    "DOMAIN_VALIDATOR_FUNCTIONS", "ISO_3166_ALPHA2", "ISO_3166_ALPHA3",
    "ISO_4217_CURRENCY_CODES", "UNECE_UCUM_UNIT_CODES",
    "is_valid_aba_routing", "is_valid_cusip", "is_valid_duns", "is_valid_e164",
    "is_valid_figi", "is_valid_gln", "is_valid_gtin", "is_valid_iban",
    "is_valid_iccid", "is_valid_icd10", "is_valid_imei", "is_valid_imsi",
    "is_valid_isin", "is_valid_iso_3166_country", "is_valid_iso_4217_ccy",
    "is_valid_iso_date", "is_valid_iso_timestamp", "is_valid_lei", "is_valid_loinc",
    "is_valid_ndc", "is_valid_npi", "is_valid_sap_dats", "is_valid_sedol",
    "is_valid_sscc", "is_valid_swift_bic", "is_valid_ulid", "is_valid_uom_code",
    "is_valid_uuid_v4", "is_valid_uuid_v7", "is_valid_vin",
]
