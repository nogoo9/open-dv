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
from opendv.models.wire_dtos_discovery import ClientAdditiveOp
from opendv.service.fibo_pack_ops import _is_fibo_backed_uri
from opendv.service.workflows._ontology_knowledge_ctx import resolve_pack_metadata_for_uri
from opendv.service.workflows._step4_op_norm_fields import (
    normalize_cardinality as _normalize_cardinality,
)
from opendv.service.workflows._step4_op_norm_fields import (
    normalize_citation_dict as _normalize_citation_dict,
)
from opendv.service.workflows._step4_op_norm_fields import (
    normalize_citations_list as _normalize_citations_list,
)
from opendv.service.workflows._step4_op_norm_fields import (
    normalize_enumeration_dict as _normalize_enumeration_dict,
)
from opendv.service.workflows._step4_op_norm_fields import (
    normalize_logical_type as normalize_logical_type,
)
from opendv.service.workflows._step4_op_norm_fields import (
    slug_name as _slug,
)

_DELTA_ADAPTER: TypeAdapter[OntologyDelta] = TypeAdapter(OntologyDelta)
_TOP_KEYS_BY_OP: dict[str, frozenset[str]] = {
    str(m.model_fields["op_type"].default): frozenset(m.model_fields)
    for m in get_args(get_args(OntologyDelta)[0])
    if isinstance(m, type) and issubclass(m, BaseModel) and "op_type" in m.model_fields
}
_KEY_TIER_ALIASES: dict[str, str] = {
    "TIER_3_ENTERPRISE_STANDARD": "TIER_3_LOCAL_SCOPED",
    "TIER_2_INDUSTRY_CONSORTIUM": "TIER_2_ENTERPRISE_SOR",
}


def _pop_first_str(mapping: dict[str, Any], *keys: str, pop: bool = False) -> str | None:
    for k in keys:
        if isinstance(mapping.get(k), str) and mapping[k]:
            return str(mapping.pop(k) if pop else mapping[k])
    return None


def _apply_attr_meta_aliases(src: dict[str, Any], dst: dict[str, Any], *, pop: bool) -> None:
    gv = src.pop if pop else src.get
    if "enum_uri" not in dst and isinstance(src.get("enumeration"), str):
        dst["enum_uri"] = gv("enumeration")
    if "pii_category" not in dst and (pk := _pop_first_str(src, "pii_class", "pii_type", pop=pop)):
        dst["pii_category"] = pk
    if "is_pii" not in dst:
        if "pii" in src:
            dst["is_pii"] = bool(gv("pii"))
        elif str(src.get("sensitivity") or "").upper() == "PII":
            dst["is_pii"] = True


def _normalize_attr_dict(raw_attr: dict[str, Any]) -> dict[str, Any]:
    a = {k: v for k, v in raw_attr.items() if k in ConceptAttribute.model_fields}
    if "name" not in a and (
        nm := _pop_first_str(raw_attr, "attribute_name", "attr_name", "column_name")
    ):
        a["name"] = nm
    hint = str(a.get("sql_type_hint") or raw_attr.get("data_type") or "VARCHAR")
    a["sql_type_hint"] = hint
    a["logical_type"] = normalize_logical_type(a.get("logical_type") or hint)
    a["is_business_key"] = bool(a.get("is_business_key", raw_attr.get("is_primary_key", False)))
    a.setdefault("nullable", not a["is_business_key"])
    _apply_attr_meta_aliases(raw_attr, a, pop=False)
    a.setdefault("is_pii", False)
    for opt in ("description", "synonyms", "source_citations"):
        if a.get(opt) is None:
            a.pop(opt, None)
    if isinstance(sc := a.get("source_citations"), list):
        a["source_citations"] = _normalize_citations_list(sc)
    return a


def _normalize_relationship_dict(rel: dict[str, Any], *, fallback_desc: str = "") -> dict[str, Any]:
    name = _pop_first_str(rel, "relationship_name", "name") or "relates_to"
    tl = str(rel.get("target_link") or f"lnk_{_slug(name, 'rel')}")
    desc = str(rel.get("description") if rel.get("description") is not None else fallback_desc)
    attrs = rel.get("link_attributes")
    ru = _pop_first_str(rel, "relationship_uri", "rel_uri") or f"urn:opendv:rel:{name}"
    su = _pop_first_str(rel, "source_concept_uri", "from_concept_uri", "source_concept") or ""
    du = _pop_first_str(rel, "target_concept_uri", "to_concept_uri", "target_concept") or ""
    gs = str(rel.get("grain_semantics") or desc or "Per source-target link grain")
    la = (
        [_normalize_attr_dict(a) for a in attrs if isinstance(a, dict)]
        if isinstance(attrs, list)
        else []
    )
    out: dict[str, Any] = {
        "relationship_uri": ru,
        "relationship_name": name,
        "source_concept_uri": su,
        "target_concept_uri": du,
        "cardinality": _normalize_cardinality(rel.get("cardinality")),
        "target_link": tl if tl.startswith(("lnk_", "t_lnk_", "sal_", "hal_")) else f"lnk_{tl}",
        "grain_semantics": gs,
        "description": desc,
        "link_attributes": la,
    }
    if rel.get("source_table_id") is None and isinstance(rel.get("table_id"), str):
        out["source_table_id"] = rel["table_id"]
    for k in OntologyRelationship.model_fields:
        if k not in out and rel.get(k) is not None:
            out[k] = _normalize_citations_list(rel[k]) if k == "source_citations" else rel[k]
    return out


