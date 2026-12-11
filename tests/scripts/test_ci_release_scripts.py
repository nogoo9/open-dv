"""Unit tests for CI and release automation helper scripts under `scripts/`."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tarfile
import zipfile
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.architecture.conftest import REPO_ROOT

SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_script(name: str) -> ModuleType:
    path = SCRIPTS_DIR / f"{name}.py"
    mod_name = f"ci_script_{name}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def test_run_pytest_shard_partitions_all_non_live_tests_without_overlap_or_drops() -> None:
    mod = _load_script("run_pytest_shard")
    tests_root = REPO_ROOT / "tests"
    all_files = mod.collect_test_files(tests_root)
    assert all_files, "Expected non-live test files under tests/"
    assert all(
        path.relative_to(tests_root).parts[0] != "live" for path in all_files
    ), "tests/live/** must be excluded from CI sharding"

    shards = [
        mod.select_shard_files(all_files, shard_index=i, shard_total=4)
        for i in range(1, 5)
    ]
    assert all(len(shard) > 0 for shard in shards)

    union = [path for shard in shards for path in shard]
    assert len(union) == len(all_files)
    assert set(union) == set(all_files)

    with pytest.raises(ValueError):
        mod.select_shard_files(all_files, shard_index=5, shard_total=4)


def test_run_pytest_shard_zero_skip_gate_and_empty_fail(tmp_path: Path) -> None:
    mod = _load_script("run_pytest_shard")
    empty_dir = tmp_path / "empty_tests"
    empty_dir.mkdir()
    assert mod.run_shard(shard_index=1, shard_total=4, tests_dir=empty_dir) == 1

    tests_dir = tmp_path / "sample_tests"
    tests_dir.mkdir()
    (tests_dir / "test_alpha.py").write_text("def test_ok(): assert True\n", encoding="utf-8")

    class _FakeProc:
        def __init__(self, lines: list[str], rc: int) -> None:
            self.stdout = iter(lines)
            self._rc = rc

        def wait(self) -> int:
            return self._rc

    assert (
        mod.run_shard(
            shard_index=1,
            shard_total=1,
            tests_dir=tests_dir,
            popen=lambda *_a, **_kw: _FakeProc(
                ["SKIPPED [1] test_alpha.py:1: reason\n", "1 skipped in 0.1s\n"],
                0,
            ),
        )
        == 1
    )
    assert (
        mod.run_shard(
            shard_index=1,
            shard_total=1,
            tests_dir=tests_dir,
            popen=lambda *_a, **_kw: _FakeProc(["1 passed in 0.05s\n"], 0),
        )
        == 0
    )

    assert mod.count_reported_skips("1 skipped in 0.12s\n") == 1
    assert mod.count_reported_skips("=== 2 passed, 1 skipped in 0.12s ===\n") == 1
    assert mod.count_reported_skips("error: foo=bar 1 skipped test message\n") == 0


def test_check_sarif_gate_rules_severities_extensions_and_suppressions(tmp_path: Path) -> None:
    mod = _load_script("check_sarif_gate")

    empty_dir = tmp_path / "empty_sarif"
    empty_dir.mkdir()
    assert mod.main([str(empty_dir)]) == 1

    clean_sarif = tmp_path / "clean.sarif"
    clean_sarif.write_text(
        json.dumps(
            {
                "version": "2.1.0",
                "runs": [
                    {
                        "tool": {
                            "driver": {
                                "name": "CodeQL",
                                "rules": [
                                    {
                                        "id": "py/low-warn",
                                        "defaultConfiguration": {"level": "warning"},
                                        "properties": {"security-severity": "4.0"},
                                    },
                                    {
                                        "id": "py/suppressed-high",
                                        "defaultConfiguration": {"level": "error"},
                                        "properties": {"security-severity": "8.8"},
                                    },
                                ],
                            }
                        },
                        "results": [
                            {"ruleId": "py/low-warn", "level": "warning", "message": {"text": "warn"}},
                            {
                                "ruleId": "py/suppressed-high",
                                "level": "error",
                                "suppressions": [{"kind": "inSource"}],
                                "message": {"text": "suppressed"},
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert mod.main([str(clean_sarif)]) == 0

    ext_high_sarif = tmp_path / "ext_high.sarif"
    ext_high_sarif.write_text(
        json.dumps(
            {
                "version": "2.1.0",
                "runs": [
                    {
                        "tool": {
                            "driver": {"name": "CodeQL", "rules": []},
                            "extensions": [
                                {
                                    "name": "codeql/python-queries",
                                    "rules": [
                                        {
                                            "id": "py/path-injection",
                                            "defaultConfiguration": {"level": "warning"},
                                            "properties": {"security-severity": "7.5"},
                                        }
                                    ],
                                }
                            ],
                        },
                        "results": [
                            {
                                "ruleId": "py/path-injection",
                                "message": {"text": "Path depends on user value"},
                                "locations": [
                                    {
                                        "physicalLocation": {
                                            "artifactLocation": {"uri": "src/opendv/x.py"},
                                            "region": {"startLine": 42},
                                        }
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert mod.main([str(ext_high_sarif)]) == 1

    default_error_sarif = tmp_path / "default_error.sarif"
    default_error_sarif.write_text(
        json.dumps(
            {
                "version": "2.1.0",
                "runs": [
                    {
                        "tool": {
                            "driver": {
                                "name": "CodeQL",
                                "rules": [
                                    {
                                        "id": "py/default-err",
                                        "defaultConfiguration": {"level": "error"},
                                    }
                                ],
                            }
                        },
                        "results": [
                            {
                                "ruleId": "py/default-err",
                                "message": {"text": "Default error rule triggered"},
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert mod.main([str(default_error_sarif)]) == 1

    # SARIF 2.1.0 positional lookup via ruleIndex / rule.index + rejected suppression
    indexed_sarif = tmp_path / "indexed_and_rejected.sarif"
    indexed_sarif.write_text(
        json.dumps(
            {
                "version": "2.1.0",
                "runs": [
                    {
                        "tool": {
                            "driver": {
                                "name": "CodeQL",
                                "rules": [
                                    {
                                        "id": "py/driver-high",
                                        "defaultConfiguration": {"level": "warning"},
                                        "properties": {"security-severity": 8.0},
                                    }
                                ],
                            },
                            "extensions": [
                                {
                                    "name": "codeql/python-queries",
                                    "rules": [
                                        {
                                            "id": "py/ext-high",
                                            "defaultConfiguration": {"level": "warning"},
                                            "properties": {"security-severity": "7.2"},
                                        }
                                    ],
                                }
                            ],
                        },
                        "results": [
                            {
                                "ruleIndex": 0,
                                "suppressions": [{"kind": "inSource", "status": "rejected"}],
                                "message": {"text": "Rejected suppression must fail"},
                            },
                            {
                                "rule": {"index": 0, "toolComponent": {"index": 0}},
                                "message": {"text": "Extension indexed high finding"},
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    _scanned, indexed_findings = mod.evaluate_sarif_paths([indexed_sarif], min_severity=7.0)
    assert [f.rule_id for f in indexed_findings] == ["py/driver-high", "py/ext-high"]

    missing_runs_sarif = tmp_path / "missing_runs.sarif"
    missing_runs_sarif.write_text("{}", encoding="utf-8")
    assert mod.main([str(missing_runs_sarif)]) == 1


def test_run_semgrep_gate_fail_closed_and_tag_outage_resilience() -> None:
    mod = _load_script("run_semgrep_gate")

    def _mk_proc(rc: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["uvx"], rc, stdout="", stderr=stderr)

    # Exit 1 (actual security findings) must always fail without retrying even on tag release
    calls_findings: list[int] = []

    def _findings_runner(*_a: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls_findings.append(1)
        return _mk_proc(1, "Finding detected")

    assert (
        mod.run_semgrep_with_resilience(
            semgrep_version="1.189.0",
            allow_registry_outage=True,
            runner=_findings_runner,
            sleeper=lambda _s: None,
        )
        == 1
    )
    assert len(calls_findings) == 1

    # PR mode (allow_registry_outage=False) must fail closed even on HTTP 503 outage
    calls_pr: list[int] = []

    def _outage_runner(*_a: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls_pr.append(1)
        return _mk_proc(2, "Failed to download config: HTTP 503 Service Unavailable")

    assert (
        mod.run_semgrep_with_resilience(
            semgrep_version="1.189.0",
            allow_registry_outage=False,
            runner=_outage_runner,
            sleeper=lambda _s: None,
        )
        == 2
    )
    assert len(calls_pr) == 1

    # Tag mode retries transient outage and warns + passes if all retries fail on outage
    sleeps: list[float] = []
    assert (
        mod.run_semgrep_with_resilience(
            semgrep_version="1.189.0",
            max_retries=2,
            allow_registry_outage=True,
            runner=_outage_runner,
            sleeper=sleeps.append,
        )
        == 0
    )
    assert sleeps == [5, 15]

    # Tag mode recovers cleanly when retry succeeds
    attempts = {"n": 0}

    def _flaky_runner(*_a: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return _mk_proc(2, "ConnectionError: ReadTimeout from registry")
        return _mk_proc(0, "")

    assert (
        mod.run_semgrep_with_resilience(
            semgrep_version="1.189.0",
            allow_registry_outage=True,
            runner=_flaky_runner,
            sleeper=lambda _s: None,
        )
        == 0
    )
    assert attempts["n"] == 2

    # Bare semgrep.dev URL in local CLI syntax error must NOT trigger outage bypass
    calls_cli_err: list[int] = []

    def _local_cli_err(*_a: Any, **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls_cli_err.append(1)
        return _mk_proc(2, "Error: invalid flag. See https://semgrep.dev/docs for usage.")

    assert (
        mod.run_semgrep_with_resilience(
            semgrep_version="1.189.0",
            allow_registry_outage=True,
            runner=_local_cli_err,
            sleeper=lambda _s: None,
        )
        == 2
    )
    assert len(calls_cli_err) == 1


def _build_synthetic_project_and_archives(
    root: Path,
    *,
    bpe_bytes: bytes,
    omit_static_index: bool = False,
) -> tuple[Path, Path, Path]:
    repo = root / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(
        """
