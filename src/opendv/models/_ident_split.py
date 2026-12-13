"""Layer-1 pure-stdlib Unicode NFC identifier tokenization and camel/script splitting."""

from __future__ import annotations

import unicodedata
from collections.abc import Set as AbstractSet
from functools import lru_cache
from typing import Final

DDL_STOPWORDS: Final[frozenset[str]] = frozenset({
    "id", "cd", "flg", "ind", "sts", "nbr", "num",
    "dt", "ts", "dts", "tms", "key", "pk", "fk", "bk", "hk", "sk",
    "tbl", "col", "fld", "hdr", "dtl", "mstr", "rec", "row", "val",
    "src", "tgt", "sys", "vw", "tmp", "stg",
})


def _char_class(ch: str) -> str:
    """Classify a single Unicode character into 'D', 'U', 'L', or 'O'."""
    if ch.isascii():
        if ch.isdigit():
            return "D"
        if ch.isupper():
            return "U"
        if ch.islower():
            return "L"
        return "O"
    if ch.isdigit() or unicodedata.category(ch).startswith("N"):
        return "D"
    if ch.isupper() or unicodedata.category(ch) == "Lt":
        return "U"
    if ch.islower():
        return "L"
    return "O"


def _split_alnum_run(run: str, *, split_digits: bool) -> list[str]:
    if len(run) <= 1:
        return [run] if run else []
    classes = [_char_class(ch) for ch in run]
    parts: list[str] = []
    start = 0
    n = len(run)
    for i in range(1, n):
        prev = classes[i - 1]
        curr = classes[i]
        should_split = (
            (prev == "L" and curr == "U")
            or (prev == "U" and curr == "U" and i + 1 < n and classes[i + 1] == "L")
            or (prev == "O" and curr in ("L", "U", "D"))
            or (prev in ("L", "U", "D") and curr == "O")
            or (split_digits and (prev == "D") != (curr == "D"))
            or (not split_digits and prev == "D" and curr == "U")
        )
        if should_split:
            parts.append(run[start:i])
            start = i
    parts.append(run[start:])
    return parts


def split_unicode_camel_and_script(text: str, *, split_digits: bool = False) -> str:
    """Normalize via Unicode NFC and insert spaces at camelCase and script boundaries."""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFC", text)
    out: list[str] = []
    i = 0
    n = len(normalized)
    while i < n:
        if normalized[i].isalnum():
            j = i + 1
            while j < n and normalized[j].isalnum():
                j += 1
            out.append(" ".join(_split_alnum_run(normalized[i:j], split_digits=split_digits)))
            i = j
        else:
            out.append(normalized[i])
            i += 1
    return "".join(out)


@lru_cache(maxsize=16384)
def _split_unicode_identifier_cached(text: str, split_digits: bool) -> tuple[str, ...]:
    normalized = text if text.isascii() else unicodedata.normalize("NFC", text)
    tokens: list[str] = []
    i = 0
    n = len(normalized)
    while i < n:
        if normalized[i].isalnum():
            j = i + 1
            while j < n and normalized[j].isalnum():
                j += 1
            for sub in _split_alnum_run(normalized[i:j], split_digits=split_digits):
                if sub:
                    tokens.append(sub.lower())
            i = j
        else:
            i += 1
    return tuple(tokens)


def split_unicode_identifier(text: str, *, split_digits: bool = False) -> list[str]:
    """Split an identifier into lowercased Unicode NFC tokens on separators, camelCase, & script."""
    if not text:
        return []
    if len(text) <= 256:
        return list(_split_unicode_identifier_cached(text, split_digits))
    normalized = text if text.isascii() else unicodedata.normalize("NFC", text)
    tokens: list[str] = []
    i = 0
    n = len(normalized)
    while i < n:
        if normalized[i].isalnum():
            j = i + 1
            while j < n and normalized[j].isalnum():
                j += 1
            for sub in _split_alnum_run(normalized[i:j], split_digits=split_digits):
                if sub:
                    tokens.append(sub.lower())
            i = j
        else:
            i += 1
    return tokens


def split_identifier_tokens(
    identifier: str,
    *,
    drop_stopwords: bool = False,
    stopwords: AbstractSet[str] = DDL_STOPWORDS,
) -> list[str]:
    """Split camelCase, PascalCase, snake_case, kebab-case, Unicode, and spaced identifiers."""
    if not identifier:
        return []
    tokens = split_unicode_identifier(identifier, split_digits=True)
    if drop_stopwords:
        return [tok for tok in tokens if tok not in stopwords]
    return tokens


__all__ = [
    "DDL_STOPWORDS",
    "split_identifier_tokens",
    "split_unicode_camel_and_script",
    "split_unicode_identifier",
]
