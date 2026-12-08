"""Static analysis mock guards enforcing testkit and mock isolation (T14 / REQ-MOCK-01).

Guards:
1. AST scan asserting zero testkit, mock, Fake*, and pytest imports/symbols in `src/opendv/`.
2. Root `pyproject.toml` parse asserting runtime dependencies exclude test/mock libraries.
3. Frontend `web/src/` cleanliness asserting zero mock exports or demo test harnesses.
4. `OpenDVService` starts empty asserting zero projects and 404 `RESOURCE_NOT_FOUND` fail-closed.
5. AST scan of `tests/` enforcing zero internal `opendv.*` mocks and zero duplicate inline harnesses.
"""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import pytest

from opendv.models import ErrorCode, OpenDVError
from opendv.service import OpenDVService
from tests.architecture.conftest import REPO_ROOT

PRODUCTION_PY_DIRS = ["src/opendv"]

BANNED_PRODUCTION_MODULES = {
    "opendv_" + "testkit",
    "tests.helpers",
    "unittest.mock",
    "mock",
    "pytest",
    "pytest_asyncio",
}

BANNED_PRODUCTION_IDENTIFIERS = {
    "deterministicmockharness",
    "fakeexternalmcpserver",
    "deterministic_adapter",
    "build_deterministic",
    "deterministic_seam",
    "_deterministic_shim",
    "sdk_shim",
}


