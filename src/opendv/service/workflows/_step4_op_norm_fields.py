"""Pure field-level normalization helpers for Step 4 coordinator delta ops."""

from __future__ import annotations

from typing import Any, Final

from pydantic import BaseModel

from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.ontology import OntologyEnumeration
from opendv.models.vault_ir import map_sql_to_portable_type

_CARDINALITY_ALIASES: Final[dict[str, str]] = {
    "1:1": "ONE_TO_ONE",
    "1-1": "ONE_TO_ONE",
    "1_1": "ONE_TO_ONE",
    "ONE-TO-ONE": "ONE_TO_ONE",
    "1:N": "ONE_TO_MANY",
    "1:M": "ONE_TO_MANY",
    "1:*": "ONE_TO_MANY",
    "1-N": "ONE_TO_MANY",
    "1-M": "ONE_TO_MANY",
    "1_N": "ONE_TO_MANY",
    "1_M": "ONE_TO_MANY",
    "ONE-TO-MANY": "ONE_TO_MANY",
    "N:1": "MANY_TO_ONE",
    "M:1": "MANY_TO_ONE",
    "*:1": "MANY_TO_ONE",
    "N-1": "MANY_TO_ONE",
    "M-1": "MANY_TO_ONE",
    "N_1": "MANY_TO_ONE",
    "M_1": "MANY_TO_ONE",
    "MANY-TO-ONE": "MANY_TO_ONE",
    "N:M": "MANY_TO_MANY",
    "M:N": "MANY_TO_MANY",
    "N:N": "MANY_TO_MANY",
    "M:M": "MANY_TO_MANY",
    "*:*": "MANY_TO_MANY",
    "N-M": "MANY_TO_MANY",
    "M-N": "MANY_TO_MANY",
    "N_M": "MANY_TO_MANY",
    "M_N": "MANY_TO_MANY",
    "MANY-TO-MANY": "MANY_TO_MANY",
}


def slug_name(val: Any, fallback: str) -> str:
    """Return lowercase alphanumeric/underscore identifier slug or fallback."""
    s = "".join(c if c.isalnum() else "_" for c in str(val or fallback).lower()).strip("_")
    return s or fallback


def normalize_cardinality(raw: Any) -> str:
    """Map shorthand cardinality tokens (e.g. N:1, 1:N, M:N) onto OntologyRelationship literals."""
    raw_card = str(raw or "ONE_TO_MANY").strip().upper().replace(" ", "_")
    return _CARDINALITY_ALIASES.get(raw_card, raw_card)


def normalize_citation_dict(raw_c: dict[str, Any]) -> dict[str, Any]:
    """Normalize shorthand quote/page citation keys into DocumentCitationRef fields."""
    c = dict(raw_c)
    if "verbatim_quote" not in c and "quote" in c:
        c["verbatim_quote"] = c.pop("quote")
    if "page_number" not in c and "page" in c:
        c["page_number"] = c.pop("page")
    return {k: v for k, v in c.items() if k in DocumentCitationRef.model_fields}


def normalize_citations_list(raw_list: Any) -> list[dict[str, Any]]:
    """Normalize a list of citation dicts, ignoring non-dict items."""
    return (
        [normalize_citation_dict(c) for c in raw_list if isinstance(c, dict)]
        if isinstance(raw_list, list)
        else []
    )


def normalize_enumeration_dict(raw_e: dict[str, Any]) -> dict[str, Any]:
    """Normalize shorthand code lists, ref_ prefix, and citations on AddEnumeration."""
    e = dict(raw_e)
    raw_codes = e.get("codes")
    if isinstance(raw_codes, list):
        e["codes"] = {
            str(x["code"] if isinstance(x, dict) else x): str(
                (x.get("description") or x.get("label") or x["code"]) if isinstance(x, dict) else x
            )
            for x in raw_codes
            if (isinstance(x, str) and x) or (isinstance(x, dict) and x.get("code"))
        }
    elif not isinstance(raw_codes, dict):
        e["codes"] = {}
    rt = str(e.get("target_reference_table") or "").strip()
    if not rt.startswith("ref_"):
        rt = f"ref_{rt or slug_name(e.get('enumeration_name'), 'codes')}"
    e["target_reference_table"] = rt
    e.setdefault("description", str(e.get("enumeration_name") or rt))
    if "source_citations" in e:
        e["source_citations"] = normalize_citations_list(e["source_citations"])
    return {k: v for k, v in e.items() if k in OntologyEnumeration.model_fields}


def normalize_logical_type(raw_val: Any) -> Any:
    """Map SQL/LLM type shorthands onto PortableLogicalType via precision-safe mapper."""
    if isinstance(raw_val, str):
        mapped = map_sql_to_portable_type(raw_val)
        return mapped.model_dump(mode="json") if isinstance(mapped, BaseModel) else mapped
    return raw_val


__all__ = [
    "normalize_cardinality",
    "normalize_citation_dict",
    "normalize_citations_list",
    "normalize_enumeration_dict",
    "normalize_logical_type",
    "slug_name",
]
