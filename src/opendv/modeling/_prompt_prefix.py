"""Prefix-cache static Markdown assembly and Hub preallocation ranking helpers."""

from __future__ import annotations

import re
from collections.abc import Sequence

import opendv.models as m
from opendv.models.conformance import MountedEntityContractSpec

MAX_PREALLOCATED_HUBS = 64
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _concept_hub_name(concept_name: str) -> str:
    slug = _SLUG_RE.sub("_", concept_name.strip().lower()).strip("_")
    return f"hub_{slug}" if slug else ""


def rank_preallocated_hubs(
    preallocated_hubs: Sequence[str],
    *,
    ontology: m.GraphAOntology,
    profiles: Sequence[m.SourceProfile],
    active_tables: Sequence[m.TableProfile],
    limit: int = MAX_PREALLOCATED_HUBS,
) -> list[str]:
    """Rank preallocated_hubs deterministically to <= limit entries.

    Sort key: (-direct_cluster_grounding_count, -fk_degree, hub_name).
    """
    unique_hubs = list(dict.fromkeys(preallocated_hubs))
    if not unique_hubs:
        return []
    hub_set = set(unique_hubs)
    active_ids = {t.table_id for t in active_tables}

    concept_uri_to_hub: dict[str, str] = {}
    table_to_hubs: dict[str, set[str]] = {}
    grounding_count: dict[str, int] = {h: 0 for h in unique_hubs}
    for concept in ontology.concepts:
        hname = _concept_hub_name(concept.concept_name)
        if not hname or hname not in hub_set:
            continue
        concept_uri_to_hub[concept.concept_uri] = hname
        for tb in concept.table_bindings:
            table_to_hubs.setdefault(tb.table_id, set()).add(hname)
            if tb.table_id in active_ids:
                grounding_count[hname] += 1

    fk_degree: dict[str, int] = {h: 0 for h in unique_hubs}
    for rel in ontology.relationships:
        touched = {
            h
            for uri in (rel.source_concept_uri, rel.target_concept_uri)
            if (h := concept_uri_to_hub.get(uri)) is not None
        }
        for h in touched:
            fk_degree[h] += 1

    all_tables = [t for p in profiles for t in p.tables]
    name_to_tid = {t.table_name: t.table_id for t in all_tables}
    tid_set = {t.table_id for t in all_tables}

    for prof in profiles:
        for ov in prof.pk_containment_overlaps:
            if ov.confidence_tier == "LOW_SUPPRESSED":
                continue
            touched = table_to_hubs.get(ov.left_table_id, set()) | table_to_hubs.get(
                ov.right_table_id, set()
            )
            for h in touched:
                fk_degree[h] += 1

    for tbl in all_tables:
        src_hubs = table_to_hubs.get(tbl.table_id, set())
        for col in tbl.columns:
            if not col.fk_ref:
                continue
            ref_tbl = col.fk_ref.rsplit(".", 1)[0].strip('[]"')
            tgt_tid = (
                ref_tbl
                if ref_tbl in tid_set
                else name_to_tid.get(ref_tbl)
                or name_to_tid.get(ref_tbl.rsplit(".", 1)[-1].strip('[]"'))
            )
            tgt_hubs = table_to_hubs.get(tgt_tid, set()) if tgt_tid else set()
            for h in src_hubs | tgt_hubs:
                fk_degree[h] += 1

    ranked = sorted(
        unique_hubs,
        key=lambda h: (-grounding_count.get(h, 0), -fk_degree.get(h, 0), h),
    )
    return ranked[: max(0, limit)]


def build_ship_vault_static_prefix(
    guide_markdown: str,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
) -> str:
    """Build deterministic static Markdown leading prefix for prompt prefix caching."""
    lines: list[str] = [
        guide_markdown.strip(),
        "",
        "## Pinned Enterprise Hub & Mounted Contract Summary",
        (
            "- Preserve pinned Enterprise Hub names, `key_tier`, canonical BK tuples,"
            " and hash recipes verbatim."
        ),
        (
            "- Consume `EXTERNAL_READ_ONLY` mounted Hubs solely via their declared"
            " `vw_port_*` logical ports."
        ),
        (
            "- Attach `HUB_FEEDER` source bindings only to declared feeder tables"
            " targeting the pinned Hub grain."
        ),
    ]
    if mounted_contracts:
        ordered = sorted(
            mounted_contracts,
            key=lambda mc: (
                mc.entity_name,
                mc.upstream_project_id,
                mc.contract_epoch,
                mc.contract_sha256,
            ),
        )
        lines.append("")
        lines.append("### Active Pinned Mounts")
        for mc in ordered:
            parts = [
                f"role={mc.mount_role}",
                f"upstream={mc.upstream_project_id}@w{mc.upstream_wave_number}",
                f"epoch={mc.contract_epoch}",
                f"sha={mc.contract_sha256[:12]}",
            ]
            if mc.hub_contract is not None:
                gl = mc.hub_contract.grain_lock
                parts.append(f"tier={gl.key_tier}")
                if gl.canonical_bk_tuple:
                    parts.append(f"bks=({','.join(gl.canonical_bk_tuple)})")
            port_names = sorted(
                {
                    *(lp.port_view_name for lp in mc.logical_ports),
                    *(
                        (lp.port_view_name for lp in mc.hub_contract.exported_ports)
                        if mc.hub_contract is not None
                        else ()
                    ),
                }
            )
            if port_names:
                parts.append(f"ports=[{','.join(port_names)}]")
            lines.append(f"- `{mc.entity_name}`: {', '.join(parts)}")
    return "\n".join(lines).strip()


__all__ = [
    "MAX_PREALLOCATED_HUBS",
    "build_ship_vault_static_prefix",
    "rank_preallocated_hubs",
]
