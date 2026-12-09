"""Step 4 coordinator raw LLM delta normalization helpers."""

from __future__ import annotations

from typing import Any, get_args

from pydantic import BaseModel, TypeAdapter, ValidationError

from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256
from opendv.grounding.spi import KnowledgeSource
from opendv.models.diagnostics import DocumentCitationRef
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology import (
    ConceptAttribute,
    ExternalMapping,
    OntologyEnumeration,
    OntologyRelationship,
)
from opendv.models.ontology_deltas import OntologyDelta, is_agent_op_permitted
from opendv.models.vault_ir import map_sql_to_portable_type
from opendv.models.wire_dtos_discovery import ClientAdditiveOp
from opendv.service.fibo_pack_ops import _is_fibo_backed_uri
from opendv.service.workflows._ontology_knowledge_ctx import resolve_pack_metadata_for_uri

_DELTA_ADAPTER: TypeAdapter[OntologyDelta] = TypeAdapter(OntologyDelta)
_TOP_KEYS_BY_OP: dict[str, frozenset[str]] = {
    str(m.model_fields["op_type"].default): frozenset(m.model_fields.keys())
    for m in get_args(get_args(OntologyDelta)[0])
    if isinstance(m, type) and issubclass(m, BaseModel) and "op_type" in m.model_fields
}
_ALLOWED_ATTR_KEYS: frozenset[str] = frozenset(ConceptAttribute.model_fields)
_ALLOWED_MAP_KEYS: frozenset[str] = frozenset(ExternalMapping.model_fields)
_ALLOWED_CITATION_KEYS: frozenset[str] = frozenset(DocumentCitationRef.model_fields)
_ALLOWED_ENUM_KEYS: frozenset[str] = frozenset(OntologyEnumeration.model_fields)

_KEY_TIER_ALIASES: dict[str, str] = {
    "TIER_3_ENTERPRISE_STANDARD": "TIER_3_LOCAL_SCOPED",
    "TIER_2_INDUSTRY_CONSORTIUM": "TIER_2_ENTERPRISE_SOR",
}


def _normalize_citation_dict(raw_c: dict[str, Any]) -> dict[str, Any]:
    c = dict(raw_c)
    if "verbatim_quote" not in c and "quote" in c:
        c["verbatim_quote"] = c.pop("quote")
    if "page_number" not in c and "page" in c:
        c["page_number"] = c.pop("page")
    return {k: v for k, v in c.items() if k in _ALLOWED_CITATION_KEYS}


def _normalize_citations_list(raw_list: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_list, list):
        return []
    return [_normalize_citation_dict(c) for c in raw_list if isinstance(c, dict)]


def _normalize_enumeration_dict(raw_e: dict[str, Any]) -> dict[str, Any]:
    e = dict(raw_e)
    raw_codes = e.get("codes")
    if isinstance(raw_codes, list):
        codes_map: dict[str, str] = {}
        for entry in raw_codes:
            if isinstance(entry, str) and entry:
                codes_map[entry] = entry
            elif isinstance(entry, dict) and entry.get("code"):
                code_s = str(entry["code"])
                codes_map[code_s] = str(entry.get("description") or entry.get("label") or code_s)
        e["codes"] = codes_map
    elif not isinstance(raw_codes, dict):
        e["codes"] = {}
    ref_tbl = str(e.get("target_reference_table") or "").strip()
    if not ref_tbl:
        slug = "".join(
            ch if ch.isalnum() else "_"
            for ch in str(e.get("enumeration_name") or "codes").lower()
        ).strip("_")
        ref_tbl = f"ref_{slug or 'codes'}"
    elif not ref_tbl.startswith("ref_"):
        ref_tbl = f"ref_{ref_tbl}"
    e["target_reference_table"] = ref_tbl
    e.setdefault("description", str(e.get("enumeration_name") or ref_tbl))
    if "source_citations" in e:
        e["source_citations"] = _normalize_citations_list(e["source_citations"])
    return {k: v for k, v in e.items() if k in _ALLOWED_ENUM_KEYS}


