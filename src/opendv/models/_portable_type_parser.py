"""PortableLogicalType hierarchy, formatter, and balanced-delimiter SQL type parser.

Strictly Layer 1: imports only stdlib, pydantic, and opendv.models.diagnostics.
Pre-split from src/opendv/models/vault_ir.py to keep every module < 5,000 tokens.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any, Literal

from pydantic import Field, model_validator

from opendv.models.diagnostics import StrictModel


class DecimalType(StrictModel):
    """Fixed-precision decimal logical type."""

    kind: Literal["DECIMAL"] = "DECIMAL"
    precision: int = Field(ge=1, le=38)
    scale: int = Field(ge=0, le=38)

    @model_validator(mode="after")
    def _validate_scale(self) -> DecimalType:
        if self.scale > self.precision:
            raise ValueError(
                f"Decimal scale ({self.scale}) cannot exceed precision ({self.precision})"
            )
        return self


class ArrayType(StrictModel):
    """Ordered array logical type."""

    kind: Literal["ARRAY"] = "ARRAY"
    element_type: PortableLogicalType


class MapType(StrictModel):
    """Key-value map logical type."""

    kind: Literal["MAP"] = "MAP"
    key_type: PortableLogicalType
    value_type: PortableLogicalType


class StructField(StrictModel):
    """Named typed field inside a StructType."""

    name: str = Field(
        min_length=1,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
        description="Field identifier inside StructType.",
    )
    field_type: PortableLogicalType = Field(
        description="Portable physical-neutral logical type of this struct field.",
    )
    nullable: bool = Field(
        default=True,
        description="Whether NULL values are permitted for this struct field.",
    )


class StructType(StrictModel):
    """Ordered named-field struct logical type."""

    kind: Literal["STRUCT"] = Field(
        default="STRUCT", description="Discriminant tag for StructType."
    )
    fields: tuple[StructField, ...] = Field(
        min_length=1, description="Ordered named fields inside the struct."
    )

    @model_validator(mode="after")
    def _validate_unique_fields(self) -> StructType:
        seen: set[str] = set()
        for sf in self.fields:
            key = sf.name.casefold()
            if key in seen:
                raise ValueError(f"Duplicate StructField name {sf.name!r} in StructType")
            seen.add(key)
        return self


PortableLogicalType = (
    Literal[
        "FIXED_BINARY_32",
        "UTF8_STRING",
        "INT32",
        "INT64",
        "DATE32",
        "TIMESTAMP_UTC_US",
        "BOOLEAN",
        "JSON_DOCUMENT",
    ]
    | DecimalType
    | ArrayType
    | MapType
    | StructType
)

ArrayType.model_rebuild()
MapType.model_rebuild()
StructField.model_rebuild()
StructType.model_rebuild()

_CANONICAL_PORTABLE_LOGICAL_TYPES: dict[str, PortableLogicalType] = {
    "FIXED_BINARY_32": "FIXED_BINARY_32",
    "UTF8_STRING": "UTF8_STRING",
    "INT32": "INT32",
    "INT64": "INT64",
    "DATE32": "DATE32",
    "TIMESTAMP_UTC_US": "TIMESTAMP_UTC_US",
    "BOOLEAN": "BOOLEAN",
    "JSON_DOCUMENT": "JSON_DOCUMENT",
}


def format_portable_logical_type(ltype: Any) -> str:
    """Format a PortableLogicalType model, dict, or literal as a display string."""
    if ltype is None or ltype == "":
        return "UTF8_STRING"
    if isinstance(ltype, str):
        return ltype
    g = ltype.get if isinstance(ltype, Mapping) else lambda k, d=None: getattr(ltype, k, d)
    kind = g("kind")
    if isinstance(ltype, DecimalType) or kind == "DECIMAL":
        return f"DECIMAL({g('precision', 38)},{g('scale', 0)})"
    if isinstance(ltype, ArrayType) or kind == "ARRAY":
        return f"ARRAY<{format_portable_logical_type(g('element_type'))}>"
    if isinstance(ltype, MapType) or kind == "MAP":
        kt = format_portable_logical_type(g("key_type"))
        vt = format_portable_logical_type(g("value_type"))
        return f"MAP<{kt}, {vt}>"
    if isinstance(ltype, StructType) or kind == "STRUCT":
        raw_fields = g("fields", ()) or ()
        parts: list[str] = []
        for sf in raw_fields:
            sfg = (
                sf.get if isinstance(sf, Mapping) else lambda k, d=None, _sf=sf: getattr(_sf, k, d)
            )
            parts.append(f"{sfg('name', '')}: {format_portable_logical_type(sfg('field_type'))}")
        return f"STRUCT<{', '.join(parts)}>"
    return str(ltype)


_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_WRAPPER_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*([<(])")
_ARRAY_SUFFIX_RE = re.compile(r"^(.*?)\s*\[\s*\]\s*$", re.DOTALL)
_NOT_NULL_SUFFIX_RE = re.compile(r"^(.*?)\s+NOT\s+NULL\s*$", re.IGNORECASE | re.DOTALL)
_NULL_SUFFIX_RE = re.compile(r"^(.*?)\s+NULL\s*$", re.IGNORECASE | re.DOTALL)
_DECIMAL_PREFIX_RE = re.compile(
    r"^(?:DECIMAL|NUMERIC|BIGNUMERIC|NUMBER)(?:\s*\(([^)]*)\))?(?:\s+.*)?$",
    re.IGNORECASE,
)


def _iter_top_level(text: str) -> Iterator[tuple[int, str, bool]]:
    """Yield `(index, ch, is_top_level)` tracking quotes, backticks, <>, (), and []."""
    angle = paren = bracket = 0
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            yield i, ch, False
            if ch == "\\" and i + 1 < n:
                i += 1
                yield i, text[i], False
            elif ch == quote:
                if i + 1 < n and text[i + 1] == quote:
                    i += 1
                    yield i, text[i], False
                else:
                    quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            yield i, ch, False
        elif ch == "<":
            angle += 1
            yield i, ch, False
        elif ch == ">" and angle > 0:
            angle -= 1
            yield i, ch, False
        elif ch == "(":
            paren += 1
            yield i, ch, False
        elif ch == ")" and paren > 0:
            paren -= 1
            yield i, ch, False
        elif ch == "[":
            bracket += 1
            yield i, ch, False
        elif ch == "]" and bracket > 0:
            bracket -= 1
            yield i, ch, False
        else:
            yield i, ch, (angle == 0 and paren == 0 and bracket == 0)
        i += 1


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split text on `sep` only at delimiter depth 0 (tracking <>, (), [], quotes, backticks)."""
    if not text.strip():
        return []
    parts: list[str] = []
    start = 0
    skip_until = -1
    sep_len = len(sep)
    for i, _, top in _iter_top_level(text):
        if i < skip_until:
            continue
        if top and text.startswith(sep, i):
            part = text[start:i].strip()
            if part:
                parts.append(part)
            start = i + sep_len
            skip_until = start
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _strip_outer_quotes(ident: str) -> str:
    """Unwrap balanced identifier quotes (`...`, \"...\", [...], '...') preserving casing."""
    s = ident.strip()
    if len(s) < 2:
        return s
    if s[0] == "[" and s[-1] == "]":
        depth = 0
        for idx, ch in enumerate(s):
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    return s
        return s[1:-1].strip() if depth == 0 else s
    if s[0] == s[-1] and s[0] in ("`", '"', "'"):
        q = s[0]
        i = 1
        n = len(s)
        while i < n - 1:
            if s[i] == "\\" and i + 1 < n - 1:
                i += 2
                continue
            if s[i] == q:
                if i + 1 < n - 1 and s[i + 1] == q:
                    i += 2
                    continue
                return s
            i += 1
        return s[1:-1].replace(q + q, q).strip()
    return s


