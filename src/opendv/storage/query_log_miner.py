"""Dialect-tolerant sqlglot AST miner for read-only SQL query logs with Layer-1 PII scrubbing."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from typing import Any, Final, Literal

from pydantic import Field
from sqlglot import ErrorLevel, exp, parse
from sqlglot.errors import ParseError, TokenError

from opendv.models._pii_spans import find_pii_spans
from opendv.models.diagnostics import StrictModel
from opendv.models.grounding_ext import CatalogDescriptionBundle, RawDescriptionEntry
from opendv.models.json_hasher import sha256_jcs
from opendv.models.pii_tokenizer import has_redacted_placeholder, strip_pii_spans
from opendv.models.sources import (
    QueryLogDerivedMetricHint,
    QueryLogJoinHint,
    QueryLogSurvivorshipHint,
    SourceProfile,
    TableProfile,
)

DEFAULT_DIALECT_FALLBACKS: Final[tuple[str | None, ...]] = (
    None, "snowflake", "postgres", "oracle", "tsql", "duckdb",
)
_TRIVIAL_ALIAS_RE: Final[re.Pattern[str]] = re.compile(r"(?i)^(?:c|col|f|fld)_?\d+$")
_SHORT_SYN_RE: Final[re.Pattern[str]] = re.compile(r"(?i)^[a-z]{1,2}\d*$")
_SQL_SPLIT_RE: Final[re.Pattern[str]] = re.compile(
    r"--[^\n]*|/\*[\s\S]*?\*/|'(?:\\.|''|[^'\\])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|(;)"
)

_Inst = tuple[str, TableProfile, str | None]
_ResCol = tuple[str, TableProfile, str | None, str]
_JoinKey = tuple[str, tuple[str, ...], str, tuple[str, ...], str, str | None, str | None]
_SJoinKey = tuple[str, str, str, str, str | None, str, str | None]
_MetKey = tuple[str, Literal["case_when", "arithmetic"], tuple[str, ...], str]


class QueryLogMineResult(StrictModel):
    """Mined join, alias, survivorship, metric hints & PII counters."""

    join_hints: list[QueryLogJoinHint] = Field(default_factory=list)
    alias_descriptions: list[RawDescriptionEntry] = Field(default_factory=list)
    survivorship_hints: list[QueryLogSurvivorshipHint] = Field(default_factory=list)
    derived_metric_hints: list[QueryLogDerivedMetricHint] = Field(default_factory=list)
    parsed_query_count: int = Field(0, ge=0)
    skipped_query_count: int = Field(0, ge=0)
    pii_literals_scrubbed: int = Field(0, ge=0)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.strip().casefold()).strip("_")


def _has_pii(text: str, col: str | None = None) -> bool:
    return bool(
        find_pii_spans(text, col_name=col, include_redacted_leaks=True)
        or has_redacted_placeholder(text)
    )


def _extract_role_alias(table_name: str, alias: str) -> str | None:
    cln = alias.strip().strip('"`[]')
    if len(cln) < 3 or _SHORT_SYN_RE.fullmatch(cln) or _has_pii(cln):
        return None
    al = cln.casefold()
    unq = table_name.rsplit(".", 1)[-1].strip().casefold()
    toks = [t for t in re.split(r"[^a-z0-9]+", unq) if t]
    sing = (
        unq[:-3] + "y"
        if unq.endswith("ies") and len(unq) > 3
        else (unq[:-1] if unq.endswith("s") and len(unq) > 2 else unq)
    )
    if al in {unq, sing, "".join(t[0] for t in toks), *toks}:
        return None
    if len(al) <= 3:
        alnum = re.sub(r"[^a-z0-9]", "", unq)
        it = iter(alnum)
        if alnum.startswith(al) or any(t.startswith(al) for t in toks) or all(c in it for c in al):
            return None
    return cln


def _split_stmts(script: str) -> list[str]:
    stmts, start = [], 0
    for m in _SQL_SPLIT_RE.finditer(script):
        if m.group(1):
            if chunk := script[start : m.start()].strip():
                stmts.append(chunk)
            start = m.end()
    if tail := script[start:].strip():
        stmts.append(tail)
    return stmts


class _SchemaIdx:
    def __init__(self, tables: Sequence[TableProfile]) -> None:
        self.exact: dict[str, dict[str, TableProfile]] = defaultdict(dict)
        self.unqual: dict[str, dict[str, TableProfile]] = defaultdict(dict)
        self.cols: dict[str, dict[str, str]] = {}
        for t in tables:
            tn = t.table_name.strip()
            for k in {t.table_id.casefold(), tn.casefold()}:
                self.exact[k][t.table_id] = t
            self.unqual[tn.rsplit(".", 1)[-1].strip().casefold()][t.table_id] = t
            self.cols[t.table_id] = {c.col_name.casefold(): c.col_name for c in t.columns}

    def resolve_table(self, tbl: exp.Table, ctes: set[str]) -> TableProfile | None:
        name = tbl.name.strip()
        if not name:
            return None
        db, cat = (tbl.db or "").strip(), (tbl.catalog or "").strip()
        if not db and not cat and name.casefold() in ctes:
            return None
        for cand in (f"{cat}.{db}.{name}", f"{db}.{name}", name):
            if not cand.startswith(".") and (m := self.exact.get(cand.casefold())):
                return next(iter(m.values())) if len(m) == 1 else None
        u = self.unqual.get(name.casefold(), {})
        return next(iter(u.values())) if len(u) == 1 else None

    def resolve_col(self, tbl: TableProfile, cname: str) -> str | None:
        return self.cols.get(tbl.table_id, {}).get(cname.strip().casefold())


def _cte_names(sel: exp.Select) -> set[str]:
    ctes: set[str] = set()
    cur: exp.Expr | None = sel
    while cur is not None:
        p = cur.parent
        w = cur.args.get("with_") if isinstance(cur, exp.Select) else None
        if isinstance(w, exp.With):
            ctes.update(
                c.alias_or_name.strip().casefold() for c in w.expressions if c.alias_or_name
            )
        if isinstance(cur, exp.CTE) and isinstance(p, exp.With):
            own = cur.alias_or_name.strip().casefold() if cur.alias_or_name else ""
            ctes.update(
                sn for s in p.expressions
                if (sn := s.alias_or_name.strip().casefold() if s.alias_or_name else "")
                and sn != own
            )
        cur = p
    return ctes


def _in_scope(node: exp.Expr, root: exp.Select) -> Iterator[exp.Expr]:
    yield node
    for ch in node.iter_expressions():
        if not (isinstance(ch, exp.Select) and ch is not root):
            yield from _in_scope(ch, root)


def _iter_eqs(node: exp.Expr) -> Iterator[exp.EQ]:
    if isinstance(node, exp.Paren) and node.this is not None:
        yield from _iter_eqs(node.this)
    elif isinstance(node, exp.And):
        for s in (node.left, node.right):
            if s is not None:
                yield from _iter_eqs(s)
    elif isinstance(node, exp.EQ):
        yield node


def _sanitize_formula(expr: exp.Expr, dialect: str | None) -> str:
    cloned = expr.copy()
    for lit in list(cloned.find_all(exp.Literal)):
        vs = str(lit.this or "")
        if lit.is_string or sum(1 for c in vs if c.isdigit()) >= 6:
            lit.replace(exp.var("?"))
    sql_t = cloned.sql(dialect=dialect) if dialect else cloned.sql()
    return strip_pii_spans(sql_t, strip_placeholders=True).strip()[:256].strip()


def _res_col(
    col_e: exp.Column, by_ref: dict[str, _Inst], bound: Sequence[_Inst], idx: _SchemaIdx
) -> _ResCol | None:
    if not (cname := col_e.name.strip()):
        return None
    if tq := (col_e.table.strip().casefold() if col_e.table else ""):
        h = by_ref.get(tq)
        return (h[0], h[1], h[2], rc) if h and (rc := idx.resolve_col(h[1], cname)) else None
    m = [(i, tp, r, rc) for i, tp, r in bound if (rc := idx.resolve_col(tp, cname))]
    return m[0] if len(m) == 1 else None


def _process_select(
    sel: exp.Select,
    idx: _SchemaIdx,
    dialect: str | None,
    j_acc: dict[_JoinKey, int],
    a_acc: dict[tuple[str, str], list[str]],
    s_acc: dict[tuple[str | None, tuple[str, ...]], int],
    m_acc: dict[_MetKey, int],
) -> int:
    pii_hits, ctes = 0, _cte_names(sel)
    by_ref: dict[str, _Inst] = {}
    bound: list[_Inst] = []

    def _bind(te: exp.Table) -> str | None:
        nonlocal pii_hits
        if (tp := idx.resolve_table(te, ctes)) is None:
            return None
        ral = te.alias.strip() if te.alias else ""
        if ral and _has_pii(ral):
            pii_hits += 1
        role = _extract_role_alias(tp.table_name, ral) if ral else None
        key = (ral or te.name).strip().casefold()
        iid = f"{tp.table_id}::{key}"
        rec: _Inst = (iid, tp, role)
        bound.append(rec)
        by_ref[key] = rec
        if not ral:
            by_ref.setdefault(tp.table_name.casefold(), rec)
        return iid

    from_iid = (
        _bind(fx.this)
        if isinstance(fx := sel.args.get("from_"), exp.From) and isinstance(fx.this, exp.Table)
        else None
    )
    j_recs = [
        (j, _bind(j.this) if isinstance(j.this, exp.Table) else None)
        for j in (sel.args.get("joins") or ()) if isinstance(j, exp.Join)
    ]
    joined_iids = {ji for _, ji in j_recs if ji is not None and ji != from_iid}
    sel_joins: dict[_SJoinKey, list[tuple[str, str]]] = defaultdict(list)

    def _r(c: exp.Column) -> _ResCol | None:
        return _res_col(c, by_ref, bound, idx)

    def _collect(root_ex: exp.Expr, jk: str, j_iid: str | None) -> None:
        for eq in _iter_eqs(root_ex):
            if not (isinstance(eq.left, exp.Column) and isinstance(eq.right, exp.Column)):
                continue
            if not (e1 := _r(eq.left)) or not (e2 := _r(eq.right)) or e1[0] == e2[0]:
                continue
            if j_iid is not None:
                lep, rep = (e2, e1) if e1[0] == j_iid else (e1, e2)
                keep_l = not (lep[0] in joined_iids and lep[1].table_id != rep[1].table_id)
                lr = lep[2] if keep_l else None
            else:
                k1 = (e1[1].table_id, e1[2] or "", e1[3])
                k2 = (e2[1].table_id, e2[2] or "", e2[3])
                lep, rep = (e1, e2) if k1 <= k2 else (e2, e1)
                lr = lep[2]
            jkey = (lep[0], rep[0], jk, lep[1].table_id, lr, rep[1].table_id, rep[2])
            if (pair := (lep[3], rep[3])) not in (ps := sel_joins[jkey]):
                ps.append(pair)

    for j, jiid in j_recs:
        if isinstance(ox := j.args.get("on"), exp.Expr):
            sd = (j.side or "").upper()
            _collect(ox, sd if sd in ("LEFT", "RIGHT", "FULL") else "INNER", jiid or "")
    if isinstance(wx := sel.args.get("where"), exp.Where) and isinstance(wx.this, exp.Expr):
        _collect(wx.this, "INNER", None)

    for (_, _, jk, lt_id, lr, rt_id, rr), ps in sel_joins.items():
        j_acc[(lt_id, tuple(p[0] for p in ps), rt_id, tuple(p[1] for p in ps), jk, lr, rr)] += 1

    for proj in sel.expressions:
        body = proj.this if isinstance(proj, exp.Alias) and proj.this is not None else proj
        b_rc = _r(body) if isinstance(body, exp.Column) else None
        al_txt, tainted = None, False
        if isinstance(proj, exp.Alias) and (ral := proj.alias.strip()):
            chint = (
                b_rc[3] if b_rc else (body.name.strip() if isinstance(body, exp.Column) else None)
            )
            if _has_pii(ral, chint):
                pii_hits += 1
                tainted = True
            else:
                al_txt = ral

        srefs: set[str] = set()
        has_case = has_arith = False
        for sub in _in_scope(body, sel):
            if isinstance(sub, exp.Coalesce):
                refs = list(dict.fromkeys(
                    f"{rc[1].table_id}.{rc[3]}"
                    for a in (sub.this, *sub.expressions)
                    if isinstance(a, exp.Column) and (rc := _r(a))
                ))
                if len(refs) >= 2:
                    s_acc[(al_txt if (sub is body and not tainted) else None, tuple(refs))] += 1
            elif isinstance(sub, exp.Case):
                has_case = True
            elif isinstance(sub, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
                has_arith = True
            elif isinstance(sub, exp.Column) and (rc := _r(sub)):
                srefs.add(f"{rc[1].table_id}.{rc[3]}")

        if tainted or not al_txt:
            continue
        if isinstance(body, exp.Column):
            if (
                b_rc and _norm(al_txt) != _norm(b_rc[3])
                and not _TRIVIAL_ALIAS_RE.fullmatch(al_txt)
                and al_txt not in (bkt := a_acc[(b_rc[1].table_id, b_rc[3])])
            ):
                bkt.append(al_txt)
        elif (
            srefs and (has_case or has_arith) and (fm := _sanitize_formula(body, dialect))
            and not has_redacted_placeholder(fm)
        ):
            kind: Literal["case_when", "arithmetic"] = "case_when" if has_case else "arithmetic"
            m_acc[(al_txt, kind, tuple(sorted(srefs)), fm)] += 1
    return pii_hits


def mine_sql_query_logs(
    sql_inputs: Sequence[str] | str,
    tables: Sequence[TableProfile],
    *,
    source_id: str = "src",
    dialect: str | None = None,
) -> QueryLogMineResult:
    """Walk multi-dialect sqlglot ASTs to extract join, alias, survivorship, & metric hints."""
    entries = [sql_inputs] if isinstance(sql_inputs, str) else list(sql_inputs)
    stmts = [s for e in entries if e and e.strip() for s in _split_stmts(e)]
    dialects = list(dict.fromkeys([dialect, *DEFAULT_DIALECT_FALLBACKS]))
    idx = _SchemaIdx(tables)

    j_acc: dict[_JoinKey, int] = defaultdict(int)
    a_acc: dict[tuple[str, str], list[str]] = defaultdict(list)
    s_acc: dict[tuple[str | None, tuple[str, ...]], int] = defaultdict(int)
    m_acc: dict[_MetKey, int] = defaultdict(int)
    parsed = skipped = pii = 0

    for sql in stmts:
        valid: list[exp.Expr] = []
        used_d: str | None = dialect
        for d in dialects:
            try:
                nodes = parse(sql, read=d, error_level=ErrorLevel.RAISE)
            except (ParseError, TokenError, ValueError):
                continue
            if exprs := [n for n in nodes if n is not None and not isinstance(n, exp.Command)]:
                valid, used_d = exprs, d
                break
        if not valid:
            skipped += 1
            continue
        parsed += 1
        for st in valid:
            pii += sum(
                1 for lit in st.find_all(exp.Literal) if (t := str(lit.this or "")) and _has_pii(t)
            ) + sum(
                _process_select(sel, idx, used_d, j_acc, a_acc, s_acc, m_acc)
                for sel in st.find_all(exp.Select)
            )

    return QueryLogMineResult(
        join_hints=[
            QueryLogJoinHint(
                left_table_id=lt, left_cols=list(lc), right_table_id=rt, right_cols=list(rc),
                join_kind=jk, left_role_alias=lr, right_role_alias=rr, occurrence_count=cnt,
            ) for (lt, lc, rt, rc, jk, lr, rr), cnt in sorted(j_acc.items())
        ],
        alias_descriptions=[
            RawDescriptionEntry(
                source_id=source_id, table_id=tid, column_name=cn,
                raw_text=" | ".join(vals)[:512].strip(), origin="query_log_alias",
                origin_locator=f"query_log:{source_id}", pii_spans_stripped=0,
            ) for (tid, cn), vals in sorted(a_acc.items()) if vals
        ],
        survivorship_hints=[
            QueryLogSurvivorshipHint(
                target_alias=ta, ordered_column_refs=list(r), occurrence_count=c
            ) for (ta, r), c in sorted(s_acc.items(), key=lambda x: (x[0][0] or "", x[0][1]))
        ],
        derived_metric_hints=[
            QueryLogDerivedMetricHint(
                metric_alias=ma, expression_kind=ek, source_column_refs=list(r),
                sanitized_formula=fm, occurrence_count=cnt,
            ) for (ma, ek, r, fm), cnt in sorted(m_acc.items())
        ],
        parsed_query_count=parsed, skipped_query_count=skipped, pii_literals_scrubbed=pii,
    )


def _hk(x: Any) -> Any:
    if isinstance(x, QueryLogJoinHint):
        return (
            x.left_table_id, tuple(x.left_cols), x.right_table_id, tuple(x.right_cols),
            x.join_kind, x.left_role_alias or "", x.right_role_alias or "",
        )
    if isinstance(x, QueryLogSurvivorshipHint):
        return (x.target_alias or "", tuple(x.ordered_column_refs))
    return (x.metric_alias, x.expression_kind, tuple(x.source_column_refs), x.sanitized_formula)


def _merge_occ(old: Sequence[Any], new: Sequence[Any]) -> list[Any]:
    m: dict[Any, Any] = {}
    for x in (*old, *new):
        k = _hk(x)
        m[k] = (
            m[k].model_copy(update={"occurrence_count": m[k].occurrence_count + x.occurrence_count})
            if k in m else x
        )
    return [m[k] for k in sorted(m)]


def apply_query_log_hints(
    profile: SourceProfile,
    sql_inputs: Sequence[str] | str,
    *,
    catalog_bundle: CatalogDescriptionBundle | None = None,
    dialect: str | None = None,
) -> tuple[SourceProfile, CatalogDescriptionBundle | None, QueryLogMineResult]:
    """Mine SQL query logs and merge hints/aliases onto SourceProfile & CatalogDescriptionBundle."""
    mined = mine_sql_query_logs(
        sql_inputs, profile.tables, source_id=profile.source_id, dialect=dialect
    )
    up_prof = profile.model_copy(
        update={
            "query_log_join_hints": _merge_occ(profile.query_log_join_hints, mined.join_hints),
            "query_log_survivorship_hints": _merge_occ(
                profile.query_log_survivorship_hints, mined.survivorship_hints
            ),
            "query_log_derived_metrics": _merge_occ(
                profile.query_log_derived_metrics, mined.derived_metric_hints
            ),
        }
    )

    up_bundle = catalog_bundle
    if mined.alias_descriptions:
        base = catalog_bundle.entries if catalog_bundle else ()
        dedup = {
            (e.table_id, e.column_name, e.origin, e.origin_locator): e
            for e in (*base, *mined.alias_descriptions)
        }
        entries = sorted(
            dedup.values(),
            key=lambda e: (e.table_id, e.column_name or "", e.origin, e.origin_locator),
        )
        rep = catalog_bundle.sidecar_report if catalog_bundle else None
        up_bundle = CatalogDescriptionBundle(
            schema_version=1,
            bundle_sha256=sha256_jcs({
                "entries": [e.model_dump(mode="json") for e in entries],
                "sidecar_report": rep.model_dump(mode="json") if rep else None,
            }),
            entries=entries, sidecar_report=rep,
        )
    return up_prof, up_bundle, mined


__all__ = [
    "DEFAULT_DIALECT_FALLBACKS", "QueryLogMineResult",
    "apply_query_log_hints", "mine_sql_query_logs",
]
