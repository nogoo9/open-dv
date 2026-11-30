"""MCP URI userinfo and nested secret redaction helpers."""

from __future__ import annotations

import re
from typing import Any

from opendv.models.sources import ConnectorConfigPayload, SourceSummary

SECRET_KEY_RE = re.compile(
    r"(?:token|secret|password|passphrase|api[_-]?key|credential|auth|private_key)",
    re.IGNORECASE,
)
_MCP_SQL_KEYS = frozenset(
    {"sql", "query", "query_params", "params", "arguments", "raw_args", "raw_sql", "raw_response"}
)
_URI_DELIMS = frozenset("\"'<>{}(),;")
_CONTEXTUAL_DELIMS = frozenset("|&`")
_PROSE_KEYWORDS = frozenset({"and", "or", "see", "mail", "to", "from"})
_SCHEME_CONT = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+.-")
_IPV6_CHARS = frozenset("0123456789abcdefABCDEF:.")


def _find_scheme_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    pos = prev_end = 0
    while (idx := text.find("://", pos)) != -1:
        start = idx
        while start > prev_end and text[start - 1] in _SCHEME_CONT:
            start -= 1
        while start < idx and not text[start].isalpha():
            start += 1
        if start < idx:
            spans.append((start, idx + 3))
            prev_end = idx + 3
        pos = idx + 3
    return spans


def _has_port_or_ipv6(host_port: str) -> bool:
    if host_port.startswith("["):
        return True
    host, sep, port = host_port.partition(":")
    return bool(sep and host and port)


def _is_tcp_host_port(host_port: str) -> bool:
    host, sep, port = host_port.partition(":")
    return bool(
        sep
        and host
        and port.isascii()
        and port.isdigit()
        and len(port) <= 5
        and 1 <= int(port) <= 65535
    )


def _has_cred_colon_seg(seg: str, *, allow_numeric: bool = False) -> bool:
    return (
        ":" in seg
        and seg != ":"
        and not seg.startswith("[")
        and (allow_numeric or not (seg.startswith(":") and seg[1:].isdigit()))
    )


def _has_cred_target(
    uri_or_path: str, start: int, limit: int, *, allow_amp_kv: bool
) -> tuple[bool, int]:
    """Return (True, at_pos) if @host(/|?|#|:port|[ipv6]) or @host&k=v follows before ws/delims."""
    j = start
    while j < limit:
        cj = uri_or_path[j]
        if cj == "@":
            k = j + 1
            bdepth = 0
            seen_dot = False
            while k < limit:
                ck = uri_or_path[k]
                if ck.isspace() or ck in _URI_DELIMS:
                    break
                if ck in ("/", "?", "#") and k > j + 1:
                    return True, j
                if ck == "[" and k == j + 1:
                    bdepth = 1
                elif ck == "]" and bdepth > 0:
                    bdepth = 0
                    inner = uri_or_path[j + 2 : k]
                    next_ch = uri_or_path[k + 1] if k + 1 < limit else ""
                    if (
                        ":" in inner
                        and all(c in _IPV6_CHARS for c in inner)
                        and (
                            not next_ch
                            or next_ch.isspace()
                            or next_ch in _URI_DELIMS
                            or next_ch in _CONTEXTUAL_DELIMS
                            or next_ch in ("/", "?", "#")
                        )
                    ):
                        return True, j
                elif ck == ":" and bdepth == 0 and k > j + 1:
                    p_start = k + 1
                    p_end = p_start
                    all_digits = True
                    while p_end < limit:
                        cp = uri_or_path[p_end]
                        if (
                            cp.isspace()
                            or cp in _URI_DELIMS
                            or cp in _CONTEXTUAL_DELIMS
                            or cp in ("/", "?", "#", "@")
                        ):
                            break
                        if not (cp.isascii() and cp.isdigit()):
                            all_digits = False
                        p_end += 1
                    if (
                        all_digits
                        and 0 < p_end - p_start <= 5
                        and 1 <= int(uri_or_path[p_start:p_end]) <= 65535
                        and (p_end == limit or uri_or_path[p_end] != "@")
                    ):
                        return True, j
                    if p_end < limit and uri_or_path[p_end] in ("/", "?", "#"):
                        return True, j
                    break
                elif ck in _CONTEXTUAL_DELIMS:
                    if allow_amp_kv and ck == "&" and k > j + 1 and not seen_dot:
                        m = k + 1
                        while m < limit:
                            cm = uri_or_path[m]
                            if cm == "=":
                                return True, j
                            if cm.isspace() or cm in _URI_DELIMS or cm in ("/", "?", "#", "@"):
                                break
                            m += 1
                    break
                elif ck == "@":
                    break
                elif ck == "." and bdepth == 0:
                    seen_dot = True
                k += 1
            return False, j
        if cj.isspace() or cj in _URI_DELIMS or cj in ("/", "?", "#"):
            return False, j
        j += 1
    return False, j