[project]
name = "open-dv-py"
version = "0.0.1"

[tool.hatch.build.targets.wheel]
packages = ["src/opendv"]

[tool.hatch.build.targets.wheel.force-include]
"schemas/v2" = "opendv/schemas/v2"
".agents/skills/data-vault-2-modeling" = "opendv/skills/data-vault-2-modeling"

[tool.hatch.build.targets.sdist]
only-include = [
  "src/opendv",
  "schemas/v2",
  ".agents/skills/data-vault-2-modeling",
  "pyproject.toml",
]
""".strip()
        + "\n",
        encoding="utf-8",
    )

    sample_files: dict[str, bytes] = {
        "schemas/v2/openapi.json": b"{}\n",
        ".agents/skills/data-vault-2-modeling/SKILL.md": b"# skill\n",
        "src/opendv/__init__.py": b"",
        "src/opendv/api/static/index.html": b"<div id='root'></div>",
        "src/opendv/api/static/assets/tokens.css": b"body{}",
        "src/opendv/api/static/assets/elk-worker.js": b"//elk",
        "src/opendv/api/static/assets/chunk1.js": b"console.log(1);",
        "src/opendv/api/static/assets/chunk2.js": b"console.log(2);",
        "src/opendv/api/static/assets/guide/intro.json": b"{}",
        "src/opendv/api/static/assets/guide/whitepaper.json": b"{}",
        "src/opendv/api/static/assets/guide/glossary.json": b"{}",
        "src/opendv/api/static/assets/fonts/a.woff2": b"w",
        "src/opendv/api/static/assets/fonts/b.woff2": b"w",
        "src/opendv/api/static/assets/fonts/c.woff2": b"w",
        "src/opendv/api/static/assets/fonts/d.woff2": b"w",
        "src/opendv/_tiktoken_data/9b5ad71b2ce5302211f9c61530b329a4922fc6a4": bpe_bytes,
        "src/opendv/grounding/kernel/iso_codes.json": b"{}",
        "src/opendv/grounding/providers/fibo/fibo-core-pack.json": b"{}",
        "src/opendv/grounding/providers/fibo/fibo_calibration.json": b"{}",
        "src/opendv/grounding/providers/glossary/example_glossary.yaml": b"terms: []\n",
        "src/opendv/agents/packs/dv2-modeling-guide.md": b"# guide\n",
    }
    for i in range(6):
        sample_files[f"src/opendv/agents/packs/pack_{i}/SKILL.md"] = b"# pack\n"

    for rel, content in sample_files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    wheel_path = root / "open_dv_py-0.0.1-py3-none-any.whl"
    with zipfile.ZipFile(wheel_path, "w") as zf:
        for rel, content in sample_files.items():
            if omit_static_index and rel == "src/opendv/api/static/index.html":
                continue
            if rel.startswith("src/"):
                arc_name = rel[4:]
            elif rel.startswith("schemas/"):
                arc_name = f"opendv/{rel}"
            elif rel.startswith(".agents/skills/"):
                arc_name = f"opendv/{rel.removeprefix('.agents/')}"
            else:
                continue
            zf.writestr(arc_name, content)

    sdist_path = root / "open_dv_py-0.0.1.tar.gz"
    with tarfile.open(sdist_path, "w:gz") as tf:
        for rel in [*sample_files.keys(), "pyproject.toml"]:
            raw = (repo / rel).read_bytes()
            info = tarfile.TarInfo(name=f"open_dv_py-0.0.1/{rel}")
            info.size = len(raw)
            tf.addfile(info, BytesIO(raw))

    return repo / "pyproject.toml", wheel_path, sdist_path


def test_verify_distribution_glob_checksums_and_archive_validation(tmp_path: Path) -> None:
    mod = _load_script("verify_distribution")

    fake_bpe = b"cl100k_synthetic_bytes"
    expected_digest = hashlib.sha256(fake_bpe).hexdigest()
    original_expected = mod.EXPECTED_TIKTOKEN_SHA256
    mod.EXPECTED_TIKTOKEN_SHA256 = expected_digest
    try:
        pyproject, whl, sdist = _build_synthetic_project_and_archives(tmp_path, bpe_bytes=fake_bpe)
        mod.verify_archives(whl, sdist, pyproject)

        assert mod.resolve_single_archive(str(tmp_path / "open_dv_py-*.whl"), "wheel") == whl.resolve()
        with pytest.raises(ValueError):
            mod.resolve_single_archive(str(tmp_path / "missing-*.whl"), "wheel")

        extra_whl = tmp_path / "open_dv_py-0.0.2-py3-none-any.whl"
        extra_whl.write_bytes(whl.read_bytes())
        with pytest.raises(ValueError):
            mod.resolve_single_archive(str(tmp_path / "open_dv_py-*.whl"), "wheel")

        sums_path = tmp_path / "out" / "SHA256SUMS.txt"
        mod.write_checksums(sums_path, [whl, sdist])
        lines = sums_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 2
        expected_order = sorted([whl.name, sdist.name])
        assert lines[0].endswith(f"  {expected_order[0]}")
        assert lines[1].endswith(f"  {expected_order[1]}")

        # Missing static asset must fail archive inspection
        bad_dir = tmp_path / "bad_missing"
        bad_dir.mkdir()
        bad_py, bad_whl, bad_sdist = _build_synthetic_project_and_archives(
            bad_dir,
            bpe_bytes=fake_bpe,
            omit_static_index=True,
        )
        with pytest.raises(AssertionError, match="index.html"):
            mod.verify_archives(bad_whl, bad_sdist, bad_py)

        # Corrupted tiktoken BPE SHA-256 must fail archive inspection
        bad_bpe_dir = tmp_path / "bad_bpe"
        bad_bpe_dir.mkdir()
        bpe_py, bpe_whl, bpe_sdist = _build_synthetic_project_and_archives(
            bad_bpe_dir,
            bpe_bytes=b"corrupted",
        )
        with pytest.raises(AssertionError, match="SHA-256"):
            mod.verify_archives(bpe_whl, bpe_sdist, bpe_py)
    finally:
        mod.EXPECTED_TIKTOKEN_SHA256 = original_expected
