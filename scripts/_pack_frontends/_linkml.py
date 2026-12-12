"""Zero-dependency LinkML YAML/JSON metamodel frontend for Pack v2 compilation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import yaml
from scripts._pack_frontends import inherit_and_classify_classes, uri_local_name
from scripts._pack_frontends._owl_rdfs import matches_namespace_prefixes

_XSD: Final[str] = "http://www.w3.org/2001/XMLSchema#"

_DEFAULT_PREFIXES: Final[dict[str, str]] = {
    "linkml": "https://w3id.org/linkml/",
    "owl": "http://www.w3.org/2002/07/owl#",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "schema": "https://schema.org/",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "xsd": _XSD,
}

_LINKML_PRIMITIVE_XSD: Final[dict[str, str]] = {
    "boolean": f"{_XSD}boolean",
    "date": f"{_XSD}date",
    "datetime": f"{_XSD}dateTime",
    "decimal": f"{_XSD}decimal",
    "double": f"{_XSD}double",
    "float": f"{_XSD}float",
    "int": f"{_XSD}integer",
    "integer": f"{_XSD}integer",
    "ncname": f"{_XSD}string",
    "nodeidentifier": f"{_XSD}anyURI",
    "objectidentifier": f"{_XSD}string",
    "string": f"{_XSD}string",
    "time": f"{_XSD}time",
    "uri": f"{_XSD}anyURI",
    "uriorcurie": f"{_XSD}anyURI",
}


def _as_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        s = val.strip()
        return [s] if s else []
    if isinstance(val, Sequence) and not isinstance(val, (bytes, str)):
        return [str(item).strip() for item in val if item is not None and str(item).strip()]
    return []


def _extract_definition(spec: Mapping[str, Any]) -> str:
    desc = spec.get("description")
    if isinstance(desc, str) and desc.strip():
        return desc.strip()
    comments = _as_str_list(spec.get("comments"))
    return " ".join(comments)


def _extract_synonyms(spec: Mapping[str, Any], label: str) -> list[str]:
    syns: set[str] = set()
    for alias in _as_str_list(spec.get("aliases")):
        if alias.lower() != label.lower():
            syns.add(alias)
    title = spec.get("title")
    if isinstance(title, str):
        t_clean = title.strip()
        if t_clean and t_clean.lower() != label.lower():
            syns.add(t_clean)
    return sorted(syns)


class _LinkMLContext:
    """CURIE, type, class, and enum resolver across one or more LinkML schemas."""

    def __init__(self, docs: Sequence[Mapping[str, Any]]) -> None:
        self.prefixes: dict[str, str] = dict(_DEFAULT_PREFIXES)
        self.default_base: str = "https://opendv.dev/linkml/"
        self.default_range: str = "string"
        self.type_uris: dict[str, str] = dict(_LINKML_PRIMITIVE_XSD)
        self.class_uris: dict[str, str] = {}
        self.enum_uris: dict[str, str] = {}

        for doc in docs:
            raw_prefs = doc.get("prefixes")
            if isinstance(raw_prefs, Mapping):
                for p_key, p_val in raw_prefs.items():
                    if isinstance(p_val, str) and p_val.strip():
                        self.prefixes[str(p_key)] = p_val.strip()
                    elif isinstance(p_val, Mapping) and isinstance(
                        p_val.get("prefix_reference"), str
                    ):
                        self.prefixes[str(p_key)] = str(p_val["prefix_reference"]).strip()

        if docs:
            last_doc = docs[-1]
            def_pref = str(last_doc.get("default_prefix") or "").strip()
            if def_pref and def_pref in self.prefixes:
                self.default_base = self.prefixes[def_pref]
            elif def_pref.startswith(("http://", "https://", "urn:")):
                self.default_base = def_pref
            elif isinstance(last_doc.get("id"), str) and str(last_doc["id"]).strip():
                self.default_base = str(last_doc["id"]).strip().rstrip("/#") + "/"
            if isinstance(last_doc.get("default_range"), str) and last_doc["default_range"].strip():
                self.default_range = str(last_doc["default_range"]).strip()

        for doc in docs:
            types_sec = doc.get("types")
            if isinstance(types_sec, Mapping):
                for t_name, t_spec in types_sec.items():
                    t_key = str(t_name).strip()
                    spec = t_spec if isinstance(t_spec, Mapping) else {}
                    if isinstance(spec.get("uri"), str) and str(spec["uri"]).strip():
                        self.type_uris[t_key] = self.expand_curie(str(spec["uri"]).strip())
                    elif isinstance(spec.get("typeof"), str):
                        parent = str(spec["typeof"]).strip()
                        if parent in self.type_uris:
                            self.type_uris[t_key] = self.type_uris[parent]

            classes_sec = doc.get("classes")
            if isinstance(classes_sec, Mapping):
                for c_name, c_spec in classes_sec.items():
                    c_key = str(c_name).strip()
                    spec = c_spec if isinstance(c_spec, Mapping) else {}
                    c_uri = spec.get("class_uri")
                    self.class_uris[c_key] = (
                        self.expand_curie(str(c_uri).strip())
                        if isinstance(c_uri, str) and c_uri.strip()
                        else self.expand_curie(c_key)
                    )

            enums_sec = doc.get("enums")
            if isinstance(enums_sec, Mapping):
                for e_name, e_spec in enums_sec.items():
                    e_key = str(e_name).strip()
                    spec = e_spec if isinstance(e_spec, Mapping) else {}
                    e_uri = spec.get("enum_uri")
                    self.enum_uris[e_key] = (
                        self.expand_curie(str(e_uri).strip())
                        if isinstance(e_uri, str) and e_uri.strip()
                        else self.expand_curie(e_key)
                    )

    def expand_curie(self, token: str) -> str:
        clean = token.strip()
        if not clean:
            return clean
        if clean.startswith(("http://", "https://", "urn:")):
            return clean
        if ":" in clean:
            pref, local = clean.split(":", 1)
            if pref in self.prefixes:
                return f"{self.prefixes[pref]}{local}"
        return f"{self.default_base}{clean}"

    def resolve_class_or_enum_uri(self, name: str) -> str:
        clean = name.strip()
        if clean in self.class_uris:
            return self.class_uris[clean]
        if clean in self.enum_uris:
            return self.enum_uris[clean]
        return self.expand_curie(clean)

    def resolve_range_uri(self, range_name: str) -> str:
        clean = range_name.strip()
        if clean in self.class_uris:
            return self.class_uris[clean]
        if clean in self.enum_uris:
            return self.enum_uris[clean]
        if clean in self.type_uris:
            return self.type_uris[clean]
        low = clean.lower()
        if low in self.type_uris:
            return self.type_uris[low]
        return self.expand_curie(clean)


def _load_linkml_docs(sources: Sequence[Path]) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for path in sources:
        if not path.exists():
            raise FileNotFoundError(f"LinkML source path does not exist: {path}")
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"LinkML schema root in {path} must be a mapping")
        docs.append(raw)
    if not docs:
        raise ValueError("At least one LinkML source file is required")
    return docs


def _merge_assoc_prop(
    assoc_map: dict[tuple[str, str], dict[str, Any]],
    entry: dict[str, Any],
) -> None:
    key = (entry["property_uri"], entry["restriction_kind"])
    existing = assoc_map.get(key)
    if existing is None:
        assoc_map[key] = entry
    else:
        existing["target_uris"] = sorted(
            set(existing["target_uris"]) | set(entry["target_uris"])
        )
        if "min_card" in entry:
            existing["min_card"] = max(int(existing.get("min_card", 0)), int(entry["min_card"]))
        if "max_card" in entry:
            cur_max = existing.get("max_card")
            existing["max_card"] = (
                int(entry["max_card"])
                if cur_max is None
                else min(int(cur_max), int(entry["max_card"]))
            )


def _build_restriction_entry(
    prop_uri: str,
    target_uris: Sequence[str],
    *,
    required: bool,
    is_id_or_key: bool,
    multivalued: bool,
) -> dict[str, Any]:
    targets = sorted({u for u in target_uris if u})
    if is_id_or_key or (required and not multivalued):
        return {
            "max_card": 1,
            "min_card": 1,
            "property_uri": prop_uri,
            "restriction_kind": "card",
            "target_uris": targets,
        }
    return {
        "min_card": 1,
        "property_uri": prop_uri,
        "restriction_kind": "min",
        "target_uris": targets,
    }


def extract_linkml_pack_v2(
    sources: Sequence[Path],
    *,
    namespace_prefixes: Sequence[str] | None = None,
    default_module: str = "CORE",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Extract Pack v2 classes, properties, and individuals from LinkML YAML/JSON schemas.

    Supports CURIE expansion (prefixes/default_prefix/id), class is_a/mixins/disjoint_with,
    global slots + inline attributes + slot_usage, identifier/key/required/multivalued/inverse,
    and LinkML enums (mapped to code_classifier classes + permissible_value individuals).
    """
    docs = _load_linkml_docs(sources)
    ctx = _LinkMLContext(docs)
    known_class_uris = set(ctx.class_uris.values())

    classes: dict[str, dict[str, Any]] = {}
    disjoint_map: dict[str, set[str]] = {}
    assoc_by_class: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    individuals: dict[str, dict[str, Any]] = {}

    for doc in docs:
        classes_sec = doc.get("classes")
        if isinstance(classes_sec, Mapping):
            for c_name, raw_spec in classes_sec.items():
                c_key = str(c_name).strip()
                spec = raw_spec if isinstance(raw_spec, Mapping) else {}
                c_uri = ctx.class_uris[c_key]
                parents: set[str] = set()
                for p_name in (
                    *_as_str_list(spec.get("is_a")),
                    *_as_str_list(spec.get("mixins")),
                ):
                    p_uri = ctx.resolve_class_or_enum_uri(p_name)
                    if p_uri and p_uri != c_uri:
                        parents.add(p_uri)
                for d_name in _as_str_list(spec.get("disjoint_with")):
                    d_uri = ctx.resolve_class_or_enum_uri(d_name)
                    if d_uri and d_uri != c_uri:
                        disjoint_map.setdefault(c_uri, set()).add(d_uri)
                        disjoint_map.setdefault(d_uri, set()).add(c_uri)

                dep = bool(spec.get("deprecated"))
                repl_raw = spec.get("deprecated_element_has_exact_replacement")
                repl_by = (
                    ctx.resolve_class_or_enum_uri(str(repl_raw))
                    if isinstance(repl_raw, str) and repl_raw.strip()
                    else None
                )
                entry: dict[str, Any] = {
                    "associated_properties": [],
                    "definition": _extract_definition(spec),
                    "deprecated": dep,
                    "disjoint_with": [],
                    "identified_entity_uris": [],
                    "is_played_by": [],
                    "label": c_key,
                    "module": default_module,
                    "sub_class_of": sorted(parents),
                    "synonyms": _extract_synonyms(spec, c_key),
                    "uri": c_uri,
                }
                if repl_by is not None and repl_by != c_uri:
                    entry["replaced_by"] = repl_by
                classes[c_uri] = entry
                assoc_by_class.setdefault(c_uri, {})

        enums_sec = doc.get("enums")
        if isinstance(enums_sec, Mapping):
            for e_name, raw_spec in enums_sec.items():
                e_key = str(e_name).strip()
                spec = raw_spec if isinstance(raw_spec, Mapping) else {}
                e_uri = ctx.enum_uris[e_key]
                parents = {
                    ctx.resolve_class_or_enum_uri(p)
                    for p in _as_str_list(spec.get("inherits")) + _as_str_list(spec.get("is_a"))
                } - {e_uri, ""}
                enum_dep = bool(spec.get("deprecated"))
                enum_repl_raw = spec.get("deprecated_element_has_exact_replacement")
                enum_repl = (
                    ctx.resolve_class_or_enum_uri(str(enum_repl_raw))
                    if isinstance(enum_repl_raw, str) and enum_repl_raw.strip()
                    else None
                )
                enum_entry: dict[str, Any] = {
                    "archetype": "code_classifier",
                    "associated_properties": [],
                    "definition": _extract_definition(spec),
                    "deprecated": enum_dep,
                    "disjoint_with": [],
                    "identified_entity_uris": [],
                    "is_played_by": [],
                    "label": e_key,
                    "module": default_module,
                    "sub_class_of": sorted(parents),
                    "synonyms": _extract_synonyms(spec, e_key),
                    "uri": e_uri,
                }
                if enum_repl is not None and enum_repl != e_uri:
                    enum_entry["replaced_by"] = enum_repl
                classes[e_uri] = enum_entry
                assoc_by_class.setdefault(e_uri, {})

                pv_sec = spec.get("permissible_values")
                if isinstance(pv_sec, Mapping):
                    for pv_code, raw_pv in pv_sec.items():
                        pv_label = str(pv_code).strip()
                        pv_spec = raw_pv if isinstance(raw_pv, Mapping) else {}
                        meaning = pv_spec.get("meaning")
                        cand_uri = (
                            ctx.expand_curie(str(meaning))
                            if isinstance(meaning, str) and meaning.strip()
                            else f"{e_uri}#{pv_label}"
                        )
                        ind_uri = (
                            f"{e_uri}#{pv_label}" if cand_uri in individuals else cand_uri
                        )
                        aliases_set: set[str] = set()
                        for al in _as_str_list(pv_spec.get("aliases")):
                            if al.lower() != pv_label.lower():
                                aliases_set.add(al)
                        for extra_fld in ("title", "description"):
                            val = pv_spec.get(extra_fld)
                            if isinstance(val, str):
                                cleaned = val.strip()
                                if cleaned and cleaned.lower() != pv_label.lower():
                                    aliases_set.add(cleaned)
                        pv_dep = enum_dep or bool(pv_spec.get("deprecated"))
                        pv_repl_raw = pv_spec.get("deprecated_element_has_exact_replacement")
                        pv_rec: dict[str, Any] = {
                            "aliases": sorted(aliases_set),
                            "deprecated": pv_dep,
                            "label": pv_label,
                            "module": default_module,
                            "types": [e_uri],
                            "uri": ind_uri,
                        }
                        if isinstance(pv_repl_raw, str) and pv_repl_raw.strip():
                            pv_rec["replaced_by"] = ctx.expand_curie(pv_repl_raw.strip())
                        individuals[ind_uri] = pv_rec

    # Collect global slots across documents
    global_slots: dict[str, dict[str, Any]] = {}
    for doc in docs:
        slots_sec = doc.get("slots")
        if isinstance(slots_sec, Mapping):
            for s_name, raw_slot in slots_sec.items():
                s_key = str(s_name).strip()
                global_slots[s_key] = dict(raw_slot) if isinstance(raw_slot, Mapping) else {}

    slot_uri_by_name: dict[str, str] = {}
    claimed_slot_uris: set[str] = set()
    for s_name, s_spec in global_slots.items():
        explicit_su = s_spec.get("slot_uri")
        cand = (
            ctx.expand_curie(str(explicit_su))
            if isinstance(explicit_su, str) and explicit_su.strip()
            else ctx.expand_curie(s_name)
        )
        if cand in claimed_slot_uris:
            cand = ctx.expand_curie(s_name)
        slot_uri_by_name[s_name] = cand
        claimed_slot_uris.add(cand)

    properties: dict[str, dict[str, Any]] = {}
    prop_inlined: dict[str, bool] = {}

    def _ensure_property(
        prop_name: str,
        spec: Mapping[str, Any],
        *,
        owning_class_uri: str | None = None,
    ) -> str:
        explicit_su = spec.get("slot_uri")
        if prop_name in slot_uri_by_name:
            p_uri = slot_uri_by_name[prop_name]
        else:
            cand = (
                ctx.expand_curie(str(explicit_su))
                if isinstance(explicit_su, str) and explicit_su.strip()
                else ctx.expand_curie(prop_name)
            )
            if cand in properties and properties[cand]["label"] != prop_name:
                cand = ctx.expand_curie(prop_name)
            p_uri = cand

        domains: set[str] = {
            ctx.resolve_class_or_enum_uri(d)
            for d in (*_as_str_list(spec.get("domain")), *_as_str_list(spec.get("domain_of")))
        } - {""}
        if owning_class_uri:
            domains.add(owning_class_uri)

        rng_tokens = _as_str_list(spec.get("range")) or _as_str_list(spec.get("any_of"))
        if not rng_tokens and prop_name in global_slots:
            rng_tokens = _as_str_list(global_slots[prop_name].get("range"))
        if not rng_tokens:
            rng_tokens = [ctx.default_range]
        ranges = {ctx.resolve_range_uri(r) for r in rng_tokens if r} - {""}

        sub_props: set[str] = set()
        for sp_name in (
            *_as_str_list(spec.get("is_a")),
            *_as_str_list(spec.get("subproperty_of")),
            *_as_str_list(spec.get("mixins")),
        ):
            sp_uri = slot_uri_by_name.get(sp_name) or ctx.expand_curie(sp_name)
            if sp_uri and sp_uri != p_uri:
                sub_props.add(sp_uri)
        if isinstance(explicit_su, str) and explicit_su.strip():
            su_uri = ctx.expand_curie(explicit_su.strip())
            if su_uri and su_uri != p_uri:
                sub_props.add(su_uri)

        inv_set: set[str] = set()
        for inv_name in _as_str_list(spec.get("inverse")):
            inv_uri = slot_uri_by_name.get(inv_name) or ctx.expand_curie(inv_name)
            if inv_uri and inv_uri != p_uri:
                inv_set.add(inv_uri)

        is_id = bool(spec.get("identifier"))
        is_key = bool(spec.get("key"))
        is_multi = bool(spec.get("multivalued", False))
        is_func = (not is_multi) or is_id or is_key
        is_inv_func = is_id or is_key
        if bool(spec.get("inlined")) or bool(spec.get("inlined_as_list")):
            prop_inlined[p_uri] = True

        dep = bool(spec.get("deprecated"))
        repl_raw = spec.get("deprecated_element_has_exact_replacement")
        repl_by = (
            slot_uri_by_name.get(str(repl_raw).strip())
            or ctx.expand_curie(str(repl_raw).strip())
            if isinstance(repl_raw, str) and repl_raw.strip()
            else None
        )

        if p_uri in properties:
            ex = properties[p_uri]
            ex["domain"] = sorted(set(ex["domain"]) | domains)
            ex["range"] = sorted(set(ex["range"]) | ranges)
            ex["sub_property_of"] = sorted(set(ex["sub_property_of"]) | sub_props)
            ex["inverse_of"] = sorted(set(ex["inverse_of"]) | inv_set)
            ex["synonyms"] = sorted(set(ex["synonyms"]) | set(_extract_synonyms(spec, prop_name)))
            ex["is_functional"] = bool(ex["is_functional"] or is_func)
            ex["is_inverse_functional"] = bool(ex["is_inverse_functional"] or is_inv_func)
            ex["deprecated"] = bool(ex["deprecated"] or dep)
            if not ex["definition"]:
                ex["definition"] = _extract_definition(spec)
            if not ex.get("replaced_by") and repl_by and repl_by != p_uri:
                ex["replaced_by"] = repl_by
        else:
            prop_entry: dict[str, Any] = {
                "definition": _extract_definition(spec),
                "deprecated": dep,
                "domain": sorted(domains),
                "inverse_of": sorted(inv_set),
                "is_functional": is_func,
                "is_inverse_functional": is_inv_func,
                "label": prop_name,
                "module": default_module,
                "property_type": "DatatypeProperty",
                "range": sorted(ranges),
                "sub_property_of": sorted(sub_props),
                "synonyms": _extract_synonyms(spec, prop_name),
                "uri": p_uri,
            }
            if repl_by is not None and repl_by != p_uri:
                prop_entry["replaced_by"] = repl_by
            properties[p_uri] = prop_entry
        return p_uri

    # Register global slots first
    for s_name, s_spec in sorted(global_slots.items()):
        _ensure_property(s_name, s_spec)

    # Bind class slots, inline attributes, and slot_usage
    for doc in docs:
        classes_sec = doc.get("classes")
        if not isinstance(classes_sec, Mapping):
            continue
        for c_name, raw_spec in classes_sec.items():
            c_key = str(c_name).strip()
            spec = raw_spec if isinstance(raw_spec, Mapping) else {}
            c_uri = ctx.class_uris[c_key]
            raw_slot_usage = spec.get("slot_usage")
            slot_usage: Mapping[str, Any] = (
                raw_slot_usage if isinstance(raw_slot_usage, Mapping) else {}
            )
            listed_slots = _as_str_list(spec.get("slots"))
            for u_name in slot_usage:
                u_key = str(u_name).strip()
                if u_key not in listed_slots:
                    listed_slots.append(u_key)

            for s_name in listed_slots:
                base_spec = dict(global_slots.get(s_name, {}))
                usage_spec = slot_usage.get(s_name)
                if isinstance(usage_spec, Mapping):
                    base_spec.update(usage_spec)
                p_uri = _ensure_property(s_name, base_spec, owning_class_uri=c_uri)
                _apply_class_slot_semantics(
                    c_uri,
                    p_uri,
                    base_spec,
                    properties[p_uri]["range"],
                    classes,
                    assoc_by_class,
                )

            attrs = spec.get("attributes")
            if isinstance(attrs, Mapping):
                for a_name, raw_attr in attrs.items():
                    a_key = str(a_name).strip()
                    a_spec = raw_attr if isinstance(raw_attr, Mapping) else {}
                    p_uri = _ensure_property(a_key, a_spec, owning_class_uri=c_uri)
                    _apply_class_slot_semantics(
                        c_uri,
                        p_uri,
                        a_spec,
                        properties[p_uri]["range"],
                        classes,
                        assoc_by_class,
                    )

    # Propagate global identifier/key domain -> range class identified_entity_uris
    for p_val in properties.values():
        if p_val.get("is_inverse_functional"):
            for r_uri in p_val.get("range", ()):
                if r_uri in known_class_uris and r_uri in classes:
                    existing_ids = list(classes[r_uri]["identified_entity_uris"])
                    for d_uri in p_val.get("domain", ()):
                        if d_uri not in existing_ids:
                            existing_ids.append(d_uri)
                    classes[r_uri]["identified_entity_uris"] = existing_ids

    # Finalize property_type and symmetric inverse_of
    for p_uri, p_val in properties.items():
        if prop_inlined.get(p_uri) or any(r_uri in known_class_uris for r_uri in p_val["range"]):
            p_val["property_type"] = "ObjectProperty"
        else:
            p_val["property_type"] = "DatatypeProperty"
        for inv_uri in list(p_val["inverse_of"]):
            if inv_uri in properties and inv_uri != p_uri:
                inv_list = set(properties[inv_uri]["inverse_of"])
                inv_list.add(p_uri)
                properties[inv_uri]["inverse_of"] = sorted(inv_list)

    for c_uri, c_val in classes.items():
        c_val["disjoint_with"] = sorted(disjoint_map.get(c_uri, ()))
        c_val["associated_properties"] = sorted(
            assoc_by_class.get(c_uri, {}).values(),
            key=lambda x: (x["property_uri"], x["restriction_kind"]),
        )

    if namespace_prefixes:
        classes = {
            u: v for u, v in classes.items() if matches_namespace_prefixes(u, namespace_prefixes)
        }
        properties = {
            u: v for u, v in properties.items() if matches_namespace_prefixes(u, namespace_prefixes)
        }
        individuals = {
            u: v
            for u, v in individuals.items()
            if matches_namespace_prefixes(u, namespace_prefixes)
        }

    inherit_and_classify_classes(classes, is_skos_taxonomy=False)
    return classes, properties, individuals


