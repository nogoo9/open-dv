"""8-dialect SqlGlotVaultCompiler orchestrating DDL, DML, WaveMigrator, and TargetManifest.

Strictly Layer 2a: imports opendv.models, dialects, ddl_builders, dml_builders, wave_migrator.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from opendv.models.conformance import EnterpriseCrosswalkContractSpec
from opendv.models.project import EvolutionLockSpec, TargetManifest
from opendv.models.vault_ir_certified import CertifiedVaultIR
from opendv.storage.dialects import (
    SqlDialectProfile,
    TargetId,
    assign_physical_aliases,
    get_dialect_profile,
)
from opendv.storage.sql_compiler._federation_compiler import (
    build_port_descriptor_files,
    feeder_relpath,
    resolve_federation_context,
)
from opendv.storage.sql_compiler._federation_dml import build_duckdb_mounted_stubs_sql
from opendv.storage.sql_compiler.ddl_builders import (
    compile_full_ddl,
    resolve_staging_hd_col_map,
)
from opendv.storage.sql_compiler.dml_builders import build_hub_load_dml, compile_full_dml
from opendv.storage.sql_compiler.wave_migrator import WaveMigrator


def _join_sql(stmts: Sequence[str]) -> str:
    parts: list[str] = []
    for s in stmts:
        cleaned = s.strip()
        if not cleaned:
            continue
        if not cleaned.endswith(";"):
            cleaned += ";"
        parts.append(cleaned)
    return "\n\n".join(parts) + ("\n" if parts else "")


@dataclass(frozen=True, slots=True)
class CompiledSqlBundle:
    """Deterministic compiled SQL artifacts and locked aliases for a SQL target."""

    target_id: TargetId
    dialect_profile: SqlDialectProfile
    ddl_statements: list[str]
    dml_statements: list[str]
    migration_statements: list[str]
    ddl_sql: str
    dml_sql: str
    migration_sql: str
    full_sql: str
    physical_aliases: dict[str, str]
    stg_hd_col_map: dict[tuple[str, str], str]
    files: dict[str, str] = field(default_factory=dict)
    manifest: TargetManifest | None = None


class SqlGlotVaultCompiler:
    """Zero-fallback parameterized 8-dialect Data Vault 2.0 compiler."""

    def __init__(self, target_or_dialect: str = "duckdb_local") -> None:
        self.profile = get_dialect_profile(target_or_dialect)
        if self.profile.sqlglot_dialect is None:
            raise ValueError(
                f"SqlGlotVaultCompiler requires a SQL dialect target, got {self.profile.target_id}"
            )
        self.target_id: TargetId = self.profile.target_id
        self.migrator = WaveMigrator()

    def compile(
        self,
        ir: CertifiedVaultIR,
        *,
        prior_ir: CertifiedVaultIR | None = None,
        locks: EvolutionLockSpec | None = None,
        output_dir: Path | None = None,
        verification_tier_override: str | None = None,
        certification_status: str = "CERTIFIED",
        crosswalk_contracts: Sequence[EnterpriseCrosswalkContractSpec] = (),
        core_schema_override: str | None = None,
        include_estate_tests: bool = False,
        high_water_mark: str = "1970-01-01T00:00:00Z",
        prefix_len: int = 8,
    ) -> CompiledSqlBundle:
        """Compile CertifiedVaultIR into verified DDL, DML, migration SQL, and TargetManifest."""
        aliases = assign_physical_aliases(ir, self.target_id, locks=locks)
        hd_col_map = resolve_staging_hd_col_map(ir, max_ident_bytes=self.profile.max_ident_bytes)
        fed = (
            resolve_federation_context(ir, core_schema_override=core_schema_override)
            if (ir.mounted_contracts or ir.logical_ports)
            else None
        )

        ddl_stmts = compile_full_ddl(
            ir, self.profile, aliases, hd_col_map,
            locks=locks, core_schema_override=core_schema_override,
        )
        dml_stmts = compile_full_dml(
            ir, self.profile, aliases, hd_col_map,
            crosswalk_contracts=crosswalk_contracts,
            core_schema_override=core_schema_override,
        )
        mig_stmts = self.migrator.compile_migration(
            prior_ir,
            ir,
            self.target_id,
            locks=locks,
            aliases=aliases,
            core_schema_override=core_schema_override,
        )

        ddl_sql = _join_sql(ddl_stmts)
        dml_sql = _join_sql(dml_stmts)
        mig_sql = _join_sql(mig_stmts)
        full_sql = f"{ddl_sql}\n{dml_sql}" if dml_sql else ddl_sql

        wave = ir.wave_number
        synapse_note = (
            "-- NOTE: sqlserver_fabric HASHBYTES supports >8000B on SQL Server 2016+/Fabric; "
            "Azure Synapse dedicated pools enforce an 8,000-byte HASHBYTES input ceiling.\n"
            if self.target_id == "sqlserver_fabric"
            else ""
        )
        files: dict[str, str] = {
            f"ddl/full_schema_w{wave}.sql": synapse_note + ddl_sql,
            f"dml/load_w{wave}.sql": dml_sql,
            f"migrations/V{wave:03d}_migrate.sql": synapse_note + mig_sql,
        }
        if fed is not None:
            for h in ir.hubs:
                if h.hub_name in fed.feeder_hubs and not h.is_planned_concept:
                    f_stmts = build_hub_load_dml(
                        h, ir, self.profile, aliases,
                        target_schema_override=fed.hub_schemas[h.hub_name],
                    )
                    if f_stmts:
                        files[feeder_relpath(h.hub_name, ir.project_id)] = _join_sql(f_stmts)
            files.update(build_port_descriptor_files(ir))
            # Local stub DDL/views are emitted strictly for duckdb_local proving only.
            if self.target_id == "duckdb_local":
                stubs_sql = build_duckdb_mounted_stubs_sql(
                    ir, self.profile, aliases, core_schema_override=core_schema_override
                )
                if stubs_sql:
                    files["00_mounted_stubs_local_only.sql"] = stubs_sql

        estate_sha: str | None = None
        if include_estate_tests:
            from opendv.storage.emitters._estate_verify_sql import emit_estate_verification_pack

            pack = emit_estate_verification_pack(
                ir, self.target_id, aliases=aliases, locks=locks,
                high_water_mark=high_water_mark, prefix_len=prefix_len,
                core_schema_override=core_schema_override,
            )
            files["verification/estate_verification_pack.sql"] = pack.sql
            estate_sha = pack.sha256

        tier = verification_tier_override or self.profile.verification_tier
        cert_stat = "CERTIFIED_FAST" if certification_status == "CERTIFIED_FAST" else "CERTIFIED"
        manifest = TargetManifest(
            target_id=self.target_id,
            last_compiled_wave=wave,
            last_materialized_wave=None,
            verification_tier=tier,  # type: ignore[arg-type]
            certification_status=cert_stat,  # type: ignore[arg-type]
            physical_aliases=aliases,
            eval_receipts=["EVAL-AST-01", "EVAL-AST-02", "EVAL-AST-03"],
            generated_files=sorted([*files.keys(), "target_manifest.json"]),
            stubbed_boundary_hub_count=len(fed.non_owner_hubs) if fed is not None else 0,
            estate_sql_pack_sha256=estate_sha,
            mounted_contract_digests={
                f"{mc.upstream_project_id}:{mc.entity_name}": mc.contract_sha256
                for mc in ir.mounted_contracts
            },
        )
        files["target_manifest.json"] = manifest.model_dump_json(indent=2) + "\n"

        if output_dir is not None:
            for rel, content in sorted(files.items()):
                dest = output_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8", newline="\n")

        return CompiledSqlBundle(
            target_id=self.target_id,
            dialect_profile=self.profile,
            ddl_statements=ddl_stmts,
            dml_statements=dml_stmts,
            migration_statements=mig_stmts,
            ddl_sql=ddl_sql,
            dml_sql=dml_sql,
            migration_sql=mig_sql,
            full_sql=full_sql,
            physical_aliases=aliases,
            stg_hd_col_map=hd_col_map,
            files=files,
            manifest=manifest,
        )


__all__ = ["CompiledSqlBundle", "SqlGlotVaultCompiler"]
