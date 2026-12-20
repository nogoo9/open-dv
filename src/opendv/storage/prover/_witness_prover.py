"""Offline :memory: DuckDB WitnessVectorSpec prover for cross-domain Alg A.5 parity.

Strictly Layer 2a: imports only opendv.models, duckdb, stdlib, and sibling storage modules.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from typing import Any

import duckdb

from opendv.models.conformance import MountedEntityContractSpec, WitnessVectorSpec
from opendv.models.diagnostics import KeyTierEnum
from opendv.models.errors import CONFORMANCE_CONTRACT_VIOLATION, ErrorCode, OpenDVError
from opendv.models.pii_tokenizer import (
    PII_TOKEN_RE,
    RE_CC_PAN,
    RE_EMAIL,
    RE_IBAN,
    RE_PHONE,
    RE_SSN,
    REDACTED_LEAK_RE,
    detect_pii_in_value,
)
from opendv.models.vault_ir import DecimalType, PortableLogicalType
from opendv.models.vault_ir_certified import (
    CertifiedVaultIR,
    HashRecipeSpec,
    LinkParticipantHashSpec,
)
from opendv.storage.prover._metamorphic_probes import open_duckdb_conn
from opendv.storage.sql_compiler._ddl_common import quote_ident
from opendv.storage.sql_compiler.dialect_hashing import compile_hash_recipe_sql

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEX_64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SQ_RE = re.compile(r"'(?:[^'\\]|\\.|'')*'")
_DQ_RE = re.compile(r'"(?:[^"\\]|\\.|"")*"')
_NUM_RE = re.compile(r"\b\d{6,}\b")
_CeRow = dict[str, str | int | float | None]


def scrub_prover_exception(msg: str) -> str:
    """Redact quoted literals, PII patterns, and long digit runs before 500-char truncation."""
    for rx, rep in (
        (_SQ_RE, "'<REDACTED>'"), (_DQ_RE, '"<REDACTED>"'), (RE_EMAIL, "<REDACTED>"),
        (RE_SSN, "<REDACTED>"), (RE_PHONE, "<REDACTED>"), (RE_IBAN, "<REDACTED>"),
        (RE_CC_PAN, "<REDACTED>"), (_NUM_RE, "<REDACTED>"),
    ):
        msg = rx.sub(rep, msg)
    return msg[:500]


def _fail_witness(detail: str, *, entity_name: str = "") -> OpenDVError:
    ctx: dict[str, str | int | bool | None] = {
        "reason": CONFORMANCE_CONTRACT_VIOLATION,
        "field": "witness_vectors",
    }
    if entity_name:
        ctx["entity_name"] = entity_name
    return OpenDVError(detail, error_code=ErrorCode.VERIFICATION_GATE_FAILED, context=ctx)


def validate_witness_vector_pii(
    vector: WitnessVectorSpec | Mapping[str, Any],
    *,
    entity_name: str = "",
) -> WitnessVectorSpec:
    """Re-validate WitnessVectorSpec against PII/placeholder leaks and 64-hex format."""
    if isinstance(vector, WitnessVectorSpec):
        # Re-validate via model_validate to defend against model_construct() or mutation.
        vec = WitnessVectorSpec.model_validate(vector.model_dump())
    else:
        vec = WitnessVectorSpec.model_validate(dict(vector))
    if not _HEX_64_RE.fullmatch(vec.expected_hk_hex):
        raise _fail_witness(
            f"WitnessVectorSpec expected_hk_hex for '{entity_name}' must be 64 hex chars.",
            entity_name=entity_name,
        )
    return vec


def _duckdb_type_for_logical(ltype: PortableLogicalType | None) -> str:
    if ltype == "INT32":
        return "INTEGER"
    if ltype == "INT64":
        return "BIGINT"
    if ltype == "BOOLEAN":
        return "BOOLEAN"
    if ltype == "DATE32":
        return "DATE"
    if ltype == "TIMESTAMP_UTC_US":
        return "TIMESTAMPTZ"
    if isinstance(ltype, DecimalType):
        return f"DECIMAL({ltype.precision}, {ltype.scale})"
    return "VARCHAR"


def _check_ident(name: str, entity_name: str) -> str:
    if not _SAFE_IDENT_RE.fullmatch(name):
        raise _fail_witness(
            f"Unsafe witness column identifier '{name}' on '{entity_name}'.",
            entity_name=entity_name,
        )
    return name


def _remap_inputs(
    vec_inputs: Mapping[str, str],
    upstream_cols: Sequence[str],
    target_cols: Sequence[str],
) -> dict[str, str] | None:
    if all(c in vec_inputs for c in target_cols):
        return dict(vec_inputs)
    if len(upstream_cols) == len(target_cols):
        mapped: dict[str, str] = {}
        for up_c, tgt_c in zip(upstream_cols, target_cols, strict=True):
            if up_c not in vec_inputs:
                return None
            mapped[tgt_c] = vec_inputs[up_c]
        return mapped
    return None


def _check_bkcc_literal(bkcc_literal: str | None, entity_name: str, label: str) -> None:
    if bkcc_literal is not None and (
        REDACTED_LEAK_RE.search(bkcc_literal)
        or PII_TOKEN_RE.search(bkcc_literal)
        or detect_pii_in_value(bkcc_literal)
    ):
        raise _fail_witness(
            f"{label} bkcc_literal on '{entity_name}' contains PII, token, or placeholder.",
            entity_name=entity_name,
        )


def _validate_recipe_pre_duckdb(recipe: HashRecipeSpec, entity_name: str) -> None:
    """Validate HashRecipeSpec bkcc_literal and column identifiers before opening DuckDB."""
    _check_bkcc_literal(recipe.bkcc_literal, entity_name, "HashRecipeSpec")
    for col in recipe.key_columns or recipe.source_columns:
        _check_ident(col, entity_name)
    if recipe.bkcc_col is not None:
        _check_ident(recipe.bkcc_col, entity_name)


def _norm_bkcc(val: str | None) -> str | None:
    if val is None:
        return None
    stripped = val.strip().upper()
    return stripped or None


def _participant_hash_recipe(entity_name: str, ps: LinkParticipantHashSpec) -> HashRecipeSpec:
    return HashRecipeSpec(
        target_col=f"hk_{entity_name.removeprefix('hub_')}",
        recipe_kind="HUB_HK",
        bkcc_literal=ps.bkcc_literal,
        bkcc_col=ps.bkcc_col,
        source_columns=list(ps.source_columns),
        key_columns=list(ps.source_columns),
        sort_alphabetically=False,
        unknown_predicate=ps.unknown_predicate,
        error_predicate=ps.error_predicate,
    )


def _remap_col_types(
    up_types: Mapping[str, PortableLogicalType],
    up_cols: Sequence[str],
    target_cols: Sequence[str],
    local_types: Mapping[str, PortableLogicalType] | None = None,
) -> dict[str, PortableLogicalType]:
    out = dict(up_types)
    if len(up_cols) == len(target_cols):
        for up_c, tgt_c in zip(up_cols, target_cols, strict=True):
            if up_c in up_types:
                out[tgt_c] = up_types[up_c]
    if local_types:
        out.update(local_types)
    return out


def _merge_mounts_local(
    ir_mounts: Sequence[MountedEntityContractSpec],
    extra_mounts: Sequence[MountedEntityContractSpec],
) -> list[MountedEntityContractSpec]:
    by_key: dict[tuple[str, str], MountedEntityContractSpec] = {}
    for mc in (*ir_mounts, *extra_mounts):
        key = (mc.upstream_project_id, mc.entity_name)
        prev = by_key.get(key)
        if prev is None or (mc.contract_epoch, mc.upstream_wave_number, mc.contract_sha256) > (
            prev.contract_epoch, prev.upstream_wave_number, prev.contract_sha256
        ):
            by_key[key] = mc
    return [by_key[k] for k in sorted(by_key)]


def _eval_recipe_on_vectors(
    conn: duckdb.DuckDBPyConnection,
    recipe: HashRecipeSpec,
    vectors: Sequence[WitnessVectorSpec],
    *,
    key_tier: KeyTierEnum,
    col_types: Mapping[str, PortableLogicalType] | None,
    entity_name: str,
    rule_id: str,
    upstream_cols: Sequence[str] | None = None,
    allow_vec_bkcc_fallback: bool = True,
    scrub_fn: Callable[[str], str] | None = None,
) -> tuple[bool, list[_CeRow]]:
    _validate_recipe_pre_duckdb(recipe, entity_name)
    target_cols = list(recipe.key_columns or recipe.source_columns)
    eff_scrub = scrub_fn or scrub_prover_exception

    all_ok = True
    ces: list[_CeRow] = []
    for idx, vec in enumerate(vectors):
        if upstream_cols is not None:
            eff_inputs = _remap_inputs(vec.inputs, upstream_cols, target_cols)
            missing_issue = "witness_column_arity_mismatch"
        elif all(c in vec.inputs for c in target_cols):
            eff_inputs = dict(vec.inputs)
            missing_issue = "witness_missing_input_columns"
        else:
            eff_inputs = None
            missing_issue = "witness_missing_input_columns"
        if eff_inputs is None:
            all_ok = False
            ces.append(
                {
                    "rule_id": rule_id,
                    "entity_name": entity_name,
                    "vector_index": idx,
                    "issue": missing_issue,
                }
            )
            continue
        eff_recipe = recipe
        if recipe.bkcc_col is not None:
            if vec.bkcc_literal is not None:
                eff_inputs.setdefault(recipe.bkcc_col, vec.bkcc_literal)
        elif vec.bkcc_literal is not None and key_tier != "TIER_1_GLOBAL_STANDARD":
            rec_bkcc = _norm_bkcc(recipe.bkcc_literal)
            vec_bkcc = _norm_bkcc(vec.bkcc_literal)
            if rec_bkcc is not None:
                if rec_bkcc != vec_bkcc:
                    all_ok = False
                    ces.append(
                        {
                            "rule_id": rule_id,
                            "entity_name": entity_name,
                            "vector_index": idx,
                            "issue": "witness_bkcc_literal_mismatch",
                        }
                    )
                    continue
            elif allow_vec_bkcc_fallback:
                eff_recipe = recipe.model_copy(update={"bkcc_literal": vec.bkcc_literal})

        col_order = list(target_cols)
        if recipe.bkcc_col is not None and recipe.bkcc_col not in col_order:
            col_order.append(recipe.bkcc_col)
        col_defs = ", ".join(
            f"{quote_ident(c)} {_duckdb_type_for_logical(col_types.get(c) if col_types else None)}"
            for c in col_order
        )
        try:
            expr_sql = compile_hash_recipe_sql(
                eff_recipe, "duckdb", key_tier=key_tier, col_types=col_types
            )
            placeholders = ", ".join(["?"] * len(col_order))
            params = [eff_inputs.get(c) for c in col_order]
            conn.execute(f"CREATE OR REPLACE TEMP TABLE _odv_witness_in ({col_defs})")
            conn.execute(f"INSERT INTO _odv_witness_in VALUES ({placeholders})", params)
            row = conn.execute(
                f"SELECT LOWER(HEX({expr_sql})) AS actual_hk_hex FROM _odv_witness_in"
            ).fetchone()
            actual_hex = str(row[0]).lower() if row and row[0] is not None else ""
        except (duckdb.Error, ValueError) as exc:
            all_ok = False
            issue = (
                "witness_duckdb_error"
                if isinstance(exc, duckdb.Error)
                else "witness_recipe_error"
            )
            ces.append(
                {
                    "rule_id": rule_id,
                    "entity_name": entity_name,
                    "vector_index": idx,
                    "issue": issue,
                    "error": eff_scrub(str(exc)),
                }
            )
            continue
        finally:
            conn.execute("DROP TABLE IF EXISTS _odv_witness_in")

        expected_hex = vec.expected_hk_hex.lower()
        if actual_hex != expected_hex:
            all_ok = False
            ces.append(
                {
                    "rule_id": rule_id,
                    "entity_name": entity_name,
                    "vector_index": idx,
                    "expected_hk_hex": expected_hex,
                    "actual_hk_hex": actual_hex,
                    "issue": "witness_vector_hk_mismatch",
                }
            )
    return all_ok, ces


def prove_hash_recipe_witness_vectors(
    recipe: HashRecipeSpec,
    witness_vectors: Sequence[WitnessVectorSpec],
    *,
    key_tier: KeyTierEnum = "TIER_2_ENTERPRISE_SOR",
    col_types: Mapping[str, PortableLogicalType] | None = None,
    entity_name: str = "",
    rule_id: str = "DV-DYN-006",
    memory_limit: str = "1GB",
    threads: int = 2,
    conn: duckdb.DuckDBPyConnection | None = None,
    scrub_fn: Callable[[str], str] | None = None,
) -> tuple[bool, list[_CeRow]]:
    """Validate witness PII and recipe first, then prove a HashRecipeSpec in :memory: DuckDB."""
    validated = [validate_witness_vector_pii(v, entity_name=entity_name) for v in witness_vectors]
    if not validated:
        return True, []
    _validate_recipe_pre_duckdb(recipe, entity_name)
    if conn is not None:
        return _eval_recipe_on_vectors(
            conn, recipe, validated, key_tier=key_tier, col_types=col_types,
            entity_name=entity_name, rule_id=rule_id, scrub_fn=scrub_fn,
        )
    local_conn = open_duckdb_conn(memory_limit=memory_limit, threads=threads)
    try:
        return _eval_recipe_on_vectors(
            local_conn, recipe, validated, key_tier=key_tier, col_types=col_types,
            entity_name=entity_name, rule_id=rule_id, scrub_fn=scrub_fn,
        )
    finally:
        local_conn.close()


_EvalSpec = tuple[
    str, HashRecipeSpec, KeyTierEnum, Mapping[str, PortableLogicalType], str,
    Sequence[str] | None, bool,
]


def _collect_mount_eval_specs(
    mc: MountedEntityContractSpec,
    certified_ir: CertifiedVaultIR,
    local_hubs: Mapping[str, Any],
) -> list[_EvalSpec]:
    """Collect (rule_id, recipe, tier, col_types, label, up_cols, allow_vec_bkcc) to prove."""
    assert mc.hub_contract is not None
    hc = mc.hub_contract
    up_cols = list(
        hc.grain_lock.canonical_bk_tuple
        or hc.hash_recipe.key_columns
        or hc.hash_recipe.source_columns
    )
    has_sat = any(s.parent_name == mc.entity_name for s in certified_ir.satellites)
    has_link = any(
        any(p.hub_name == mc.entity_name for p in lk.participants) for lk in certified_ir.links
    )
    primary_rule = "DV-DYN-006" if (has_sat or not has_link) else "DV-DYN-007"
    specs: list[_EvalSpec] = [
        (
            primary_rule, hc.hash_recipe, hc.grain_lock.key_tier,
            hc.grain_lock.bk_types, mc.entity_name, None, True,
        )
    ]
    local_hub = local_hubs.get(mc.entity_name)
    if local_hub is not None:
        lh_types = {c.name: c.logical_type for c in local_hub.columns}
        if local_hub.hash_recipe is not None:
            lh_cols = list(
                local_hub.hash_recipe.key_columns or local_hub.hash_recipe.source_columns
            )
            specs.append((
                primary_rule,
                local_hub.hash_recipe,
                local_hub.key_tier,
                _remap_col_types(hc.grain_lock.bk_types, up_cols, lh_cols, lh_types),
                local_hub.hub_name,
                up_cols if lh_cols != up_cols else None,
                False,
            ))
        for sb in local_hub.source_bindings:
            if sb.hash_recipe is None:
                continue
            sb_cols = list(sb.hash_recipe.key_columns or sb.hash_recipe.source_columns)
            specs.append((
                primary_rule,
                sb.hash_recipe,
                sb.key_tier or local_hub.key_tier,
                _remap_col_types(hc.grain_lock.bk_types, up_cols, sb_cols, lh_types),
                f"{local_hub.hub_name}[{sb.table_id}]",
                up_cols if sb_cols != up_cols else None,
                False,
            ))
    for lk in certified_ir.links:
        recipe_sources: list[tuple[str, HashRecipeSpec]] = []
        if lk.hash_recipe is not None and lk.hash_recipe.participant_specs:
            recipe_sources.append((lk.link_name, lk.hash_recipe))
        for sb in lk.source_bindings:
            if sb.hash_recipe is not None and sb.hash_recipe.participant_specs:
                recipe_sources.append((f"{lk.link_name}[{sb.table_id}]", sb.hash_recipe))
        for src_label, lk_rec in recipe_sources:
            for part in lk.participants:
                if part.hub_name != mc.entity_name:
                    continue
                ps = next(
                    (
                        s for s in lk_rec.participant_specs
                        if s.hub_name == part.hub_name and s.role_name == part.role_name
                    ),
                    None,
                )
                if ps is None:
                    continue
                p_cols = list(ps.source_columns)
                specs.append((
                    "DV-DYN-007",
                    _participant_hash_recipe(mc.entity_name, ps),
                    ps.key_tier,
                    _remap_col_types(hc.grain_lock.bk_types, up_cols, p_cols),
                    f"{src_label}.{part.role_name}",
                    up_cols if p_cols != up_cols else None,
                    False,
                ))
    return specs


def prove_mounted_witness_vectors(
    certified_ir: CertifiedVaultIR,
    *,
    mounted_contracts: Sequence[MountedEntityContractSpec] = (),
    memory_limit: str = "1GB",
    threads: int = 2,
    timed_conn: Callable[[float], AbstractContextManager[duckdb.DuckDBPyConnection]] | None = None,
    timeout_seconds: float = 30.0,
    scrub_fn: Callable[[str], str] | None = None,
) -> tuple[dict[str, bool], list[_CeRow]]:
    """Prove cross-domain Alg A.5 parity offline from mounted_contracts WitnessVectorSpecs."""
    effective_mounts = _merge_mounts_local(certified_ir.mounted_contracts, mounted_contracts)
    mounts_with_vectors = sorted(
        (
            mc
            for mc in effective_mounts
            if mc.hub_contract is not None and mc.hub_contract.witness_vectors
        ),
        key=lambda mc: (mc.upstream_project_id, mc.entity_name),
    )
    if not mounts_with_vectors:
        return {}, []

    local_hubs = {h.hub_name: h for h in certified_ir.hubs}
    # Fail closed on ALL witness PII/placeholder and recipe violations before opening DuckDB.
    prepared: list[
        tuple[MountedEntityContractSpec, list[WitnessVectorSpec], list[_EvalSpec], bool, bool]
    ] = []
    for mc in mounts_with_vectors:
        assert mc.hub_contract is not None
        vecs = [
            validate_witness_vector_pii(v, entity_name=mc.entity_name)
            for v in mc.hub_contract.witness_vectors
        ]
        eval_specs = _collect_mount_eval_specs(mc, certified_ir, local_hubs)
        for _rid, rec, _tier, _ctypes, label, _ucols, _allow in eval_specs:
            _validate_recipe_pre_duckdb(rec, label)
        has_sat = any(s.parent_name == mc.entity_name for s in certified_ir.satellites)
        has_link = any(
            any(p.hub_name == mc.entity_name for p in lk.participants) for lk in certified_ir.links
        )
        prepared.append((mc, vecs, eval_specs, has_sat, has_link))

    dyn_out: dict[str, bool] = {}
    ces: list[_CeRow] = []
    raw_conn: duckdb.DuckDBPyConnection | None = None
    cm: AbstractContextManager[duckdb.DuckDBPyConnection]
    if timed_conn is not None:
        cm = timed_conn(timeout_seconds)
    else:
        raw_conn = open_duckdb_conn(memory_limit=memory_limit, threads=threads)
        cm = nullcontext(raw_conn)
    try:
        with cm as conn:
            for _mc, vecs, eval_specs, has_sat, has_link in prepared:
                for rid, rec, tier, ctypes, label, ucols, allow_vec in eval_specs:
                    ok, rec_ce = _eval_recipe_on_vectors(
                        conn, rec, vecs,
                        key_tier=tier, col_types=ctypes,
                        entity_name=label, rule_id=rid,
                        upstream_cols=ucols, allow_vec_bkcc_fallback=allow_vec,
                        scrub_fn=scrub_fn,
                    )
                    dyn_out[rid] = dyn_out.get(rid, True) and ok
                    if rid == "DV-DYN-006" and has_sat and has_link:
                        dyn_out["DV-DYN-007"] = dyn_out.get("DV-DYN-007", True) and ok
                    ces.extend(rec_ce)
    finally:
        if raw_conn is not None:
            raw_conn.close()
    return dyn_out, ces


__all__ = [
    "prove_hash_recipe_witness_vectors",
    "prove_mounted_witness_vectors",
    "scrub_prover_exception",
    "validate_witness_vector_pii",
]
