"""dbt `estate_schema_tests.yml` builder and non-owner Hub HK helper for estate verification.

Strictly Layer 2a: imports opendv.models, pyyaml, _ddl_common, _federation_compiler.
"""

from __future__ import annotations

from typing import Any

import yaml

from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.sql_compiler._ddl_common import planned_exclusion_sets
from opendv.storage.sql_compiler._federation_compiler import (
    FederationContext,
    is_local_port_owner,
    resolve_federation_context,
    resolve_mounted_source_names,
)


def non_owner_hub_hk(hub_name: str, fed: FederationContext, fallback: str) -> str:
    """Resolve physical HK column for a mounted non-owner Hub using its contract recipe first."""
    mc = fed.mounts_by_hub.get(hub_name)
    if mc is not None and mc.hub_contract is not None:
        return mc.hub_contract.hash_recipe.target_col or f"hk_{hub_name.removeprefix('hub_')}"
    return fallback


def build_dbt_tests_yaml(ir: CertifiedVaultIR, core_schema_override: str | None) -> str:
    """Emit dbt v2 schema tests YAML covering local/mounted Hub, Link, Sat, and Port checks."""
    planned_hubs, excluded_links, excluded_sats = planned_exclusion_sets(ir)
    fed = resolve_federation_context(ir, core_schema_override=core_schema_override)
    src_map = resolve_mounted_source_names(fed, ir)[0]
    local_hk = {
        h.hub_name: h.hk_col_name
        for h in ir.hubs
        if h.hub_name not in planned_hubs and h.hub_name not in fed.non_owner_hubs
    }
    models: list[dict[str, Any]] = [
        {"name": h, "columns": [{"name": hk, "tests": ["not_null", "unique"]}]}
        for h, hk in local_hk.items()
    ]
    for lk in ir.links:
        if lk.link_name in excluded_links:
            continue
        cols: list[dict[str, Any]] = [{"name": lk.hk_col_name, "tests": ["not_null", "unique"]}]
        for p in lk.participants:
            if p.hub_name in local_hk:
                to_ref, fld = f"ref('{p.hub_name}')", local_hk[p.hub_name]
            elif p.hub_name in fed.non_owner_hubs:
                sname = src_map.get(p.hub_name, "mounted_upstream")
                to_ref = f"source('{sname}', '{p.hub_name}')"
                fld = non_owner_hub_hk(p.hub_name, fed, p.fk_col_name)
            else:
                continue
            cols.append(
                {"name": p.fk_col_name, "tests": [{"relationships": {"to": to_ref, "field": fld}}]}
            )
        models.append({"name": lk.link_name, "columns": cols})
    for sat in ir.satellites:
        if sat.sat_name not in excluded_sats:
            phk = sat.columns[0].name if sat.columns else "parent_hk"
            models.append({"name": sat.sat_name, "columns": [{"name": phk, "tests": ["not_null"]}]})
    for lp in fed.ports:
        if is_local_port_owner(lp, ir):
            models.append(
                {
                    "name": lp.port_view_name,
                    "columns": [{"name": lp.parent_hk_col, "tests": ["not_null", "unique"]}],
                }
            )
    return yaml.safe_dump({"version": 2, "models": models}, sort_keys=False)


__all__ = ["build_dbt_tests_yaml", "non_owner_hub_hk"]
