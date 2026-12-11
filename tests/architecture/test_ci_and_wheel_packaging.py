"""Architecture Gate: CI workflow parity, wheel packaging config, and `.env.example` sync."""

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
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"
SRC_OPENDV_DIR = REPO_ROOT / "src" / "opendv"

_ENV_VAR_RE = re.compile(r"\b(OPENDV_[A-Z0-9_]+)\b")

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


@pytest.mark.architecture
def test_ci_workflow_dual_os_and_zero_skip_gates() -> None:
    """Assert `.github/workflows/ci.yml` enforces dual OS, lock check, wheel build, & 0 skips."""
    assert CI_YML_PATH.is_file(), f"Missing {CI_YML_PATH}"
    raw_ci = CI_YML_PATH.read_text(encoding="utf-8")
    parsed: dict[str, Any] = yaml.safe_load(raw_ci)

    on_cfg = parsed.get("on") or parsed.get(True)
    assert "workflow_call" in on_cfg, "ci.yml must support workflow_call for release gating"

    job = parsed["jobs"]["validate-v2"]
    matrix_os = job["strategy"]["matrix"]["os"]
    assert set(matrix_os) == {"ubuntu-latest", "windows-latest"}

    steps = job["steps"]
    runs = [str(step.get("run", "")) for step in steps]
    joined = "\n".join(runs)

    assert "uv lock --check" in joined
    assert "uv sync --locked --group dev" in joined
    assert "--extra dev" not in joined
    assert "bun x --cwd web" not in joined
    assert "bun run --cwd web playwright install" in joined
    assert "uv run mypy src tests/helpers" in joined

    web_build_idx = next(
        i for i, cmd in enumerate(runs) if "bun run --cwd web build" in cmd
    )
    wheel_idx = next(
        i for i, cmd in enumerate(runs) if "uv build --wheel" in cmd
    )
    assert web_build_idx < wheel_idx, (
        "`bun run --cwd web build` must execute strictly before `uv build --wheel`"
    )

    wheel_cmd = runs[wheel_idx]
    for required_asset in (
        "open_dv_py-*.whl",
        "opendv/api/static/index.html",
        "opendv/api/static/assets/tokens.css",
        "opendv/api/static/assets/guide/intro.json",
        "opendv/_tiktoken_data/9b5ad71b2ce5302211f9c61530b329a4922fc6a4",
        "opendv/grounding/kernel/iso_codes.json",
        "opendv/grounding/providers/fibo/fibo-core-pack.json",
        "opendv/grounding/providers/fibo/fibo_calibration.json",
        "opendv/grounding/providers/glossary/example_glossary.yaml",
        "opendv/agents/packs/dv2-modeling-guide.md",
        "opendv/agents/packs/",
        "opendv/schemas/v2/",
        "opendv/skills/",
        "data-vault-2-modeling",
        "skills list",
        "opendv --help",
        "agents list",
        "model spec",
        "opendv.cli.main",
    ):
        assert required_asset in wheel_cmd, f"Wheel check missing '{required_asset}'"

    pytest_cmds = [
        cmd
        for cmd in runs
        if "pytest" in cmd and '-m "not live_provider"' in cmd
    ]
    assert len(pytest_cmds) == 1
    pytest_cmd = pytest_cmds[0]
    assert '-o addopts=""' in pytest_cmd
    assert "-rs" in pytest_cmd
    assert "skipped" in pytest_cmd, "CI pytest step must fail when any test is skipped"

    assert "bun run --cwd apps/opendv-website build" in joined
    assert "bun test apps/opendv-website/tests" in joined
    assert PAGES_YML_PATH.is_file(), f"Missing {PAGES_YML_PATH}"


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
    assert {"src/opendv", "schemas/v2", "pyproject.toml", "README.md", "CHANGELOG.md", "LICENSE"} <= sdist_includes
    assert {"src/opendv/api/static/**", "src/opendv/_tiktoken_data/**"} <= set(sdist_cfg["artifacts"])

    # Confirm tracked non-generated package inputs exist on disk
    gitattributes_text = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "src/opendv/_tiktoken_data/** binary" in gitattributes_text
    assert (
        SRC_OPENDV_DIR / "_tiktoken_data" / "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
    ).is_file()
    assert (
        SRC_OPENDV_DIR / "grounding" / "kernel" / "iso_codes.json"
    ).is_file()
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
def test_release_workflow_pypi_oidc_and_packaging() -> None:
    """Assert `.github/workflows/workflow.yml` builds web+wheel+sdist and publishes to PyPI via OIDC."""
    assert RELEASE_YML_PATH.is_file(), f"Missing {RELEASE_YML_PATH}"
    assert CODEQL_YML_PATH.is_file(), f"Missing {CODEQL_YML_PATH}"
    assert not LEGACY_RELEASE_YML_PATH.exists(), f"Remove legacy {LEGACY_RELEASE_YML_PATH}"

    codeql_parsed: dict[str, Any] = yaml.safe_load(CODEQL_YML_PATH.read_text(encoding="utf-8"))
    codeql_on = codeql_parsed.get("on") or codeql_parsed.get(True)
    assert "workflow_call" in codeql_on, "codeql.yml must support workflow_call for release gating"

    raw_rel = RELEASE_YML_PATH.read_text(encoding="utf-8")
    parsed: dict[str, Any] = yaml.safe_load(raw_rel)
    on_cfg = parsed.get("on") or parsed.get(True)
    assert set(on_cfg.keys()) == {"push"}
    assert set(on_cfg["push"].keys()) == {"tags"}
    assert on_cfg["push"]["tags"] == ["v*"]

    jobs = parsed["jobs"]
    validate_job = jobs["validate-tag"]
    checkout_step = next(
        s for s in validate_job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout_step["with"]["fetch-depth"] == 0
    validate_run = "\n".join(str(s.get("run", "")) for s in validate_job["steps"])
    assert '! "$TAG" =~ (a|b|rc)[0-9]+$' in validate_run
    assert "git merge-base --is-ancestor HEAD refs/remotes/origin/main" in validate_run

    assert jobs["ci-gate"]["uses"] == "./.github/workflows/ci.yml"
    assert jobs["ci-gate"]["needs"] == "validate-tag"
    assert jobs["codeql-gate"]["uses"] == "./.github/workflows/codeql.yml"
    assert jobs["codeql-gate"]["needs"] == "validate-tag"

    build_job = jobs["verify-and-build"]
    assert {"validate-tag", "ci-gate", "codeql-gate"} <= set(build_job["needs"])
    build_runs = [str(step.get("run", "")) for step in build_job["steps"]]
    web_idx = next(i for i, cmd in enumerate(build_runs) if "bun run --cwd web build" in cmd)
    pkg_idx = next(i for i, cmd in enumerate(build_runs) if "uv build" in cmd)
    assert web_idx < pkg_idx, "`bun run --cwd web build` must run before `uv build`"

    pkg_cmd = build_runs[pkg_idx]
    for token in (
        "open_dv_py-*.whl",
        "open_dv_py-*.tar.gz",
        "opendv/api/static/index.html",
        "opendv/api/static/assets/tokens.css",
        "opendv/_tiktoken_data/9b5ad71b2ce5302211f9c61530b329a4922fc6a4",
        "opendv/skills/",
        "opendv --json doctor",
        "resolve_cl100k_encoding",
        "opendv.cli.main",
    ):
        assert token in pkg_cmd, f"workflow.yml build verification missing '{token}'"

    joined_build = "\n".join(build_runs)
    assert "CHANGELOG.md" in joined_build and "release-notes.md" in joined_build

    release_job = jobs["publish-release"]
    assert {"validate-tag", "ci-gate", "codeql-gate", "verify-and-build"} <= set(
        release_job["needs"]
    )
    release_step = release_job["steps"][-1]
    assert release_step["env"]["GH_REPO"] == "${{ github.repository }}"
    assert '--repo "${GITHUB_REPOSITORY}"' in str(release_step["run"])

    pypi_job = jobs["publish-pypi"]
    assert {
        "validate-tag",
        "ci-gate",
        "codeql-gate",
        "verify-and-build",
        "publish-release",
    } <= set(pypi_job["needs"])
    assert pypi_job["environment"]["name"] == "pypi"
    assert pypi_job["permissions"]["id-token"] == "write"
    uses_steps = [str(step.get("uses", "")) for step in pypi_job["steps"]]
    assert any(u.startswith("pypa/gh-action-pypi-publish@") for u in uses_steps)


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
