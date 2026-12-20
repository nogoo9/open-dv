"""dbt `{{ ref(...) }}` and `{{ source(...) }}` SQL reference rewriter.

Strictly Layer 2a: imports only opendv.models, _ddl_common, _federation_compiler, and stdlib.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.sql_compiler._ddl_common import jinja_str, qualify_name
from opendv.storage.sql_compiler._federation_compiler import (
    FederationContext,
    is_local_port_owner,
    qualify_with_schema,
    resolve_federation_context,
    resolve_mounted_source_names,
)

_CTE_DEF_RE = re.compile(
    r"(?:(?:\bWITH(?:\s+RECURSIVE)?)\s+|,\s*)([\"`\[]?[A-Za-z_][A-Za-z0-9_]*[\"`\]]?)\s+AS\s*\(",
    flags=re.IGNORECASE,
)


def rewrite_dbt_vault_refs(
    sql: str,
    ir: CertifiedVaultIR,
    aliases: Mapping[str, str],
    dialect: DbtSqlDialect = "duckdb",
    *,
    core_schema_override: str | None = None,
    fed: FederationContext | None = None,
    mounted_source_map: Mapping[str, str] | None = None,
) -> str:
    """Rewrite qualified Z0-Z3 refs to dbt `{{ ref(...) }}` or matching `{{ source(...) }}`."""
    cte_names: set[str] = {m.group(1).strip('"`[]').lower() for m in _CTE_DEF_RE.finditer(sql)}
    eff_fed = fed or resolve_federation_context(ir, core_schema_override=core_schema_override)
    src_map = (
        mounted_source_map
        if mounted_source_map is not None
        else resolve_mounted_source_names(eff_fed, ir)[0]
    )
    ref_map: dict[str, str] = {}

    for r in ir.reference_tables:
        if r.ref_name.lower() not in cte_names:
            ref_map[qualify_name("Z0", r.ref_name, aliases, dialect)] = (
                f"{{{{ source('bronze', {jinja_str(r.ref_name)}) }}}}"
            )
    for b in ir.bronze_tables:
        if b.table_name.lower() not in cte_names:
            ref_map[qualify_name("Z0", b.table_name, aliases, dialect)] = (
                f"{{{{ source('bronze', {jinja_str(b.table_name)}) }}}}"
            )
    for stg in ir.staging_views:
        if stg.view_name.lower() not in cte_names:
            ref_map[qualify_name("Z1", stg.view_name, aliases, dialect)] = (
                f"{{{{ ref({jinja_str(stg.view_name)}) }}}}"
            )

    for h in ir.hubs:
        if not h.is_planned_concept and h.hub_name.lower() not in cte_names:
            if h.hub_name in eff_fed.non_owner_hubs:
                q = qualify_with_schema(
                    eff_fed.hub_schemas[h.hub_name], h.hub_name, aliases, dialect
                )
                sname = src_map.get(h.hub_name, "mounted_upstream")
                ref_map[q] = f"{{{{ source({jinja_str(sname)}, {jinja_str(h.hub_name)}) }}}}"
            else:
                qh = qualify_name(h.zone_id, h.hub_name, aliases, dialect)
                ref_map[qh] = f"{{{{ ref({jinja_str(h.hub_name)}) }}}}"
    for hn in eff_fed.non_owner_hubs:
        if hn.lower() not in cte_names:
            sname = src_map.get(hn, "mounted_upstream")
            ref_map.setdefault(
                qualify_with_schema(eff_fed.hub_schemas[hn], hn, aliases, dialect),
                f"{{{{ source({jinja_str(sname)}, {jinja_str(hn)}) }}}}",
            )

    local_ents = (
        *((lk.zone_id, lk.link_name) for lk in ir.links),
        *((s.zone_id, s.sat_name) for s in ir.satellites),
        *((pb.zone_id, pb.object_name) for pb in ir.pit_bridges),
        *((bv.zone_id, bv.sat_name) for bv in ir.business_rule_sats),
    )
    for z, name in local_ents:
        if name.lower() not in cte_names:
            ref_map[qualify_name(z, name, aliases, dialect)] = f"{{{{ ref({jinja_str(name)}) }}}}"

    for lp in eff_fed.ports:
        if lp.port_view_name.lower() not in cte_names:
            ps = eff_fed.port_schemas[lp.port_view_name]
            q_p = qualify_with_schema(ps, lp.port_view_name, aliases, dialect)
            if is_local_port_owner(lp, ir):
                ref_map[q_p] = f"{{{{ ref({jinja_str(lp.port_view_name)}) }}}}"
            else:
                sname = src_map.get(lp.port_view_name, "mounted_upstream")
                ref_map[q_p] = (
                    f"{{{{ source({jinja_str(sname)}, {jinja_str(lp.port_view_name)}) }}}}"
                )

    out = sql
    for q_name, repl in sorted(ref_map.items(), key=lambda kv: len(kv[0]), reverse=True):
        if q_name.lower() in cte_names:
            continue
        out = re.sub(
            rf"(?<![A-Za-z0-9_\"\`\]]){re.escape(q_name)}(?![A-Za-z0-9_\"\`\[])",
            repl.replace("\\", "\\\\"),
            out,
        )
    return out


__all__ = ["rewrite_dbt_vault_refs"]