def normalize_logical_type(raw_val: Any) -> Any:
    """Map SQL/LLM type shorthands onto PortableLogicalType via precision-safe mapper."""
    if isinstance(raw_val, str):
        mapped = map_sql_to_portable_type(raw_val)
        return mapped.model_dump(mode="json") if isinstance(mapped, BaseModel) else mapped
    return raw_val


def _pop_first_str(mapping: dict[str, Any], *keys: str, pop: bool = True) -> str | None:
    for k in keys:
        if isinstance(mapping.get(k), str) and mapping[k]:
            return str(mapping.pop(k) if pop else mapping[k])
    return None


def _apply_attr_meta_aliases(
    src: dict[str, Any], dst: dict[str, Any], *, pop: bool
) -> None:
    if "enum_uri" not in dst and isinstance(src.get("enumeration"), str):
        dst["enum_uri"] = src.pop("enumeration") if pop else src["enumeration"]
    if "pii_category" not in dst and (
        pk := _pop_first_str(src, "pii_class", "pii_type", pop=pop)
    ):
        dst["pii_category"] = pk
    if "is_pii" not in dst:
        if "pii" in src:
            dst["is_pii"] = bool(src.pop("pii") if pop else src["pii"])
        elif str(src.get("sensitivity") or "").upper() == "PII":
            dst["is_pii"] = True


def _normalize_attr_dict(raw_attr: dict[str, Any]) -> dict[str, Any]:
    a = {k: v for k, v in raw_attr.items() if k in _ALLOWED_ATTR_KEYS}
    if "name" not in a and (
        nm := _pop_first_str(raw_attr, "attribute_name", "attr_name", "column_name", pop=False)
    ):
        a["name"] = nm
    sql_hint = str(a.get("sql_type_hint") or raw_attr.get("data_type") or "VARCHAR")
    a["sql_type_hint"] = sql_hint
    a["logical_type"] = normalize_logical_type(a.get("logical_type") or sql_hint)
    is_bk = bool(a.get("is_business_key", raw_attr.get("is_primary_key", False)))
    a["is_business_key"] = is_bk
    a.setdefault("nullable", not is_bk)
    _apply_attr_meta_aliases(raw_attr, a, pop=False)
    a.setdefault("is_pii", False)
    for opt in ("description", "synonyms"):
        if a.get(opt) is None:
            a.pop(opt, None)
    if a.get("source_citations") is None:
        a.pop("source_citations", None)
    elif isinstance(a.get("source_citations"), list):
        a["source_citations"] = _normalize_citations_list(a["source_citations"])
    return a


def _normalize_relationship_dict(rel: dict[str, Any], *, fallback_desc: str = "") -> dict[str, Any]:
    name = _pop_first_str(rel, "relationship_name", "name", pop=False) or "relates_to"
    slug = "".join(c if c.isalnum() else "_" for c in name.lower()).strip("_") or "rel"
    t_link = str(rel.get("target_link") or f"lnk_{slug}")
    if not t_link.startswith(("lnk_", "t_lnk_", "sal_", "hal_")):
        t_link = f"lnk_{t_link}"
    desc = str(rel.get("description") if rel.get("description") is not None else fallback_desc)
    attrs = rel.get("link_attributes")
    r_uri = (
        _pop_first_str(rel, "relationship_uri", "rel_uri", pop=False)
        or f"urn:opendv:rel:{name}"
    )
    src_u = _pop_first_str(
        rel, "source_concept_uri", "from_concept_uri", "source_concept", pop=False
    ) or ""
    dst_u = _pop_first_str(
        rel, "target_concept_uri", "to_concept_uri", "target_concept", pop=False
    ) or ""
    out: dict[str, Any] = {
        "relationship_uri": r_uri,
        "relationship_name": name,
        "source_concept_uri": src_u,
        "target_concept_uri": dst_u,
        "cardinality": str(rel.get("cardinality") or "ONE_TO_MANY").strip().upper(),
        "target_link": t_link,
        "grain_semantics": str(
            rel.get("grain_semantics") or desc or "Per source-target link grain"
        ),
        "description": desc,
        "link_attributes": (
            [_normalize_attr_dict(a) for a in attrs if isinstance(a, dict)]
            if isinstance(attrs, list)
            else []
        ),
    }
    if rel.get("source_table_id") is None and isinstance(rel.get("table_id"), str):
        out["source_table_id"] = rel["table_id"]
    for opt_key in OntologyRelationship.model_fields:
        if opt_key not in out and rel.get(opt_key) is not None:
            val = rel[opt_key]
            out[opt_key] = (
                _normalize_citations_list(val) if opt_key == "source_citations" else val
            )
    return out


