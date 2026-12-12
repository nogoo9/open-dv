"""Column-pair detection (composite keys, effective intervals, amount/ccy, qty/uom, alt keys)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from opendv.models.domain_packs import (
    COMMON_DOMAIN_PACK,
    FINANCE_DOMAIN_PACK,
    get_non_pii_bk_validator_keys,
    has_foreign_role_prefix,
)
from opendv.models.grounding import ColumnPair, InferredValueProfile, TableEvidence
from opendv.models.vault_ir import DecimalType

_FIN_RULE = FINANCE_DOMAIN_PACK.paired_column_rules[0]
_QTY_RULE = COMMON_DOMAIN_PACK.paired_column_rules[0]
_AMT_TOKS = frozenset(_FIN_RULE.measure_tokens)
_NON_CCY_TOKS = frozenset(_FIN_RULE.excluded_measure_tokens)
_CCY_TOKS = frozenset(_FIN_RULE.unit_tokens)
_SAP_UOM_TOKS = frozenset({"meins", "vrkme", "gewei", "voleh"})
_UOM_ALL_TOKS = frozenset(_QTY_RULE.unit_tokens)
_SAP_QTY_UOM_MAP = {
    "ntgew": "gewei",
    "brgew": "gewei",
    "kwmeng": "vrkme",
    "lfimg": "meins",
    "menge": "meins",
}
_QTY_MEASURE_TOKS = frozenset(_QTY_RULE.measure_tokens)
_INLINE_UNIT_TOKS = frozenset(
    {"mg", "kg", "g", "lb", "lbs", "oz", "ml", "cm", "mm", "km", "kwh", "mwh"}
)
_QTY_STEM_ALIASES = {"dosage": "dose", "wt": "weight", "vol": "volume", "qty": "quantity"}
_INTERVALS = (
    ("effective_from", "effective_to"),
    ("effective_start_date", "effective_end_date"),
    ("valid_from", "valid_to"),
    ("valid_from_dts", "valid_to_dts"),
    ("start_date", "end_date"),
    ("from_date", "to_date"),
    ("open_date", "close_date"),
)


def _pref(toks: Sequence[str], suffixes: frozenset[str]) -> str | None:
    return "_".join(toks[:-1]) if toks and toks[-1] in suffixes else None


def _match_quantity_uom(
    qtys: Sequence[str],
    uoms: Sequence[str],
    tm: Mapping[str, list[str]],
    tname: str,
    *,
    sole_ok: bool,
    split_fn: Callable[[str], list[str]],
    sing_fn: Callable[[str], str],
) -> list[ColumnPair]:
    if not qtys or not uoms:
        return []

    def qstem(t: str) -> str:
        s = sing_fn(lo := t.lower())
        return _QTY_STEM_ALIASES.get(lo) or _QTY_STEM_ALIASES.get(s, s)

    ub = {u: (t[:-1] if (t := tm[u]) and t[-1] in _UOM_ALL_TOKS else t) for u in uoms}
    up = {u: "_".join(ub[u]) if len(ub[u]) < len(tm[u]) else "" for u in uoms}
    us = {u: {qstem(t) for t in ub[u]} for u in uoms}
    ts = {sing_fn(t) for t in split_fn(tname)}
    u0 = uoms[0]
    sole = u0 if len(uoms) == 1 and (not ub[u0] or sole_ok or us[u0] <= ts) else None
    out: list[ColumnPair] = []
    for qn in qtys:
        qt = tm[qn]
        su = _SAP_QTY_UOM_MAP.get(qn.strip().lower()) or (
            _SAP_QTY_UOM_MAP.get(qt[-1]) if qt else None
        )
        mu = next(
            (u for u in uoms if su and (u.strip().lower() == su or (tm[u] and tm[u][-1] == su))),
            None,
        )
        if mu is None:
            qt_p = list(qt)
            while qt_p and (qt_p[-1] in _QTY_MEASURE_TOKS or qt_p[-1] in _INLINE_UNIT_TOKS):
                qt_p.pop()
            if qp := "_".join(qt_p):
                mu = next((u for u in uoms if up[u] == qp), None)
        if mu is None:
            qs = {qstem(t) for t in qt}
            ov = [(len(qs & us[u]), u) for u in uoms if qs & us[u]]
            mu = max(ov, key=lambda x: x[0])[1] if ov else sole
        if mu is not None:
            out.append(ColumnPair(kind="quantity_uom", columns=[qn, mu]))
    return out


def detect_paired_columns_impl(
    table: TableEvidence,
    profs: Mapping[str, InferredValueProfile],
    top_ch: Mapping[str, str | None],
    prescr: Mapping[str, str | None],
    *,
    include_sole_ccy: bool = False,
    include_alt_keys: bool = False,
    split_fn: Callable[[str], list[str]],
    sing_fn: Callable[[str], str],
) -> list[ColumnPair]:
    """Detect paired columns across composite PKs, intervals, amount/ccy, qty/uom, and alt keys."""
    pairs: list[ColumnPair] = []
    act = [c for c in table.columns if prescr.get(c.column_name) is None]
    if len(pks := [c for c in act if c.is_pk]) >= 2:
        opks = sorted(pks, key=lambda c: (c.pk_ord is None, c.pk_ord or 0, c.column_name))
        pairs.append(ColumnPair(kind="composite_key", columns=[c.column_name for c in opks]))
    by_low = {c.column_name.strip().lower(): c.column_name for c in act}
    pairs.extend(
        ColumnPair(kind="effective_interval", columns=[by_low[s], by_low[e]])
        for s, e in _INTERVALS
        if s in by_low and e in by_low
    )
    tm = {c.column_name: split_fn(c.column_name) for c in act}
    fr = {
        c.column_name
        for c in act
        if has_foreign_role_prefix(c.column_name, table_name=table.table_name, is_pk=c.is_pk)
    }
    ccys, amts, uoms, qcands = [], [], [], []
    for c in act:
        cn, tks, p = c.column_name, tm[c.column_name], profs[c.column_name]
        loc = (top_ch.get(cn) or "").rsplit("/", 1)[-1]
        if (
            p.shape.structural_patterns.get("iso_4217_ccy", 0.0) >= 0.80
            or loc in _FIN_RULE.grounded_unit_names
            or (tks and tks[-1] in _CCY_TOKS)
        ):
            ccys.append(cn)
            continue
        dt, ts = p.declared_logical_type, set(tks)
        if dt == "UTF8_STRING" and (
            (bool(tks) and tks[-1] in _UOM_ALL_TOKS)
            or cn.strip().lower() in _SAP_UOM_TOKS
            or loc in _QTY_RULE.grounded_unit_names
        ):
            uoms.append(cn)
        elif dt in ("INT32", "INT64") or isinstance(dt, DecimalType):
            if not (ts & _NON_CCY_TOKS) and (
                (ts & _AMT_TOKS) or loc in _FIN_RULE.grounded_measure_names
            ):
                amts.append(cn)
            if (
                not c.is_pk
                and not c.fk_ref
                and cn not in fr
                and ((ts & _QTY_MEASURE_TOKS) or (bool(tks) and tks[-1] in _INLINE_UNIT_TOKS))
            ):
                qcands.append(cn)
    ma: set[str] = set()
    for an in amts:
        if ap := _pref(tm[an], _AMT_TOKS):
            for cn in ccys:
                if _pref(tm[cn], _CCY_TOKS) == ap:
                    pairs.append(ColumnPair(kind="amount_currency", columns=[an, cn]))
                    ma.add(an)
                    break
    if include_sole_ccy and len(ccys) == 1:
        pairs.extend(
            ColumnPair(kind="amount_currency", columns=[an, ccys[0]])
            for an in amts
            if an not in ma
        )
    pairs.extend(
        _match_quantity_uom(
            [q for q in qcands if q not in ma],
            uoms,
            tm,
            table.table_name,
            sole_ok=include_sole_ccy,
            split_fn=split_fn,
            sing_fn=sing_fn,
        )
    )
    if include_alt_keys:
        bks = get_non_pii_bk_validator_keys()
        owners = [
            cn
            for c in act
            for cn, p in ((c.column_name, profs[c.column_name]),)
            if not c.fk_ref
            and not p.pii_tags
            and cn not in fr
            and (c.is_pk or p.shape.distinct_ratio >= 0.95)
            and (
                c.is_pk
                or p.shape.surrogate_kind == "prefixed_operational_id"
                or any(p.shape.structural_patterns.get(k, 0.0) >= 0.90 for k in bks)
            )
        ]
        if len(owners) >= 2:
            pairs.append(ColumnPair(kind="alternative_keys", columns=owners))
    return pairs


__all__ = ["detect_paired_columns_impl"]
