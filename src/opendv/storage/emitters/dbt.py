"""dbt + AutomateDV 0.11.x bundle emitter (`EVAL-FMT-03`).

Strictly Layer 2a: imports only opendv.models, pyyaml, dialects, sql_compiler, stdlib.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from opendv.models.conformance import EnterpriseCrosswalkContractSpec
from opendv.models.project import DbtSqlDialect, EvolutionLockSpec, TargetManifest
from opendv.models.vault_ir import hub_canonical_bk_cols
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.dialects import assign_physical_aliases, get_dialect_profile
from opendv.storage.emitters._dbt_federation import (
    build_dbt_feeder_sql,
    emit_dbt_crosswalk_models,
    emit_dbt_local_ports,
    write_mounted_upstream_schema_yml,
)
from opendv.storage.emitters._dbt_streaming import DbtOutputSink
from opendv.storage.emitters._estate_verify_sql import emit_estate_verification_pack
from opendv.storage.sql_compiler._business_sat_compiler import (
    build_business_sat_select_sql,
    resolve_bv_sat_columns,
)
from opendv.storage.sql_compiler._dbt_ref_rewriter import rewrite_dbt_vault_refs
from opendv.storage.sql_compiler._ddl_common import (
    is_pit_bridge_excluded,
    jinja_str,
    qualify_name,
)
from opendv.storage.sql_compiler._federation_compiler import (
    build_port_descriptor_files,
    feeder_model_name,
    resolve_federation_context,
)
from opendv.storage.sql_compiler._z3_z4_dml import (
    build_dbt_esat_sql,
    build_pit_bridge_select_sql,
)
from opendv.storage.sql_compiler.ddl_builders import (
    build_mart_view_ddl,
    build_staging_view_ddl,
    excluded_business_sat_names,
    planned_exclusion_sets,
    resolve_staging_hd_col_map,
)


def _jinja_str_list(values: Sequence[str]) -> str:
    """Format a sequence of strings as a Jinja single-quoted list literal."""
    return "[" + ", ".join(jinja_str(v) for v in values) + "]"


@dataclass(frozen=True, slots=True)
class DbtBundle:
    """Generated dbt + AutomateDV 0.11.x files and TargetManifest."""

    dbt_sql_dialect: DbtSqlDialect
    files: Mapping[str, str]
    z1_plain_sqls: Mapping[str, str]
    manifest: TargetManifest


class DbtEmitter:
    """Emit dbt project pinning datavault-uk/automate_dv 0.11.x with pre-hashed Alg A.5 Z1 SQL."""

    def emit(
        self,
        ir: CertifiedVaultIR,
        *,
        dbt_sql_dialect: DbtSqlDialect = "duckdb",
        locks: EvolutionLockSpec | None = None,
        output_dir: Path | None = None,
        crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec] = (),
        core_schema_override: str | None = None,
        include_estate_tests: bool = False,
        high_water_mark: str = "1970-01-01T00:00:00Z",
        prefix_len: int = 8,
    ) -> DbtBundle:
        """Emit dbt_project.yml, packages.yml, models/<zone>/*.sql, and schema.yml."""
        profile = get_dialect_profile(dbt_sql_dialect)
        dbt_dialect = profile.sqlglot_dialect or dbt_sql_dialect
        aliases = assign_physical_aliases(ir, "dbt", locks=locks)
        planned_hubs, excluded_links, excluded_sats = planned_exclusion_sets(ir)
        fed = (
            resolve_federation_context(ir, core_schema_override=core_schema_override)
            if (ir.mounted_contracts or ir.logical_ports)
            else None
        )
        non_owner_hubs = fed.non_owner_hubs if fed is not None else frozenset()
        feeder_hubs = fed.feeder_hubs if fed is not None else frozenset()
        hd_col_map = resolve_staging_hd_col_map(ir, max_ident_bytes=profile.max_ident_bytes)
        z1_plain_sqls: dict[str, str] = {}
        keep_z1_plain = output_dir is None

        with DbtOutputSink(output_dir) as sink:
            proj_slug = ir.project_id.replace("-", "_").lower()
            dbt_project = {
                "name": f"opendv_{proj_slug}",
                "version": f"{ir.wave_number}.0.0",
                "config-version": 2,
                "profile": f"opendv_{dbt_sql_dialect}",
                "model-paths": ["models"],
                "models": {
                    f"opendv_{proj_slug}": {
                        "Z1_staging": {"+materialized": "view"},
                        "Z2_raw_vault": {"+materialized": "incremental"},
                        "Z3_business_vault": {"+materialized": "table"},
                        "Z4_information_mart": {"+materialized": "view"},
                    }
                },
            }
            sink.write_text("dbt_project.yml", yaml.safe_dump(dbt_project, sort_keys=False))

            packages = {
                "packages": [
                    {"package": "datavault-uk/automate_dv", "version": [">=0.11.0", "<0.12.0"]}
                ]
            }
            sink.write_text("packages.yml", yaml.safe_dump(packages, sort_keys=False))

            # Z0 sources schema (streamed entry-by-entry, including ref_* lookup tables)
            z0_writer = sink.schema_writer("models/Z0_bronze/schema.yml", is_z0_sources=True)
            bronze_by_tbl_id: dict[str, str] = {}
            seen_z0_names: set[str] = set()
            for b in ir.bronze_tables:
                bronze_by_tbl_id[b.source_table_id] = b.table_name
                seen_z0_names.add(b.table_name)
                z0_writer.write_entry(
                    {
                        "name": b.table_name,
                        "columns": [{"name": c.name} for c in b.columns],
                    }
                )
            for ref in ir.reference_tables:
                if ref.ref_name not in seen_z0_names:
                    seen_z0_names.add(ref.ref_name)
                    z0_writer.write_entry(
                        {
                            "name": ref.ref_name,
                            "columns": [{"name": ref.code_col}, {"name": ref.label_col}],
                        }
                    )
            z0_writer.finish()

            mounted_source_map = (
                write_mounted_upstream_schema_yml(sink, fed, ir) if fed is not None else {}
            )

            # Z1 Staging (pre-hashed Alg A.5 SQL replacing automate_dv hash macros)
            z1_writer = sink.schema_writer("models/Z1_staging/schema.yml")
            for stg in ir.staging_views:
                ddl_list = build_staging_view_ddl(stg, ir, profile, aliases, hd_col_map)
                if not ddl_list:
                    continue
                create_stmt = ddl_list[-1]
                if keep_z1_plain:
                    z1_plain_sqls[stg.view_name] = create_stmt
                select_body = (
                    create_stmt.split(" AS\n", 1)[1] if " AS\n" in create_stmt else create_stmt
                )
                bronze_tbl = bronze_by_tbl_id.get(stg.source_table_id, stg.view_name)
                bronze_q = qualify_name("Z0", bronze_tbl, aliases, dbt_dialect)
                source_jinja = f"{{{{ source('bronze', {jinja_str(bronze_tbl)}) }}}}"
                select_jinja = (
                    select_body
                    .replace(f"FROM {bronze_q} AS src", f"FROM {source_jinja} AS src")
                    .replace(f"FROM {bronze_q} AS _b", f"FROM {source_jinja} AS _b")
                )
                sink.write_model_sql(
                    "Z1_staging",
                    stg.view_name,
                    "{{ config(materialized='view') }}\n\n" + select_jinja + "\n",
                )
                z1_writer.write_entry(
                    {
                        "name": stg.view_name,
                        "columns": [{"name": f.name} for f in stg.projected_fields],
                    }
                )
            z1_writer.finish()

            # Z2 Raw Vault & Z3 Business Vault AutomateDV models
            stg_by_tbl = {s.source_table_id: s.view_name for s in ir.staging_views}
            z2_writer = sink.schema_writer("models/Z2_raw_vault/schema.yml")
            z3_writer = sink.schema_writer("models/Z3_business_vault/schema.yml")

            for h in ir.hubs:
                if h.hub_name in planned_hubs:
                    continue
                hk = h.columns[0].name
                bks = hub_canonical_bk_cols(h)
                src_models = [
                    stg_by_tbl[sb.table_id] for sb in h.source_bindings if sb.table_id in stg_by_tbl
                ]
                if h.hub_name in non_owner_hubs:
                    if h.hub_name in feeder_hubs:
                        built_f = build_dbt_feeder_sql(
                            h, ir, profile, mounted_source_map=mounted_source_map
                        )
                        if built_f is not None:
                            f_cols, feeder_sql = built_f
                            f_stem = feeder_model_name(h.hub_name, ir.project_id)
                            sink.write_model_sql("Z2_raw_vault", f_stem, feeder_sql)
                            z2_writer.write_entry(
                                {"name": f_stem, "columns": [{"name": c} for c in f_cols]}
                            )
                    continue
                if not src_models:
                    src_models = [next(iter(stg_by_tbl.values()), h.hub_name)]
                sink.write_model_sql(
                    "Z2_raw_vault",
                    h.hub_name,
                    "{{ config(materialized='incremental') }}\n"
                    f"{{{{ automate_dv.hub(src_pk={jinja_str(hk)}, "
                    f"src_nk={_jinja_str_list(bks)}, "
                    f"src_ldts='load_dts', src_source='rec_src', "
                    f"source_model={_jinja_str_list(src_models)}) }}}}\n",
                )
                z2_writer.write_entry(
                    {"name": h.hub_name, "columns": [{"name": c.name} for c in h.columns]}
                )

            emitted_link_names: set[str] = set()
            for lk in ir.links:
                if lk.link_name in excluded_links:
                    continue
                emitted_link_names.add(lk.link_name)
                hk = lk.columns[0].name
                fks = [p.fk_col_name for p in lk.participants]
                src_models = [
                    stg_by_tbl[sb.table_id]
                    for sb in lk.source_bindings
                    if sb.table_id in stg_by_tbl
                ]
                src_model = src_models[0] if src_models else lk.link_name
                macro = "t_link" if lk.link_kind == "TRANSACTIONAL" else "link"
                zone_dir = "Z3_business_vault" if lk.zone_id == "Z3" else "Z2_raw_vault"
                sink.write_model_sql(
                    zone_dir,
                    lk.link_name,
                    "{{ config(materialized='incremental') }}\n"
                    f"{{{{ automate_dv.{macro}(src_pk={jinja_str(hk)}, "
                    f"src_fk={_jinja_str_list(fks)}, "
                    f"src_ldts='load_dts', src_source='rec_src', "
                    f"source_model={jinja_str(src_model)}) }}}}\n",
                )
                model_entry = {
                    "name": lk.link_name,
                    "columns": [{"name": c.name} for c in lk.columns],
                }
                if zone_dir == "Z2_raw_vault":
                    z2_writer.write_entry(model_entry)
                else:
                    z3_writer.write_entry(model_entry)

            for sat in ir.satellites:
                if sat.sat_name in excluded_sats:
                    continue
                parent_hk = sat.columns[0].name
                src_model = stg_by_tbl.get(sat.source_table_id, sat.sat_name)
                payload = [a.name for a in sat.attributes]
                zone_dir = "Z3_business_vault" if sat.zone_id == "Z3" else "Z2_raw_vault"
                src_hd = hd_col_map.get((src_model, sat.sat_name), "hash_diff")
                model_entry = {
                    "name": sat.sat_name,
                    "columns": [{"name": c.name} for c in sat.columns],
                }
                if sat.sat_kind == "ESAT":
                    is_z3_view = sat.zone_id == "Z3"
                    sink.write_model_sql(
                        zone_dir,
                        sat.sat_name,
                        build_dbt_esat_sql(
                            sat, src_model, ir, profile, is_z3_view=is_z3_view
                        ),
                    )
                else:
                    if sat.sat_kind == "MAS" or bool(sat.child_dependent_keys):
                        macro_call = (
                            f"automate_dv.ma_sat(src_pk={jinja_str(parent_hk)}, "
                            f"src_cdk={_jinja_str_list(sat.child_dependent_keys)}, "
                            f"src_hashdiff={jinja_str(src_hd)}, "
                            f"src_payload={_jinja_str_list(payload)}, "
                            f"src_ldts='load_dts', src_source='rec_src', "
                            f"source_model={jinja_str(src_model)})"
                        )
                    else:
                        macro_call = (
                            f"automate_dv.sat(src_pk={jinja_str(parent_hk)}, "
                            f"src_hashdiff={jinja_str(src_hd)}, "
                            f"src_payload={_jinja_str_list(payload)}, "
                            f"src_ldts='load_dts', src_source='rec_src', "
                            f"source_model={jinja_str(src_model)})"
                        )
                    sink.write_model_sql(
                        zone_dir,
                        sat.sat_name,
                        "{{ config(materialized='incremental') }}\n{{ " + macro_call + " }}\n",
                    )

                if zone_dir == "Z2_raw_vault":
                    z2_writer.write_entry(model_entry)
                else:
                    z3_writer.write_entry(model_entry)

            z2_writer.finish()

            # Local Logical Ports, port descriptors, and SELECT-only crosswalk models
            if fed is not None:
                emit_dbt_local_ports(
                    sink, z3_writer, fed, ir, profile, aliases,
                    locks=locks, core_schema_override=core_schema_override,
                    mounted_source_map=mounted_source_map,
                )
                for p_rel, p_json in sorted(build_port_descriptor_files(ir).items()):
                    sink.write_text(p_rel, p_json)

            emit_dbt_crosswalk_models(
                sink, z3_writer, emitted_link_names, crosswalk_contracts, ir, profile, aliases,
                core_schema_override=core_schema_override,
                fed=fed, mounted_source_map=mounted_source_map,
            )

            # Z3 PITs / Bridges (SELECT-only views)
            for pb in ir.pit_bridges:
                if is_pit_bridge_excluded(pb, planned_hubs, excluded_links):
                    continue
                built = build_pit_bridge_select_sql(
                    pb, ir, ir.seed_records, profile, aliases,
                    core_schema_override=core_schema_override,
                )
                if built is None:
                    continue
                pb_cols, select_sql = built
                select_jinja = rewrite_dbt_vault_refs(
                    select_sql, ir, aliases,
                    dialect=dbt_dialect, core_schema_override=core_schema_override,
                    fed=fed, mounted_source_map=mounted_source_map,
                )
                sink.write_model_sql(
                    "Z3_business_vault",
                    pb.object_name,
                    "{{ config(materialized='view') }}\n\n" + select_jinja + "\n",
                )
                z3_writer.write_entry(
                    {"name": pb.object_name, "columns": [{"name": c} for c in pb_cols]}
                )

            # Z3 Business Rule Satellites (bv_sat_*)
            excluded_bv = excluded_business_sat_names(
                ir, planned_hubs, excluded_links, excluded_sats
            )
            for bv in ir.business_rule_sats:
                if bv.sat_name in excluded_bv:
                    continue
                select_sql = build_business_sat_select_sql(
                    bv, ir, profile, aliases, core_schema_override=core_schema_override
                )
                select_jinja = rewrite_dbt_vault_refs(
                    select_sql, ir, aliases,
                    dialect=dbt_dialect, core_schema_override=core_schema_override,
                    fed=fed, mounted_source_map=mounted_source_map,
                )
                sink.write_model_sql(
                    "Z3_business_vault",
                    bv.sat_name,
                    "{{ config(materialized='table') }}\n\n" + select_jinja + "\n",
                )
                bv_cols = resolve_bv_sat_columns(bv)
                z3_writer.write_entry(
                    {"name": bv.sat_name, "columns": [{"name": c.name} for c in bv_cols]}
                )

            # Z3 ESAT_INTERVALS & Z4 Information Marts
            z4_writer = sink.schema_writer("models/Z4_information_mart/schema.yml")
            for mart in ir.information_marts:
                if (
                    mart.root_entity in planned_hubs
                    or mart.root_entity in excluded_sats
                    or mart.root_entity in excluded_links
                ):
                    continue
                ddl_list = build_mart_view_ddl(
                    mart, ir, profile, aliases, core_schema_override=core_schema_override
                )
                if not ddl_list:
                    continue
                obj_name = mart.view_name.split(".")[-1]
                select_body = (
                    ddl_list[-1].split(" AS\n", 1)[1] if " AS\n" in ddl_list[-1] else ddl_list[-1]
                )
                model_entry = {
                    "name": obj_name,
                    "columns": [{"name": c.name} for c in mart.columns],
                }
                select_jinja = rewrite_dbt_vault_refs(
                    select_body, ir, aliases,
                    dialect=dbt_dialect, core_schema_override=core_schema_override,
                    fed=fed, mounted_source_map=mounted_source_map,
                )
                if mart.zone_id == "Z3" or mart.view_kind == "ESAT_INTERVALS":
                    sink.write_model_sql(
                        "Z3_business_vault",
                        obj_name,
                        "{{ config(materialized='view') }}\n\n" + select_jinja + "\n",
                    )
                    z3_writer.write_entry(model_entry)
                else:
                    sink.write_model_sql(
                        "Z4_information_mart",
                        obj_name,
                        "{{ config(materialized='view') }}\n\n" + select_jinja + "\n",
                    )
                    z4_writer.write_entry(model_entry)

            z3_writer.finish()
            z4_writer.finish()

            estate_sha: str | None = None
            if include_estate_tests:
                pack = emit_estate_verification_pack(
                    ir, "dbt", dbt_sql_dialect=dbt_sql_dialect,
                    aliases=aliases, locks=locks,
                    high_water_mark=high_water_mark, prefix_len=prefix_len,
                    core_schema_override=core_schema_override,
                )
                sink.write_text("verification/estate_verification_pack.sql", pack.sql)
                sink.write_text("verification/estate_schema_tests.yml", pack.dbt_tests_yaml)
                estate_sha = pack.sha256

            manifest = TargetManifest(
                target_id="dbt",
                last_compiled_wave=ir.wave_number,
                last_materialized_wave=None,
                verification_tier="SYNTAX_AND_CONTRACT_CHECKED",
                certification_status="CERTIFIED",
                physical_aliases=aliases,
                eval_receipts=["EVAL-FMT-03"],
                generated_files=sorted([*sink.relpaths, "target_manifest.json"]),
                stubbed_boundary_hub_count=len(non_owner_hubs),
                estate_sql_pack_sha256=estate_sha,
                mounted_contract_digests={
                    f"{mc.upstream_project_id}:{mc.entity_name}": mc.contract_sha256
                    for mc in ir.mounted_contracts
                },
            )
            sink.write_text("target_manifest.json", manifest.model_dump_json(indent=2) + "\n")
            files = sink.finalize_files()

        return DbtBundle(
            dbt_sql_dialect=dbt_sql_dialect,
            files=files,
            z1_plain_sqls=z1_plain_sqls,
            manifest=manifest,
        )


__all__ = ["DbtBundle", "DbtEmitter"]
