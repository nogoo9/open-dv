"""Federation DML & local-only DuckDB stub builders (`sal_*` crosswalks, `00_mounted_stubs`).

Strictly Layer 2a: imports opendv.models, dialects, _ddl_common, _dml_common, _federation_compiler.
"""

from __future__ import annotations

from collections.abc import Mapping

from opendv.models.conformance import (
    EnterpriseCrosswalkContractSpec,
    MountedEntityContractSpec,
)
from opendv.models.errors import ErrorCode, OpenDVError
from opendv.models.vault_ir import DecimalType, PortableLogicalType
from opendv.models.vault_ir_certified import CertifiedVaultIR, HashRecipeSpec, IRField
from opendv.storage.dialects import SqlDialectProfile, lower_logical_type
from opendv.storage.sql_compiler._ddl_common import (
    ZONE_SCHEMAS,
    assert_parsed_clean,
    quote_ident,
    wrap_replace_view,
)
from opendv.storage.sql_compiler._dml_common import (
    ghost_col_default_sql,
    idempotent_insert_from_select,
    ts_literal_sql,
)
from opendv.storage.sql_compiler._federation_compiler import (
    FederationContext,
    is_local_port_owner,
    qualify_with_schema,
    resolve_federation_context,
    validate_safe_ident,
)
from opendv.storage.sql_compiler.dialect_hashing import compile_hash_recipe_sql, zero_key_hex_sql