def _match_balanced_wrapper(raw: str) -> tuple[str, str] | None:
    """If `raw` is `KW<...>` or `KW(...)` spanning the full string, return `(KW_UPPER, inner)`."""
    m = _WRAPPER_RE.match(raw)
    if m is None:
        return None
    kw = m.group(1).upper()
    open_d = m.group(2)
    close_d = ">" if open_d == "<" else ")"
    depth = 0
    quote: str | None = None
    i = m.end() - 1
    n = len(raw)
    while i < n:
        ch = raw[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                if i + 1 < n and raw[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == open_d:
            depth += 1
        elif ch == close_d:
            depth -= 1
            if depth == 0:
                return (kw, raw[m.end() : -1].strip()) if i == n - 1 else None
        i += 1
    return None


def _split_top_level_whitespace(text: str) -> list[str]:
    tokens: list[str] = []
    start = 0
    for i, ch, top in _iter_top_level(text):
        if top and ch.isspace():
            if i > start:
                tokens.append(text[start:i])
            start = i + 1
    if start < len(text):
        tokens.append(text[start:])
    return tokens


def _strip_null_suffix(text: str) -> tuple[str, bool | None]:
    m_nn = _NOT_NULL_SUFFIX_RE.match(text)
    if m_nn is not None:
        return m_nn.group(1).strip(), False
    m_n = _NULL_SUFFIX_RE.match(text)
    if m_n is not None:
        return m_n.group(1).strip(), True
    return text.strip(), None


def _is_positional_multiword_type(tokens: list[str]) -> bool:
    u0, u1 = tokens[0].upper(), tokens[1].upper()
    return (
        (u0 == "DOUBLE" and u1 == "PRECISION")
        or (u0 in ("TIMESTAMP", "TIME") and u1 in ("WITH", "WITHOUT"))
        or (
            u0 in ("CHARACTER", "CHAR", "NATIONAL")
            and u1 in ("VARYING", "CHAR", "CHARACTER", "LARGE")
        )
        or (u0 == "LONG" and u1 in ("VARCHAR", "VARBINARY", "RAW"))
        or (
            u0 in ("UNSIGNED", "SIGNED")
            and u1 in ("INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT")
        )
    )


def _parse_struct_field(raw_field: str, index: int, *, default_nullable: bool) -> StructField:
    """Parse a single struct/tuple field (`name: TYPE`, `name TYPE NOT NULL`, or positional)."""
    text = raw_field.strip()
    colon_idx = next((i for i, ch, top in _iter_top_level(text) if top and ch == ":"), None)
    if colon_idx is not None:
        raw_name = text[:colon_idx].strip()
        name = _strip_outer_quotes(raw_name) or f"f{index}"
        type_str, explicit_null = _strip_null_suffix(text[colon_idx + 1 :].strip())
    else:
        body, explicit_null = _strip_null_suffix(text)
        tokens = _split_top_level_whitespace(body)
        if len(tokens) >= 2:
            t0 = tokens[0]
            is_quoted = (t0[0] in ("`", '"', "'") and t0[-1] == t0[0]) or (
                t0[0] == "[" and t0[-1] == "]"
            )
            if is_quoted or (
                _IDENT_RE.fullmatch(t0)
                and not tokens[1].startswith("[")
                and not _is_positional_multiword_type(tokens)
            ):
                name = _strip_outer_quotes(t0) or f"f{index}"
                type_str = " ".join(tokens[1:])
            else:
                name = f"f{index}"
                type_str = body
        else:
            name = f"f{index}"
            type_str = body

    wrapped = _match_balanced_wrapper(type_str)
    if wrapped is not None and wrapped[0] == "NULLABLE":
        if explicit_null is None:
            explicit_null = True
        type_str = wrapped[1]

    nullable = default_nullable if explicit_null is None else explicit_null
    return StructField(
        name=name,
        field_type=parse_sql_to_portable_type(type_str),
        nullable=nullable,
    )


def _parse_decimal_args(inner: str) -> tuple[int, int]:
    """Parse `(precision[, scale])` clamped to `(1..38, 0..precision)`."""
    parts = [p.strip() for p in _split_top_level(inner, ",")]
    prec = min(38, max(1, int(parts[0]))) if parts and parts[0].isdigit() else 38
    scale = min(prec, max(0, int(parts[1]))) if len(parts) > 1 and parts[1].isdigit() else 0
    return prec, scale


def parse_sql_to_portable_type(sql_type: str) -> PortableLogicalType:
    """Map SQL type strings (including nested STRUCT/ARRAY/MAP/ROW/Tuple) to PortableLogicalType."""
    raw, _ = _strip_null_suffix(sql_type.strip())
    if not raw:
        return "UTF8_STRING"
    upper = raw.upper()
    if upper in _CANONICAL_PORTABLE_LOGICAL_TYPES:
        return _CANONICAL_PORTABLE_LOGICAL_TYPES[upper]

    wrapped = _match_balanced_wrapper(raw)
    if wrapped is not None and wrapped[0] == "NULLABLE":
        return parse_sql_to_portable_type(wrapped[1])

    arr_m = _ARRAY_SUFFIX_RE.match(raw)
    if arr_m is not None and arr_m.group(1).strip():
        return ArrayType(element_type=parse_sql_to_portable_type(arr_m.group(1).strip()))

    if wrapped is not None:
        kw, inner = wrapped
        if kw in ("ARRAY", "LIST"):
            return ArrayType(
                element_type=parse_sql_to_portable_type(inner) if inner else "UTF8_STRING"
            )
        if kw == "MAP":
            kv = _split_top_level(inner, ",")
            if len(kv) == 2:
                return MapType(
                    key_type=parse_sql_to_portable_type(kv[0]),
                    value_type=parse_sql_to_portable_type(kv[1]),
                )
            return MapType(key_type="UTF8_STRING", value_type="UTF8_STRING")
        if kw in ("STRUCT", "ROW", "TUPLE"):
            field_strs = _split_top_level(inner, ",")
            if field_strs:
                default_null = kw != "TUPLE"
                fields = tuple(
                    _parse_struct_field(fs, idx, default_nullable=default_null)
                    for idx, fs in enumerate(field_strs, start=1)
                )
                return StructType(fields=fields)
            return "UTF8_STRING"
        if kw in ("DECIMAL", "NUMERIC", "BIGNUMERIC", "NUMBER"):
            prec, scale = _parse_decimal_args(inner)
            return DecimalType(precision=prec, scale=scale)
        if kw in ("INT", "INT4", "INTEGER", "SMALLINT", "TINYINT"):
            return "INT32"
        if kw in ("BIGINT", "INT8", "INT64", "HUGEINT"):
            return "INT64"
        if kw in ("DOUBLE", "FLOAT", "REAL", "FLOAT8", "FLOAT4", "FLOAT64", "FLOAT32"):
            return DecimalType(precision=38, scale=10)

    if upper in ("ARRAY", "LIST"):
        return ArrayType(element_type="UTF8_STRING")
    if upper == "MAP":
        return MapType(key_type="UTF8_STRING", value_type="UTF8_STRING")

    dec_m = _DECIMAL_PREFIX_RE.match(upper)
    if dec_m is not None:
        inner_args = dec_m.group(1) if dec_m.group(1) is not None else "38,10"
        prec, scale = _parse_decimal_args(inner_args)
        return DecimalType(precision=prec, scale=scale)
    if "BOOL" in upper:
        return "BOOLEAN"
    if upper in ("INT", "INT4", "INTEGER", "SMALLINT", "TINYINT"):
        return "INT32"
    if any(tok in upper for tok in ("BIGINT", "INT8", "INT64", "HUGEINT")):
        return "INT64"
    if upper in (
        "DOUBLE",
        "DOUBLE PRECISION",
        "FLOAT",
        "REAL",
        "FLOAT8",
        "FLOAT4",
        "FLOAT64",
        "FLOAT32",
    ):
        return DecimalType(precision=38, scale=10)
    if upper == "DATE":
        return "DATE32"
    if "TIMESTAMP" in upper or "DATETIME" in upper:
        return "TIMESTAMP_UTC_US"
    if "JSON" in upper:
        return "JSON_DOCUMENT"
    if "BLOB" in upper or "BINARY" in upper or "BYTEA" in upper:
        return "FIXED_BINARY_32"
    return "UTF8_STRING"


__all__ = [
    "ArrayType",
    "DecimalType",
    "MapType",
    "PortableLogicalType",
    "StructField",
    "StructType",
    "format_portable_logical_type",
    "parse_sql_to_portable_type",
]
