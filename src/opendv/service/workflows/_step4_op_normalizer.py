"""Step 4 coordinator raw LLM delta normalization helpers."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from opendv.grounding.providers.fibo.loader import get_bundled_fibo_pack_sha256
from opendv.grounding.spi import KnowledgeSource
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.ontology_deltas import AGENT_ADDITIVE_OPS, OntologyDelta
from opendv.models.vault_ir import map_sql_to_portable_type
from opendv.models.wire_dtos_discovery import ClientAdditiveOp
from opendv.service.fibo_pack_ops import _is_fibo_backed_uri
from opendv.service.workflows._ontology_deltas import ATTR_METADATA_FIELDS
from opendv.service.workflows._ontology_knowledge_ctx import resolve_pack_metadata_for_uri

_DELTA_ADAPTER: TypeAdapter[OntologyDelta] = TypeAdapter(OntologyDelta)

_ALLOWED_ATTR_KEYS: frozenset[str] = frozenset({"name", *ATTR_METADATA_FIELDS})

_ALLOWED_MAP_KEYS: frozenset[str] = frozenset(
    {
        "standard_uri",
        "reference_pack_id",
        "reference_pack_sha256",
        "mapping_type",
        "confidence",
        "grounding_receipt_id",
    }
)

_KEY_TIER_ALIASES: dict[str, str] = {
    "TIER_3_ENTERPRISE_STANDARD": "TIER_3_LOCAL_SCOPED",
    "TIER_2_INDUSTRY_CONSORTIUM": "TIER_2_ENTERPRISE_SOR",
}


def normalize_logical_type(raw_val: Any) -> Any:
    """Map SQL/LLM type shorthands onto PortableLogicalType via precision-safe mapper."""
    if isinstance(raw_val, str):
        mapped = map_sql_to_portable_type(raw_val)
        return mapped.model_dump(mode="json") if isinstance(mapped, BaseModel) else mapped
    return raw_val


def _normalize_attr_dict(raw_attr: dict[str, Any]) -> dict[str, Any]:
    a = {k: v for k, v in raw_attr.items() if k in _ALLOWED_ATTR_KEYS}
    if "name" not in a and "attribute_name" in raw_attr:
        a["name"] = raw_attr["attribute_name"]
    sql_hint = str(a.get("sql_type_hint") or raw_attr.get("data_type") or "VARCHAR")
    a["sql_type_hint"] = sql_hint
    raw_logical = a.get("logical_type") or sql_hint
    a["logical_type"] = normalize_logical_type(raw_logical)
    is_bk = bool(a.get("is_business_key", raw_attr.get("is_primary_key", False)))
    a["is_business_key"] = is_bk
    a.setdefault("nullable", not is_bk)
    a.setdefault("is_pii", False)
    return a


def _normalize_relationship_dict(rel: dict[str, Any], *, fallback_desc: str = "") -> dict[str, Any]:
    name = str(rel.get("relationship_name") or "relates_to")
    uri = str(rel.get("relationship_uri") or f"urn:opendv:rel:{name}")
    src_uri = str(rel.get("source_concept_uri") or rel.get("from_concept_uri") or "")
    dst_uri = str(rel.get("target_concept_uri") or rel.get("to_concept_uri") or "")
    desc = str(rel.get("description") if rel.get("description") is not None else fallback_desc)
    slug = "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_") or "rel"
    target_link = str(rel.get("target_link") or f"lnk_{slug}")
    if not target_link.startswith(("lnk_", "t_lnk_", "sal_", "hal_")):
        target_link = f"lnk_{target_link}"
    grain = str(rel.get("grain_semantics") or desc or "Per source-target link grain")
    raw_link_attrs = rel.get("link_attributes")
    link_attrs = (
        [_normalize_attr_dict(a) for a in raw_link_attrs if isinstance(a, dict)]
        if isinstance(raw_link_attrs, list)
        else []
    )
    out: dict[str, Any] = {
        "relationship_uri": uri,
        "relationship_name": name,
        "source_concept_uri": src_uri,
        "target_concept_uri": dst_uri,
        "cardinality": str(rel.get("cardinality") or "ONE_TO_MANY"),
        "target_link": target_link,
        "grain_semantics": grain,
        "description": desc,
        "link_attributes": link_attrs,
    }
    for opt_key in (
        "standard_property_uri",
        "role_uri",
        "played_by_uri",
        "source_table_id",
        "source_col_name",
        "target_col_name",
        "source_anchor_col_name",
        "source_col_names",
        "target_col_names",
        "source_anchor_col_names",
    ):
        if rel.get(opt_key) is not None:
            out[opt_key] = rel[opt_key]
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


def _expand_table_bindings(raw_b: dict[str, Any]) -> list[dict[str, Any]]:
    base = {
        k: v
        for k, v in raw_b.items()
        if k in ("source_id", "table_id", "col_name", "attribute_name")
    }
    if (
        "source_id" not in base
        and isinstance(base.get("table_id"), str)
        and ":" in str(base["table_id"])
    ):
        base["source_id"] = str(base["table_id"]).split(":", 1)[0]
    cols = raw_b.get("source_anchor_col_names") or raw_b.get("col_names")
    if not base.get("col_name") and isinstance(cols, list) and cols:
        return [{**base, "col_name": str(col)} for col in cols]
    return [base]


def _normalize_table_binding(raw_b: dict[str, Any]) -> dict[str, Any]:
    return _expand_table_bindings(raw_b)[0]


def _split_add_attribute_ops(
    op: dict[str, Any],
    raw_tbs: Any,
) -> list[dict[str, Any]]:
    out_ops: list[dict[str, Any]] = [op]
    if not isinstance(raw_tbs, list):
        return out_ops
    attr_name = str(op["attribute"].get("name") or "")
    for item in raw_tbs:
        if not isinstance(item, dict):
            continue
        binding = dict(item)
        if attr_name and not binding.get("attribute_name"):
            binding["attribute_name"] = attr_name
        tb_op: dict[str, Any] = {
            "op_type": "AddTableBinding",
            "concept_uri": op.get("concept_uri", ""),
            "binding": binding,
        }
        if op.get("rationale"):
            tb_op["rationale"] = op["rationale"]
        out_ops.append(tb_op)
    return out_ops


def normalize_step4_raw_ops(
    raw: dict[str, Any],
    *,
    knowledge_source: KnowledgeSource | None = None,
    reference_pack_id: str | None = None,
    reference_pack_sha256: str | None = None,
) -> list[dict[str, Any]]:
    """Normalize Step 4 additive op dict(s), expanding composite bindings and AddAttribute."""
    has_explicit_pack = reference_pack_id is not None or reference_pack_sha256 is not None
    eff_pack_id = reference_pack_id or "fibo-core"
    eff_pack_sha = reference_pack_sha256 or get_bundled_fibo_pack_sha256()
    op = dict(raw["op"]) if isinstance(raw.get("op"), dict) else dict(raw)
    op.pop("candidate_id", None)
    if "op_type" not in op:
        alias = op.pop("type", None) or op.pop("operation", None)
        if isinstance(alias, str) and alias:
            op["op_type"] = alias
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
        expanded_tbs: list[dict[str, Any]] = []
        for b in op["table_bindings"]:
            if isinstance(b, dict):
                expanded_tbs.extend(_expand_table_bindings(b))
        op["table_bindings"] = expanded_tbs
    op_type = op.get("op_type")
    if op_type != "AddTableBinding" and isinstance(op.get("binding"), dict):
        op["binding"] = _normalize_table_binding(op["binding"])
    if isinstance(op.get("attributes"), list):
        op["attributes"] = [
            _normalize_attr_dict(item) for item in op["attributes"] if isinstance(item, dict)
        ]
    if isinstance(op.get("key_authority_tier"), str):
        tier_up = op["key_authority_tier"].strip().upper()
        if tier_up in _KEY_TIER_ALIASES:
            op["key_authority_tier"] = _KEY_TIER_ALIASES[tier_up]
    if op_type == "AddAttribute" and "attribute" not in op:
        flat_attr: dict[str, Any] = {
            "name": str(op.pop("attribute_name", None) or op.pop("name", None) or "attr"),
            "sql_type_hint": str(
                op.pop("data_type", None) or op.pop("sql_type_hint", None) or "VARCHAR"
            ),
            "is_business_key": bool(op.pop("is_primary_key", op.pop("is_business_key", False))),
        }
        for k in ATTR_METADATA_FIELDS:
            if k in op:
                flat_attr[k] = op.pop(k)
        raw_tbs = op.pop("table_bindings", None)
        op["attribute"] = _normalize_attr_dict(flat_attr)
        return _split_add_attribute_ops(op, raw_tbs)
    if op_type == "AddAttribute" and isinstance(op.get("attribute"), dict):
        attr_in = dict(op["attribute"])
        top_desc = op.pop("description", None)
        if top_desc is not None and attr_in.get("description") is None:
            attr_in["description"] = top_desc
        raw_tbs = op.pop("table_bindings", None)
        op["attribute"] = _normalize_attr_dict(attr_in)
        return _split_add_attribute_ops(op, raw_tbs)
    if op_type == "AddTableBinding" and "binding" not in op:
        flat_b = {
            k: op.pop(k)
            for k in (
                "source_id",
                "table_id",
                "col_name",
                "col_names",
                "source_anchor_col_names",
                "attribute_name",
            )
            if k in op
        }
        op.pop("description", None)
        return [{**op, "binding": b} for b in _expand_table_bindings(flat_b)]
    if op_type == "AddTableBinding" and isinstance(op.get("binding"), dict):
        raw_b = op.pop("binding")
        return [{**op, "binding": b} for b in _expand_table_bindings(raw_b)]
    if op_type == "AddExternalMapping" and "mapping" not in op:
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
        rel_fields = {
            k: op.pop(k)
            for k in (
                "relationship_uri",
                "relationship_name",
                "source_concept_uri",
                "from_concept_uri",
                "target_concept_uri",
                "to_concept_uri",
                "cardinality",
                "target_link",
                "grain_semantics",
                "standard_property_uri",
                "role_uri",
                "played_by_uri",
                "source_table_id",
                "source_col_name",
                "target_col_name",
                "source_anchor_col_name",
                "source_col_names",
                "target_col_names",
                "source_anchor_col_names",
                "link_attributes",
            )
            if k in op
        }
        desc_fallback = str(op.pop("description", "") or "")
        op["relationship"] = _normalize_relationship_dict(rel_fields, fallback_desc=desc_fallback)
    elif op_type == "AddRelationship" and isinstance(op.get("relationship"), dict):
        op["relationship"] = _normalize_relationship_dict(dict(op["relationship"]))
    return [op]


def normalize_step4_raw_op(
    raw: dict[str, Any],
    *,
    knowledge_source: KnowledgeSource | None = None,
    reference_pack_id: str | None = None,
    reference_pack_sha256: str | None = None,
) -> dict[str, Any]:
    """Normalize minor LLM JSON omissions on Step 4 additive op dicts before strict validation."""
    return normalize_step4_raw_ops(
        raw,
        knowledge_source=knowledge_source,
        reference_pack_id=reference_pack_id,
        reference_pack_sha256=reference_pack_sha256,
    )[0]


def validate_step4_additive_op(norm_op: dict[str, Any], *, run_id: str) -> ClientAdditiveOp:
    """Verify additive-only policy and validate normalized Step 4 coordinator delta."""
    op_type = str(norm_op.get("op_type", ""))
    if op_type not in AGENT_ADDITIVE_OPS:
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


__all__ = [
    "normalize_logical_type",
    "normalize_step4_raw_op",
    "normalize_step4_raw_ops",
    "validate_step4_additive_op",
]