def _resolve_binding_source_schema(
    source_entity: str, ir: CertifiedVaultIR, fed: FederationContext
) -> str:
    if source_entity in fed.port_schemas:
        return fed.port_schemas[source_entity]
    if source_entity in fed.hub_schemas:
        return fed.hub_schemas[source_entity]
    for r in ir.reference_tables:
        if r.ref_name == source_entity:
            return ZONE_SCHEMAS["Z0"]
    for b in ir.bronze_tables:
        if b.table_name == source_entity:
            return ZONE_SCHEMAS["Z0"]
    for s in ir.staging_views:
        if s.view_name == source_entity:
            return ZONE_SCHEMAS["Z1"]
    for ent, z in (
        *((h.hub_name, h.zone_id) for h in ir.hubs),
        *((lk.link_name, lk.zone_id) for lk in ir.links),
        *((s.sat_name, s.zone_id) for s in ir.satellites),
    ):
        if ent == source_entity:
            return ZONE_SCHEMAS[z]
    if source_entity.startswith("ref_"):
        return ZONE_SCHEMAS["Z0"]
    if source_entity.startswith("stg_"):
        return ZONE_SCHEMAS["Z1"]
    if source_entity.startswith(("vw_port_", "sal_", "pit_", "brg_", "bv_sat_")):
        return ZONE_SCHEMAS["Z3"]
    return ZONE_SCHEMAS["Z2"]


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def build_crosswalk_sal_selects(
    cw: EnterpriseCrosswalkContractSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    core_schema_override: str | None = None,
) -> tuple[str, list[str], str, list[str]]:
    """Build `(sal_full, cols, hk_col, select_sqls)` for EnterpriseCrosswalkContractSpec."""
    if cw.status == "SUPERSEDED" or not cw.crosswalk_bindings:
        return "", [], "", []
    dialect = profile.sqlglot_dialect or "duckdb"
    validate_safe_ident(cw.sal_name, "sal_name")
    validate_safe_ident(cw.left_hub, "left_hub")
    validate_safe_ident(cw.right_hub, "right_hub")
    fed = resolve_federation_context(ir, core_schema_override=core_schema_override)
    link = next((lk for lk in ir.links if lk.link_name == cw.sal_name), None)
    if link is not None:
        sal_zone, hk_col = link.zone_id, link.hk_col_name
        cols = [c.name for c in link.columns]
        fk_left = (
            link.participants[0].fk_col_name
            if link.participants
            else f"hk_{cw.left_hub.removeprefix('hub_')}_left"
        )
        fk_right = (
            link.participants[1].fk_col_name
            if len(link.participants) >= 2
            else f"hk_{cw.right_hub.removeprefix('hub_')}_right"
        )
    else:
        sal_zone, hk_col = "Z3", f"hk_{cw.sal_name}"
        bl, br = f"hk_{cw.left_hub.removeprefix('hub_')}", f"hk_{cw.right_hub.removeprefix('hub_')}"
        fk_left, fk_right = (f"{bl}_left", f"{br}_right") if bl == br else (bl, br)
        cols = [hk_col, fk_left, fk_right, "load_dts", "rec_src"]

    sal_full = qualify_with_schema(ZONE_SCHEMAS[sal_zone], cw.sal_name, aliases, dialect)
    z0, zf = zero_key_hex_sql(dialect, is_error=False), zero_key_hex_sql(dialect, is_error=True)
    ts_type = lower_logical_type("TIMESTAMP_UTC_US", profile.target_id)
    null_str_dt = lower_logical_type("UTF8_STRING", profile.target_id, include_tsql_collation=False)
    ts_src = "now64(6, 'UTC')" if dialect == "clickhouse" else "CURRENT_TIMESTAMP"
    ref_by_name = {r.ref_name: r for r in ir.reference_tables}
    left_mc, right_mc = fed.mounts_by_hub.get(cw.left_hub), fed.mounts_by_hub.get(cw.right_hub)

    def _side_hk(
        side_cols: list[str],
        fk_col: str,
        mc: MountedEntityContractSpec | None,
        tbl_alias: str,
    ) -> tuple[bool, str]:
        if len(side_cols) == 1 and side_cols[0].startswith("hk_"):
            return True, f"{tbl_alias}.{quote_ident(side_cols[0], dialect)}"
        tier = (
            mc.hub_contract.grain_lock.key_tier
            if (mc and mc.hub_contract)
            else "TIER_3_LOCAL_SCOPED"
        )
        raw_bkcc = (
            mc.hub_contract.hash_recipe.bkcc_literal if (mc and mc.hub_contract) else "CROSSWALK"
        )
        raw_bkcc_col = mc.hub_contract.hash_recipe.bkcc_col if (mc and mc.hub_contract) else None
        bkcc_col = validate_safe_ident(raw_bkcc_col, "bkcc_col") if raw_bkcc_col else None
        bkcc = (
            raw_bkcc
            if (raw_bkcc and raw_bkcc.strip()) or bkcc_col is not None
            else "CROSSWALK"
        )
        rec = HashRecipeSpec(
            target_col=fk_col,
            recipe_kind="HUB_HK",
            bkcc_literal=bkcc,
            bkcc_col=bkcc_col,
            source_columns=list(side_cols),
            key_columns=list(side_cols),
            sort_alphabetically=False,
        )
        return False, compile_hash_recipe_sql(rec, dialect, key_tier=tier, table_alias=tbl_alias)

    selects: list[str] = []
    for binding in cw.crosswalk_bindings:
        validate_safe_ident(binding.source_entity, "source_entity")
        if not binding.left_key_cols or not binding.right_key_cols:
            raise OpenDVError(
                f"Crosswalk binding for '{cw.sal_name}' on '{binding.source_entity}' "
                "requires non-empty left_key_cols and right_key_cols.",
                error_code=ErrorCode.SYNTAX_INVALID_ARGUMENT,
                context={"sal_name": cw.sal_name, "source_entity": binding.source_entity},
            )
        for col in (*binding.left_key_cols, *binding.right_key_cols):
            validate_safe_ident(col, "crosswalk_key_col")
        src_schema = _resolve_binding_source_schema(binding.source_entity, ir, fed)
        src_full = qualify_with_schema(src_schema, binding.source_entity, aliases, dialect)
        join_sql, right_alias = "", "src"
        if binding.lookup_ref_table:
            validate_safe_ident(binding.lookup_ref_table, "lookup_ref_table")
            ref_full = qualify_with_schema(
                ZONE_SCHEMAS["Z0"], binding.lookup_ref_table, aliases, dialect
            )
            ref_spec = ref_by_name.get(binding.lookup_ref_table)
            on_l = (
                validate_safe_ident(ref_spec.code_col, "lookup_code_col")
                if ref_spec is not None
                else binding.left_key_cols[0]
            )
            q_l0 = quote_ident(binding.left_key_cols[0], dialect)
            join_sql = (
                f"\nINNER JOIN {ref_full} AS lk "
                f"ON lk.{quote_ident(on_l, dialect)} = src.{q_l0}"
            )
            right_alias = "lk"

        l_is_hk, l_hk = _side_hk(binding.left_key_cols, fk_left, left_mc, "src")
        r_is_hk, r_hk = _side_hk(binding.right_key_cols, fk_right, right_mc, right_alias)
        where_parts = [f"{l_hk} <> {z0}", f"{l_hk} <> {zf}", f"{r_hk} <> {z0}", f"{r_hk} <> {zf}"]
        if cw.left_hub == cw.right_hub:
            where_parts.append(f"{l_hk} <> {r_hk}")

        if right_alias != "src" or l_is_hk or r_is_hk:
            cw_cols: list[str] = []
            cw_types: dict[str, PortableLogicalType] = {}
            inner_projs = [f"{l_hk} AS _cw_l_hk", f"{r_hk} AS _cw_r_hk"]
            for idx, col in enumerate(binding.left_key_cols):
                alias_c = f"_cw_l_{idx}"
                cw_cols.append(alias_c)
                cw_types[alias_c] = "FIXED_BINARY_32" if l_is_hk else "UTF8_STRING"
                inner_projs.append(f"src.{quote_ident(col, dialect)} AS {alias_c}")
            for idx, col in enumerate(binding.right_key_cols):
                alias_c = f"_cw_r_{idx}"
                cw_cols.append(alias_c)
                cw_types[alias_c] = "FIXED_BINARY_32" if r_is_hk else "UTF8_STRING"
                inner_projs.append(f"{right_alias}.{quote_ident(col, dialect)} AS {alias_c}")
            sal_hk = compile_hash_recipe_sql(
                HashRecipeSpec(
                    target_col=hk_col,
                    recipe_kind="LINK_HK",
                    source_columns=cw_cols,
                    key_columns=cw_cols,
                    sort_alphabetically=False,
                ),
                dialect,
                col_types=cw_types,
                table_alias="_cw_in",
            )
            inner = (
                f"SELECT {', '.join(inner_projs)}\n"
                f"FROM {src_full} AS src{join_sql}\nWHERE {' AND '.join(where_parts)}"
            )
            sel_map = {
                hk_col: f"{sal_hk} AS {quote_ident(hk_col, dialect)}",
                fk_left: f"_cw_in._cw_l_hk AS {quote_ident(fk_left, dialect)}",
                fk_right: f"_cw_in._cw_r_hk AS {quote_ident(fk_right, dialect)}",
                "load_dts": f"CAST({ts_src} AS {ts_type}) AS load_dts",
                "rec_src": f"{_sql_str(cw.sal_name)} AS rec_src",
            }
            projs = ", ".join(
                sel_map.get(c, f"CAST(NULL AS {null_str_dt}) AS {quote_ident(c, dialect)}")
                for c in cols
            )
            select_sql = f"SELECT {projs}\nFROM (\n{inner}\n) AS _cw_in"
        else:
            sal_cols = list(dict.fromkeys([*binding.left_key_cols, *binding.right_key_cols]))
            sal_hk = compile_hash_recipe_sql(
                HashRecipeSpec(
                    target_col=hk_col,
                    recipe_kind="LINK_HK",
                    source_columns=sal_cols,
                    key_columns=sal_cols,
                    sort_alphabetically=False,
                ),
                dialect,
                table_alias="src",
            )
            sel_map = {
                hk_col: f"{sal_hk} AS {quote_ident(hk_col, dialect)}",
                fk_left: f"{l_hk} AS {quote_ident(fk_left, dialect)}",
                fk_right: f"{r_hk} AS {quote_ident(fk_right, dialect)}",
                "load_dts": f"CAST({ts_src} AS {ts_type}) AS load_dts",
                "rec_src": f"{_sql_str(cw.sal_name)} AS rec_src",
            }
            projs = ", ".join(
                sel_map.get(c, f"CAST(NULL AS {null_str_dt}) AS {quote_ident(c, dialect)}")
                for c in cols
            )
            select_sql = (
                f"SELECT {projs}\nFROM {src_full} AS src\nWHERE {' AND '.join(where_parts)}"
            )
        selects.append(select_sql)
    return sal_full, cols, hk_col, selects


