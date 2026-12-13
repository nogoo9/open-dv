"""Salted uint64 digest-backed Referential Integrity prover for >5,000-row parent Hubs.

Strictly Layer 2a: imports only opendv.models, stdlib, and sibling prover helpers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from opendv.models.diagnostics import KeyTierEnum
from opendv.models.ir_kernel import evaluate_predicate, resolve_bkcc
from opendv.models.key_digests import (
    MAX_DIGESTS_PER_KEY,
    canonicalize_key_value,
    digest_scalar,
    digest_tuple,
    normalize_salt,
)
from opendv.models.pii_tokenizer import MASKED_PII_TOKEN, tokenize_pii_scalar
from opendv.models.sources import ColumnProfile, TableProfile
from opendv.models.vault_ir import PredicateNode, format_portable_logical_type
from opendv.models.vault_ir_certified import (
    BronzeTableSpec,
    CertifiedHubSpec,
    CertifiedLinkSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
    HashRecipeSpec,
    LoadSemanticsSpec,
    SourceBindingSpec,
    StagingViewSpec,
)
from opendv.storage.prover._batch_probes import mask_counterexamples

DigestEdgeOutcome = Literal["PASS_BOUNDED", "FAIL", "SKIP"]
_Bkcc = tuple[KeyTierEnum, str | None, str | None]


@dataclass(frozen=True, slots=True)
class DigestEdgeResult:
    """Outcome of salted target_key_digests RI evaluation for one incomplete parent Hub edge."""

    outcome: DigestEdgeOutcome
    counterexamples: list[dict[str, str | int | float | None]] = field(default_factory=list)


@dataclass(slots=True)
class _Ctx:
    ir: CertifiedVaultIR
    rows: Mapping[str, Sequence[Mapping[str, Any]]]
    flags: Mapping[str, bool]
    digs: Mapping[str, Mapping[str, Sequence[int]]]
    capped: Mapping[str, Sequence[str]]
    pii_salt: bytes | str
    cprofs: Mapping[str, Mapping[str, ColumnProfile]]
    tprofs: Mapping[str, TableProfile]
    pii: set[str]
    salt: bytes = field(init=False)
    brz: dict[str, BronzeTableSpec] = field(init=False)
    stg: dict[str, StagingViewSpec] = field(init=False)

    def __post_init__(self) -> None:
        self.salt = normalize_salt(self.pii_salt)
        self.brz = {b.source_table_id: b for b in self.ir.bronze_tables}
        self.stg = {s.source_table_id: s for s in self.ir.staging_views}


def _hub_hk(hub: CertifiedHubSpec, fallback: str | None = None) -> str:
    return (
        hub.columns[0].name
        if hub.columns
        else (fallback or f"hk_{hub.hub_name.removeprefix('hub_')}")
    )


def _find_rec(
    stg: StagingViewSpec | None, targets: Sequence[str], *, hub_hk: bool = False
) -> HashRecipeSpec | None:
    if stg is None:
        return None
    tset = set(targets)
    return next(
        (
            r
            for r in stg.hash_recipes
            if r.target_col in tset and (not hub_hk or r.recipe_kind == "HUB_HK")
        ),
        None,
    )


def _col_meta(ctx: _Ctx, tid: str, col: str) -> tuple[str, str, bool, bool]:
    if (cp := ctx.cprofs.get(tid, {}).get(col)) is not None:
        return cp.sql_type, cp.format_shape, cp.is_pk, bool(cp.pii_tags)
    brz = ctx.brz.get(tid)
    bf = next((c for c in brz.columns if c.name == col), None) if brz else None
    lt = format_portable_logical_type(bf.logical_type) if bf is not None else "UTF8_STRING"
    return lt, "MIXED", True, (bf.is_pii if bf is not None else False)


def _passes_sem(
    row: Mapping[str, Any], sem: LoadSemanticsSpec | None, *, app: bool = False
) -> bool:
    if sem is not None:
        if sem.filter_ast is not None and not evaluate_predicate(sem.filter_ast, row):
            return False
        if sem.require_review_status == "APPROVED" and row.get("steward_gate_status") != "APPROVED":
            return False
    return not (app and row.get("steward_gate_status") != "APPROVED")


def _is_zero_key(
    row: Mapping[str, Any], cols: Sequence[str], preds: Sequence[PredicateNode | None] = ()
) -> bool:
    if any(p is not None and evaluate_predicate(p, row) for p in preds):
        return True
    vals = [row.get(c) for c in cols]
    if len(vals) == 1 and vals[0] is not None and str(vals[0]).strip() in ("-1", "-2"):
        return True
    return not vals or all(v is None or (isinstance(v, str) and v.strip() == "") for v in vals)


def _hash_row(
    ctx: _Ctx, row: Mapping[str, Any], tid: str, cols: Sequence[str], *, force_pk: bool = False
) -> int | None:
    parts: list[str] = []
    for c in cols:
        lt, fmt, c_pk, is_pii = _col_meta(ctx, tid, c)
        val = row.get(c)
        if val is not None and is_pii:
            val = tokenize_pii_scalar(val, salt=ctx.pii_salt)
        canon = canonicalize_key_value(
            val, sql_type=lt, format_shape=fmt, is_pk=True if force_pk else c_pk
        )
        if canon is None:
            return None
        parts.append(canon)
    if not parts:
        return None
    return (
        digest_scalar(parts[0], salt_bytes=ctx.salt)
        if len(parts) == 1
        else digest_tuple(parts, salt_bytes=ctx.salt)
    )


def _hub_bk_cols(
    hub: CertifiedHubSpec, hsb: SourceBindingSpec, stg: Mapping[str, StagingViewSpec]
) -> list[str]:
    if cols := [bk.col_name for bk in hub.business_keys if bk.table_id == hsb.table_id]:
        return cols
    rec = (
        hsb.hash_recipe
        or hub.hash_recipe
        or _find_rec(stg.get(hsb.table_id), (_hub_hk(hub),), hub_hk=True)
    )
    if rec is not None and (rc := rec.key_columns or rec.source_columns):
        return [hsb.col_mappings.get(c, c) for c in rc]
    return list(dict.fromkeys(hsb.col_mappings.values()))


def _hub_bkcc(hub: CertifiedHubSpec, htid: str, stg: Mapping[str, StagingViewSpec]) -> _Bkcc:
    sb = next(
        (s for s in hub.source_bindings if s.table_id == htid),
        hub.source_bindings[0] if hub.source_bindings else None,
    )
    bks = [bk for bk in hub.business_keys if bk.table_id == htid]
    bk0 = bks[0] if bks else (hub.business_keys[0] if hub.business_keys else None)
    tier: KeyTierEnum = (sb.key_tier if sb else None) or (bk0.key_tier if bk0 else hub.key_tier)
    rec = (sb.hash_recipe if sb else None) or hub.hash_recipe or _find_rec(
        stg.get(htid), (_hub_hk(hub),)
    )
    return (
        tier,
        (rec.bkcc_literal if rec else None) or (bk0.bkcc_value if bk0 else None),
        (rec.bkcc_col if rec else None) or (bk0.bkcc_col if bk0 else None),
    )


def _bkcc_ok(hub_spec: _Bkcc, child_spec: _Bkcc) -> bool:
    ht, hr, hc = hub_spec
    pt, pr, pc = child_spec
    if pt != ht:
        return False
    if (ht != "TIER_1_GLOBAL_STANDARD" and bool(hc and hc.strip())) or (
        pt != "TIER_1_GLOBAL_STANDARD" and bool(pc and pc.strip())
    ):
        return True
    try:
        return resolve_bkcc(ht, hr) == resolve_bkcc(pt, pr)
    except ValueError:
        return False


def _assemble_hub_digests(ctx: _Ctx, hub: CertifiedHubSpec) -> tuple[set[int], bool] | None:
    if not hub.source_bindings:
        return None
    out: set[int] = set()
    any_capped = False
    hk = _hub_hk(hub)
    for hsb in hub.source_bindings:
        bk_cols = _hub_bk_cols(hub, hsb, ctx.stg)
        if not bk_cols:
            return None
        tp = ctx.tprofs.get(hsb.table_id)
        if ctx.flags.get(hsb.table_id, False) is True:
            rows = ctx.rows.get(hsb.table_id)
            if rows is None:
                if tp is None or tp.row_count_est > 0:
                    return None
                rows = ()
            sem = hsb.load_semantics or hub.load_semantics
            rec = hsb.hash_recipe or hub.hash_recipe or _find_rec(ctx.stg.get(hsb.table_id), (hk,))
            preds = (rec.error_predicate if rec else None, rec.unknown_predicate if rec else None)
            for r in rows:
                if (
                    _passes_sem(r, sem)
                    and not _is_zero_key(r, bk_cols, preds)
                    and (d := _hash_row(ctx, r, hsb.table_id, bk_cols)) is not None
                ):
                    out.add(d)
        else:
            kspec = ",".join(bk_cols)
            digs = ctx.digs.get(hsb.table_id, {}).get(kspec)
            if not digs:
                return None
            out.update(int(d) for d in digs)
            est = tp.row_count_est if tp is not None else 0
            if kspec in ctx.capped.get(hsb.table_id, ()) or (
                len(digs) >= MAX_DIGESTS_PER_KEY and est > MAX_DIGESTS_PER_KEY
            ):
                any_capped = True
    return out, any_capped


_Bind = tuple[
    str, list[str], LoadSemanticsSpec | None, tuple[PredicateNode | None, ...], _Bkcc | None
]


def _pick_fk_cols(
    override: Sequence[str] | None, fk_rec: HashRecipeSpec | None, fallback: list[str]
) -> list[str]:
    if override:
        return list(override)
    if fk_rec is not None and (fk_rec.key_columns or fk_rec.source_columns):
        return list(fk_rec.key_columns or fk_rec.source_columns)
    return fallback


def _run_edge(
    ctx: _Ctx,
    hub: CertifiedHubSpec,
    hub_spec: _Bkcc,
    bindings: Sequence[_Bind],
    meta: Mapping[str, str],
    *,
    app: bool = False,
) -> DigestEdgeResult:
    def _fail(rows: Sequence[Mapping[str, Any]], cols: Sequence[str], tid: str) -> DigestEdgeResult:
        pii_f = {c for c in cols if _col_meta(ctx, tid, c)[3] or c in ctx.pii}
        raw = [
            {
                **{c: r.get(c) for c in cols},
                "missing_fk": MASKED_PII_TOKEN if pii_f else "|".join(str(r.get(c)) for c in cols),
            }
            for r in list(rows)[:5]
        ]
        ce = [{**meta, **r} for r in mask_counterexamples(raw, ctx.pii | pii_f, limit=5)]
        return DigestEdgeResult("FAIL", counterexamples=ce)

    batches: list[tuple[str, list[str], list[Mapping[str, Any]]]] = []
    for tid, fk_cols, sem, preds, bkcc in bindings:
        active = [
            r
            for r in ctx.rows.get(tid, ())
            if _passes_sem(r, sem, app=app) and not _is_zero_key(r, fk_cols, preds)
        ]
        if bkcc is not None and active and not _bkcc_ok(hub_spec, bkcc):
            return _fail(active, fk_cols, tid)
        batches.append((tid, fk_cols, active))

    assembled = _assemble_hub_digests(ctx, hub)
    if assembled is None:
        return DigestEdgeResult("SKIP")
    parent_digs, any_capped = assembled
    for tid, fk_cols, active in batches:
        orphans = [
            r
            for r in active
            if (d := _hash_row(ctx, r, tid, fk_cols, force_pk=True)) is not None
            and d not in parent_digs
        ]
        if orphans:
            return DigestEdgeResult("SKIP") if any_capped else _fail(orphans, fk_cols, tid)
    return DigestEdgeResult("PASS_BOUNDED")


def evaluate_digest_link_to_hub_edge(
    ir: CertifiedVaultIR,
    lk: CertifiedLinkSpec,
    hub: CertifiedHubSpec,
    participant_fk_col: str,
    *,
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    table_sample_flags: Mapping[str, bool],
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]],
    capped_digest_keys_by_table: Mapping[str, Sequence[str]],
    proving_salt: bytes | str,
    col_profs_by_table: Mapping[str, Mapping[str, ColumnProfile]],
    tbl_profs_by_id: Mapping[str, TableProfile],
    pii_cols: set[str],
) -> DigestEdgeResult:
    """Evaluate DV-DYN-007 Link->Hub RI against complete + salted-digest Hub key sets."""
    ctx = _Ctx(
        ir, source_rows_by_table, table_sample_flags, target_key_digests_by_table,
        capped_digest_keys_by_table, proving_salt, col_profs_by_table, tbl_profs_by_id, pii_cols,
    )
    cands = [p for p in lk.participants if p.fk_col_name == participant_fk_col]
    lp = next((p for p in cands if p.hub_name == hub.hub_name), cands[0] if cands else None)
    if lp is None or not hub.source_bindings:
        return DigestEdgeResult("SKIP")

    htid = lp.target_hub_binding_table_id or hub.source_bindings[0].table_id
    hub_spec = _hub_bkcc(hub, htid, ctx.stg)
    meta = {
        "rule_id": "DV-DYN-007", "entity_name": lk.link_name,
        "hub_name": hub.hub_name, "fk_col": participant_fk_col,
        "remediation_hint": (
            f"Link '{lk.link_name}' -> Hub '{hub.hub_name}' ({participant_fk_col}) has "
            f"orphan FKs: bind every Link source table to Hub '{hub.hub_name}' with "
            "matching BK/BKCC."
        ),
    }
    binds: list[_Bind] = []
    lnk_hk, is_app = lk.columns[0].name, lk.link_kind == "UNSTRUCTURED_EXTRACTION_LINK"
    for sb in lk.source_bindings:
        lstg = ctx.stg.get(sb.table_id)
        l_rec = sb.hash_recipe or lk.hash_recipe or _find_rec(lstg, (lnk_hk,))
        p_spec = next(
            (ps for ps in (l_rec.participant_specs if l_rec else ())
             if not ps.is_degenerate and ps.role_name == lp.role_name),
            None,
        )
        fk_t = sb.col_mappings.get(lp.fk_col_name, lp.fk_col_name)
        fk_rec = _find_rec(lstg, (lp.fk_col_name, fk_t), hub_hk=True)
        fk_cols = _pick_fk_cols(
            p_spec.source_columns if p_spec else None,
            fk_rec,
            [sb.col_mappings.get(c, c) for c in lp.source_col_names],
        )
        if not fk_cols:
            return DigestEdgeResult("SKIP")
        p_obj = p_spec if p_spec is not None else lp
        preds = (
            l_rec.error_predicate if l_rec else None,
            l_rec.unknown_predicate if l_rec else None,
            p_obj.error_predicate,
            p_obj.unknown_predicate,
            fk_rec.error_predicate if fk_rec else None,
            fk_rec.unknown_predicate if fk_rec else None,
        )
        bkcc: _Bkcc | None = None
        if lk.link_kind != "SAME_AS":
            if p_spec is not None:
                bkcc = (p_spec.key_tier, p_spec.bkcc_literal, p_spec.bkcc_col)
            else:
                p_col = lp.bkcc_col if lp.bkcc_col is not None else (
                    fk_rec.bkcc_col if fk_rec else (
                        hub_spec[2] if lp.key_tier is None and lp.bkcc_value is None else None
                    )
                )
                p_raw = (
                    fk_rec.bkcc_literal if fk_rec and (fk_rec.bkcc_literal or fk_rec.bkcc_col)
                    else lp.bkcc_value if lp.bkcc_value is not None
                    else (None if lp.key_tier is not None else hub_spec[1])
                )
                bkcc = (lp.key_tier or sb.key_tier or hub_spec[0], p_raw, p_col)
        binds.append((sb.table_id, fk_cols, sb.load_semantics or lk.load_semantics, preds, bkcc))
    return _run_edge(ctx, hub, hub_spec, binds, meta, app=is_app)


def evaluate_digest_sat_to_hub_edge(
    ir: CertifiedVaultIR,
    sat: CertifiedSatelliteSpec,
    hub: CertifiedHubSpec,
    *,
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]],
    table_sample_flags: Mapping[str, bool],
    target_key_digests_by_table: Mapping[str, Mapping[str, Sequence[int]]],
    capped_digest_keys_by_table: Mapping[str, Sequence[str]],
    proving_salt: bytes | str,
    col_profs_by_table: Mapping[str, Mapping[str, ColumnProfile]],
    tbl_profs_by_id: Mapping[str, TableProfile],
    pii_cols: set[str],
) -> DigestEdgeResult:
    """Evaluate DV-DYN-006 Satellite->Hub RI against complete + salted-digest Hub key sets."""
    ctx = _Ctx(
        ir, source_rows_by_table, table_sample_flags, target_key_digests_by_table,
        capped_digest_keys_by_table, proving_salt, col_profs_by_table, tbl_profs_by_id, pii_cols,
    )
    if not hub.source_bindings:
        return DigestEdgeResult("SKIP")
    hub_spec = _hub_bkcc(hub, hub.source_bindings[0].table_id, ctx.stg)
    sat_phk = sat.columns[0].name
    hub_hk = _hub_hk(hub, sat_phk)
    meta = {
        "rule_id": "DV-DYN-006", "entity_name": sat.sat_name, "parent_name": hub.hub_name,
        "remediation_hint": (
            f"Satellite '{sat.sat_name}' -> '{hub.hub_name}' has orphan parent keys: "
            f"bind '{sat.source_table_id}' to '{hub.hub_name}' with matching BK/BKCC."
        ),
    }
    sat_sbs = list(sat.source_bindings) or [
        SourceBindingSpec(
            source_id=sat.source_id, table_id=sat.source_table_id,
            col_mappings={}, load_semantics=sat.load_semantics,
        )
    ]
    binds: list[_Bind] = []
    for sb in sat_sbs:
        mapped = sb.col_mappings.get(sat_phk) or sb.col_mappings.get(hub_hk)
        fk_rec = _find_rec(
            ctx.stg.get(sb.table_id),
            tuple(x for x in (sat_phk, hub_hk, mapped) if x is not None),
            hub_hk=True,
        )
        fb = [mapped] if (mapped and not mapped.startswith("hk_")) else _hub_bk_cols(
            hub, hub.source_bindings[0], ctx.stg
        )
        fk_cols = _pick_fk_cols(None, fk_rec, fb)
        if not fk_cols:
            return DigestEdgeResult("SKIP")
        preds = (
            fk_rec.error_predicate if fk_rec else None,
            fk_rec.unknown_predicate if fk_rec else None,
        )
        s_raw = (
            fk_rec.bkcc_literal
            if fk_rec and (fk_rec.bkcc_literal or fk_rec.bkcc_col)
            else hub_spec[1]
        )
        bkcc: _Bkcc = (
            sb.key_tier or hub_spec[0],
            s_raw,
            fk_rec.bkcc_col if fk_rec else hub_spec[2],
        )
        binds.append((sb.table_id, fk_cols, sb.load_semantics or sat.load_semantics, preds, bkcc))
    return _run_edge(ctx, hub, hub_spec, binds, meta)


__all__ = [
    "DigestEdgeOutcome",
    "DigestEdgeResult",
    "evaluate_digest_link_to_hub_edge",
    "evaluate_digest_sat_to_hub_edge",
]