def _normalize_ext_map(
    item: dict[str, Any],
    pack_id: str,
    pack_sha: str,
    knowledge_source: KnowledgeSource | None = None,
    has_explicit_pack: bool = False,
) -> dict[str, Any]:
    m = dict(item)
    if "mapping_uri" in m and "standard_uri" not in m:
        uri_part, _, frag = str(m.pop("mapping_uri")).partition("#")
        m["standard_uri"] = uri_part
        if frag.startswith(("grnd_", "rcpt_")):
            m.setdefault("grounding_receipt_id", frag)
    m.pop("mapping_uri", None)
    m.setdefault("mapping_type", "skos:closeMatch")
    m.setdefault("confidence", "0.85")
    std_uri = str(m.get("standard_uri") or "").strip()
    if std_uri.startswith("urn:opendv:glossary:"):
        meta = (
            resolve_pack_metadata_for_uri(std_uri, knowledge_source)
            if knowledge_source is not None
            else None
        )
        if meta is not None and meta.origin_kind == "reference_standard":
            m.setdefault("reference_pack_id", meta.source_id)
            m.setdefault("reference_pack_sha256", meta.sha256)
        elif has_explicit_pack and knowledge_source is None:
            m.setdefault("reference_pack_id", pack_id)
            m.setdefault("reference_pack_sha256", pack_sha)
        else:
            raise OpenDVError(
                f"Glossary URI '{std_uri}' requires an active glossary in this run.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
    elif knowledge_source is not None and std_uri:
        meta = resolve_pack_metadata_for_uri(std_uri, knowledge_source)
        if meta is not None and meta.origin_kind == "reference_standard":
            m.setdefault("reference_pack_id", meta.source_id)
            m.setdefault("reference_pack_sha256", meta.sha256)
        elif _is_fibo_backed_uri(std_uri, str(m.get("reference_pack_id") or "")):
            m.setdefault("reference_pack_id", "fibo-core")
            m.setdefault("reference_pack_sha256", get_bundled_fibo_pack_sha256())
    else:
        m.setdefault("reference_pack_id", pack_id)
        m.setdefault("reference_pack_sha256", pack_sha)
    return {k: v for k, v in m.items() if k in _ALLOWED_MAP_KEYS}


def _normalize_table_binding(raw_b: dict[str, Any]) -> dict[str, Any]:
    b = {k: v for k, v in raw_b.items() if k in ("source_id", "table_id", "col_name")}
    if "source_id" not in b and isinstance(b.get("table_id"), str) and ":" in str(b["table_id"]):
        b["source_id"] = str(b["table_id"]).split(":", 1)[0]
    if "col_name" not in b:
        for k, val in raw_b.items():
            if "col" not in k:
                continue
            if isinstance(val, str) and val.strip():
                b["col_name"] = val.strip()
                break
            if isinstance(val, list) and val and isinstance(val[0], str) and val[0].strip():
                b["col_name"] = val[0].strip()
                break
    return b


def normalize_step4_raw_op(
    raw: dict[str, Any],
    *,
    knowledge_source: KnowledgeSource | None = None,
    reference_pack_id: str | None = None,
    reference_pack_sha256: str | None = None,
) -> dict[str, Any]:
    """Normalize minor LLM JSON omissions on Step 4 additive op dicts before strict validation."""
    has_explicit_pack = reference_pack_id is not None or reference_pack_sha256 is not None
    eff_pack_id = reference_pack_id or "fibo-core"
    eff_pack_sha = reference_pack_sha256 or get_bundled_fibo_pack_sha256()
    op = dict(raw["op"]) if isinstance(raw.get("op"), dict) else dict(raw)
    op.pop("candidate_id", None)
    if "op_type" not in op:
        alias = op.pop("type", None) or op.pop("operation", None)
        if isinstance(alias, str) and alias:
            op["op_type"] = alias
    if op.get("op_type") == "AddConcept":
        if isinstance(op.get("concept"), dict):
            for ck, cv in dict(op.pop("concept")).items():
                op.setdefault(ck, cv)
        if "concept_uri" not in op and isinstance(op.get("uri"), str):
            op["concept_uri"] = op.pop("uri")
        if "concept_name" not in op and isinstance(op.get("name"), str):
            op["concept_name"] = op.pop("name")
    if isinstance(op.get("external_mappings"), list):
        op["external_mappings"] = [
            _normalize_ext_map(
                item, eff_pack_id, eff_pack_sha, knowledge_source, has_explicit_pack
            )
            for item in op["external_mappings"]
            if isinstance(item, dict)
        ]
    if isinstance(op.get("mapping"), dict):
        op["mapping"] = _normalize_ext_map(
            op["mapping"], eff_pack_id, eff_pack_sha, knowledge_source, has_explicit_pack
        )
    if isinstance(op.get("table_bindings"), list):
        op["table_bindings"] = [
            _normalize_table_binding(b) for b in op["table_bindings"] if isinstance(b, dict)
        ]
    if isinstance(op.get("binding"), dict):
        op["binding"] = _normalize_table_binding(op["binding"])
    elif isinstance(op.get("table_binding"), dict):
        op["binding"] = _normalize_table_binding(op.pop("table_binding"))
    if isinstance(op.get("attributes"), list):
        op["attributes"] = [
            _normalize_attr_dict(item) for item in op["attributes"] if isinstance(item, dict)
        ]
    if isinstance(op.get("source_citations"), list):
        op["source_citations"] = _normalize_citations_list(op["source_citations"])
    op_type = op.get("op_type")
    if op_type == "AddAttribute" and "attribute" not in op:
        flat_attr: dict[str, Any] = {
            "name": str(op.pop("attribute_name", None) or op.pop("name", None) or "attr"),
            "sql_type_hint": str(
                op.pop("data_type", None) or op.pop("sql_type_hint", None) or "VARCHAR"
            ),
            "is_business_key": bool(op.pop("is_primary_key", op.pop("is_business_key", False))),
        }
        for k in _ALLOWED_ATTR_KEYS:
            if k in op and k not in flat_attr:
                flat_attr[k] = op.pop(k)
        op.pop("table_bindings", None)
        op["attribute"] = _normalize_attr_dict(flat_attr)
    elif op_type == "AddAttribute" and isinstance(op.get("attribute"), dict):
        op["attribute"] = _normalize_attr_dict(dict(op["attribute"]))
    elif op_type == "AddTableBinding":
        flat_b = dict(op["binding"]) if isinstance(op.get("binding"), dict) else {}
        for k in [k for k in op if k in ("source_id", "table_id") or "col" in k]:
            flat_b.setdefault(k, op.pop(k))
        op["binding"] = _normalize_table_binding(flat_b)
    elif op_type == "AddExternalMapping" and "mapping" not in op:
        flat_m = {
            k: op.pop(k)
            for k in (*_ALLOWED_MAP_KEYS, "mapping_uri")
            if k in op
        }
        op.pop("description", None)
        op["mapping"] = _normalize_ext_map(
            flat_m, eff_pack_id, eff_pack_sha, knowledge_source, has_explicit_pack
        )
    elif op_type == "AddRelationship" and "relationship" not in op:
        rel_keys = (
            *OntologyRelationship.model_fields,
            "from_concept_uri",
            "to_concept_uri",
            "source_concept",
            "target_concept",
            "name",
            "rel_uri",
            "table_id",
        )
        rel_fields = {k: op.pop(k) for k in rel_keys if k in op}
        desc_fallback = str(op.pop("description", "") or "")
        op["relationship"] = _normalize_relationship_dict(rel_fields, fallback_desc=desc_fallback)
    elif op_type == "AddRelationship" and isinstance(op.get("relationship"), dict):
        op["relationship"] = _normalize_relationship_dict(dict(op["relationship"]))
    elif op_type == "AddSourceCitation":
        for tk, dest in (
            ("target_concept_uri", "concept_uri"),
            ("target_enum_uri", "enum_uri"),
            ("target_relationship_uri", "relationship_uri"),
            ("target_attribute_name", "attribute_name"),
            ("attribute", "attribute_name"),
        ):
            if dest not in op and isinstance(op.get(tk), str):
                op[dest] = op.pop(tk)
        t_uri = op.pop("target_uri", None) or op.pop("target", None)
        if (
            isinstance(t_uri, str)
            and t_uri.strip()
            and not any(op.get(k) for k in ("concept_uri", "relationship_uri", "enum_uri"))
        ):
            dest_k = (
                "enum_uri"
                if ":enum:" in t_uri
                else ("relationship_uri" if ":rel:" in t_uri else "concept_uri")
            )
            op[dest_k] = t_uri
        if "citation" not in op:
            cit_raw = {
                k: op.pop(k)
                for k in (*_ALLOWED_CITATION_KEYS, "quote", "page", "block_id")
                if k in op
            }
            op["citation"] = _normalize_citation_dict(cit_raw)
        elif isinstance(op.get("citation"), dict):
            op["citation"] = _normalize_citation_dict(op["citation"])
    elif op_type == "AddEnumeration":
        if "enumeration" not in op:
            en_raw = {k: op.pop(k) for k in _ALLOWED_ENUM_KEYS if k in op}
            op["enumeration"] = _normalize_enumeration_dict(en_raw)
        elif isinstance(op.get("enumeration"), dict):
            op["enumeration"] = _normalize_enumeration_dict(op["enumeration"])
    elif op_type == "UpdateAttributeMetadata":
        for nest_k in ("metadata", "attribute"):
            if isinstance(op.get(nest_k), dict):
                for mk, mv in dict(op.pop(nest_k)).items():
                    op.setdefault(mk, mv)
        if "attribute_name" not in op and (
            found_an := _pop_first_str(op, "attribute", "attr_name", "column_name", "name")
        ):
            op["attribute_name"] = found_an
        if isinstance(op.get("logical_type"), str):
            op["logical_type"] = normalize_logical_type(op["logical_type"])
        _apply_attr_meta_aliases(op, op, pop=True)
        raw_cits = op.pop("source_citations", None) or op.pop("citations", None)
        single_c = op.pop("source_citation", None) or op.pop("citation", None)
        if isinstance(raw_cits, list) and "source_citations_add" not in op:
            op["source_citations_add"] = _normalize_citations_list(raw_cits)
        elif isinstance(single_c, dict) and "source_citations_add" not in op:
            op["source_citations_add"] = [_normalize_citation_dict(single_c)]
        elif isinstance(op.get("source_citations_add"), list):
            op["source_citations_add"] = _normalize_citations_list(op["source_citations_add"])
        if isinstance(op.get("synonyms"), list) and "synonyms_add" not in op:
            op["synonyms_add"] = [str(s) for s in op.pop("synonyms")]
    if isinstance(op.get("key_authority_tier"), str):
        op["key_authority_tier"] = _KEY_TIER_ALIASES.get(
            op["key_authority_tier"].strip().upper(), op["key_authority_tier"]
        )
    if isinstance(op_type, str) and is_agent_op_permitted(op_type) and op_type in _TOP_KEYS_BY_OP:
        op = {k: v for k, v in op.items() if k in _TOP_KEYS_BY_OP[op_type]}
    return op


def validate_step4_additive_op(norm_op: dict[str, Any], *, run_id: str) -> ClientAdditiveOp:
    """Verify additive-only policy and validate normalized Step 4 coordinator delta."""
    op_type = str(norm_op.get("op_type", ""))
    if not is_agent_op_permitted(op_type):
        raise OpenDVError(
            f"Step 4 coordinator proposed non-additive op '{op_type}'.",
            error_code=ErrorCode.ONT_EVO_CONTRACT_VIOLATION,
            run_id=run_id,
        )
    try:
        delta = _DELTA_ADAPTER.validate_python(norm_op)
    except ValidationError as exc:
        raise OpenDVError(
            f"Invalid Step 4 coordinator delta payload for '{op_type}': {exc}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            run_id=run_id,
        ) from exc
    return ClientAdditiveOp(op=delta)


__all__ = ["normalize_logical_type", "normalize_step4_raw_op", "validate_step4_additive_op"]