def build_crosswalk_sal_dml(
    cw: EnterpriseCrosswalkContractSpec,
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    core_schema_override: str | None = None,
) -> list[str]:
    """Lower EnterpriseCrosswalkContractSpec bindings into deterministic sal_* INSERT/SELECT DML."""
    sal_full, cols, hk_col, selects = build_crosswalk_sal_selects(
        cw, ir, profile, aliases, core_schema_override=core_schema_override
    )
    return [
        idempotent_insert_from_select(sal_full, cols, [hk_col], sel, profile) for sel in selects
    ]


def _stub_hub_columns(
    hub_name: str, mc: MountedEntityContractSpec, ir: CertifiedVaultIR
) -> list[IRField]:
    local_hub = next((h for h in ir.hubs if h.hub_name == hub_name), None)
    if local_hub is not None and local_hub.columns:
        return list(local_hub.columns)
    hk_col = f"hk_{hub_name.removeprefix('hub_')}"
    cols: list[IRField] = [
        IRField(
            field_id=1, name=hk_col, logical_type="FIXED_BINARY_32", nullable=False, is_pii=False
        ),
        IRField(field_id=2, name="bkcc", logical_type="UTF8_STRING", nullable=False, is_pii=False),
        IRField(
            field_id=3,
            name="load_dts",
            logical_type="TIMESTAMP_UTC_US",
            nullable=False,
            is_pii=False,
        ),
        IRField(
            field_id=4, name="rec_src", logical_type="UTF8_STRING", nullable=False, is_pii=False
        ),
    ]
    if mc.hub_contract is not None:
        for fid, bk_name in enumerate(mc.hub_contract.grain_lock.canonical_bk_tuple, start=5):
            btype: PortableLogicalType = mc.hub_contract.grain_lock.bk_types.get(
                bk_name, "UTF8_STRING"
            )
            cols.append(
                IRField(
                    field_id=fid, name=bk_name, logical_type=btype, nullable=False, is_pii=False
                )
            )
    return cols


