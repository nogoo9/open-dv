"""Fail-closed SQL safety guards, splitter, & schema index helpers for query_log_miner.py."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from typing import Final

from sqlglot import exp

from opendv.models._pii_spans import find_pii_spans
from opendv.models.pii_tokenizer import has_redacted_placeholder
from opendv.models.sources import TableProfile

_SHORT_SYN_RE: Final[re.Pattern[str]] = re.compile(r"(?i)^[a-z]{1,2}\d*$")
_SQL_SPLIT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:--|//)[^\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|(;)"
)
_UNSAFE_RAW_SQL_RE: Final[re.Pattern[str]] = re.compile(
    r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`"
    r"|(--|//|/\*|\*/|\b(?:execute\s+immediate|sp_executesql|exec(?:ute)?|prepare|dbms_sql|eval)\b"
    r"|\{[^{}]*\}|%\([A-Za-z0-9_]+\)s|%s)",
    re.IGNORECASE,
)
_FORBIDDEN_AST_TYPES: Final[tuple[type[exp.Expr], ...]] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Merge,
    exp.Into,
    exp.Copy,
    exp.TruncateTable,
    exp.Set,
    exp.Command,
)


def norm_ident(text: str) -> str:
    """Normalize SQL identifier to lowercase underscore form."""
    return re.sub(r"[^a-z0-9]+", "_", text.strip().casefold()).strip("_")


def has_pii(text: str, col: str | None = None) -> bool:
    """Return True if text contains PII spans or redacted placeholder tokens."""
    return bool(
        find_pii_spans(text, col_name=col, include_redacted_leaks=True)
        or has_redacted_placeholder(text)
    )


def extract_role_alias(table_name: str, alias: str) -> str | None:
    """Return semantic role-playing table alias or None for syntactic/short/PII aliases."""
    cln = alias.strip().strip('"`[]')
    if len(cln) < 3 or _SHORT_SYN_RE.fullmatch(cln) or has_pii(cln):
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


def has_unsafe_raw_sql(sql: str) -> bool:
    """Return True if sql contains comments, dynamic SQL keywords, or format placeholders."""
    return any(m.group(1) is not None for m in _UNSAFE_RAW_SQL_RE.finditer(sql))


def is_safe_select_ast(root: exp.Expr) -> bool:
    """Fail-closed guard allowing only comment-free static SELECT/WITH/UNION ASTs."""
    cur: exp.Expr | None = root
    while isinstance(cur, exp.Subquery):
        cur = cur.this
    if not isinstance(cur, (exp.Select, exp.Union)):
        return False
    return not any(
        bool(node.comments) or isinstance(node, _FORBIDDEN_AST_TYPES) for node in root.walk()
    )


def strip_literals_for_mining(root: exp.Expr) -> int:
    """Count PII literals and scrub string or 6+-digit literals from a validated SELECT AST."""
    pii_hits = sum(
        1 for lit in root.find_all(exp.Literal) if (t := str(lit.this or "")) and has_pii(t)
    )
    for lit in list(root.find_all(exp.Literal)):
        vs = str(lit.this or "")
        if lit.is_string or sum(1 for c in vs if c.isdigit()) >= 6:
            lit.replace(exp.var("?"))
    return pii_hits


def split_stmts(script: str) -> list[str]:
    """Split SQL script on semicolons outside literals and comments."""
    stmts, start = [], 0
    for m in _SQL_SPLIT_RE.finditer(script):
        if m.group(1):
            if chunk := script[start : m.start()].strip():
                stmts.append(chunk)
            start = m.end()
    if tail := script[start:].strip():
        stmts.append(tail)
    return stmts


class SchemaIdx:
    """Case-insensitive exact/unqualified table and column lookup index."""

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
        """Resolve an AST table reference uniquely against profiled tables, skipping CTEs."""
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
        """Resolve column name case-insensitively on a resolved TableProfile."""
        return self.cols.get(tbl.table_id, {}).get(cname.strip().casefold())


def cte_names(sel: exp.Select) -> set[str]:
    """Collect in-scope CTE names visible to sel."""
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


def in_scope(node: exp.Expr, root: exp.Select) -> Iterator[exp.Expr]:
    """Walk AST nodes belonging directly to root without descending into nested SELECTs."""
    yield node
    for ch in node.iter_expressions():
        if not (isinstance(ch, exp.Select) and ch is not root):
            yield from in_scope(ch, root)


def iter_eqs(node: exp.Expr) -> Iterator[exp.EQ]:
    """Yield conjunctive equality predicates from a JOIN ON or WHERE clause."""
    if isinstance(node, exp.Paren) and node.this is not None:
        yield from iter_eqs(node.this)
    elif isinstance(node, exp.And):
        for s in (node.left, node.right):
            if s is not None:
                yield from iter_eqs(s)
    elif isinstance(node, exp.EQ):
        yield node


__all__ = [
    "SchemaIdx",
    "cte_names",
    "extract_role_alias",
    "has_pii",
    "has_unsafe_raw_sql",
    "in_scope",
    "is_safe_select_ast",
    "iter_eqs",
    "norm_ident",
    "split_stmts",
    "strip_literals_for_mining",
]
