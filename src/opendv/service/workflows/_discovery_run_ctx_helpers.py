"""Extracted Step-4 prompt formatting and additive snapshot folding helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from opendv.grounding.kernel.pii_core import format_untrusted_document_evidence
from opendv.models.enrichment import RetrievedDocumentBlock
from opendv.models.grounding_ext import CatalogDescriptionBundle
from opendv.models.ontology import CanonicalBusinessConcept, OntologyRelationship
from opendv.models.sources import SourceProfile
from opendv.service.workflows._ontology_grounding import extract_attr_scalar_patch


def format_bounded_catalog_descriptions(
    profiles: Sequence[SourceProfile],
    catalog_metadata: Mapping[str, CatalogDescriptionBundle] | None,
    *,
    active_glossary_labels: AbstractSet[str] = frozenset(),
    max_table_chars: int = 120,
    max_col_chars: int = 80,
    max_total_chars: int = 2_400,
) -> str:
    """Format PII-scrubbed, DF-cleaned catalog descriptions within bounded char limits."""
    if not catalog_metadata or not profiles:
        return ""
    wanted_tids = {tbl.table_id for prof in profiles for tbl in prof.tables}
    if not wanted_tids:
        return ""
    from opendv.service._mcp_grounding_helpers import build_clean_cluster_descriptions

    descs_by_tid, _ = build_clean_cluster_descriptions(
        profiles, catalog_metadata, wanted_tids, active_glossary_labels
    )
    if not descs_by_tid:
        return ""

    out_lines: list[str] = []
    total = 0
    for prof in profiles:
        for tbl in prof.tables:
            td = descs_by_tid.get(tbl.table_id)
            if not td:
                continue
            parts: list[str] = []
            if tdesc := (td.get("__table__") or "").strip():
                parts.append(f"table: {tdesc[:max_table_chars].rstrip()}")
            col_strs: list[str] = []
            for col in tbl.columns:
                if cdesc := (td.get(col.col_name) or "").strip():
                    col_strs.append(f"{col.col_name}={cdesc[:max_col_chars].rstrip()}")
            if col_strs:
                parts.append("cols=[" + "; ".join(col_strs[:12]) + "]")
            if not parts:
                continue
            line = f"- {tbl.table_id}: " + " | ".join(parts)
            if total + len(line) + 1 > max_total_chars:
                rem = max_total_chars - total - 4
                if rem > 24:
                    out_lines.append(line[:rem].rstrip() + "...")
                return "\n".join(out_lines)
            out_lines.append(line)
            total += len(line) + 1
    return "\n".join(out_lines)


def absorb_step4_op_into_snapshot(
    op: Any,
    concepts: dict[str, CanonicalBusinessConcept],
    rels: dict[str, OntologyRelationship],
    known: dict[str, set[str]],
    deferred_attrs: dict[str, list[Any]],
) -> None:
    """Fold one validated Step-4 OntologyDelta into working concepts, rels, and known attrs."""
    ot, cu = getattr(op, "op_type", None), getattr(op, "concept_uri", None)
    if ot == "AddConcept" and cu:
        merged = list(op.attributes)
        seen_a = {a.name for a in merged}
        for da in deferred_attrs.pop(cu, ()):
            if da.name not in seen_a:
                merged.append(da)
                seen_a.add(da.name)
        known.setdefault(cu, set()).update(seen_a)
        concepts.setdefault(
            cu,
            CanonicalBusinessConcept(
                concept_uri=cu,
                concept_name=op.concept_name,
                description=op.description or "",
                parent_concept_uri=op.parent_concept_uri,
                key_authority_tier=op.key_authority_tier,
                key_authority_patterns=list(op.key_authority_patterns),
                bkcc_default=op.bkcc_default,
                governance_tags=list(op.governance_tags),
                governance_constraints=dict(op.governance_constraints),
                attributes=merged,
                synonyms=list(op.synonyms),
                external_mappings=list(op.external_mappings),
                table_bindings=list(op.table_bindings),
                source_citations=list(op.source_citations),
                mcp_evidence=list(op.mcp_evidence),
            ),
        )
    elif ot == "AddAttribute" and cu:
        known.setdefault(cu, set()).add(op.attribute.name)
        if (c := concepts.get(cu)) is None:
            deferred_attrs.setdefault(cu, []).append(op.attribute)
        elif all(a.name != op.attribute.name for a in c.attributes):
            concepts[cu] = c.model_copy(update={"attributes": [*c.attributes, op.attribute]})
    elif ot == "AddTableBinding" and cu and (c := concepts.get(cu)) is not None:
        b = op.binding
        bkey = (b.source_id, b.table_id, b.col_name, b.attribute_name)
        existing = {
            (x.source_id, x.table_id, x.col_name, x.attribute_name) for x in c.table_bindings
        }
        if bkey not in existing:
            concepts[cu] = c.model_copy(update={"table_bindings": [*c.table_bindings, b]})
    elif ot == "SetConceptKeyAuthority" and cu and (c := concepts.get(cu)) is not None:
        upd: dict[str, Any] = {"key_authority_tier": op.key_authority_tier}
        if op.bkcc_default is not None:
            upd["bkcc_default"] = op.bkcc_default
        concepts[cu] = c.model_copy(update=upd)
    elif ot == "AddKeyAuthorityPattern" and cu and (c := concepts.get(cu)) is not None:
        concepts[cu] = c.model_copy(
            update={"key_authority_patterns": [*c.key_authority_patterns, op.pattern]}
        )
    elif ot == "AddExternalMapping" and cu and (c := concepts.get(cu)) is not None:
        concepts[cu] = c.model_copy(
            update={"external_mappings": [*c.external_mappings, op.mapping]}
        )
    elif ot == "AddSynonym" and cu and (c := concepts.get(cu)) is not None:
        if op.synonym not in c.synonyms:
            concepts[cu] = c.model_copy(update={"synonyms": [*c.synonyms, op.synonym]})
    elif ot == "AddSourceCitation" and cu and (c := concepts.get(cu)) is not None:
        concepts[cu] = c.model_copy(
            update={"source_citations": [*c.source_citations, op.citation]}
        )
    elif ot == "SetDescription" and cu and (c := concepts.get(cu)) is not None:
        concepts[cu] = c.model_copy(update={"description": op.description})
    elif ot == "UpdateAttributeMetadata" and cu and (c := concepts.get(cu)) is not None:
        if patch := extract_attr_scalar_patch(op):
            concepts[cu] = c.model_copy(
                update={
                    "attributes": [
                        a.model_copy(update=patch) if a.name == op.attribute_name else a
                        for a in c.attributes
                    ]
                }
            )
    elif ot == "AddRelationship":
        rels.setdefault(op.relationship.relationship_uri, op.relationship)
    elif (
        ot == "UpdateRelationshipMetadata"
        and (ru := getattr(op, "relationship_uri", None))
        and (r := rels.get(ru)) is not None
        and op.description is not None
    ):
        rels[ru] = r.model_copy(update={"description": op.description})


def _canon_ref(val: Any, by_name: Mapping[str, str], by_low: Mapping[str, str]) -> Any:
    if not isinstance(val, str):
        return val
    low = val.strip().lower()
    return by_low.get(low) or (by_name[low] if ":" not in val and low in by_name else val)


def resolve_bare_urns(
    raw: dict[str, Any],
    c_names: Mapping[str, str],
    e_names: Mapping[str, str],
    c_low: Mapping[str, str] | None = None,
    e_low: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Canonicalize bare concept and enumeration references inside raw Step-4 op dicts."""
    op, cl, el = dict(raw), c_low or {}, e_low or {}
    ot = op.get("op_type") or op.get("type") or op.get("operation")
    for k in ("concept_uri", "target_concept_uri", "uri"):
        if k in op:
            op[k] = _canon_ref(op[k], c_names, cl)
    for k in ("enum_uri", "target_enum_uri"):
        if k in op:
            op[k] = _canon_ref(op[k], e_names, el)
    tgt = op.get("target") or op.get("target_uri")
    if ot == "AddSourceCitation" and isinstance(tgt, str):
        tlow, tk = tgt.strip().lower(), "target" if "target" in op else "target_uri"
        if tlow in el or (":" not in tgt and tlow in e_names):
            op["enum_uri"] = _canon_ref(tgt, e_names, el)
            op.pop(tk, None)
        elif tlow in cl or (":" not in tgt and tlow in c_names):
            op["concept_uri"] = _canon_ref(tgt, c_names, cl)
            op.pop(tk, None)
    if (
        ot != "AddConcept"
        and "concept_uri" not in op
        and isinstance(cn := op.get("concept_name"), str)
        and (cval := c_names.get(cn.strip().lower()))
    ):
        op["concept_uri"] = cval
    if ot == "AddConcept" and isinstance(cbox := op.get("concept"), dict):
        op["concept"] = {
            k: (_canon_ref(v, c_names, cl) if k in ("concept_uri", "uri") else v)
            for k, v in cbox.items()
        }
    if isinstance(abox := op.get("attribute"), dict) and "enum_uri" in abox:
        op["attribute"] = {**abox, "enum_uri": _canon_ref(abox["enum_uri"], e_names, el)}
    if ot == "AddRelationship":
        rel = dict(op["relationship"]) if isinstance(op.get("relationship"), dict) else op
        for rk in (
            "source_concept_uri",
            "source_concept",
            "from_concept_uri",
            "target_concept_uri",
            "target_concept",
            "to_concept_uri",
            "played_by_uri",
        ):
            if rk in rel:
                rel[rk] = _canon_ref(rel[rk], c_names, cl)
        if rel is not op:
            op["relationship"] = rel
    return op


