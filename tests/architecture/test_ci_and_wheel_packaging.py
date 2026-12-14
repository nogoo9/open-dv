"""Architecture Gate: CI workflow parity, security hardening, packaging config & `.env.example`."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.architecture.conftest import REPO_ROOT

CI_YML_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"
CODEQL_YML_PATH = REPO_ROOT / ".github" / "workflows" / "codeql.yml"
RELEASE_YML_PATH = REPO_ROOT / ".github" / "workflows" / "workflow.yml"
LEGACY_RELEASE_YML_PATH = REPO_ROOT / ".github" / "workflows" / "release.yml"
PAGES_YML_PATH = REPO_ROOT / ".github" / "workflows" / "pages.yml"
SCORECARD_YML_PATH = REPO_ROOT / ".github" / "workflows" / "scorecard.yml"
DEPENDABOT_YML_PATH = REPO_ROOT / ".github" / "dependabot.yml"
CODEQL_CONFIG_DIR = REPO_ROOT / ".github" / "codeql"
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"
SRC_OPENDV_DIR = REPO_ROOT / "src" / "opendv"

_ENV_VAR_RE = re.compile(r"\b(OPENDV_[A-Z0-9_]+)\b")
_SHA_PIN_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")

REQUIRED_ENV_VARS: frozenset[str] = frozenset(
    {
        "OPENDV_HOME",
        "OPENDV_SECRET_PRECEDENCE",
        "OPENDV_WORKSPACE_ROOTS",
        "OPENDV_API_URL",
        "OPENDV_STATIC_DIR",
        "OPENDV_BOUND_HOST",
        "OPENDV_ALLOW_REMOTE_UNAUTHENTICATED",
        "OPENDV_MCP_COORD_TOKEN",
        "OPENDV_MCP_SCOUT_TOKEN",
        "OPENDV_AGY_CLI_BIN",
        "OPENDV_CLAUDE_CLI_BIN",
        "OPENDV_CLAUDE_EFFORT",
        "OPENDV_AGY_HIGH_MODEL",
        "OPENDV_AGY_FAST_MODEL",
        "OPENDV_GEMINI_HIGH_MODEL",
        "OPENDV_GEMINI_FAST_MODEL",
        "OPENDV_CLAUDE_HIGH_MODEL",
        "OPENDV_CLAUDE_FAST_MODEL",
        "OPENDV_FIBO_PACK_PATH",
        "OPENDV_BASELINE_DIGESTS_PATH",
    }
)


def _load_workflow(path: Path) -> dict[str, Any]:
    assert path.is_file(), f"Missing {path}"
    parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    return parsed


@pytest.mark.architecture
def test_all_workflows_enforce_sha_pinning_timeouts_concurrency_and_safe_checkouts() -> None:
    """Enforce supply-chain and operational baselines across every GitHub workflow."""
    for wf_path in (
        CI_YML_PATH,
        CODEQL_YML_PATH,
        PAGES_YML_PATH,
        RELEASE_YML_PATH,
        SCORECARD_YML_PATH,
    ):
        parsed = _load_workflow(wf_path)
        assert "concurrency" in parsed and parsed["concurrency"], (
            f"{wf_path.name} must define top-level concurrency"
        )
        assert "pull_request_target" not in (parsed.get("on") or parsed.get(True) or {}), (
            f"{wf_path.name} must never use pull_request_target"
        )

        jobs = parsed.get("jobs", {})
        assert isinstance(jobs, dict) and jobs
        for job_id, job in jobs.items():
            assert isinstance(job, dict)
            if "uses" in job:
                # Reusable workflow callers must stay local and must not set timeout-minutes
                assert str(job["uses"]).startswith("./.github/workflows/"), (
                    f"{wf_path.name}:{job_id} reusable caller must stay local"
                )
                assert "timeout-minutes" not in job, (
                    f"{wf_path.name}:{job_id} reusable caller must not set timeout-minutes"
                )
                continue

            timeout = job.get("timeout-minutes")
            assert isinstance(timeout, int) and 1 <= timeout <= 60, (
                f"{wf_path.name}:{job_id} must set bounded integer timeout-minutes"
            )
            runs_on_str = str(job.get("runs-on", ""))
            uses_windows = "windows" in runs_on_str or "matrix.os" in runs_on_str
            for idx, step in enumerate(job.get("steps", [])):
                run_cmd = str(step.get("run", ""))
                if uses_windows and re.search(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", run_cmd):
                    assert step.get("shell") == "bash", (
                        f"{wf_path.name}:{job_id} step {idx} uses bash ${{VAR}} syntax on "
                        "Windows-capable runner and must set shell: bash"
                    )
                uses = step.get("uses")
                if not uses:
                    continue
                uses_str = str(uses).strip()
                if not uses_str.startswith("./"):
                    assert _SHA_PIN_RE.match(uses_str), (
                        f"{wf_path.name}:{job_id} step {idx} uses mutable ref '{uses_str}'; "
                        "must pin to 40-char commit SHA"
                    )
                if uses_str.startswith("actions/checkout@"):
                    with_cfg = step.get("with", {})
                    assert with_cfg.get("persist-credentials") is False, (
                        f"{wf_path.name}:{job_id} step {idx} checkout must set "
                        "persist-credentials: false"
                    )


@pytest.mark.architecture
def test_ci_workflow_sharded_topology_runtime_audits_and_gate() -> None:
    """Assert `.github/workflows/ci.yml` enforces static-gate, semgrep, 4x2 pytest, e2e & gate."""
    parsed = _load_workflow(CI_YML_PATH)
    raw_ci = CI_YML_PATH.read_text(encoding="utf-8")

    on_cfg = parsed.get("on") or parsed.get(True)
    assert "workflow_call" in on_cfg, "ci.yml must support workflow_call for release gating"
    assert on_cfg["push"]["branches"] == ["main"]
    assert "release/**" in on_cfg["pull_request"]["branches"]
    assert parsed["permissions"] == {"contents": "read"}
    assert "apps/opendv-website" not in raw_ci.replace(
        "scripts/website/generate_fixtures.py", ""
    ), "Website build/tests belong solely in pages.yml, not ci.yml"

    jobs = parsed["jobs"]
    static_job = jobs["static-gate"]
    assert static_job["runs-on"] == "ubuntu-latest"
    static_runs = "\n".join(str(step.get("run", "")) for step in static_job["steps"])
    assert "uv lock --check" in static_runs
    assert "uv sync --locked --group dev" in static_runs
    assert "--extra dev" not in static_runs
    assert "uv run --no-sync ruff check src tests scripts" in static_runs
    for expected_mypy_target in (
        "scripts/verify_distribution.py",
        "scripts/check_sarif_gate.py",
        "scripts/run_semgrep_gate.py",
        "scripts/run_pytest_shard.py",
    ):
        assert expected_mypy_target in static_runs
    assert "export_contracts --check" in static_runs
    assert "scripts/check_error_codes.py" in static_runs
    assert "scripts/generate_cli_reference.py" in static_runs
    assert "scripts/website/generate_fixtures.py --check" in static_runs
    assert "bun run --cwd web build" in static_runs
    assert "bun run --cwd web test" in static_runs
    assert "uv export --frozen --no-dev --no-emit-project --no-hashes" in static_runs
    assert "uv run --no-sync pip-audit" in static_runs
    assert "--no-deps --strict" in static_runs
    assert "bun audit --cwd web --prod --audit-level=high" in static_runs

    upload_step = next(
        s for s in static_job["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert upload_step["with"]["name"] == "web-static-assets"
    assert upload_step["with"]["path"] == "src/opendv/api/static"
    assert upload_step["with"]["retention-days"] == 7

    semgrep_job = jobs["semgrep"]
    semgrep_runs = "\n".join(str(step.get("run", "")) for step in semgrep_job["steps"])
    assert "scripts/run_semgrep_gate.py" in semgrep_runs
    assert "--allow-registry-outage" in semgrep_runs

    pytest_job = jobs["pytest"]
    assert set(pytest_job["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "windows-latest"}
    assert pytest_job["strategy"]["matrix"]["shard_index"] == [1, 2, 3, 4]
    assert pytest_job["strategy"]["fail-fast"] is False
    pytest_runs = "\n".join(str(step.get("run", "")) for step in pytest_job["steps"])
    assert "scripts/run_pytest_shard.py" in pytest_runs
    assert "--shard-total 4" in pytest_runs

    pkg_job = jobs["package-and-e2e"]
    assert pkg_job["needs"] == "static-gate"
    assert set(pkg_job["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "windows-latest"}
    pkg_runs = "\n".join(str(step.get("run", "")) for step in pkg_job["steps"])
    assert "uv build" in pkg_runs
    assert "scripts/verify_distribution.py" in pkg_runs
    assert "--sdist-smoke" in pkg_runs
    assert "--twine-check" in pkg_runs
    assert "bun run --cwd web playwright install chromium" in pkg_runs
    assert "bun run --cwd web test:e2e" in pkg_runs
    trace_upload = next(
        s for s in pkg_job["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert trace_upload["if"] == "failure()"
    assert trace_upload["with"]["path"] == "web/test-results/"

    gate_job = jobs["ci-gate"]
    assert gate_job["name"] == "CI Gate"
    assert gate_job["if"] == "always()"
    assert set(gate_job["needs"]) == {"static-gate", "semgrep", "pytest", "package-and-e2e"}


@pytest.mark.architecture
def test_codeql_pages_and_dependabot_hardening() -> None:
    """Assert CodeQL v4/SARIF gate, Pages split concurrency, CodeQL removal, & Dependabot."""
    assert not CODEQL_CONFIG_DIR.exists(), "Legacy .github/codeql/ directory must be deleted"

    codeql = _load_workflow(CODEQL_YML_PATH)
    codeql_on = codeql.get("on") or codeql.get(True)
    assert "workflow_call" in codeql_on
    assert "release/**" in codeql_on["pull_request"]["branches"]
    assert codeql["permissions"] == {"contents": "read"}

    analyze_job = codeql["jobs"]["analyze"]
    assert analyze_job["permissions"] == {
        "actions": "read",
        "contents": "read",
        "security-events": "write",
    }
    raw_codeql = CODEQL_YML_PATH.read_text(encoding="utf-8")
    assert "config-file" not in raw_codeql
    init_step = next(
        s for s in analyze_job["steps"] if str(s.get("uses", "")).startswith("github/codeql-action/init@")
    )
    analyze_step = next(
        s for s in analyze_job["steps"] if str(s.get("uses", "")).startswith("github/codeql-action/analyze@")
    )
    assert re.search(
        rf"{re.escape(str(init_step['uses']))}\s+#\s*v4\.",
        raw_codeql,
    ), "codeql-action/init must pin to v4 commit SHA with # v4.* comment"
    assert re.search(
        rf"{re.escape(str(analyze_step['uses']))}\s+#\s*v4\.",
        raw_codeql,
    ), "codeql-action/analyze must pin to v4 commit SHA with # v4.* comment"
    assert analyze_step["with"]["output"] == "sarif-results"
    assert "head.repo.full_name == github.repository" in str(analyze_step["with"]["upload"])
    analyze_runs = "\n".join(str(s.get("run", "")) for s in analyze_job["steps"])
    assert "scripts/check_sarif_gate.py sarif-results" in analyze_runs

    codeql_gate = codeql["jobs"]["codeql-gate"]
    assert codeql_gate["name"] == "CodeQL Gate"
    assert codeql_gate["if"] == "always()"
    assert codeql_gate["needs"] == "analyze"

    pages = _load_workflow(PAGES_YML_PATH)
    pages_on = pages.get("on") or pages.get(True)
    assert "release/**" in pages_on["pull_request"]["branches"]
    assert "pages-pr-" in str(pages["concurrency"]["group"])
    assert "pages-deploy" in str(pages["concurrency"]["group"])
    pages_build = pages["jobs"]["build"]
    assert pages_build["name"] == "Build, Test & Verify Website"
    pages_runs = "\n".join(str(s.get("run", "")) for s in pages_build["steps"])
    assert "bun test apps/opendv-website/tests" in pages_runs
    assert "bun run --cwd apps/opendv-website test:e2e" in pages_runs
    pages_trace = next(
        s for s in pages_build["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert pages_trace["if"] == "failure()"
    assert pages_trace["with"]["path"] == "apps/opendv-website/test-results/"

    assert DEPENDABOT_YML_PATH.is_file(), f"Missing {DEPENDABOT_YML_PATH}"
    dep = yaml.safe_load(DEPENDABOT_YML_PATH.read_text(encoding="utf-8"))
    meg = dep["multi-ecosystem-groups"]["monthly-dependencies"]
    assert meg["schedule"]["interval"] == "monthly"
    assert meg["open-pull-requests-limit"] == 1
    assert set(meg["update-types"]) == {"major", "minor", "patch"}
    updates = dep["updates"]
    ecosystems = {(u["package-ecosystem"], u["directory"]): u for u in updates}
    assert ("npm", "/web") not in ecosystems
    assert ("npm", "/apps/opendv-website") not in ecosystems
    for key in (
        ("uv", "/"),
        ("bun", "/web"),
        ("bun", "/apps/opendv-website"),
        ("github-actions", "/"),
    ):
        assert key in ecosystems, f"Dependabot missing {key}"
        entry = ecosystems[key]
        assert entry["multi-ecosystem-group"] == "monthly-dependencies"
        assert entry["patterns"] == ["*"]
        assert entry["cooldown"]["default-days"] == 7


@pytest.mark.architecture
def test_pyproject_wheel_packaging_configuration() -> None:
    """Assert `pyproject.toml` ships open-dv-py wheel/sdist, static UI, tiktoken BPE, & CLI."""
    assert PYPROJECT_PATH.is_file(), f"Missing {PYPROJECT_PATH}"
    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))

    assert data["project"]["name"] == "open-dv-py"
    assert data["project"]["scripts"]["opendv"] == "opendv.cli.main:main"
    assert "Development Status :: 4 - Beta" in data["project"]["classifiers"]
    assert "Development Status :: 5 - Production/Stable" not in data["project"]["classifiers"]
    assert "dev" in data["dependency-groups"]
    dev_deps_joined = " ".join(data["dependency-groups"]["dev"])
    assert "pip-audit" in dev_deps_joined
    assert "twine" in dev_deps_joined
    assert "dev" not in data["project"].get("optional-dependencies", {})

    wheel_cfg = data["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel_cfg["packages"] == ["src/opendv"]
    artifacts = set(wheel_cfg["artifacts"])
    assert "src/opendv/api/static/**" in artifacts
    assert "src/opendv/_tiktoken_data/**" in artifacts
    assert "src/opendv/grounding/kernel/iso_codes.json" in artifacts
    assert "src/opendv/grounding/providers/fibo/fibo-core-pack.json" in artifacts
    assert "src/opendv/grounding/providers/fibo/fibo_calibration.json" in artifacts
    assert "src/opendv/grounding/providers/glossary/example_glossary.yaml" in artifacts
    assert wheel_cfg["force-include"]["schemas/v2"] == "opendv/schemas/v2"
    for public_skill in (
        "opendv-copilot",
        "data-vault-2-modeling",
        "opendv-modeling",
        "opendv-grounding",
        "opendv-parsing",
    ):
        src_rel = f".agents/skills/{public_skill}"
        assert wheel_cfg["force-include"][src_rel] == f"opendv/skills/{public_skill}"
        assert (REPO_ROOT / src_rel / "SKILL.md").is_file()

    sdist_cfg = data["tool"]["hatch"]["build"]["targets"]["sdist"]
    sdist_includes = set(sdist_cfg["only-include"])
    assert {
        "src/opendv",
        "schemas/v2",
        "pyproject.toml",
        "README.md",
        "CHANGELOG.md",
        "LICENSE",
    } <= sdist_includes
    assert {"src/opendv/api/static/**", "src/opendv/_tiktoken_data/**"} <= set(sdist_cfg["artifacts"])

    # Confirm tracked non-generated package inputs exist on disk
    gitattributes_text = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "src/opendv/_tiktoken_data/** binary" in gitattributes_text
    assert (
        SRC_OPENDV_DIR / "_tiktoken_data" / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
    ).is_file()
    assert (SRC_OPENDV_DIR / "grounding" / "kernel" / "iso_codes.json").is_file()
    assert (
        SRC_OPENDV_DIR / "grounding" / "providers" / "fibo" / "fibo-core-pack.json"
    ).is_file()
    assert (
        SRC_OPENDV_DIR / "grounding" / "providers" / "fibo" / "fibo_calibration.json"
    ).is_file()
    assert (
        SRC_OPENDV_DIR / "grounding" / "providers" / "glossary" / "example_glossary.yaml"
    ).is_file()
    assert (SRC_OPENDV_DIR / "agents" / "packs" / "dv2-modeling-guide.md").is_file()
    pack_skills = sorted((SRC_OPENDV_DIR / "agents" / "packs").glob("*/SKILL.md"))
    assert len(pack_skills) == 6
    assert (REPO_ROOT / "schemas" / "v2" / "openapi.json").is_file()


@pytest.mark.architecture
def test_release_workflow_pypi_oidc_atomic_order_and_provenance() -> None:
    """Assert `workflow.yml` enforces tag ancestry, verify_distribution, publish-pypi -> release."""
    assert RELEASE_YML_PATH.is_file(), f"Missing {RELEASE_YML_PATH}"
    assert CODEQL_YML_PATH.is_file(), f"Missing {CODEQL_YML_PATH}"
    assert not LEGACY_RELEASE_YML_PATH.exists(), f"Remove legacy {LEGACY_RELEASE_YML_PATH}"

    parsed = _load_workflow(RELEASE_YML_PATH)
    on_cfg = parsed.get("on") or parsed.get(True)
    assert set(on_cfg.keys()) == {"push"}
    assert set(on_cfg["push"].keys()) == {"tags"}
    assert on_cfg["push"]["tags"] == ["v*"]
    assert parsed["permissions"] == {}

    jobs = parsed["jobs"]
    validate_job = jobs["validate-tag"]
    checkout_step = next(
        s for s in validate_job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout_step["with"]["fetch-depth"] == 0
    assert set(validate_job["outputs"].keys()) == {"tag", "version"}
    validate_run = "\n".join(str(s.get("run", "")) for s in validate_job["steps"])
    assert '! "$TAG" =~ (a|b|rc)[0-9]+$' in validate_run
    assert "git merge-base --is-ancestor HEAD refs/remotes/origin/main" in validate_run

    assert jobs["ci-gate"]["uses"] == "./.github/workflows/ci.yml"
    assert jobs["ci-gate"]["needs"] == "validate-tag"
    assert jobs["codeql-gate"]["uses"] == "./.github/workflows/codeql.yml"
    assert jobs["codeql-gate"]["needs"] == "validate-tag"

    build_job = jobs["verify-and-build"]
    assert build_job["permissions"] == {"contents": "read"}
    assert {"validate-tag", "ci-gate", "codeql-gate"} <= set(build_job["needs"])
    build_runs = [str(step.get("run", "")) for step in build_job["steps"]]
    web_idx = next(i for i, cmd in enumerate(build_runs) if "bun run --cwd web build" in cmd)
    pkg_idx = next(i for i, cmd in enumerate(build_runs) if "uv build" in cmd)
    assert web_idx < pkg_idx, "`bun run --cwd web build` must run before `uv build`"

    pkg_cmd = build_runs[pkg_idx]
    assert "scripts/verify_distribution.py" in pkg_cmd
    assert "--sdist-smoke" in pkg_cmd
    assert "--twine-check" in pkg_cmd
    assert "SHA256SUMS.txt" in pkg_cmd

    joined_build = "\n".join(build_runs)
    assert "CHANGELOG.md" in joined_build and "release-notes.md" in joined_build

    uploads = {
        s["with"]["name"]: s["with"]
        for s in build_job["steps"]
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    }
    assert "release-dist" in uploads and "release-meta" in uploads
    assert "dist/*.whl" in str(uploads["release-dist"]["path"])
    assert "dist/*.tar.gz" in str(uploads["release-dist"]["path"])

    pypi_job = jobs["publish-pypi"]
    pypi_needs = set(pypi_job["needs"])
    assert {"validate-tag", "ci-gate", "codeql-gate", "verify-and-build"} <= pypi_needs
    assert "publish-release" not in pypi_needs, (
        "publish-pypi must execute before publish-release"
    )
    assert pypi_job["environment"]["name"] == "pypi"
    assert pypi_job["permissions"] == {"id-token": "write"}
    uses_steps = [str(step.get("uses", "")) for step in pypi_job["steps"]]
    assert any(u.startswith("pypa/gh-action-pypi-publish@") for u in uses_steps)
    pypi_downloads = [
        s["with"]["name"]
        for s in pypi_job["steps"]
        if str(s.get("uses", "")).startswith("actions/download-artifact@")
    ]
    assert pypi_downloads == ["release-dist"]

    release_job = jobs["publish-release"]
    assert {
        "validate-tag",
        "ci-gate",
        "codeql-gate",
        "verify-and-build",
        "publish-pypi",
    } <= set(release_job["needs"])
    assert release_job["permissions"] == {
        "contents": "write",
        "id-token": "write",
        "attestations": "write",
    }
    rel_uses = [str(s.get("uses", "")) for s in release_job["steps"]]
    assert any(u.startswith("actions/attest-build-provenance@") for u in rel_uses)
    rel_runs = "\n".join(str(s.get("run", "")) for s in release_job["steps"])
    assert "https://pypi.org/pypi/open-dv-py/" in rel_runs
    assert "SHA256SUMS.txt" in rel_runs
    release_step = release_job["steps"][-1]
    assert release_step["env"]["GH_REPO"] == "${{ github.repository }}"
    assert '--repo "${GITHUB_REPOSITORY}"' in str(release_step["run"])
    assert "release-meta/release-notes.md" in str(release_step["run"])
    assert "release-meta/SHA256SUMS.txt" in str(release_step["run"])


@pytest.mark.architecture
def test_env_example_parity_with_src_opendv() -> None:
    """Assert `.env.example` documents all active `OPENDV_*` runtime env vars (`UAT-S2-13`)."""
    assert ENV_EXAMPLE_PATH.is_file(), f"Missing {ENV_EXAMPLE_PATH}"
    env_text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    assert "OPENDV_SECRET_PRECEDENCE=store_first" in env_text
    assert "OPENDV_ALLOWED_HOSTS" not in env_text

    documented_vars = set(_ENV_VAR_RE.findall(env_text))
    missing_expected = sorted(REQUIRED_ENV_VARS - documented_vars)
    assert not missing_expected, (
        f".env.example missing expected OPENDV runtime variables: {missing_expected}"
    )

    discovered_src_vars: set[str] = set()
    for py_file in sorted(SRC_OPENDV_DIR.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        if rel.startswith("src/opendv/api/static/"):
            continue
        discovered_src_vars.update(_ENV_VAR_RE.findall(py_file.read_text(encoding="utf-8")))

    undocumented = sorted(discovered_src_vars - documented_vars)
    assert not undocumented, (
        f"OPENDV_* variables used in src/opendv/ missing from .env.example: {undocumented}"
    )
