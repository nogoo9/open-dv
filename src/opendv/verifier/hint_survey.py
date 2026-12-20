"""Deterministic zero-LLM data-driven modeling hint survey (P1-P4)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from typing import Any

import networkx as nx  # type: ignore[import-untyped]

from opendv.models.diagnostics import ClarificationQuestion
from opendv.models.modeling_preferences import ModelingPreferences, TableClusterResult
from opendv.models.ontology import GraphAOntology
from opendv.models.pii_tokenizer import detect_pii_in_column_name
from opendv.models.sources import ColumnProfile, SourceProfile, TableProfile
from opendv.models.vault_ir import DraftVaultIR
from opendv.verifier._hint_survey_helpers import (
    _AUDIT_RE,
    _ESFX,
    _MUT_RE,
    _SFX,
    _Ctx,
    _dedup_overlaps,
    _fk_graph,
    _hid,
    _ov_cols,
    _q,
    _safe,
    _stem,
    _surr,
)


def _edge_fk_cols(g: nx.DiGraph, tid: str) -> set[str]:
    out: set[str] = set()
    for _, _, d in g.out_edges(tid, data=True):
        if "fk_cols" in d:
            out.update(d["fk_cols"])
        elif "fk_col" in d:
            out.add(d["fk_col"])
    return out


def _p1(ctx: _Ctx) -> list[ClarificationQuestion]:
    groups: list[tuple[str, list[str], list[str]]] = []
    seen: set[frozenset[str]] = set()
    if ctx.o is not None:
        for con in ctx.o.concepts:
            tids = sorted({tb.table_id for tb in con.table_bindings if tb.table_id in ctx.t})
            fs = frozenset(tids)
            if len(tids) >= 2 and fs not in seen:
                seen.add(fs)
                groups.append(
                    (_stem(con.concept_name), tids, [b.col_name for b in con.table_bindings])
                )
    if not groups and ctx.ov:
        ug: nx.Graph = nx.Graph()
        ovc: set[str] = set()
        for ov in ctx.ov:
            l_id, r_id = ov.left_table_id, ov.right_table_id
            l_cols = _ov_cols(ov.left_cols, ov.left_col)
            r_cols = _ov_cols(ov.right_cols, ov.right_col)
            lp = all((cl := ctx.c[l_id].get(cn)) is not None and cl.is_pk for cn in l_cols)
            rp = all((cr := ctx.c[r_id].get(cn)) is not None and cr.is_pk for cn in r_cols)
            if ctx.st[l_id] == ctx.st[r_id] or (lp and rp):
                ug.add_edge(l_id, r_id)
                ovc.update(l_cols, r_cols)
        ov_list = sorted(ovc)
        for cs in nx.connected_components(ug):
            comp = sorted(cs)
            fs = frozenset(comp)
            if len(comp) >= 2 and fs not in seen:
                seen.add(fs)
                groups.append((ctx.st[comp[0]], comp, ov_list))
    by_st: dict[str, list[str]] = defaultdict(list)
    for tid in sorted(ctx.t):
        by_st[ctx.st[tid]].append(tid)
    for st, tids in sorted(by_st.items()):
        fs = frozenset(tids)
        if len(tids) >= 2 and not any(fs <= s for s in seen):
            seen.add(fs)
            groups.append((st, tids, []))
    done = {
        sb.table_id for h in (ctx.d.hubs if ctx.d else ())
        if len(h.survivorship_priority) >= 2 for sb in h.source_bindings
    }
    out: list[ClarificationQuestion] = []
    for st, tids, ghints in groups:
        if any(t in done for t in tids):
            continue
        kset: set[str] = set(ghints)
        by_col: dict[str, list[tuple[str, ColumnProfile]]] = defaultdict(list)
        for tid in tids:
            for col in ctx.t[tid].columns:
                if col.is_pk or col.col_name == ctx.n[tid]:
                    kset.add(col.col_name)
                by_col[col.col_name].append((tid, col))
        shared = sorted(
            cn for cn, ents in by_col.items()
            if len({t for t, _ in ents}) >= 2 and cn not in kset
            and not _AUDIT_RE.match(cn) and not any(_surr(c, cn) for _, c in ents)
        )
        if not shared:
            continue
        a, b = tids[0], tids[1]
        m0, m1 = ctx.c[a], ctx.c[b]
        both = [c for c in m0 if c in m1]
        cands = (
            *ghints, ctx.n[a], ctx.n[b],
            *(c for c in both if m0[c].is_pk or m1[c].is_pk),
            *(c for c in both if c.lower().endswith(_SFX) and not _surr(m0[c], c)), *both,
        )
        jk = next((k for k in cands if k and k in m0 and k in m1), None)
        samples: list[str] = []
        if jk and (ra := ctx.r.get(a)) and (rb := ctx.r.get(b)):
            i0 = {str(r[jk]): r for r in ra if r.get(jk) is not None}
            i1 = {str(r[jk]): r for r in rb if r.get(jk) is not None}
            pii_c = {
                cn for cn in shared
                if detect_pii_in_column_name(cn) or any(x.pii_tags for _, x in by_col[cn])
            }
            for kv in sorted(set(i0) & set(i1)):
                for cn in shared:
                    v0, v1 = i0[kv].get(cn), i1[kv].get(cn)
                    if v0 != v1 and len(samples) < 5:
                        sv0, sv1 = _safe(v0, cn in pii_c, cn), _safe(v1, cn in pii_c, cn)
                        samples.append(f"{jk}={kv} {cn}: {ctx.s[a]}={sv0} vs {ctx.s[b]}={sv1}")
        sl = ", ".join(sorted({ctx.s[t] for t in tids}))
        out.append(_q(
            f"Q-P1-{st}-{_hid('|'.join(tids))}", f"hub_{st}", f"Survivorship: {st} ({sl})",
            f"{sl} overlap on [{', '.join(shared)}] for {st}.",
            samples, "survivorship_priority", sl,
        ))
    return out


def _p2(
    ctx: _Ctx,
    g: nx.DiGraph,
    anchor_hub_tables: Collection[str] = (),
    cluster_result: TableClusterResult | None = None,
) -> list[ClarificationQuestion]:
    resolved = {_stem(b.root_hub.removeprefix("hub_")) for b in (ctx.d.bridges if ctx.d else ())}
    nodes = sorted(g.nodes())

    supernodes: set[str] = set(anchor_hub_tables)
    if cluster_result is not None:
        supernodes.update(cluster_result.anchor_hub_tables)
        if cluster_result.anchor_hub_clusters:
            for tid, cid in cluster_result.table_to_cluster.items():
                if cid in cluster_result.anchor_hub_clusters:
                    supernodes.add(tid)

    # Prune outgoing edges from super-nodes in O(1) via subgraph_view so DFS
    # never traverses through an anchor hub while still allowing terminal hits.
    g_search: nx.DiGraph = (
        nx.subgraph_view(g, filter_edge=lambda u, _v: u not in supernodes)
        if supernodes
        else g
    )

    best_by_ch: dict[str, tuple[list[str], list[str]]] = {}
    for root in nodes:
        if ctx.st[root] in resolved or root in supernodes:
            continue
        paths: list[list[str]] = []
        tgts = [n for n in nodes if n != root]
        for p in nx.all_simple_paths(g_search, source=root, target=tgts, cutoff=4):
            if len(p) >= 3:
                paths.append(list(p))
                if len(paths) >= 25:
                    break
        for path in sorted(paths, key=lambda p: (-len(p), p)):
            stems = [ctx.st[n] for n in path]
            ch = " -> ".join(stems)
            if ch not in best_by_ch or path < best_by_ch[ch][0]:
                best_by_ch[ch] = (path, stems)
    return [
        _q(
            f"Q-P2-{stems[0]}-{stems[-1]}-{_hid(ch)}", f"brg_{'_'.join(stems)}",
            f"Bridge ({len(path) - 1} hops): {ch}", f"Materialize {ch} as Z3 brg_*?",
            [ch], "Z3 DraftBridgeSpec", f"Create brg_{'_'.join(stems)}",
        )
        for ch, (path, stems) in best_by_ch.items()
    ]


def _p3(ctx: _Ctx, g: nx.DiGraph) -> list[ClarificationQuestion]:
    sats = ctx.d.satellites if ctx.d else ()
    esats = {s.parent_name for s in sats if s.sat_kind == "ESAT"}
    done = {
        b.table_id for lnk in (ctx.d.links if ctx.d else ())
        if lnk.link_kind == "TRANSACTIONAL" or lnk.link_name in esats for b in lnk.source_bindings
    }
    out: list[ClarificationQuestion] = []
    for tid, tbl in sorted(ctx.t.items()):
        fks = sorted(_edge_fk_cols(g, tid) | {c.col_name for c in tbl.columns if c.fk_ref})
        if tid in done or not fks:
            continue
        has_turn = any(float(v) > 0.0 for v in ctx.tr.get(tid, {}).values())
        mut = [c.col_name for c in tbl.columns if _MUT_RE.match(c.col_name)]
        reass: dict[str, list[str]] = {}
        if rows := ctx.r.get(tid, ()):
            nf = [c for c in tbl.columns if c.col_name not in fks]
            nat = ctx.n[tid]
            oc = next((c.col_name for c in nf if c.is_pk), None) or (
                nat if nat and nat not in fks else next((
                    c.col_name for c in nf
                    if not _AUDIT_RE.match(c.col_name) and c.col_name.lower().endswith(_SFX)
                ), None)
            )
            oc_col = ctx.c[tid].get(oc) if oc else None
            rev_ok = bool(
                oc and oc_col is not None and not oc_col.is_pk
                and (mut or not oc.lower().startswith(ctx.st[tid]))
            )
            for fk in fks if oc else ():
                by_o: dict[str, set[str]] = defaultdict(set)
                by_f: dict[str, set[str]] = defaultdict(set)
                for r in rows:
                    ov, fv = r.get(oc or ""), r.get(fk)
                    if ov is not None and fv is not None:
                        by_o[str(ov)].add(str(fv))
                        if rev_ok:
                            by_f[str(fv)].add(str(ov))
                hits = [f"{oc}={k}->{sorted(v)}" for k, v in sorted(by_o.items()) if len(v) > 1]
                if not hits and rev_ok:
                    hits = [f"{fk}={k}->{sorted(v)}" for k, v in sorted(by_f.items()) if len(v) > 1]
                if hits:
                    reass[fk] = hits[:3]
        if has_turn or mut or reass:
            st, foc = ctx.st[tid], next(iter(reass), fks[0])
            ev = [
                *reass.get(foc, ()), *([f"cols: {', '.join(mut)}"] if mut else ()),
                *(("fk_turnover > 0",) if has_turn else ()),
            ]
            out.append(_q(
                f"Q-P3-{st}-{foc}-{_hid(tid)}", f"lnk_{st}",
                f"Mutability: {tbl.table_name} ({foc})",
                f"{tbl.table_name} ({'; '.join(ev)}). Z2 esat_* or t_lnk_*?",
                ev[:5], "Z2 esat_* vs t_lnk_*", "Attach Z2 esat_*",
            ))
    return out


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _concept_map(ctx: _Ctx) -> dict[str, str]:
    out: dict[str, str] = {}
    if ctx.o is not None:
        for con in ctx.o.concepts:
            slug = _SLUG_RE.sub("_", _stem(con.concept_name)).strip("_")
            if slug:
                for tb in con.table_bindings:
                    out.setdefault(tb.table_id, slug)
    return out


def _p4(
    ctx: _Ctx, g: nx.DiGraph, prefs: ModelingPreferences | None = None
) -> list[ClarificationQuestion]:
    refs = {
        (e.table_id, e.col_name) for e in (ctx.d.column_triage if ctx.d else ())
        if e.disposition == "OMITTED_INTENTIONALLY" or (e.target_ref or "").startswith("ref_")
    }
    bks = {(b.table_id, b.col_name) for h in (ctx.d.hubs if ctx.d else ()) for b in h.business_keys}
    enum_rec = (prefs or ModelingPreferences()).low_cardinality_strategy
    cmap = _concept_map(ctx)
    enum_groups: dict[tuple[str, str], list[tuple[str, TableProfile, ColumnProfile]]] = defaultdict(
        list
    )
    out: list[ClarificationQuestion] = []
    for tid, tbl in sorted(ctx.t.items()):
        st, pks, nat = ctx.st[tid], [c for c in tbl.columns if c.is_pk], ctx.n[tid]
        fkc = _edge_fk_cols(g, tid)
        if len(pks) == 1 and _surr(pks[0], pks[0].col_name) and nat and (tid, nat) not in bks:
            pkc = pks[0].col_name
            out.append(_q(
                f"Q-P4-SURR-{st}-{pkc}-{_hid(tid)}", f"hub_{st}",
                f"Surrogate {pkc} vs {nat} ({tbl.table_name})",
                f"{tbl.table_name}: use {nat} over {pkc}?",
                [], "surrogate_key_strategy", f"Use {nat}",
            ))
        for c in tbl.columns:
            cn = c.col_name
            if (
                (tid, cn) in refs or c.is_pk or c.fk_ref or c.pii_tags or cn in (nat, *fkc)
                or detect_pii_in_column_name(cn) or _AUDIT_RE.match(cn)
                or _surr(c, cn) or c.sql_type.strip().upper() in ("BOOLEAN", "BOOL")
            ):
                continue
            if 2 <= c.distinct_count_est <= 20 and (
                tbl.row_count_est > c.distinct_count_est
                or cn.lower().endswith(_ESFX) or c.format_shape == "CODE_UPPER"
            ):
                enum_groups[(cmap.get(tid, st), cn.lower())].append((tid, tbl, c))
    for (concept_or_stem, _), ents in sorted(enum_groups.items()):
        sent = sorted(ents, key=lambda e: (e[0], e[2].col_name))
        sorted_tids = [tid for tid, _, _ in sent]
        cn = sent[0][2].col_name
        d_vals = [c.distinct_count_est for _, _, c in sent]
        d_lo, d_hi = min(d_vals), max(d_vals)
        d_rng = str(d_lo) if d_lo == d_hi else f"{d_lo}..{d_hi}"
        raw_names = [tbl.table_name for _, tbl, _ in sent]
        lbls = (
            [f"{ctx.s[tid]}:{tbl.table_name}" for tid, tbl, _ in sent]
            if len(set(raw_names)) < len(raw_names)
            else raw_names
        )
        t_names = ", ".join(dict.fromkeys(lbls))
        title = (
            f"Low-card {t_names}.{cn} ({d_rng})"
            if len(sent) == 1
            else f"Low-card {cn} across [{t_names}] ({d_rng})"
        )
        prompt = (
            f"Promote {t_names}.{cn} to Z0 ref_* or Sat?"
            if len(sent) == 1
            else f"Promote {cn} across [{t_names}] (distinct {d_rng}) to Z0 ref_* or Sat?"
        )
        samples = [
            f"{tid} ({tbl.table_name}.{c.col_name}: distinct={c.distinct_count_est})"
            for tid, tbl, c in sent
        ]
        out.append(_q(
            f"Q-P4-ENUM-{concept_or_stem}-{cn}-{_hid(','.join(sorted_tids))}", f"ref_{cn}",
            title, prompt, samples, "low_cardinality_strategy", enum_rec,
        ))
    return out


def survey_modeling_hints(
    profiles: Sequence[SourceProfile],
    ontology: GraphAOntology | None = None,
    source_rows_by_table: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    draft_ir: DraftVaultIR | None = None,
    answered_question_ids: Collection[str] | None = None,
    *,
    fk_turnover_by_table: Mapping[str, Mapping[str, float]] | None = None,
    modeling_preferences: ModelingPreferences | None = None,
    max_questions: int | None = 5,
    offset: int = 0,
    anchor_hub_tables: Collection[str] = (),
    cluster_result: TableClusterResult | None = None,
) -> tuple[list[ClarificationQuestion], dict[str, int]]:
    """Deterministically survey P1-P4 ambiguities and return paginated questions."""
    tbls = {t.table_id: t for p in profiles for t in p.tables}
    srcs = {t.table_id: p.source_id for p in profiles for t in p.tables}
    cols = {tid: {c.col_name: c for c in t.columns} for tid, t in tbls.items()}
    stems = {tid: _stem(t.table_name, srcs[tid]) for tid, t in tbls.items()}
    nats = {tid: t.best_non_surrogate_bk_candidate_col for tid, t in tbls.items()}
    ovs = _dedup_overlaps(profiles, tbls)
    ctx = _Ctx(
        tbls, srcs, cols, stems, nats, ovs,
        source_rows_by_table or {}, fk_turnover_by_table or {}, ontology, draft_ir,
    )
    ans, fg = set(answered_question_ids or ()), _fk_graph(ctx)
    p1, p2, p3 = (
        sorted((q for q in qs if q.question_id not in ans), key=lambda q: q.question_id)
        for qs in (_p1(ctx), _p2(ctx, fg, anchor_hub_tables, cluster_result), _p3(ctx, fg))
    )
    p4 = sorted(
        (q for q in _p4(ctx, fg, modeling_preferences) if q.question_id not in ans),
        key=lambda q: (0 if q.question_id.startswith("Q-P4-SURR-") else 1, q.question_id),
    )
    cands = [*p1, *p2, *p3, *p4]
    total, off = len(cands), max(0, offset)
    ret = cands[off:] if not max_questions else cands[off : off + max_questions]
    return ret, {
        "total_candidates": total, "returned_count": len(ret), "offset": off,
        "remaining_count": max(0, total - off - len(ret)),
        "P1": len(p1), "P2": len(p2), "P3": len(p3), "P4": len(p4),
    }


__all__ = ["survey_modeling_hints"]
