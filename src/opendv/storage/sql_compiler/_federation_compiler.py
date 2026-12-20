"""Federation compiler helpers: Logical Ports (`vw_port_*`), mounted Hub resolution, schemas.

Strictly Layer 2a: imports only opendv.models, dialects, _ddl_common, dialect_hashing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from opendv.models.conformance import LogicalPortContractSpec, MountedEntityContractSpec
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.evolution_lock import EvolutionLockSpec
from opendv.models.project import DbtSqlDialect
from opendv.models.vault_ir_certified import CertifiedSatelliteSpec, CertifiedVaultIR, IRField
from opendv.storage.dialects import SqlDialectProfile, lower_logical_type
from opendv.storage.sql_compiler._ddl_common import (
    ZONE_SCHEMAS,
    alias_of,
    planned_exclusion_sets,
    qualify_name,
    quote_cols,
    quote_ident,
    wrap_replace_view,
)
from opendv.storage.sql_compiler.dialect_hashing import zero_key_hex_sql

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DOMAIN_SLUG_RE = re.compile(r"[^a-z0-9_]+")


def validate_safe_ident(name: str, label: str = "identifier") -> str:
    """Fail closed unless name matches ^[A-Za-z_][A-Za-z0-9_]*$."""
    if not _SAFE_IDENT_RE.fullmatch(name):
        raise OpenDVError(
            f"Unsafe SQL {label}: {name!r}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": label},
        )
    return name


def validate_safe_schema(schema: str) -> str:
    """Validate single or catalog.schema identifier path (fail-closed against injection)."""
    if not schema or not schema.strip():
        raise OpenDVError(
            f"Unsafe SQL schema name: {schema!r}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": "schema"},
        )
    parts = schema.split(".")
    if len(parts) > 3 or any(not _SAFE_IDENT_RE.fullmatch(p) for p in parts):
        raise OpenDVError(
            f"Unsafe SQL schema name: {schema!r}",
            error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
            context={"field": "schema"},
        )
    return schema


def qualify_with_schema(
    schema: str,
    logical_name: str,
    aliases: Mapping[str, str],
    dialect: DbtSqlDialect = "duckdb",
) -> str:
    """Qualify logical_name under an explicit validated schema (or catalog.schema)."""
    clean_schema = validate_safe_schema(schema)
    schema_sql = ".".join(quote_ident(p, dialect) for p in clean_schema.split("."))
    obj_sql = quote_ident(alias_of(logical_name, aliases), dialect)
    return f"{schema_sql}.{obj_sql}"


def domain_slug(project_id: str) -> str:
    """Normalize project_id into a safe lowercase snake_case domain suffix."""
    return _DOMAIN_SLUG_RE.sub("_", project_id.lower()).strip("_") or "domain"


def feeder_relpath(hub_name: str, project_id: str) -> str:
    """Return canonical standalone feeder SQL path `dml/<hub>__feeder_<domain>.sql`."""
    return f"dml/{validate_safe_ident(hub_name, 'hub_name')}__feeder_{domain_slug(project_id)}.sql"


def feeder_model_name(hub_name: str, project_id: str) -> str:
    """Return canonical dbt feeder model stem `<hub>__feeder_<domain>`."""
    return f"{validate_safe_ident(hub_name, 'hub_name')}__feeder_{domain_slug(project_id)}"


@dataclass(frozen=True, slots=True)
class FederationContext:
    """Resolved non-owner mounted Hub and Logical Port emission plan for an IR."""

    mounts_by_hub: dict[str, MountedEntityContractSpec]
    external_ro_hubs: frozenset[str]
    feeder_hubs: frozenset[str]
    hub_schemas: dict[str, str]
    ports: list[LogicalPortContractSpec]
    ports_by_name: dict[str, LogicalPortContractSpec]
    port_schemas: dict[str, str]

    @property
    def non_owner_hubs(self) -> frozenset[str]:
        """Return all Hub names not owned locally (EXTERNAL_READ_ONLY | HUB_FEEDER)."""
        return self.external_ro_hubs | self.feeder_hubs


def is_local_port_owner(port: LogicalPortContractSpec, ir: CertifiedVaultIR) -> bool:
    """Return True when the current IR owns and compiles the backing view for port."""
    return port.upstream_project_id == ir.project_id


def resolve_federation_context(
    ir: CertifiedVaultIR,
    *,
    core_schema_override: str | None = None,
) -> FederationContext:
    """Resolve mounted Hub roles, target schemas, and deduplicated Logical Ports."""
    clean_override = validate_safe_schema(core_schema_override) if core_schema_override else None
    mounts_by_hub: dict[str, MountedEntityContractSpec] = {}
    mounts_by_proj_ent: dict[tuple[str, str], MountedEntityContractSpec] = {}
    for mc in ir.mounted_contracts:
        rank = (mc.contract_epoch, mc.upstream_wave_number, mc.contract_sha256)
        pe_key = (mc.upstream_project_id, mc.entity_name)
        prev_pe = mounts_by_proj_ent.get(pe_key)
        if prev_pe is None or rank > (
            prev_pe.contract_epoch,
            prev_pe.upstream_wave_number,
            prev_pe.contract_sha256,
        ):
            mounts_by_proj_ent[pe_key] = mc
        if mc.hub_contract is None and not mc.entity_name.startswith("hub_"):
            continue
        if mc.hub_contract is not None and mc.hub_contract.owner_project_id == ir.project_id:
            continue
        prev = mounts_by_hub.get(mc.entity_name)
        if prev is None or rank > (
            prev.contract_epoch,
            prev.upstream_wave_number,
            prev.contract_sha256,
        ):
            mounts_by_hub[mc.entity_name] = mc

    external_ro: set[str] = set()
    feeder: set[str] = set()
    hub_schemas: dict[str, str] = {}
    for hub_name, mc in sorted(mounts_by_hub.items()):
        (feeder if mc.mount_role == "HUB_FEEDER" else external_ro).add(hub_name)
        raw_hint = (
            mc.hub_contract.target_schema_hint
            if mc.hub_contract is not None and mc.hub_contract.target_schema_hint.strip()
            else ZONE_SCHEMAS["Z2"]
        )
        hub_schemas[hub_name] = clean_override or validate_safe_schema(raw_hint)

    port_map: dict[str, LogicalPortContractSpec] = {}
    explicit_port_names: set[str] = set()
    for lp in ir.logical_ports:
        validate_safe_ident(lp.port_view_name, "port_view_name")
        port_map[lp.port_view_name] = lp
        explicit_port_names.add(lp.port_view_name)
    port_ranks: dict[str, tuple[int, int, str]] = {}
    for mc in ir.mounted_contracts:
        for lp in (*mc.logical_ports, *(mc.hub_contract.exported_ports if mc.hub_contract else ())):
            validate_safe_ident(lp.port_view_name, "port_view_name")
            if lp.port_view_name in explicit_port_names:
                continue
            p_rank = (mc.contract_epoch, lp.upstream_wave_number, lp.contract_sha256)
            prev_rank = port_ranks.get(lp.port_view_name)
            if prev_rank is None or p_rank > prev_rank:
                port_map[lp.port_view_name] = lp
                port_ranks[lp.port_view_name] = p_rank

    ports = [port_map[k] for k in sorted(port_map)]
    port_schemas: dict[str, str] = {}
    for lp in ports:
        if is_local_port_owner(lp, ir):
            port_schemas[lp.port_view_name] = ZONE_SCHEMAS["Z3"]
        elif clean_override is not None:
            port_schemas[lp.port_view_name] = clean_override
        else:
            mc_ent = mounts_by_proj_ent.get((lp.upstream_project_id, lp.entity_name))
            if mc_ent is None or mc_ent.hub_contract is None:
                mc_ent = mounts_by_hub.get(lp.entity_name)
            if (
                mc_ent is not None
                and mc_ent.hub_contract is not None
                and mc_ent.hub_contract.target_schema_hint.strip()
            ):
                port_schemas[lp.port_view_name] = validate_safe_schema(
                    mc_ent.hub_contract.target_schema_hint
                )
            else:
                port_schemas[lp.port_view_name] = ZONE_SCHEMAS["Z3"]

    return FederationContext(
        mounts_by_hub=mounts_by_hub,
        external_ro_hubs=frozenset(external_ro),
        feeder_hubs=frozenset(feeder),
        hub_schemas=hub_schemas,
        ports=ports,
        ports_by_name=port_map,
        port_schemas=port_schemas,
    )


def qualify_federated_name(
    zone_id: str,
    logical_name: str,
    aliases: Mapping[str, str],
    dialect: DbtSqlDialect,
    ir: CertifiedVaultIR,
    *,
    core_schema_override: str | None = None,
    fed: FederationContext | None = None,
) -> str:
    """Resolve mounted Hub / Logical Port schema qualification or fall back to zone schema."""
    if fed is not None or ir.mounted_contracts or ir.logical_ports:
        ctx = fed or resolve_federation_context(ir, core_schema_override=core_schema_override)
        if logical_name in ctx.hub_schemas:
            return qualify_with_schema(
                ctx.hub_schemas[logical_name], logical_name, aliases, dialect
            )
        if logical_name in ctx.port_schemas:
            return qualify_with_schema(
                ctx.port_schemas[logical_name], logical_name, aliases, dialect
            )
    return qualify_name(zone_id, logical_name, aliases, dialect)


def resolve_mounted_source_names(
    fed: FederationContext, ir: CertifiedVaultIR
) -> tuple[dict[str, str], dict[str, str]]:
    """Map (entity_name -> dbt source_name, schema -> dbt source_name) across upstream mounts."""
    entity_schemas: dict[str, str] = {hn: fed.hub_schemas[hn] for hn in sorted(fed.non_owner_hubs)}
    for lp in fed.ports:
        if not is_local_port_owner(lp, ir):
            entity_schemas[lp.port_view_name] = fed.port_schemas[lp.port_view_name]
    distinct_schemas = sorted(set(entity_schemas.values()))
    schema_to_src: dict[str, str] = {}
    if len(distinct_schemas) == 1:
        schema_to_src[distinct_schemas[0]] = "mounted_upstream"
    else:
        used: set[str] = set()
        for sch in distinct_schemas:
            slug = _DOMAIN_SLUG_RE.sub("_", sch.lower()).strip("_") or "default"
            cand = f"mounted_upstream_{slug}"
            idx = 2
            while cand in used:
                cand = f"mounted_upstream_{slug}_{idx}"
                idx += 1
            used.add(cand)
            schema_to_src[sch] = cand
    return {ent: schema_to_src[sch] for ent, sch in entity_schemas.items()}, schema_to_src


def _greatest_ldts(terms: list[str], dialect: DbtSqlDialect) -> str:
    if len(terms) == 1:
        return terms[0]
    if dialect in ("tsql", "clickhouse"):
        acc = terms[0]
        for nxt in terms[1:]:
            acc = (
                f"CASE WHEN {nxt} > {acc} THEN {nxt} ELSE {acc} END"
                if dialect == "tsql"
                else f"greatest({acc}, {nxt})"
            )
        return acc
    return f"GREATEST({', '.join(terms)})"


def _ordered_port_sats(
    port: LogicalPortContractSpec,
    ir: CertifiedVaultIR,
    excluded_sats: set[str],
    locks: EvolutionLockSpec | None,
) -> list[CertifiedSatelliteSpec]:
    locked_specs = locks.locked_sat_specs if locks is not None else {}
    sats = [
        s
        for s in ir.satellites
        if s.parent_name == port.entity_name and s.sat_name not in excluded_sats
    ]

    def _sort_key(sat: CertifiedSatelliteSpec) -> tuple[int, int, str]:
        ls = locked_specs.get(sat.sat_name)
        ext_of = sat.extends_sat_name or (ls.extends_sat_name if ls else None)
        epoch = sat.companion_epoch or (ls.companion_epoch if ls else None) or 0
        return (1 if (ext_of is not None or sat.sat_kind == "EXT") else 0, epoch, sat.sat_name)

    return sorted(sats, key=_sort_key)


def build_logical_port_view_ddl(
    port: LogicalPortContractSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    locks: EvolutionLockSpec | None = None,
    core_schema_override: str | None = None,
) -> list[str]:
    """Emit dialect-accurate `vw_port_*` view DDL coalescing sat_* and sat_*_ext_vN."""
    if not is_local_port_owner(port, ir):
        return []
    dialect = profile.sqlglot_dialect or "duckdb"
    _, _, excluded_sats = planned_exclusion_sets(ir)
    sats = _ordered_port_sats(port, ir, excluded_sats, locks)
    port_full = qualify_with_schema(ZONE_SCHEMAS["Z3"], port.port_view_name, aliases, dialect)
    z0, zf = zero_key_hex_sql(dialect, is_error=False), zero_key_hex_sql(dialect, is_error=True)
    q_phk_out = quote_ident(port.parent_hk_col, dialect)

    hub = next(
        (h for h in ir.hubs if h.hub_name == port.entity_name and not h.is_planned_concept), None
    )
    lnk = next((lk for lk in ir.links if lk.link_name == port.entity_name), None)
    root_zone = hub.zone_id if hub is not None else (lnk.zone_id if lnk is not None else None)
    root_hk = (
        hub.hk_col_name
        if hub is not None
        else (lnk.hk_col_name if lnk is not None else port.parent_hk_col)
    )

    if root_zone is None and not sats:
        bin_dt = lower_logical_type("FIXED_BINARY_32", profile.target_id)
        ts_dt = lower_logical_type("TIMESTAMP_UTC_US", profile.target_id)
        null_projs = [
            f"CAST(NULL AS {bin_dt}) AS {q_phk_out}",
            *(
                f"CAST(NULL AS {lower_logical_type(f.logical_type, profile.target_id)}) "
                f"AS {quote_ident(f.name, dialect)}"
                for f in port.exposed_fields
                if f.name != port.parent_hk_col
            ),
        ]
        if all(f.name != "load_dts" for f in port.exposed_fields):
            null_projs.append(f"CAST(NULL AS {ts_dt}) AS load_dts")
        return wrap_replace_view(port_full, f"SELECT {', '.join(null_projs)} WHERE 1 = 0", profile)

    ctes: list[str] = []
    sat_aliases: list[tuple[str, str]] = []
    sat_col_maps: list[dict[str, IRField]] = []
    for idx, sat in enumerate(sats):
        cte_alias = (
            f"s_ext_{idx}" if (sat.extends_sat_name or sat.sat_kind == "EXT") else f"s_base_{idx}"
        )
        sat_full = qualify_name(sat.zone_id, sat.sat_name, aliases, dialect)
        sat_hk = sat.columns[0].name if sat.columns else port.parent_hk_col
        q_shk = quote_ident(sat_hk, dialect)
        ord_parts = (
            [f"{quote_ident(sat.applied_dts_col, dialect)} DESC"]
            if (sat.is_bitemporal and sat.applied_dts_col)
            else []
        ) + ["load_dts DESC"]
        ctes.append(
            f"{quote_ident(cte_alias, dialect)} AS (\n"
            f"    SELECT {quote_cols([c.name for c in sat.columns], dialect)}, "
            f"ROW_NUMBER() OVER (PARTITION BY {q_shk} ORDER BY {', '.join(ord_parts)}) AS _rn\n"
            f"    FROM {sat_full}\n    WHERE {q_shk} <> {z0} AND {q_shk} <> {zf}\n)"
        )
        sat_aliases.append((cte_alias, sat_hk))
        sat_col_maps.append({c.name: c for c in sat.columns})

    if root_zone is not None:
        root_full = qualify_federated_name(
            root_zone,
            port.entity_name,
            aliases,
            dialect,
            ir,
            core_schema_override=core_schema_override,
        )
        q_rhk = quote_ident(root_hk, dialect)
        from_sql, hk_expr = f"FROM {root_full} AS _p_root", f"_p_root.{q_rhk}"
        join_lines = [
            f"LEFT JOIN {quote_ident(sa, dialect)} "
            f"ON {quote_ident(sa, dialect)}.{quote_ident(shk, dialect)} = _p_root.{q_rhk} "
            f"AND {quote_ident(sa, dialect)}._rn = 1"
            for sa, shk in sat_aliases
        ]
        where_sql = f"WHERE _p_root.{q_rhk} <> {z0} AND _p_root.{q_rhk} <> {zf}"
        ldts_terms = [
            "_p_root.load_dts",
            *(
                f"COALESCE({quote_ident(sa, dialect)}.load_dts, _p_root.load_dts)"
                for sa, _ in sat_aliases
            ),
        ]
    else:
        anc, anc_hk = sat_aliases[0]
        q_anc, q_ahk = quote_ident(anc, dialect), quote_ident(anc_hk, dialect)
        from_sql, hk_expr, where_sql, ldts_terms = (
            f"FROM {q_anc}",
            f"{q_anc}.{q_ahk}",
            f"WHERE {q_anc}._rn = 1",
            [f"{q_anc}.load_dts"],
        )
        join_lines = [
            f"LEFT JOIN {quote_ident(sa, dialect)} "
            f"ON {quote_ident(sa, dialect)}.{quote_ident(shk, dialect)} = {q_anc}.{q_ahk} "
            f"AND {quote_ident(sa, dialect)}._rn = 1"
            for sa, shk in sat_aliases[1:]
        ]

    projs: list[str] = [f"{hk_expr} AS {q_phk_out}"]
    emitted = {port.parent_hk_col}
    for fld in port.exposed_fields:
        if fld.name in emitted:
            continue
        emitted.add(fld.name)
        q_out = quote_ident(fld.name, dialect)
        tgt_dt = lower_logical_type(
            fld.logical_type, profile.target_id, include_tsql_collation=False
        )
        cands: list[str] = []
        for s_idx in range(len(sat_aliases) - 1, -1, -1):
            scol = sat_col_maps[s_idx].get(fld.name)
            if scol is None:
                continue
            ref = f"{quote_ident(sat_aliases[s_idx][0], dialect)}.{q_out}"
            cands.append(
                f"CAST({ref} AS {tgt_dt})" if scol.logical_type != fld.logical_type else ref
            )
        if not cands:
            projs.append(f"CAST(NULL AS {tgt_dt}) AS {q_out}")
        elif len(cands) == 1:
            projs.append(f"{cands[0]} AS {q_out}")
        else:
            projs.append(f"COALESCE({', '.join(cands)}) AS {q_out}")
    if "load_dts" not in emitted:
        projs.append(f"{_greatest_ldts(ldts_terms, dialect)} AS load_dts")

    cte_sql = f"WITH\n{',\n'.join(ctes)}\n" if ctes else ""
    join_sql = ("\n" + "\n".join(join_lines)) if join_lines else ""
    return wrap_replace_view(
        port_full,
        f"{cte_sql}SELECT\n    {',\n    '.join(projs)}\n{from_sql}{join_sql}\n{where_sql}",
        profile,
    )


def build_port_descriptor_files(ir: CertifiedVaultIR) -> dict[str, str]:
    """Build `ports/<port_view_name>.port.json` metadata descriptors for all Logical Ports."""
    fed = resolve_federation_context(ir)
    return {
        f"ports/{lp.port_view_name}.port.json": lp.model_dump_json(indent=2) + "\n"
        for lp in fed.ports
    }


__all__ = [
    "FederationContext",
    "build_logical_port_view_ddl",
    "build_port_descriptor_files",
    "domain_slug",
    "feeder_model_name",
    "feeder_relpath",
    "is_local_port_owner",
    "qualify_federated_name",
    "qualify_with_schema",
    "resolve_federation_context",
    "resolve_mounted_source_names",
    "validate_safe_ident",
    "validate_safe_schema",
]
