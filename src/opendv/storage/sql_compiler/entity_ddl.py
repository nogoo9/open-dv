"""Scoped single-entity DDL/DML compiler reusing Z0-Z4 builders (`storage/sql_compiler`).

Strictly Layer 2a: imports only opendv.models, dialects, ddl_builders, and dml_builders.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from opendv.models.conformance import EnterpriseCrosswalkContractSpec
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.project import DbtSqlDialect, EvolutionLockSpec
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.dialects import assign_physical_aliases, get_dialect_profile
from opendv.storage.sql_compiler._federation_compiler import (
    build_logical_port_view_ddl,
    is_local_port_owner,
    resolve_federation_context,
)
from opendv.storage.sql_compiler._federation_dml import build_crosswalk_sal_dml
from opendv.storage.sql_compiler.ddl_builders import (
    build_bronze_table_ddl,
    build_hub_ddl,
    build_link_ddl,
    build_mart_view_ddl,
    build_pit_bridge_ddl,
    build_ref_table_ddl,
    build_sat_ddl,
    build_staging_view_ddl,
    is_pit_bridge_excluded,
    planned_exclusion_sets,
    resolve_staging_hd_col_map,
)
from opendv.storage.sql_compiler.dml_builders import (
    build_hub_load_dml,
    build_hub_seed_dml,
    build_link_load_dml,
    build_link_seed_dml,
    build_pit_bridge_dml,
    build_sat_ghost_dml,
    build_sat_load_dml,
)


@dataclass(frozen=True, slots=True)
class EntityScopedSql:
    """Scoped DDL, DML, and exclusion state for one Vault entity."""

    entity_name: str
    dialect: DbtSqlDialect
    scoped_ddl: str
    scoped_dml: str
    is_planned_excluded: bool = False


def _join_sql(stmts: list[str]) -> str:
    parts: list[str] = []
    for s in stmts:
        cleaned = s.strip()
        if not cleaned:
            continue
        if not cleaned.endswith(";"):
            cleaned += ";"
        parts.append(cleaned)
    return "\n\n".join(parts) + ("\n" if parts else "")


def _excluded_stub(entity_name: str, reason: str) -> str:
    return f"-- PLANNED CONCEPT ONLY: '{entity_name}' omitted from DDL/DML ({reason}).\n"


def compile_entity_scoped_sql(
    ir: CertifiedVaultIR,
    entity_name: str,
    *,
    dialect: DbtSqlDialect = "duckdb",
    locks: EvolutionLockSpec | None = None,
    crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec] = (),
    core_schema_override: str | None = None,
) -> EntityScopedSql:
    """Compile DDL and DML for a single Z0-Z4 Vault entity using deterministic aliases."""
    profile = get_dialect_profile(dialect)
    if profile.sqlglot_dialect is None:
        raise OpenDVError(
            f"Unsupported SQL dialect '{dialect}' for entity DDL.",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
        )
    aliases = assign_physical_aliases(ir, profile.target_id, locks=locks)
    hd_col_map = resolve_staging_hd_col_map(ir, max_ident_bytes=profile.max_ident_bytes)
    planned_hubs, excluded_links, excluded_sats = planned_exclusion_sets(ir)
    fed = (
        resolve_federation_context(ir, core_schema_override=core_schema_override)
        if (ir.mounted_contracts or ir.logical_ports)
        else None
    )

    bronze = next((b for b in ir.bronze_tables if b.table_name == entity_name), None)
    if bronze is not None:
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=_join_sql([build_bronze_table_ddl(bronze, profile, aliases)]),
            scoped_dml="",
        )

    ref = next((r for r in ir.reference_tables if r.ref_name == entity_name), None)
    if ref is not None:
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=_join_sql([build_ref_table_ddl(ref, profile, aliases)]),
            scoped_dml="",
        )

    stg = next((s for s in ir.staging_views if s.view_name == entity_name), None)
    if stg is not None:
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=_join_sql(build_staging_view_ddl(stg, ir, profile, aliases, hd_col_map)),
            scoped_dml="",
        )

    hub = next((h for h in ir.hubs if h.hub_name == entity_name), None)
    if hub is not None:
        if hub.hub_name in planned_hubs:
            return EntityScopedSql(
                entity_name=entity_name,
                dialect=dialect,
                scoped_ddl=_excluded_stub(entity_name, "is_planned_concept=True"),
                scoped_dml="",
                is_planned_excluded=True,
            )
        if fed is not None and hub.hub_name in fed.external_ro_hubs:
            mc = fed.mounts_by_hub[hub.hub_name]
            return EntityScopedSql(
                entity_name=entity_name,
                dialect=dialect,
                scoped_ddl=(
                    f"-- MOUNTED EXTERNAL_READ_ONLY: '{entity_name}' "
                    f"owned by '{mc.upstream_project_id}'.\n"
                ),
                scoped_dml="",
            )
        if fed is not None and hub.hub_name in fed.feeder_hubs:
            mc = fed.mounts_by_hub[hub.hub_name]
            f_dml = build_hub_load_dml(
                hub, ir, profile, aliases, target_schema_override=fed.hub_schemas[hub.hub_name]
            )
            return EntityScopedSql(
                entity_name=entity_name,
                dialect=dialect,
                scoped_ddl=(
                    f"-- MOUNTED HUB_FEEDER: '{entity_name}' "
                    f"DDL/Zero-Keys owned by '{mc.upstream_project_id}'.\n"
                ),
                scoped_dml=_join_sql(f_dml),
            )
        dml_stmts = [
            *build_hub_seed_dml(hub, ir.seed_records, profile, aliases),
            *build_hub_load_dml(hub, ir, profile, aliases),
        ]
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=_join_sql([build_hub_ddl(hub, profile, aliases)]),
            scoped_dml=_join_sql(dml_stmts),
        )

    lnk = next((lk for lk in ir.links if lk.link_name == entity_name), None)
    if lnk is not None:
        if lnk.link_name in excluded_links:
            return EntityScopedSql(
                entity_name=entity_name,
                dialect=dialect,
                scoped_ddl=_excluded_stub(entity_name, "depends on planned Hub"),
                scoped_dml="",
                is_planned_excluded=True,
            )
        dml_stmts = [
            *build_link_seed_dml(lnk, ir.seed_records, profile, aliases),
            *build_link_load_dml(lnk, ir, profile, aliases),
        ]
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=_join_sql([build_link_ddl(lnk, profile, aliases)]),
            scoped_dml=_join_sql(dml_stmts),
        )

    sat = next((s for s in ir.satellites if s.sat_name == entity_name), None)
    if sat is not None:
        if sat.sat_name in excluded_sats:
            return EntityScopedSql(
                entity_name=entity_name,
                dialect=dialect,
                scoped_ddl=_excluded_stub(entity_name, "parent entity is planned"),
                scoped_dml="",
                is_planned_excluded=True,
            )
        stg_match = next(
            (s for s in ir.staging_views if s.source_table_id == sat.source_table_id), None
        )
        dml_stmts = [build_sat_ghost_dml(sat, ir.seed_records, profile, aliases)]
        if stg_match is not None:
            dml_stmts.append(
                build_sat_load_dml(sat, stg_match, ir, profile, aliases, hd_col_map)
            )
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=_join_sql([build_sat_ddl(sat, profile, aliases)]),
            scoped_dml=_join_sql(dml_stmts),
        )

    pb = next((p for p in ir.pit_bridges if p.object_name == entity_name), None)
    if pb is not None:
        if is_pit_bridge_excluded(pb, planned_hubs, excluded_links):
            return EntityScopedSql(
                entity_name=entity_name,
                dialect=dialect,
                scoped_ddl=_excluded_stub(entity_name, "root/target entity is planned"),
                scoped_dml="",
                is_planned_excluded=True,
            )
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=_join_sql(build_pit_bridge_ddl(pb, ir, profile, aliases)),
            scoped_dml=_join_sql(
                build_pit_bridge_dml(
                    pb, ir, ir.seed_records, profile, aliases,
                    core_schema_override=core_schema_override,
                )
            ),
        )

    mart = next((m for m in ir.information_marts if m.view_name == entity_name), None)
    if mart is not None:
        if (
            mart.root_entity in planned_hubs
            or mart.root_entity in excluded_sats
            or mart.root_entity in excluded_links
        ):
            return EntityScopedSql(
                entity_name=entity_name,
                dialect=dialect,
                scoped_ddl=_excluded_stub(entity_name, "mart root entity is planned"),
                scoped_dml="",
                is_planned_excluded=True,
            )
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=_join_sql(
                build_mart_view_ddl(
                    mart, ir, profile, aliases, core_schema_override=core_schema_override
                )
            ),
            scoped_dml="",
        )

    if fed is not None and (lp := fed.ports_by_name.get(entity_name)) is not None:
        if is_local_port_owner(lp, ir):
            ddl_sql = _join_sql(
                build_logical_port_view_ddl(
                    lp, ir, profile, aliases, locks=locks, core_schema_override=core_schema_override
                )
            )
        else:
            ddl_sql = (
                f"-- MOUNTED LOGICAL PORT: '{entity_name}' "
                f"owned by '{lp.upstream_project_id}'.\n"
            )
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl=ddl_sql,
            scoped_dml="",
        )

    cw = next((c for c in crosswalk_contracts if c.sal_name == entity_name), None)
    if cw is not None:
        return EntityScopedSql(
            entity_name=entity_name,
            dialect=dialect,
            scoped_ddl="",
            scoped_dml=_join_sql(
                build_crosswalk_sal_dml(
                    cw, ir, profile, aliases, core_schema_override=core_schema_override
                )
            ),
        )

    raise OpenDVError(
        f"Vault entity '{entity_name}' not found in CertifiedVaultIR.",
        error_code=ErrorCode.RESOURCE_NOT_FOUND,
        context={"entity_name": entity_name},
    )


__all__ = ["EntityScopedSql", "compile_entity_scoped_sql"]
