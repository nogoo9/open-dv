"""Bundled tiktoken cl100k_base loader with offline BPE fallback."""

from __future__ import annotations

import base64
import hashlib
import logging
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import tiktoken

_LOGGER = logging.getLogger(__name__)

CL100K_ENCODING_NAME = "cl100k_base"
CL100K_CACHE_KEY = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
CL100K_EXPECTED_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"

_CL100K_PAT_STR = (
    r"'(?i:[sdmt]|ll|ve|re)"
    r"|[^\r\n\p{L}\p{N}]?+\p{L}++"
    r"|\p{N}{1,3}+"
    r"| ?[^\s\p{L}\p{N}]++[\r\n]*+"
    r"|\s++$"
    r"|\s*[\r\n]"
    r"|\s+(?!\S)"
    r"|\s"
)

_CL100K_SPECIAL_TOKENS: dict[str, int] = {
    f"<|{tag}|>": rank
    for tag, rank in (
        ("endoftext", 100257),
        ("fim_prefix", 100258),
        ("fim_middle", 100259),
        ("fim_suffix", 100260),
        ("endofprompt", 100276),
    )
}


def bundled_cl100k_path() -> Path:
    """Return the package-bundled cl100k_base BPE vocabulary path."""
    return Path(__file__).resolve().parent / "_tiktoken_data" / CL100K_CACHE_KEY


def load_bundled_cl100k_encoding(*, bpe_path: Path | None = None) -> tiktoken.Encoding:
    """Load the bundled cl100k_base BPE vocabulary directly without network access."""
    target = bundled_cl100k_path() if bpe_path is None else bpe_path
    contents = target.read_bytes()
    actual_sha256 = hashlib.sha256(contents).hexdigest()
    if actual_sha256 != CL100K_EXPECTED_SHA256:
        raise ValueError(
            f"SHA-256 mismatch for bundled tiktoken BPE '{target}': "
            f"expected {CL100K_EXPECTED_SHA256}, got {actual_sha256}."
        )

    mergeable_ranks: dict[bytes, int] = {}
    for line in contents.splitlines():
        if not line:
            continue
        token_b64, rank_bytes = line.split()
        mergeable_ranks[base64.b64decode(token_b64)] = int(rank_bytes)

    return tiktoken.Encoding(
        name=CL100K_ENCODING_NAME,
        pat_str=_CL100K_PAT_STR,
        mergeable_ranks=mergeable_ranks,
        special_tokens=dict(_CL100K_SPECIAL_TOKENS),
    )


def resolve_cl100k_encoding(
    *,
    primary_loader: Callable[[str], tiktoken.Encoding] | None = None,
) -> tiktoken.Encoding:
    """Try standard tiktoken resolution first and fall back to the bundled BPE binary."""
    loader = tiktoken.get_encoding if primary_loader is None else primary_loader
    try:
        return loader(CL100K_ENCODING_NAME)
    except (OSError, ValueError, RuntimeError, KeyError, ImportError) as exc:
        _LOGGER.debug(
            "Primary BPE load failed (%s); falling back to bundled cl100k vocabulary.",
            type(exc).__name__,
        )
        return load_bundled_cl100k_encoding()


@lru_cache(maxsize=1)
def get_cl100k_encoding() -> tiktoken.Encoding:
    """Return the cached cl100k_base Encoding using bundled BPE on offline fallback."""
    return resolve_cl100k_encoding()


def count_cl100k_tokens(text: str) -> int:
    """Count exact cl100k_base tokens for a string using the offline-safe encoder."""
    if not text:
        return 0
    return len(get_cl100k_encoding().encode(text, disallowed_special=()))


__all__ = [
    "CL100K_CACHE_KEY",
    "CL100K_ENCODING_NAME",
    "CL100K_EXPECTED_SHA256",
    "bundled_cl100k_path",
    "count_cl100k_tokens",
    "get_cl100k_encoding",
    "load_bundled_cl100k_encoding",
    "resolve_cl100k_encoding",
]
