"""Federation helpers for DbtEmitter: HUB_FEEDER, mounted_upstream YAML, ports, crosswalks.

Strictly Layer 2a: imports opendv.models, pyyaml, dialects, _dbt_streaming, sql_compiler.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import yaml

from opendv.models.conformance import EnterpriseCrosswalkContractSpec
from opendv.models.project import EvolutionLockSpec
from opendv.models.vault_ir_certified import CertifiedHubSpec, CertifiedVaultIR
from opendv.storage.dialects import SqlDialectProfile
from opendv.storage.emitters._dbt_streaming import DbtOutputSink, StreamingSchemaYamlWriter
from opendv.storage.sql_compiler._dbt_ref_rewriter import rewrite_dbt_vault_refs
from opendv.storage.sql_compiler._ddl_common import jinja_str, quote_cols, quote_ident
from opendv.storage.sql_compiler._federation_compiler import (
    FederationContext,
    build_logical_port_view_ddl,
    is_local_port_owner,
    resolve_mounted_source_names,
)
from opendv.storage.sql_compiler._federation_dml import build_crosswalk_sal_selects
from opendv.storage.sql_compiler.dml_builders import build_hub_source_selects


def build_dbt_feeder_sql(
    hub: CertifiedHubSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    *,
    mounted_source_map: Mapping[str, str],
) -> tuple[list[str], str] | None:
    """Build idempotent SELECT-only incremental dbt SQL combining all Hub feeder bindings."""
    dbt_dialect = profile.sqlglot_dialect or "duckdb"
    cols, hk_col, selects = build_hub_source_selects(
        hub, ir, profile, lambda stg: f"{{{{ ref({jinja_str(stg.view_name)}) }}}}"
    )
    if not selects:
        return None
    q_hk = quote_ident(hk_col, dbt_dialect)
    q_cols = quote_cols(cols, dbt_dialect)
    up_src_name = mounted_source_map.get(hub.hub_name, "mounted_upstream")
    up_src = f"{{{{ source({jinja_str(up_src_name)}, {jinja_str(hub.hub_name)}) }}}}"
    union_body = "\n    UNION ALL\n    ".join(sel.replace("\n", "\n    ") for sel in selects)
    sql = (
        "{{ config(materialized='incremental', incremental_strategy='append') }}\n\n"
        f"WITH _feeder_src AS (\n    {union_body}\n),\n"
        f"_feeder_dedup AS (\n"
        f"    SELECT {q_cols},\n"
        f"           ROW_NUMBER() OVER (PARTITION BY {q_hk} "
        f"ORDER BY load_dts ASC, rec_src ASC) AS _rn\n"
        f"    FROM _feeder_src\n)\n"
        f"SELECT {q_cols}\n"
        f"FROM _feeder_dedup AS _fd\n"
        f"WHERE _fd._rn = 1\n"
        f"  AND NOT EXISTS (SELECT 1 FROM {up_src} AS _ex WHERE _ex.{q_hk} = _fd.{q_hk})\n"
        "{% if is_incremental() %}\n"
        f"  AND NOT EXISTS (SELECT 1 FROM {{{{ this }}}} AS _cur WHERE _cur.{q_hk} = _fd.{q_hk})\n"
        "{% endif %}\n"
    )
    return cols, sql


def write_mounted_upstream_schema_yml(
    sink: DbtOutputSink,
    fed: FederationContext,
    ir: CertifiedVaultIR,
) -> dict[str, str]:
    """Emit valid dbt `models/mounted_upstream/schema.yml` grouped by distinct upstream schema."""
    upstream_ports = [lp for lp in fed.ports if not is_local_port_owner(lp, ir)]
    if not fed.non_owner_hubs and not upstream_ports:
        return {}
    entity_to_src, schema_to_src = resolve_mounted_source_names(fed, ir)
    by_schema: dict[str, list[dict[str, Any]]] = {}
    for hn in sorted(fed.non_owner_hubs):
        mc = fed.mounts_by_hub[hn]
        by_schema.setdefault(fed.hub_schemas[hn], []).append(
            {
                "name": hn,
                "description": f"Mounted {mc.mount_role} Hub from {mc.upstream_project_id}",
            }
        )
    for lp in upstream_ports:
        by_schema.setdefault(fed.port_schemas[lp.port_view_name], []).append(
            {
                "name": lp.port_view_name,
                "columns": [
                    {"name": lp.parent_hk_col},
                    *(
                        {"name": f.name}
                        for f in lp.exposed_fields
                        if f.name != lp.parent_hk_col
                    ),
                ],
            }
        )
    sources: list[dict[str, Any]] = []
    for sch in sorted(by_schema):
        parts = sch.split(".")
        header: dict[str, Any] = {"name": schema_to_src[sch]}
        if len(parts) == 2:
            header["database"] = parts[0]
            header["schema"] = parts[1]
        else:
            header["schema"] = sch
        header["tables"] = by_schema[sch]
        sources.append(header)
    sink.write_text(
        "models/mounted_upstream/schema.yml",
        yaml.safe_dump({"version": 2, "sources": sources}, sort_keys=False),
    )
    return entity_to_src


def emit_dbt_local_ports(
    sink: DbtOutputSink,
    z3_writer: StreamingSchemaYamlWriter,
    fed: FederationContext,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    locks: EvolutionLockSpec | None,
    core_schema_override: str | None,
    mounted_source_map: Mapping[str, str],
) -> None:
    """Emit local-owned `vw_port_*` dbt views and register their Z3 schema entries."""
    dbt_dialect = profile.sqlglot_dialect or "duckdb"
    for lp in fed.ports:
        if not is_local_port_owner(lp, ir):
            continue
        p_ddls = build_logical_port_view_ddl(
            lp, ir, profile, aliases, locks=locks, core_schema_override=core_schema_override
        )
        if not p_ddls:
            continue
        raw_p = p_ddls[-1]
        p_sel = raw_p.split(" AS\n", 1)[1] if " AS\n" in raw_p else raw_p
        p_jinja = rewrite_dbt_vault_refs(
            p_sel,
            ir,
            aliases,
            dialect=dbt_dialect,
            core_schema_override=core_schema_override,
            fed=fed,
            mounted_source_map=mounted_source_map,
        )
        sink.write_model_sql(
            "Z3_business_vault",
            lp.port_view_name,
            "{{ config(materialized='view') }}\n\n" + p_jinja + "\n",
        )
        z3_writer.write_entry(
            {
                "name": lp.port_view_name,
                "columns": [
                    {"name": lp.parent_hk_col},
                    *(
                        {"name": f.name}
                        for f in lp.exposed_fields
                        if f.name != lp.parent_hk_col
                    ),
                ],
            }
        )


def emit_dbt_crosswalk_models(
    sink: DbtOutputSink,
    z3_writer: StreamingSchemaYamlWriter,
    emitted_link_names: set[str],
    crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec],
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    core_schema_override: str | None,
    fed: FederationContext | None,
    mounted_source_map: Mapping[str, str],
) -> None:
    """Emit SELECT-only incremental dbt `sal_*` crosswalk models without colliding with ir.links."""
    dbt_dialect = profile.sqlglot_dialect or "duckdb"
    for cw in crosswalk_contracts:
        if cw.sal_name in emitted_link_names:
            continue
        _sal_full, cols, hk_col, selects = build_crosswalk_sal_selects(
            cw, ir, profile, aliases, core_schema_override=core_schema_override
        )
        if not selects:
            continue
        q_hk = quote_ident(hk_col, dbt_dialect)
        q_cols = quote_cols(cols, dbt_dialect)
        union_body = "\n    UNION ALL\n    ".join(sel.replace("\n", "\n    ") for sel in selects)
        raw_sql = (
            f"{{{{ config(materialized='incremental', unique_key={jinja_str(hk_col)}) }}}}\n\n"
            f"WITH _cw_all AS (\n    {union_body}\n),\n"
            f"_cw_dedup AS (\n"
            f"    SELECT {q_cols},\n"
            f"           ROW_NUMBER() OVER (PARTITION BY {q_hk} "
            f"ORDER BY load_dts ASC, rec_src ASC) AS _cw_rn\n"
            f"    FROM _cw_all\n)\n"
            f"SELECT {q_cols}\n"
            f"FROM _cw_dedup AS _cw_src\n"
            f"WHERE _cw_src._cw_rn = 1\n"
            "{% if is_incremental() %}\n"
            f"  AND NOT EXISTS (\n"
            f"      SELECT 1 FROM {{{{ this }}}} AS _ex WHERE _ex.{q_hk} = _cw_src.{q_hk}\n"
            f"  )\n"
            "{% endif %}\n"
        )
        cw_jinja = rewrite_dbt_vault_refs(
            raw_sql,
            ir,
            aliases,
            dialect=dbt_dialect,
            core_schema_override=core_schema_override,
            fed=fed,
            mounted_source_map=mounted_source_map,
        )
        sink.write_model_sql("Z3_business_vault", cw.sal_name, cw_jinja)
        z3_writer.write_entry({"name": cw.sal_name, "columns": [{"name": c} for c in cols]})
        emitted_link_names.add(cw.sal_name)


__all__ = [
    "build_dbt_feeder_sql",
    "emit_dbt_crosswalk_models",
    "emit_dbt_local_ports",
    "write_mounted_upstream_schema_yml",
]