def _append_atomic_evidence_section(
    chunks: list[str],
    header: str,
    blocks: Sequence[tuple[str, int, str, str]],
    *,
    seen_keys: set[tuple[str, int, str]],
    used_chars: list[int],
    max_chars: int,
) -> None:
    emitted: list[str] = []
    hdr_prefix = f"\n\n{header}\n"
    for did, pg, bid, txt in blocks:
        key = (did, pg, bid)
        if not did or not bid or not txt.strip() or key in seen_keys:
            continue
        sep = 0 if emitted else len(hdr_prefix)
        shell_len = len(format_untrusted_document_evidence(did, pg, bid, ""))
        avail = max_chars - used_chars[0] - sep - (1 if emitted else 0)
        if avail < shell_len + 20:
            break
        max_txt = avail - shell_len
        clipped = txt.strip()
        if len(clipped) > max_txt:
            clipped = clipped[: max(1, max_txt - 3)].rstrip() + "..."
        wrapped = format_untrusted_document_evidence(did, pg, bid, clipped)
        cost = sep + (1 if emitted else 0) + len(wrapped)
        if used_chars[0] + cost > max_chars:
            break
        seen_keys.add(key)
        emitted.append(wrapped)
        used_chars[0] += cost
    if emitted:
        chunks.append(f"{header}\n" + "\n".join(emitted))


