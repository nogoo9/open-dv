"""Architecture Gate: bundled tiktoken cl100k_base BPE asset and offline fallback."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import tiktoken

from opendv._tiktoken import (
    CL100K_EXPECTED_SHA256,
    bundled_cl100k_path,
    count_cl100k_tokens,
    load_bundled_cl100k_encoding,
    resolve_cl100k_encoding,
)


def _failing_primary_os(_name: str) -> tiktoken.Encoding:
    raise OSError("network disabled")


def _failing_primary_val(_name: str) -> tiktoken.Encoding:
    raise ValueError("corrupt cache")


@pytest.mark.architecture
def test_bundled_cl100k_bpe_integrity_and_parity() -> None:
    """Assert the bundled cl100k_base binary matches SHA-256 and encodes identically."""
    bpe_path = bundled_cl100k_path()
    assert bpe_path.is_file(), f"Missing bundled tiktoken BPE binary: {bpe_path}"
    digest = hashlib.sha256(bpe_path.read_bytes()).hexdigest()
    assert digest == CL100K_EXPECTED_SHA256

    bundled = load_bundled_cl100k_encoding()
    standard = tiktoken.get_encoding("cl100k_base")
    samples = [
        "",
        "Open-DV Data Vault 2.0",
        "SELECT hub_filer_hk, load_dts FROM vault.hub_filer WHERE bkcc = 'SEC';",
        '{"status": "ok", "unicode": "αβγ 日本語 🚀"}',
        "<|endoftext|>",
    ]
    for sample in samples:
        assert bundled.encode(sample, allowed_special="all") == standard.encode(
            sample, allowed_special="all"
        )
        if "<|endoftext|>" not in sample:
            assert count_cl100k_tokens(sample) == len(standard.encode(sample))


@pytest.mark.architecture
def test_resolve_cl100k_encoding_prefers_primary_and_falls_back_offline(
    tmp_path: Path,
) -> None:
    """Use standard loader when available and fall back cleanly when primary load fails."""
    primary_calls: list[str] = []

    def _recording_primary(name: str) -> tiktoken.Encoding:
        primary_calls.append(name)
        return tiktoken.get_encoding(name)

    primary_enc = resolve_cl100k_encoding(primary_loader=_recording_primary)
    assert primary_calls == ["cl100k_base"]
    assert primary_enc.name == "cl100k_base"

    fallback_os = resolve_cl100k_encoding(primary_loader=_failing_primary_os)
    fallback_val = resolve_cl100k_encoding(primary_loader=_failing_primary_val)
    assert fallback_os.encode("hub_account_hk") == primary_enc.encode("hub_account_hk")
    assert fallback_val.encode("sat_contact_pii") == primary_enc.encode("sat_contact_pii")

    bad_bpe = tmp_path / "corrupt.tiktoken"
    bad_bpe.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_bundled_cl100k_encoding(bpe_path=bad_bpe)
