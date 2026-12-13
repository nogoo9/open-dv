"""Executable CQ2SQL compiler and DuckDB prover with Cartesian fan-out detection."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

import duckdb

from opendv.models.competency import CompetencyQuestionSpec, CqExecutionProofResult, CqSqlQueryPlan
from opendv.models.errors import OpenDVError
from opendv.models.ontology import GraphAOntology
from opendv.models.vault_ir import PredicateBranch, PredicateNode, hub_canonical_bk_cols
from opendv.models.vault_ir_certified import (
    CertifiedHubSpec,
    CertifiedSatelliteSpec,
    CertifiedVaultIR,
)
from opendv.storage._readonly_sql_guard import validate_readonly_query_sql as _ro
from opendv.storage.dialects import assign_physical_aliases
from opendv.storage.prover.duckdb_prover import cq_err, cq_resolve_graph, eval_cq_sql, rel_expands
from opendv.storage.sql_compiler._ddl_common import (
    qualify_name,
    quote_cols,
    resolve_pit_bridge_columns,
)
from opendv.storage.sql_compiler._ddl_common import quote_ident as _q
from opendv.storage.sql_compiler._scalar_exprs import predicate_to_sqlglot

_Z00, _ZFF = f"UNHEX('{'0' * 64}')", f"UNHEX('{'f' * 64}')"
_IV, _ASOF = ("effective_from", "effective_to", "is_current"), ("AS_OF_PIT", "BITEMPORAL_AS_AT")


def _nz(x: str) -> str:
    return f"{x} <> {_Z00} AND {x} <> {_ZFF}"


def _col(a: str, c: str) -> str:
    return f"{a}.{_q(c)}"


def _u(xs: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(xs))


def _bks(h: CertifiedHubSpec) -> list[str]:
    return [h.hk_col_name, *hub_canonical_bk_cols(h)]


def _sc(s: CertifiedSatelliteSpec) -> set[str]:
    return {a.name for a in s.attributes} | ({s.applied_dts_col} if s.applied_dts_col else set())


def _eff(s: CertifiedSatelliteSpec) -> str:
    if not (s.is_bitemporal and (ap := s.applied_dts_col)):
        return "load_dts"
    lt, q = next((c.logical_type for c in s.columns if c.name == ap), ""), _q(ap)
    return {
        "DATE32": f"CAST({q} AS TIMESTAMPTZ)",
        "UTF8_STRING": f"TRY_CAST({q} AS TIMESTAMPTZ)",
    }.get(str(lt), q)


def _pred(n: PredicateNode, res: Callable[[str], tuple[str | None, str]]) -> str:
    if isinstance(n, PredicateBranch):
        if not n.children:
            return "TRUE" if n.op == "AND" else "FALSE"
        return f"({f' {n.op} '.join(_pred(c, res) for c in n.children)})"
    ta, cn = res(n.column)
    return predicate_to_sqlglot(
        n.model_copy(update={"column": cn}), table_alias=ta, dialect="duckdb"
    ).sql("duckdb")


def _compile_plan(
    cq: CompetencyQuestionSpec, ont: GraphAOntology, ir: CertifiedVaultIR,
    aliases: Mapping[str, str] | None = None,
) -> tuple[CqSqlQueryPlan, str, bool]:
    al = dict(aliases) if aliases is not None else assign_physical_aliases(ir, "duckdb_local")
    ahub, nodes, edges, c2h, hubs, lnks, sats, own, need, chasm = cq_resolve_graph(cq, ont, ir)
    mode, reqs, aggs = cq.temporal_mode, cq.required_attributes, cq.aggregation_grain_uris
    is_ih, is_asof = mode == "INTERVAL_HISTORY", mode in _ASOF
    sp = {s.sat_name: s.parent_name for s in sats}
    marts = {m.root_entity: m for m in ir.information_marts
             if m.view_kind == "CURRENT" and m.root_entity in hubs}
    ems = {
        pn: m for m in ir.information_marts if m.view_kind == "ESAT_INTERVALS"
        and (pn := sp.get(m.root_entity) or (m.joined_entities[0] if m.joined_entities else ""))
        in lnks
    }
    pits = {p.root_hub: p for p in ir.pit_bridges if p.object_kind == "PIT" and p.root_hub in hubs}
    cutoff: str | None = None
    if cq.as_of_timestamp:
        ts = cq.as_of_timestamp.strip()
        datetime.fromisoformat(ts.replace("Z", "+00:00"))
        cutoff = ts.replace("'", "''") if is_asof else None
    cte, joins, where, tgts, ivs = [], [], [], [], list[str]()
    binds: dict[str, tuple[CertifiedHubSpec | None, str, dict[str, str]]] = {}

    def fq(z: str, o: str) -> str:
        tgts.append(f := qualify_name(z, o, al))
        return f

    def fj(k: str, t: str, a: str, on: str) -> None:
        joins.append(f"{k} JOIN {t} AS {a} ON {on}" if k and on else f"FROM {t} AS {a}")

    def jcte(
        k: str, aln: str, z: str, o: str, on: str, p: Sequence[str],
        od: str, ts: str | None = None, tc: str = "load_dts", nzc: str = "",
    ) -> None:
        nm = f"_cte_{aln}"
        le = f" AND {tc} <= CAST('{ts}' AS TIMESTAMPTZ)" if ts else ""
        cte.append(
            f"{nm} AS (SELECT * FROM {fq(z, o)} WHERE {_nz(_q(nzc or p[0]))}{le}"
            f" QUALIFY ROW_NUMBER() OVER (PARTITION BY {quote_cols(p)} ORDER BY {od}) = 1)"
        )
        fj(k, nm, aln, on)

    def bvs(pn: str, phk: str, cm: dict[str, str], pfx: str) -> None:
        for i, b in enumerate(ir.business_rule_sats):
            if b.parent_name == pn and (need & {f.name for f in b.computed_fields}):
                ba, pk = f"bv_{pfx}_{i}", b.parent_hk_col
                jcte("LEFT", ba, b.zone_id, b.sat_name,
                     f"{_col(ba, pk)} = {phk}", [pk], "load_dts DESC", cutoff)
                cm |= {f.name: _col(ba, f.name) for f in b.computed_fields if f.name not in cm}

    def attach(uri: str, hub: CertifiedHubSpec, ni: int, fk: tuple[str, str] | None) -> None:
        ha, hkc, hn = f"t_{ni}", hub.hk_col_name, hub.hub_name
        hke, cm, arms = _col(ha, hkc), dict[str, str](), dict[str, list[str]]()
        pr = {k: i for i, k in enumerate(hub.survivorship_priority)}
        hs = sorted(
            (s for s in sats if s.parent_name == hn and s.sat_kind != "ESAT"),
            key=lambda s: (
                pr.get(f"{s.source_id}:{s.source_table_id}", pr.get(s.source_id, 9999)), s.sat_name
            ),
        )
        pa, sts = f"p_{ni}", cutoff
        onh = f"{hke} = {_col(fk[0], fk[1])}" if fk else ""
        if (is_ih or mode == "CURRENT") and (mt := marts.get(hn)):
            fj("INNER", fq(mt.zone_id, mt.view_name), ha, onh)
            cm, pmap, sts = {c.name: _col(ha, c.name) for c in mt.columns}, {}, None
            pick = [s for s in hs if (need - set(cm)) & _sc(s)]
        else:
            jcte("INNER" if onh else "", ha, hub.zone_id, hn, onh, [hkc], "load_dts ASC")
            if is_asof and (pit := pits.get(hn)):
                _, prhk, pts = resolve_pit_bridge_columns(pit, ir, 255)
                jcte("INNER", pa, pit.zone_id, pit.object_name, f"{_col(pa, prhk)} = {hke}",
                     [prhk], "snapshot_dts DESC", cutoff, "snapshot_dts")
                pmap = {t[0]: t for t in pts}
            else:
                pmap = {}
            pick = [s for i, s in enumerate(hs) if (need & _sc(s)) or (not need and i == 0)]
        for si, sat in enumerate(pick):
            shk, sa, ap = sat.columns[0].name, f"s_{ni}_{si}", sat.applied_dts_col
            pks = [shk, *sat.child_dependent_keys]
            if pt := pmap.get(sat.sat_name):
                phc = _col(pa, pt[1])
                aps = f" AND {_col(sa, ap)} = {_col(pa, pt[3])}" if pt[3] and ap else ""
                jcte(
                    "LEFT", sa, sat.zone_id, sat.sat_name,
                    f"{_col(sa, shk)} = {phc} AND {sa}.load_dts = {_col(pa, pt[2])}"
                    f" AND {_nz(phc)}{aps}",
                    [*pks, "load_dts", *([ap] if ap else [])], "load_dts DESC",
                )
            else:
                tc = _eff(sat)
                od = f"{tc} DESC, load_dts DESC" if sat.is_bitemporal and ap else "load_dts DESC"
                jcte("LEFT", sa, sat.zone_id, sat.sat_name, f"{_col(sa, shk)} = {hke}",
                     pks, od, sts, tc)
            for cn in _sc(sat):
                arms.setdefault(cn, []).append(_col(sa, cn))
        cm |= {
            c: x[0] if len(x) == 1 else f"COALESCE({', '.join(x)})"
            for c, x in arms.items() if c not in cm
        } | {b: _col(ha, b) for b in _bks(hub) if b not in cm}
        if (
            ni == 0 and is_ih and not edges
            and (ts0 := next((s for s in hs if s.is_bitemporal), hs[0] if hs else None))
        ):
            hk, ef = ts0.columns[0].name, _eff(ts0)
            ld = (f"LEAD({ef}) OVER (PARTITION BY {quote_cols([hk, *ts0.child_dependent_keys])}"
                  f" ORDER BY {ef} ASC, load_dts ASC)")
            cte.append(
                f"_cte_iv0 AS (SELECT *, {ef} AS effective_from, {ld} AS effective_to,"
                f" ({ld} IS NULL) AS is_current FROM {fq(ts0.zone_id, ts0.sat_name)}"
                f" WHERE {_nz(_q(hk))})"
            )
            fj("INNER", "_cte_iv0", "iv_0", f"{_col('iv_0', hk)} = {hke}")
            ivs.extend((hke, "iv_0.effective_from"))
            cm |= {x.name: _col("iv_0", x.name) for x in ts0.columns} | {
                c: f"iv_0.{c}" for c in _IV
            }
        bvs(hn, hke, cm, f"h{ni}")
        binds[uri] = (hub, ha, cm)

    anc = nodes[0]
    attach(anc, ahub, 0, None)
    _, aal, _ = binds[anc]
    where.append(_nz(ahk := _col(aal, ahub.hk_col_name)))

    ni, lhks, hhks = 0, [], []
    for ei, (pu, cu, rel, lnk) in enumerate(edges):
        if not (lnk and rel):
            if pu in binds:
                binds.setdefault(cu, binds[pu])
            continue
        bh, ba, _ = binds[pu]
        assert bh is not None
        la, ps = f"l_{ei}", lnk.participants
        lhk = _col(la, lnk.hk_col_name)
        pf = next((p for p in ps if p.hub_name == bh.hub_name), ps[0] if ps else None)
        ffk = pf.fk_col_name if pf else bh.hk_col_name
        jcte("INNER", la, lnk.zone_id, lnk.link_name,
             f"{_col(la, ffk)} = {_col(ba, bh.hk_col_name)}",
             [lnk.hk_col_name], "load_dts DESC", cutoff)
        lcm = {x.name: _col(la, x.name) for x in lnk.columns}
        if (em := ems.get(lnk.link_name)) and (is_ih or mode == "CURRENT"):
            efq, iva = fq(em.zone_id, em.view_name), f"iv_{ei}"
            emc = _col(iva, em.columns[0].name if em.columns else lnk.hk_col_name)
            cf = f" AND {iva}.is_current = TRUE" if mode == "CURRENT" else ""
            fj("INNER", efq, iva, f"{emc} = {lhk}{cf} AND {_nz(emc)}")
            lcm |= {c: f"{iva}.{c}" for c in _IV}
            if is_ih:
                ivs.extend((emc, f"{iva}.effective_from"))
        elif is_asof and (es := next(
            (s for s in sats if s.parent_name == lnk.link_name and s.sat_kind == "ESAT"), None
        )):
            ea, ef, ehk = f"es_{ei}", _eff(es), es.columns[0].name
            jcte("INNER", ea, es.zone_id, es.sat_name, f"{_col(ea, ehk)} = {lhk}",
                 list(es.driving_keys) or [ffk], f"{ef} DESC, load_dts DESC", cutoff, ef, ehk)
        bvs(lnk.link_name, lhk, lcm, f"l{ei}")
        binds[rel.relationship_uri] = (None, la, lcm)
        ch = c2h.get(cu)
        pto = next((
            p for p in ([p for p in ps if p is not pf] or ps)
            if (p.hub_name == ch.hub_name if ch
                else p.hub_name != bh.hub_name and p.hub_name in hubs)
        ), None)
        if pto and (ch := ch or hubs.get(pto.hub_name)):
            ni += 1
            attach(cu, ch, ni, (la, pto.fk_col_name))
            where.append(_nz(chk := _col(binds[cu][1], ch.hk_col_name)))
            if rel_expands(pu, cu, rel):
                lhks.append(lhk)
                hhks.append(chk)

    def pcol(raw: str) -> tuple[str | None, str]:
        ot, cn = raw.rsplit(".", 1) if "." in raw else ("", raw)
        bd = binds.get(ot if ot in binds else own.get(ot.lower(), "")) if ot else None
        for ex in (
            *([bd[2].get(cn, _col(bd[1], cn))] if bd else ()),
            *(b[2][raw] for u in nodes if (b := binds.get(u)) and raw in b[2]),
        ):
            if "(" not in ex and "." in ex:
                a, c = ex.split(".", 1)
                return a.strip('"'), c.strip('"')
        return aal, raw

    if cq.filter_predicates is not None:
        where.append(_pred(cq.filter_predicates, pcol))

    agg_on = any(r.agg_fn != "NONE" for r in reqs)
    gbh = [(binds[gu][1], bh) for x in aggs
           if (gu := x.strip()) in binds and (bh := binds[gu][0]) is not None]
    sels, gbs = [], []
    if reqs:
        unagg = []
        for ra in reqs:
            an = ra.attribute_name
            if not (bd := binds.get(ou := ra.concept_uri.strip())):
                raise cq_err(f"Unresolved '{an}' on '{ou}'.")
            rex = bd[2].get(an, _col(bd[1], an))
            fn = "" if ra.agg_fn == "NONE" else (
                "COUNT(DISTINCT " if ra.agg_fn == "COUNT_DISTINCT" else f"{ra.agg_fn}("
            )
            sels.append(f"{fn}{rex}{')' if fn else ''} AS {_q(an)}")
            if not fn:
                unagg.append(rex)
        if agg_on or aggs:
            gbs = _u([*(_col(ha, col) for ha, bh in gbh for col in _bks(bh)), *unagg])
    else:
        seen: set[str] = set()
        for bd in (binds[u] for u in nodes if u in binds):
            if bh := bd[0]:
                for cn in _bks(bh):
                    if cn in bd[2]:
                        an = cn if cn not in seen else f"{bh.hub_name.removeprefix('hub_')}__{cn}"
                        seen.add(an)
                        sels.append(f"{bd[2][cn]} AS {_q(an)}")
        for bd in (binds.values() if is_ih else ()):
            for cn in _IV:
                if cn in bd[2] and cn not in seen:
                    seen.add(cn)
                    sels.append(f"{bd[2][cn]} AS {cn}")

    grain = (
        _u(ivs) if is_ih and ivs
        else (_u([_col(ha, bh.hk_col_name) for ha, bh in gbh]) or _u(gbs) or ["1"])
        if agg_on or aggs
        else [ahk] if chasm or not hhks else _u([ahk, *lhks, *hhks])
    )
    cp = f"WITH\n{',\n'.join(cte)}\n" if cte else ""
    body = (
        f"\n{'\n'.join(joins)}"
        f"{f'\nWHERE {' AND '.join(where)}' if where else ''}"
        f"{f'\nGROUP BY {', '.join(gbs)}' if gbs else ''}"
    )
    sql = f"{cp}SELECT\n    {',\n    '.join(sels)}{body}"
    _ro(sql)
    gs = ", ".join(f"{e} AS _g{i}" for i, e in enumerate(grain))
    gt = ", ".join(f"_g{i}" for i in range(len(grain)))
    return (
        CqSqlQueryPlan(
            cq_id=cq.cq_id, temporal_mode=mode, sql=sql,
            target_objects=_u(tgts), anchor_grain_cols=_u(_bks(ahub)),
        ),
        f"{cp}SELECT COUNT(*), COUNT(DISTINCT ({gt})) FROM (\nSELECT {gs}{body}\n) AS _cq_g",
        chasm,
    )


def compile_cq_to_sql(
    cq: CompetencyQuestionSpec, ontology: GraphAOntology,
    ir: CertifiedVaultIR, aliases: Mapping[str, str] | None = None,
) -> CqSqlQueryPlan:
    """Compile a CQ into a single-statement read-only DuckDB SELECT."""
    return _compile_plan(cq, ontology, ir, aliases)[0]


def verify_raw_cq_sql_against_grain(
    conn: duckdb.DuckDBPyConnection, sql: str, expected_grain_exprs: Sequence[str],
    *, cq_id: str = "CQ-RAW",
) -> CqExecutionProofResult:
    """Execute raw read-only SQL and detect sentinel leakage or fan-out."""
    csql = re.sub(
        r"(?i)\bREPEAT\(\s*'([^']*)'\s*,\s*(\d+)\s*\)",
        lambda m: f"'{m.group(1) * k}'" if (k := int(m.group(2))) <= 128 else m.group(0),
        sql,
    ).strip()
    _ro(csql)
    gcsv = ", ".join(_q(g) if g.isidentifier() else g for g in expected_grain_exprs)
    gsql = f"SELECT COUNT(*), COUNT(DISTINCT ({gcsv})) FROM ({csql}) AS _cq_sub" if gcsv else None
    return eval_cq_sql(conn, cq_id, csql, gsql)


def execute_and_prove_cq_sql(
    conn: duckdb.DuckDBPyConnection, cq: CompetencyQuestionSpec, ontology: GraphAOntology,
    ir: CertifiedVaultIR, aliases: Mapping[str, str] | None = None,
) -> CqExecutionProofResult:
    """Compile and prove `cq` in DuckDB for zero-sentinel, zero-fanout."""
    try:
        plan, gsql, chasm = _compile_plan(cq, ontology, ir, aliases)
        return eval_cq_sql(conn, cq.cq_id, plan.sql, gsql, chasm)
    except (OpenDVError, ValueError, TypeError) as exc:
        return CqExecutionProofResult(
            cq_id=cq.cq_id, passed=False, sql="", error_message=str(exc)[:500]
        )


__all__ = ["compile_cq_to_sql", "execute_and_prove_cq_sql", "verify_raw_cq_sql_against_grain"]