def pack_post_pin_digest_atomic(
    prio1_lines: Sequence[str],
    *,
    blind_spot_hints: Sequence[Mapping[str, Any]] | None = None,
    cross_cutting_blocks: Sequence[RetrievedDocumentBlock] = (),
    max_chars: int = 12_000,
) -> str:
    """Pack post-pin digest atomically by Priority 1-4 without slicing mid-XML tag."""
    base = "\n".join(prio1_lines)
    if len(base) > max_chars:
        return base[: max(0, max_chars - 3)] + "..." if max_chars >= 3 else base[:max_chars]

    chunks: list[str] = [base] if base else []
    used = [len(base)]
    seen_keys: set[tuple[str, int, str]] = set()

    cc_tuples = [
        (b.doc_id, b.page_number, b.block_id, b.text_sanitized)
        for b in cross_cutting_blocks
        if b.text_sanitized.strip()
    ]
    _append_atomic_evidence_section(
        chunks,
        "Shared Cross-Cutting Policy Blocks:",
        cc_tuples,
        seen_keys=seen_keys,
        used_chars=used,
        max_chars=max_chars,
    )

    if blind_spot_hints:
        bs_hints = [h for h in blind_spot_hints if h.get("kind") != "clean_table_context"]
        clean_hints = [h for h in blind_spot_hints if h.get("kind") == "clean_table_context"]
        bs_lines = [
            f"  - [{h.get('cluster_id', '')}] {h.get('kind', '')} on {h.get('table_id', '')} "
            f"cols={h.get('col_names', [])} blocks="
            + repr(
                [
                    (b.get("doc_id"), b.get("page_number"), b.get("block_id"))
                    for b in (h.get("matched_blocks") or ())[:2]
                ]
            )
            for h in (bs_hints or list(blind_spot_hints))[:12]
        ]
        hint_sec = "Document Blind-Spot Hints:\n" + "\n".join(bs_lines)
        hint_cost = (2 if chunks else 0) + len(hint_sec)
        if used[0] + hint_cost <= max_chars:
            chunks.append(hint_sec)
            used[0] += hint_cost

        def _extract_tuples(items: Sequence[Mapping[str, Any]]) -> list[tuple[str, int, str, str]]:
            res: list[tuple[str, int, str, str]] = []
            for h in items:
                for b in h.get("matched_blocks") or ():
                    res.append(
                        (
                            str(b.get("doc_id") or ""),
                            int(b.get("page_number") or 1),
                            str(b.get("block_id") or ""),
                            str(b.get("text_sanitized") or ""),
                        )
                    )
            return res

        _append_atomic_evidence_section(
            chunks,
            "Document Evidence Blocks:",
            _extract_tuples(bs_hints),
            seen_keys=seen_keys,
            used_chars=used,
            max_chars=max_chars,
        )
        _append_atomic_evidence_section(
            chunks,
            "Clean-Table Document Excerpts:",
            _extract_tuples(clean_hints),
            seen_keys=seen_keys,
            used_chars=used,
            max_chars=max_chars,
        )

    return "\n\n".join(chunks)


__all__ = [
    "absorb_step4_op_into_snapshot",
    "format_bounded_catalog_descriptions",
]