def _apply_class_slot_semantics(
    class_uri: str,
    prop_uri: str,
    spec: Mapping[str, Any],
    prop_ranges: Sequence[str],
    classes: Mapping[str, dict[str, Any]],
    assoc_by_class: dict[str, dict[tuple[str, str], dict[str, Any]]],
) -> None:
    is_id_or_key = bool(spec.get("identifier")) or bool(spec.get("key"))
    required = bool(spec.get("required"))
    multivalued = bool(spec.get("multivalued", False))
    if is_id_or_key or required:
        assoc = _build_restriction_entry(
            prop_uri,
            prop_ranges,
            required=required,
            is_id_or_key=is_id_or_key,
            multivalued=multivalued,
        )
        _merge_assoc_prop(assoc_by_class.setdefault(class_uri, {}), assoc)

    prop_local = uri_local_name(prop_uri)
    if prop_local in ("isPlayedBy", "playedBy", "is_played_by", "played_by"):
        pb = list(classes[class_uri]["is_played_by"])
        for r_uri in prop_ranges:
            if r_uri in classes and r_uri not in pb:
                pb.append(r_uri)
        classes[class_uri]["is_played_by"] = pb
    elif prop_local in ("identifies", "denotes"):
        ident = list(classes[class_uri]["identified_entity_uris"])
        for r_uri in prop_ranges:
            if r_uri in classes and r_uri not in ident:
                ident.append(r_uri)
        classes[class_uri]["identified_entity_uris"] = ident


__all__ = ["extract_linkml_pack_v2"]
