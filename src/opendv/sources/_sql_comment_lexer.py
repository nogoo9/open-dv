"""Linear O(N) character-index SQL lexer for COMMENT ON sidecar scripts (zero regex ReDoS)."""

from __future__ import annotations

from typing import Final

_E_ESC_MAP: Final[dict[str, str]] = {"n": "\n", "t": "\t", "r": "\r"}
_Q_CLOSE_MAP: Final[dict[str, str]] = {"[": "]", "{": "}", "(": ")", "<": ">"}
_SQL_KW: Final[frozenset[str]] = frozenset(
    {"COMMENT", "ON", "TABLE", "VIEW", "MATERIALIZED", "COLUMN", "IS", "NULL"}
)


def _scan_doubled_delim(sql: str, start: int, quote: str) -> tuple[str | None, int]:
    """Scan a `'...'`, `\"...\"`, or `` `...` `` literal with doubled-quote escapes in O(N)."""
    n = len(sql)
    j = start
    buf: list[str] = []
    while j < n:
        pos = sql.find(quote, j)
        if pos < 0:
            return None, n
        buf.append(sql[j:pos])
        if pos + 1 < n and sql[pos + 1] == quote:
            buf.append(quote)
            j = pos + 2
        else:
            return "".join(buf), pos + 1
    return None, n


def _scan_pg_escape_string(sql: str, start: int) -> tuple[str | None, int]:
    """Scan a PostgreSQL ``E'...'`` string literal with backslash and ``''`` escapes in O(N)."""
    n = len(sql)
    j = start
    buf: list[str] = []
    while j < n:
        ch = sql[j]
        if ch == "\\" and j + 1 < n:
            nxt = sql[j + 1]
            buf.append(_E_ESC_MAP.get(nxt, nxt))
            j += 2
        elif ch == "'":
            if j + 1 < n and sql[j + 1] == "'":
                buf.append("'")
                j += 2
            else:
                return "".join(buf), j + 1
        else:
            buf.append(ch)
            j += 1
    return None, n


def _match_dollar_tag(sql: str, i: int) -> str | None:
    """Return ``$$`` or ``$tag$`` opening delimiter at ``i``, or ``None`` if not a dollar tag."""
    n = len(sql)
    if i + 1 >= n or sql[i] != "$":
        return None
    if sql[i + 1] == "$":
        return "$$"
    first = sql[i + 1]
    if not (first.isalpha() or first == "_"):
        return None
    j = i + 2
    while j < n and (sql[j].isalnum() or sql[j] == "_"):
        j += 1
    if j < n and sql[j] == "$":
        return sql[i : j + 1]
    return None


def lex_sql_comment_statements(sql: str) -> list[list[tuple[str, str]]]:
    """Tokenize SQL COMMENT scripts into statements in strictly linear O(N) time without regexes."""
    stmts: list[list[tuple[str, str]]] = [[]]
    n = len(sql)
    i = 0
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            nl = sql.find("\n", i + 2)
            i = n if nl < 0 else nl + 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if ch == ";" :
            if stmts[-1]:
                stmts.append([])
            i += 1
            continue
        if ch == ".":
            stmts[-1].append((".", "."))
            i += 1
            continue
        if ch == "$" and (dtag := _match_dollar_tag(sql, i)) is not None:
            body_start = i + len(dtag)
            close = sql.find(dtag, body_start)
            if close < 0:
                break
            stmts[-1].append(("S", sql[body_start:close]))
            i = close + len(dtag)
            continue
        if (
            ch in ("q", "Q")
            and i + 2 < n
            and sql[i + 1] == "'"
            and not sql[i + 2].isspace()
        ):
            open_d = sql[i + 2]
            close_seq = _Q_CLOSE_MAP.get(open_d, open_d) + "'"
            close = sql.find(close_seq, i + 3)
            if close < 0:
                break
            stmts[-1].append(("S", sql[i + 3 : close]))
            i = close + 2
            continue
        if ch in ("e", "E") and i + 1 < n and sql[i + 1] == "'":
            val, i = _scan_pg_escape_string(sql, i + 2)
            if val is not None:
                stmts[-1].append(("S", val))
            continue
        if ch in ("n", "N") and i + 1 < n and sql[i + 1] == "'":
            val, i = _scan_doubled_delim(sql, i + 2, "'")
            if val is not None:
                stmts[-1].append(("S", val))
            continue
        if ch == "'":
            val, i = _scan_doubled_delim(sql, i + 1, "'")
            if val is not None:
                stmts[-1].append(("S", val))
            continue
        if ch in ('"', "`"):
            val, i = _scan_doubled_delim(sql, i + 1, ch)
            if val is not None:
                stmts[-1].append(("I", val))
            continue
        if ch == "[":
            end = sql.find("]", i + 1)
            if end < 0:
                break
            stmts[-1].append(("I", sql[i + 1 : end]))
            i = end + 1
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] in "_$#"):
                j += 1
            word = sql[i:j]
            upper = word.upper()
            stmts[-1].append(("W", upper if upper in _SQL_KW else word))
            i = j
            continue
        stmts[-1].append(("O", ch))
        i += 1
    return stmts


__all__ = ["lex_sql_comment_statements"]