@pytest.mark.architecture
@pytest.mark.hardening
@pytest.mark.parametrize("rel_dir", PRODUCTION_PY_DIRS)
def test_no_mock_or_testkit_imports_in_production(rel_dir: str) -> None:
    """Guard 1: Assert `src/opendv/` does not import mock, testkit, or test double shims."""
    target_dir = REPO_ROOT / rel_dir
    assert target_dir.is_dir(), f"Target directory does not exist: {target_dir}"

    py_files = sorted(target_dir.rglob("*.py"))
    assert py_files, f"No Python files found in {target_dir}"

    violations: list[str] = []
    for py_file in py_files:
        rel_path = py_file.relative_to(REPO_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            mod_names: list[str] = []
            if isinstance(node, ast.Import):
                mod_names.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod_names.append(node.module)
                mod_names.extend(f"{node.module}.{alias.name}" for alias in node.names)
                mod_names.extend(alias.name for alias in node.names)

            for mod in mod_names:
                top_mod = mod.split(".")[0]
                if top_mod in BANNED_PRODUCTION_MODULES or mod in BANNED_PRODUCTION_MODULES:
                    violations.append(f"{rel_path}:{node.lineno}: banned import '{mod}'")
                if any(b in mod.lower() for b in BANNED_PRODUCTION_IDENTIFIERS):
                    violations.append(
                        f"{rel_path}:{node.lineno}: banned test-double module import '{mod}'"
                    )

            if isinstance(node, ast.Name) and any(
                b in node.id.lower() for b in BANNED_PRODUCTION_IDENTIFIERS
            ):
                violations.append(
                    f"{rel_path}:{node.lineno}: banned identifier reference '{node.id}'"
                )
            elif isinstance(node, ast.Attribute) and any(
                b in node.attr.lower() for b in BANNED_PRODUCTION_IDENTIFIERS
            ):
                violations.append(
                    f"{rel_path}:{node.lineno}: banned attribute reference '{node.attr}'"
                )

    assert not violations, (
        f"Production source directory '{rel_dir}' contains forbidden mock/testkit references:\n"
        + "\n".join(violations)
    )


@pytest.mark.architecture
@pytest.mark.hardening
def test_production_pyproject_dependencies_exclude_testkit() -> None:
    """Guard 2: Assert root `pyproject.toml` runtime dependencies exclude test/mock tools."""
    pyproject_path = REPO_ROOT / "pyproject.toml"
    assert pyproject_path.is_file(), f"Missing {pyproject_path}"

    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    deps: list[str] = list(data.get("project", {}).get("dependencies", []))
    for extra_deps in data.get("project", {}).get("optional-dependencies", {}).values():
        deps.extend(extra_deps)

    banned = {"opendv-testkit", "pytest", "pytest-asyncio", "mock"}
    violations: list[str] = []
    for dep in deps:
        dep_clean = dep.split(">=")[0].split("==")[0].split("<")[0].split(";")[0].strip().lower()
        if dep_clean in banned:
            violations.append(f"pyproject.toml: runtime dependency '{dep_clean}'")

    assert not violations, (
        "Production runtime dependencies include testkit/pytest:\n" + "\n".join(violations)
    )


@pytest.mark.architecture
@pytest.mark.hardening
def test_typescript_sdk_cleanliness() -> None:
    """Guard 3: Assert `web/src/` has no Mock* exports or test-harness references."""
    web_src = REPO_ROOT / "web" / "src"
    assert web_src.is_dir(), f"Missing {web_src}"

    mock_export_re = re.compile(
        r"export\s+(?:(?:class|const|function|interface|type|enum)\s+Mock[A-Za-z0-9_]*|"
        r"\{[^}]*\bMock[A-Za-z0-9_]*[^}]*\}|\*\s+from\s+['\"][^'\"]*mock)"
    )
    banned_tokens = ("DeterministicMockHarness", "FakeExternalMcpServer", "MOCK_HARNESS")
    violations: list[str] = []
    for ts_file in sorted(web_src.rglob("*.ts*")):
        if (
            "tests" in ts_file.parts
            or "e2e" in ts_file.parts
            or ts_file.name == "types.generated.ts"
        ):
            continue
        content = ts_file.read_text(encoding="utf-8")
        for lineno, line in enumerate(content.splitlines(), start=1):
            if mock_export_re.search(line) or any(tok in line for tok in banned_tokens):
                rel = ts_file.relative_to(REPO_ROOT).as_posix()
                violations.append(f"{rel}:{lineno}: {line.strip()}")

    assert not violations, "web/src contains Mock* exports or test doubles:\n" + "\n".join(
        violations
    )


@pytest.mark.architecture
@pytest.mark.hardening
def test_platform_starts_empty_invariant(tmp_path: Path) -> None:
    """Guard 4: Assert fresh OpenDVService starts empty with zero projects and 404 fail-closed."""
    service = OpenDVService(
        workspace_root=tmp_path / "ws",
        state_dir=tmp_path / "state",
    )
    assert service.list_projects() == []

    with pytest.raises(OpenDVError) as exc_proj:
        service.get_project("proj-nonexistent-demo")
    assert exc_proj.value.error_code == ErrorCode.RESOURCE_NOT_FOUND
    assert exc_proj.value.http_status == 404


_ALLOWED_BOUNDARY_EXACT_SUFFIXES = (
    ".socket.getaddrinfo",
    ".httpx.Client",
    ".importlib.util.find_spec",
    ".importlib.import_module",
    ".shutil.which",
    ".os.fstat",
    ".os.open",
    ".os.path.realpath",
    ".urllib.request.url2pathname",
    ".asyncio.sleep",
)

_ALLOWED_BOUNDARY_PREFIXES = (
    "os,",
    "os.path,",
    "sys,",
    "shutil,",
    "tempfile,",
    "time,",
    "importlib,",
    "importlib.util,",
    "Path,",
    "zipfile.",
    "tarfile.",
    "sqlite3.",
    "acl,",
    "locks,",
    "proc_fs,",
    "sr,",
    "sr.asyncio,",
    "ir_mod.tempfile,",
    "zg.json,",
    "sg.os,",
    "sqlite_mod.os,",
    "sqlite_mod.uuid,",
)

_ALLOWED_STRING_TARGETS = (
    "socket.getaddrinfo",
    "subprocess.run",
    "importlib.util.find_spec",
    "importlib.import_module",
    "import_module",
    "shutil.which",
    "liteparse.LiteParse.parse",
    "scripts.vendor_fibo",
    "os.path.realpath",
    "resolve_cli_binary",
    "databricks",
    "pytesseract",
)

_HARNESS_CLASS_SUFFIXES = (
    "MockHarness",
    "StubHarness",
    "FakeHarness",
    "VaultHarness",
    "Step4Harness",
)

# Temporary per-file migration allowlist for Issue #266 (burn down to frozenset() in PRs 2-4).
LEGACY_INTERNAL_MOCK_ALLOWLIST: frozenset[str] = frozenset(
    {
        "tests/api/test_glossary_rest_routes.py",
        "tests/api/test_projects_routes.py",
        "tests/api/test_stage1_ingestion_api.py",
        "tests/cli/test_glossary_cli.py",
        "tests/cli/test_mcp_stdio.py",
        "tests/cli/test_model_cli_and_governance.py",
        "tests/cli/test_settings_cli_parity.py",
        "tests/cli/test_skills_cli.py",
        "tests/grounding/test_cli_rest_and_mcp_grounding.py",
        "tests/grounding/test_fibo_pack_v2_and_sync.py",
        "tests/grounding/test_glossary_bootstrap_and_steward_gate.py",
        "tests/parsing/test_format_parsers_and_hash_parity.py",
        "tests/parsing/test_local_source_containment.py",
        "tests/parsing/test_redaction_and_ocr.py",
        "tests/project/test_concurrency_and_leases.py",
        "tests/project/test_os_guards.py",
        "tests/project/test_store_conformance.py",
        "tests/service/test_bundle_security_and_cross_os.py",
        "tests/service/test_bundles_v2.py",
        "tests/service/test_discovery_cutover.py",
        "tests/service/test_lease_fencing_workflows.py",
        "tests/service/test_m3_4_l5_cutover.py",
        "tests/service/test_parsing_service_and_bridges.py",
        "tests/service/test_project_settings_wiring.py",
        "tests/service/test_stage1_queue_and_ocr.py",
        "tests/service/test_vault_storage_cutover.py",
        "tests/sources/test_adapters_and_document_map.py",
    }
)


def _scan_test_mock_violations(py_file: Path) -> list[str]:
    rel = py_file.relative_to(REPO_ROOT).as_posix()
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            bases = [ast.unparse(b) for b in node.bases]
            if any(
                b in ("AgentHarnessPort", "DeterministicMockHarness") for b in bases
            ) or node.name.endswith(_HARNESS_CLASS_SUFFIXES):
                found.append(f"{rel}:{node.lineno}: inline harness class '{node.name}'")
        elif isinstance(node, ast.Call):
            fn = ast.unparse(node.func)
            is_umock = (
                fn in ("patch", "MagicMock", "AsyncMock", "Mock", "create_autospec")
                or fn.startswith("unittest.mock.")
                or fn.endswith(
                    (".patch.object", ".patch.dict", ".MagicMock", ".AsyncMock", ".create_autospec")
                )
            )
            is_setattr = fn.endswith(".setattr")
            if not (is_umock or is_setattr):
                continue
            args_str = ", ".join(ast.unparse(a) for a in node.args[:2])
            kw_str = ", ".join(f"{kw.arg}={ast.unparse(kw.value)}" for kw in node.keywords)
            if (
                fn.endswith(("MagicMock", "AsyncMock", "Mock"))
                and not args_str
                and "wraps=" not in kw_str
            ):
                continue
            if fn.endswith("patch.dict"):
                t0 = ast.unparse(node.args[0]) if node.args else ""
                if t0 in ("os.environ", "sys.modules"):
                    continue
            first_arg = ast.unparse(node.args[0]) if node.args else ""
            second_arg = ast.unparse(node.args[1]) if len(node.args) > 1 else ""
            raw_target = first_arg.strip("\"'")
            combo = f"{first_arg}, {second_arg}".replace("'", "").replace('"', "")
            if any(raw_target.endswith(sfx) for sfx in _ALLOWED_BOUNDARY_EXACT_SUFFIXES):
                continue
            if any(combo.startswith(pfx) for pfx in _ALLOWED_BOUNDARY_PREFIXES):
                continue
            if any(tok in raw_target for tok in _ALLOWED_STRING_TARGETS):
                continue
            found.append(f"{rel}:{node.lineno}: forbidden internal mock {fn}({args_str})")
    return found


@pytest.mark.architecture
@pytest.mark.hardening
def test_no_internal_opendv_mocks_in_tests() -> None:
    """Guard 5: Forbid internal `opendv.*` mocks and duplicate inline harnesses across `tests/`."""
    tests_dir = REPO_ROOT / "tests"
    exempt = {
        "tests/architecture/test_mock_guards.py",
        "tests/helpers/mock_harness.py",
        "tests/conftest.py",
    }
    unlisted_violations: list[str] = []
    files_with_violations: set[str] = set()

    for py_file in sorted(tests_dir.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        if rel in exempt:
            continue
        found = _scan_test_mock_violations(py_file)
        if found:
            files_with_violations.add(rel)
            if rel not in LEGACY_INTERNAL_MOCK_ALLOWLIST:
                unlisted_violations.extend(found)

    stale_allowlist = sorted(LEGACY_INTERNAL_MOCK_ALLOWLIST - files_with_violations)
    assert not stale_allowlist, (
        "Stale entries in LEGACY_INTERNAL_MOCK_ALLOWLIST (remove cleaned/deleted files!):\n"
        + "\n".join(f"  - {entry}" for entry in stale_allowlist)
    )
    assert not unlisted_violations, (
        "Forbidden internal `opendv.*` mocks or duplicate inline harnesses detected!\n"
        "Use real OpenDVService + tmp_path SQLite/DuckDB or tests.helpers.DeterministicMockHarness:\n"
        + "\n".join(f"  - {v}" for v in unlisted_violations)
    )