def _normalize_ext_map(
    item: dict[str, Any], pid: str, psha: str, ks: KnowledgeSource | None, has_pack: bool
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
    meta = resolve_pack_metadata_for_uri(std_uri, ks) if ks and std_uri else None
    if meta and meta.origin_kind == "reference_standard":
        m.setdefault("reference_pack_id", meta.source_id)
        m.setdefault("reference_pack_sha256", meta.sha256)
    elif std_uri.startswith("urn:opendv:glossary:"):
        if not (has_pack and ks is None):
            raise OpenDVError(
                f"Glossary URI '{std_uri}' requires an active glossary in this run.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            )
        m.setdefault("reference_pack_id", pid)
        m.setdefault("reference_pack_sha256", psha)
    elif ks is None or not std_uri:
        m.setdefault("reference_pack_id", pid)
        m.setdefault("reference_pack_sha256", psha)
    elif _is_fibo_backed_uri(std_uri, str(m.get("reference_pack_id") or "")):
        m.setdefault("reference_pack_id", "fibo-core")
        m.setdefault("reference_pack_sha256", get_bundled_fibo_pack_sha256())
    return {k: v for k, v in m.items() if k in ExternalMapping.model_fields}


def _expand_table_bindings(raw_b: dict[str, Any]) -> list[dict[str, Any]]:
    tb_keys = ("source_id", "table_id", "col_name", "attribute_name")
    base = {k: v for k, v in raw_b.items() if k in tb_keys}
    if "source_id" not in base and ":" in str(base.get("table_id") or ""):
        base["source_id"] = str(base["table_id"]).split(":", 1)[0]
    cols = raw_b.get("source_anchor_col_names") or raw_b.get("col_names")
    if not base.get("col_name") and isinstance(cols, list) and cols:
        return [{**base, "col_name": str(col)} for col in cols]
    if not str(base.get("col_name") or "").strip():
        for k in ("pk_col", "key_col", "business_key", "primary_key", "attribute_name"):
            if isinstance(val := raw_b.get(k), str) and val.strip():
                base["col_name"] = val.strip()
                return [base]
        for k, val in raw_b.items():
            pick = val[0] if isinstance(val, list) and val else val
            if "col" in k and isinstance(pick, str) and pick.strip():
                base["col_name"] = pick.strip()
                break
    return [base]


def _norm_add_attr_op(op: dict[str, Any]) -> list[dict[str, Any]]:
    raw_tbs = op.pop("table_bindings", None)
    if "attribute" not in op:
        keep = ("op_type", "concept_uri", "rationale")
        attr_in = {k: op.pop(k) for k in list(op) if k not in keep}
        attr_in.setdefault("name", "attr")
        op["attribute"] = _normalize_attr_dict(attr_in)
    elif isinstance(op.get("attribute"), dict):
        attr_in = dict(op["attribute"])
        if (td := op.pop("description", None)) is not None and attr_in.get("description") is None:
            attr_in["description"] = td
        op["attribute"] = _normalize_attr_dict(attr_in)
    if not isinstance(raw_tbs, list):
        return [op]
    aname = str(op["attribute"].get("name") or "").strip()
    rat = {"rationale": op["rationale"]} if op.get("rationale") else {}
    tbs = [
        b
        for item in raw_tbs
        if isinstance(item, dict)
        for b in _expand_table_bindings(
            {**item, "attribute_name": aname}
            if aname and not item.get("attribute_name")
            else dict(item)
        )
        if str(b.get("col_name") or "").strip()
    ]
    return [
        op,
        *(
            {
                "op_type": "AddTableBinding",
                "concept_uri": op.get("concept_uri", ""),
                "binding": b,
                **rat,
            }
            for b in tbs
        ),
    ]


def _wrap_or_norm(op: dict[str, Any], field: str, keys: Any, fn: Any) -> None:
    if field not in op:
        op[field] = fn({k: op.pop(k) for k in keys if k in op})
    elif isinstance(op.get(field), dict):
        op[field] = fn(op[field])


_CIT_TARGET_ALIASES = (
    ("target_concept_uri", "concept_uri"),
    ("target_enum_uri", "enum_uri"),
    ("target_relationship_uri", "relationship_uri"),
    ("target_attribute_name", "attribute_name"),
    ("attribute", "attribute_name"),
)


def _norm_source_citation_op(op: dict[str, Any]) -> None:
    for tk, dest in _CIT_TARGET_ALIASES:
        if dest not in op and isinstance(op.get(tk), str):
            op[dest] = op.pop(tk)
    t_uri = op.pop("target_uri", None) or op.pop("target", None)
    if isinstance(t_uri, str) and t_uri.strip() and not any(
        op.get(k) for k in ("concept_uri", "relationship_uri", "enum_uri")
    ):
        op[
            "enum_uri" if ":enum:" in t_uri else (
                "relationship_uri" if ":rel:" in t_uri else "concept_uri"
            )
        ] = t_uri
    _wrap_or_norm(
        op,
        "citation",
        (*DocumentCitationRef.model_fields, "quote", "page", "block_id"),
        _normalize_citation_dict,
    )


def _unwrap_nested(op: dict[str, Any], *keys: str) -> None:
    for nk in keys:
        if isinstance(op.get(nk), dict):
            for mk, mv in dict(op.pop(nk)).items():
                op.setdefault(mk, mv)


def _norm_update_attr_meta_op(op: dict[str, Any]) -> None:
    _unwrap_nested(op, "metadata", "attribute")
    if "attribute_name" not in op and (
        an := _pop_first_str(op, "attribute", "attr_name", "column_name", "name", pop=True)
    ):
        op["attribute_name"] = an
    if isinstance(op.get("logical_type"), str):
        op["logical_type"] = normalize_logical_type(op["logical_type"])
    _apply_attr_meta_aliases(op, op, pop=True)
    cits = op.pop("source_citations", None) or op.pop("citations", None)
    one_c = op.pop("source_citation", None) or op.pop("citation", None)
    if cits is None and isinstance(one_c, dict):
        cits = [one_c]
    if "source_citations_add" not in op and isinstance(cits, list):
        op["source_citations_add"] = _normalize_citations_list(cits)
    elif isinstance(op.get("source_citations_add"), list):
        op["source_citations_add"] = _normalize_citations_list(op["source_citations_add"])
    if isinstance(op.get("synonyms"), list) and "synonyms_add" not in op:
        op["synonyms_add"] = [str(s) for s in op.pop("synonyms")]


_REL_EXTRA_KEYS = (
    *OntologyRelationship.model_fields,
    "from_concept_uri",
    "to_concept_uri",
    "source_concept",
    "target_concept",
    "name",
    "rel_uri",
    "table_id",
)


def normalize_step4_raw_ops(
    raw: dict[str, Any],
    *,
    knowledge_source: KnowledgeSource | None = None,
    reference_pack_id: str | None = None,
    reference_pack_sha256: str | None = None,
) -> list[dict[str, Any]]:
    """Normalize Step 4 additive op dict(s), expanding composite bindings and AddAttribute."""
    has_pack = reference_pack_id is not None or reference_pack_sha256 is not None
    pid = reference_pack_id or "fibo-core"
    psha = reference_pack_sha256 or get_bundled_fibo_pack_sha256()
    def _ext(item: dict[str, Any]) -> dict[str, Any]:
        return _normalize_ext_map(item, pid, psha, knowledge_source, has_pack)

    op = dict(raw["op"]) if isinstance(raw.get("op"), dict) else dict(raw)
    op.pop("candidate_id", None)
    if (
        "op_type" not in op
        and isinstance(alias := (op.pop("type", None) or op.pop("operation", None)), str)
        and alias
    ):
        op["op_type"] = alias
    op_type = op.get("op_type")
    if op_type == "AddConcept":
        _unwrap_nested(op, "concept")
        for ak, dest in (("uri", "concept_uri"), ("name", "concept_name")):
            if dest not in op and isinstance(op.get(ak), str):
                op[dest] = op.pop(ak)
    if isinstance(op.get("external_mappings"), list):
        op["external_mappings"] = [_ext(x) for x in op["external_mappings"] if isinstance(x, dict)]
    if isinstance(op.get("mapping"), dict):
        op["mapping"] = _ext(op["mapping"])
    if isinstance(op.get("attributes"), list):
        op["attributes"] = [
            _normalize_attr_dict(x) for x in op["attributes"] if isinstance(x, dict)
        ]
    if isinstance(op.get("table_bindings"), list):
        expanded_tbs = [
            tb
            for b in op["table_bindings"]
            if isinstance(b, dict)
            for tb in _expand_table_bindings(b)
        ]
        if op_type == "AddConcept":
            attrs = [a for a in op.get("attributes", []) if isinstance(a, dict)]
            bk_cols = [
                str(a["name"]).strip()
                for a in attrs
                if a.get("is_business_key") and str(a.get("name") or "").strip()
            ]
            fb_cols = bk_cols or (
                [str(attrs[0]["name"]).strip()]
                if attrs and str(attrs[0].get("name") or "").strip()
                else []
            )
            fixed_tbs: list[dict[str, Any]] = []
            for tb in expanded_tbs:
                if str(tb.get("col_name") or "").strip():
                    fixed_tbs.append(tb)
                else:
                    fixed_tbs.extend({**tb, "col_name": col} for col in fb_cols)
            expanded_tbs = fixed_tbs
        op["table_bindings"] = expanded_tbs
    if op_type != "AddTableBinding" and isinstance(op.get("binding"), dict):
        op["binding"] = _expand_table_bindings(op["binding"])[0]
    elif isinstance(op.get("table_binding"), dict):
        op["binding"] = _expand_table_bindings(op.pop("table_binding"))[0]
    if isinstance(sc := op.get("source_citations"), list):
        op["source_citations"] = _normalize_citations_list(sc)
    out_ops: list[dict[str, Any]] | None = None
    if op_type == "AddAttribute":
        out_ops = _norm_add_attr_op(op)
    elif op_type == "AddTableBinding":
        rb = dict(op.pop("binding")) if isinstance(op.get("binding"), dict) else {}
        for k in [k for k in op if k in ("source_id", "table_id", "attribute_name") or "col" in k]:
            rb.setdefault(k, op.pop(k))
        op.pop("description", None)
        expanded = [b for b in _expand_table_bindings(rb) if str(b.get("col_name") or "").strip()]
        out_ops = [{**op, "binding": b} for b in expanded]
    elif op_type == "AddExternalMapping" and "mapping" not in op:
        fm = {k: op.pop(k) for k in (*ExternalMapping.model_fields, "mapping_uri") if k in op}
        op.pop("description", None)
        op["mapping"] = _ext(fm)
    elif op_type == "AddRelationship":
        if "relationship" not in op:
            rf = {k: op.pop(k) for k in _REL_EXTRA_KEYS if k in op}
            fd = str(op.pop("description", "") or "")
            op["relationship"] = _normalize_relationship_dict(rf, fallback_desc=fd)
        elif isinstance(op.get("relationship"), dict):
            op["relationship"] = _normalize_relationship_dict(dict(op["relationship"]))
    elif op_type == "AddSourceCitation":
        _norm_source_citation_op(op)
    elif op_type == "AddEnumeration":
        _wrap_or_norm(
            op, "enumeration", OntologyEnumeration.model_fields, _normalize_enumeration_dict
        )
    elif op_type == "AddEnumerationCode":
        if op.get("description") is None:
            fallback = op.pop("label", None)
            if not isinstance(fallback, str) or not fallback.strip():
                fallback = op.pop("meaning", None)
            op["description"] = (
                fallback.strip()
                if isinstance(fallback, str) and fallback.strip()
                else str(op.get("code") or "")
            )
    elif op_type == "UpdateAttributeMetadata":
        _norm_update_attr_meta_op(op)
    if isinstance(kt := op.get("key_authority_tier"), str):
        op["key_authority_tier"] = _KEY_TIER_ALIASES.get(kt.strip().upper(), kt)
    return [
        {k: v for k, v in it.items() if k in _TOP_KEYS_BY_OP[ot]}
        if isinstance(ot := it.get("op_type"), str)
        and is_agent_op_permitted(ot)
        and ot in _TOP_KEYS_BY_OP
        else it
        for it in (out_ops if out_ops is not None else [op])
    ]


def normalize_step4_raw_op(
    raw: dict[str, Any],
    *,
    knowledge_source: KnowledgeSource | None = None,
    reference_pack_id: str | None = None,
    reference_pack_sha256: str | None = None,
) -> dict[str, Any]:
    """Normalize minor LLM JSON omissions on Step 4 additive op dict before validation."""
    ops = normalize_step4_raw_ops(
        raw,
        knowledge_source=knowledge_source,
        reference_pack_id=reference_pack_id,
        reference_pack_sha256=reference_pack_sha256,
    )
    return ops[0] if ops else dict(raw)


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


__all__ = [
    "normalize_logical_type",
    "normalize_step4_raw_op",
    "normalize_step4_raw_ops",
    "validate_step4_additive_op",
]