def build_duckdb_mounted_stubs_sql(
    ir: CertifiedVaultIR,
    profile: SqlDialectProfile,
    aliases: Mapping[str, str],
    *,
    core_schema_override: str | None = None,
) -> str:
    """Emit `00_mounted_stubs_local_only.sql` EXCLUSIVELY for `duckdb_local` proving."""
    if profile.target_id != "duckdb_local":
        return ""
    fed = resolve_federation_context(ir, core_schema_override=core_schema_override)
    upstream_ports = [lp for lp in fed.ports if not is_local_port_owner(lp, ir)]
    if not fed.non_owner_hubs and not upstream_ports:
        return ""

    stmts: list[str] = []
    extra_schemas = {
        s
        for s in (
            *fed.hub_schemas.values(),
            *(fed.port_schemas[lp.port_view_name] for lp in upstream_ports),
        )
        if s not in ZONE_SCHEMAS.values()
    }
    for schema in sorted(extra_schemas):
        q_schema = ".".join(quote_ident(p, "duckdb") for p in schema.split("."))
        stmts.append(assert_parsed_clean(f"CREATE SCHEMA IF NOT EXISTS {q_schema}", "duckdb"))

    ghost_ts = ts_literal_sql(ir.seed_records.ghost_load_dts, "duckdb_local", "duckdb")
    for hub_name in sorted(fed.non_owner_hubs):
        mc = fed.mounts_by_hub[hub_name]
        hub_full = qualify_with_schema(fed.hub_schemas[hub_name], hub_name, aliases, "duckdb")
        cols = _stub_hub_columns(hub_name, mc, ir)
        hk_col = cols[0].name
        defs = [
            f"{quote_ident(c.name, 'duckdb')} {lower_logical_type(c.logical_type, 'duckdb_local')}"
            + ("" if c.nullable else " NOT NULL")
            for c in cols
        ]
        defs.append(f"PRIMARY KEY ({quote_ident(hk_col, 'duckdb')})")
        stmts.append(
            assert_parsed_clean(
                f"CREATE TABLE IF NOT EXISTS {hub_full} (\n    " + ",\n    ".join(defs) + "\n)",
                "duckdb",
            )
        )
        for is_err, lbl in ((False, ir.seed_records.default_string), (True, "ERROR")):
            z_hk = zero_key_hex_sql("duckdb", is_error=is_err)
            vals: list[str] = []
            for c in cols:
                if c.name == hk_col:
                    vals.append(z_hk)
                elif c.name == "bkcc":
                    vals.append("'GLOBAL'")
                elif c.name == "load_dts":
                    vals.append(ghost_ts)
                elif c.name == "rec_src":
                    vals.append(_sql_str(ir.seed_records.ghost_rec_src))
                elif c.logical_type in ("INT32", "INT64") or isinstance(
                    c.logical_type, DecimalType
                ):
                    num_dt = lower_logical_type(c.logical_type, "duckdb_local")
                    vals.append(f"CAST({-2 if is_err else -1} AS {num_dt})")
                elif c.logical_type == "UTF8_STRING":
                    vals.append(_sql_str(lbl))
                else:
                    vals.append(
                        ghost_col_default_sql(
                            c.name, c.logical_type, c.nullable, ir.seed_records,
                            "duckdb_local", "duckdb",
                        )
                    )
            sel = "SELECT " + ", ".join(
                f"{v} AS {quote_ident(c.name, 'duckdb')}" for c, v in zip(cols, vals, strict=True)
            )
            stmts.append(
                idempotent_insert_from_select(
                    hub_full, [c.name for c in cols], [hk_col], sel, profile
                )
            )

    for lp in upstream_ports:
        port_full = qualify_with_schema(
            fed.port_schemas[lp.port_view_name], lp.port_view_name, aliases, "duckdb"
        )
        bin_dt = lower_logical_type("FIXED_BINARY_32", "duckdb_local")
        ts_dt = lower_logical_type("TIMESTAMP_UTC_US", "duckdb_local")
        projs = [
            f"CAST(NULL AS {bin_dt}) AS {quote_ident(lp.parent_hk_col, 'duckdb')}",
            *(
                f"CAST(NULL AS {lower_logical_type(f.logical_type, 'duckdb_local')}) "
                f"AS {quote_ident(f.name, 'duckdb')}"
                for f in lp.exposed_fields
                if f.name != lp.parent_hk_col
            ),
        ]
        if all(f.name != "load_dts" for f in lp.exposed_fields):
            projs.append(f"CAST(NULL AS {ts_dt}) AS load_dts")
        stmts.extend(
            wrap_replace_view(port_full, f"SELECT {', '.join(projs)} WHERE 1 = 0", profile)
        )

    header = (
        "-- LOCAL ONLY: mounted Hub and Logical Port stubs exclusively for duckdb_local proving.\n"
    )
    return header + "\n\n".join(s.rstrip(";") + ";" for s in stmts) + "\n"


__all__ = [
    "build_crosswalk_sal_dml",
    "build_crosswalk_sal_selects",
    "build_duckdb_mounted_stubs_sql",
]