def _find_userinfo_end(span: str, term: str) -> int | None:
    if not span or span[0].isspace():
        return None
    n, i = len(span), 0
    prev_segs: list[str] = []
    while i < n:
        if span[i].isspace():
            i += 1
            continue
        seg_start = i
        while i < n and not span[i].isspace():
            i += 1
        seg = span[seg_start:i]
        if "@" in seg:
            at_idx = span.rfind("@", seg_start, i)
            host_port = span[at_idx + 1 : i]
            if not host_port:
                return None
            seg_idx = len(prev_segs)
            if seg_idx == 0:
                return at_idx if at_idx > 0 else None
            if seg.startswith("[") or any(s.startswith("[") for s in prev_segs[1:]):
                return None
            seg_0 = prev_segs[0]
            host = host_port.partition(":")[0]
            has_cred_colon = (
                _has_cred_colon_seg(seg_0)
                or any(
                    _has_cred_colon_seg(
                        s, allow_numeric=("." not in host or span[at_idx - 1].isspace())
                    )
                    for s in prev_segs[1:]
                )
                or (":" in span[seg_start:at_idx])
            )
            if _is_tcp_host_port(seg_0) and (
                "\n" in span[:seg_start]
                or "\r" in span[:seg_start]
                or ("\t" in span[:seg_start] and "." in host)
                or ("." in host and (term in ("?", "#") or _has_port_or_ipv6(host_port)))
            ):
                return None
            if seg_idx == 1:
                if span[at_idx - 1].isspace() or (
                    has_cred_colon and (bool(term) or _has_port_or_ipv6(host_port))
                ):
                    return at_idx
                return None
            if (
                (bool(term) or _has_port_or_ipv6(host_port) or span[at_idx - 1].isspace())
                and has_cred_colon
                and not (
                    "." in host
                    and any(s.lower() in _PROSE_KEYWORDS for s in prev_segs[1:])
                )
            ):
                return at_idx
            return None
        prev_segs.append(seg)
    return None


def _redact_uri_userinfo(uri_or_path: str) -> str:
    if "://" not in uri_or_path or "@" not in uri_or_path:
        return uri_or_path
    spans = _find_scheme_spans(uri_or_path)
    if not spans:
        return uri_or_path
    out: list[str] = []
    cursor, n = 0, len(uri_or_path)
    for idx, (_, auth_start) in enumerate(spans):
        limit = spans[idx + 1][0] if idx + 1 < len(spans) else n
        bracket_depth, ipv6_depth, term, span_end = 0, 0, "", limit
        seen_at = False
        first_colon = -1
        colon_rest_digits = False
        colon_has_digits = False
        cred_ok_until = auth_start
        for i in range(auth_start, limit):
            ch = uri_or_path[i]
            if ch in ("/", "?", "#"):
                term, span_end = ch, i
                break
            if ch in _URI_DELIMS:
                span_end = i
                break
            if ch in _CONTEXTUAL_DELIMS:
                if seen_at or first_colon == -1:
                    span_end = i
                    break
                if i >= cred_ok_until:
                    is_port = (
                        first_colon > auth_start
                        and colon_rest_digits
                        and colon_has_digits
                        and i - (first_colon + 1) <= 5
                        and 1 <= int(uri_or_path[first_colon + 1 : i]) <= 65535
                    )
                    has_eq = False
                    if ch == "&":
                        j = i + 1
                        while j < limit:
                            cj = uri_or_path[j]
                            if cj == "=":
                                has_eq = True
                                break
                            if cj.isspace() or cj in _URI_DELIMS or cj in ("/", "?", "#", "@"):
                                break
                            j += 1
                    ok, at_pos = _has_cred_target(
                        uri_or_path,
                        i + 1,
                        limit,
                        allow_amp_kv=(ch == "&" and not is_port and not has_eq),
                    )
                    if not ok:
                        span_end = i
                        break
                    cred_ok_until = at_pos
            if ch == "[":
                bracket_depth += 1
                if i == auth_start or (seen_at and uri_or_path[i - 1] == "@"):
                    ipv6_depth += 1
            elif ch == "]":
                if bracket_depth == 0:
                    span_end = i
                    break
                bracket_depth -= 1
                if ipv6_depth > 0:
                    ipv6_depth -= 1
            elif ch == "@":
                seen_at = True
            elif ch == ":" and ipv6_depth == 0 and first_colon == -1:
                first_colon = i
                colon_rest_digits = True
                colon_has_digits = False
                continue
            if first_colon != -1 and colon_rest_digits:
                if ch.isascii() and ch.isdigit():
                    colon_has_digits = True
                else:
                    colon_rest_digits = False
        span = uri_or_path[auth_start:span_end]
        if "@" not in span:
            continue
        at_idx = _find_userinfo_end(span, term)
        if at_idx is None or span[:at_idx] == "***":
            continue
        out.append(uri_or_path[cursor:auth_start])
        out.append("***")
        cursor = auth_start + at_idx
    if cursor == 0:
        return uri_or_path
    out.append(uri_or_path[cursor:])
    return "".join(out)


def _redact_dict_secrets(
    obj: Any, *, strip_keys: frozenset[str] = frozenset()
) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            k_str = str(k)
            if k_str.lower() in strip_keys:
                continue
            out[k_str] = (
                "<REDACTED_SECRET>"
                if SECRET_KEY_RE.search(k_str)
                else _redact_dict_secrets(v, strip_keys=strip_keys)
            )
        return out
    if isinstance(obj, list | tuple):
        return [_redact_dict_secrets(item, strip_keys=strip_keys) for item in obj]
    if isinstance(obj, str):
        return _redact_uri_userinfo(obj)
    return obj


def redact_connector_config(cfg: ConnectorConfigPayload | None) -> ConnectorConfigPayload | None:
    """Strip secret-like option values and embedded URI credentials from ConnectorConfig."""
    if cfg is None:
        return None
    redacted_opts: dict[str, str | int | bool] = {
        k: ("<REDACTED_SECRET>" if SECRET_KEY_RE.search(k) else _redact_dict_secrets(v))
        for k, v in cfg.options.items()
    }
    return cfg.model_copy(
        update={
            "uri_or_path": _redact_uri_userinfo(cfg.uri_or_path),
            "options": redacted_opts,
        }
    )


def redact_source_summary(src: SourceSummary) -> SourceSummary:
    """Return SourceSummary with URI userinfo and connector_config secrets redacted."""
    return src.model_copy(
        update={
            "uri_or_filename": _redact_uri_userinfo(src.uri_or_filename),
            "connector_config": redact_connector_config(src.connector_config),
        }
    )
