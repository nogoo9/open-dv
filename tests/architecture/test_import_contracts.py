"""AST scan of module imports enforcing strict layered boundaries (T13)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.architecture.conftest import REPO_ROOT


def _resolve_relative_import(
    file_path: Path,
    package_root: Path,
    level: int,
    module: str | None,
) -> str | None:
    """Resolve a relative Python import against `package_root` into a dotted module path."""
    try:
        rel = file_path.relative_to(package_root)
    except ValueError:
        return module
    pkg_parts = list(rel.parent.parts)
    up = level - 1
    if up > len(pkg_parts):
        return module
    base_parts = pkg_parts[: len(pkg_parts) - up] if up > 0 else pkg_parts
    base = ".".join(base_parts)
    if module:
        return f"{base}.{module}" if base else module
    return base or None


def get_imports(
    file_path: Path,
    *,
    package_root: Path | None = None,
    include_from_targets: bool = False,
) -> list[tuple[int, str]]:
    """Extract all import module names with line numbers from a Python file via AST,
    including static imports, optional relative imports, and dynamic importlib / dunder calls.
    """
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            resolved_mod = node.module
            if node.level > 0 and package_root is not None:
                resolved_mod = _resolve_relative_import(
                    file_path, package_root, node.level, node.module
                )
            if resolved_mod:
                if include_from_targets and node.names and not any(
                    a.name == "*" for a in node.names
                ):
                    for alias in node.names:
                        imports.append((node.lineno, f"{resolved_mod}.{alias.name}"))
                else:
                    imports.append((node.lineno, resolved_mod))
        elif isinstance(node, ast.Call) and (
            (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "import_module"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            )
            or (
                isinstance(node.func, ast.Name)
                and node.func.id in ("import_module", "__import__")
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            )
        ):
            imports.append((node.lineno, node.args[0].value))
    return imports


V2_LAYER_BANS: dict[str, tuple[bool, set[str], set[str]]] = {
    # (required_in_v2_1, banned_prefixes, allowed_exceptions)
    "src/opendv/models": (
        True,
        {
            "opendv.project",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.verifier",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "duckdb",
            "sqlglot",
            "networkx",
            "fastapi",
            "starlette",
            "typer",
            "mcp",
            "rdflib",
            "pyarrow",
            "yaml",
            "httpx",
            "keyring",
            "jinja2",
            "openpyxl",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "sqlite3",
            "anthropic",
            "google",
            "tiktoken",
            "jsonschema",
            "uvicorn",
            "docx",
            "pytesseract",
            "PIL",
            "databricks",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/grounding": (
        True,
        {
            "opendv.project",
            "opendv.parsing",
            "opendv.sources",
            "opendv.verifier",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "duckdb",
            "sqlglot",
            "sqlite3",
            "pyarrow",
            "openpyxl",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "docx",
            "pytesseract",
            "PIL",
            "databricks",
            "urllib",
            "http",
            "socket",
            "subprocess",
            "httpx",
            "requests",
            "aiohttp",
            "anthropic",
            "google",
            "fastapi",
            "starlette",
            "typer",
            "mcp",
            "rdflib",
            "yaml",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/grounding/kernel": (
        True,
        {
            "opendv.project",
            "opendv.grounding.providers",
            "opendv.grounding.structured",
            "opendv.grounding.unstructured",
        },
        set(),
    ),
    "src/opendv/grounding/structured": (
        True,
        {
            "opendv.project",
            "opendv.grounding.providers",
            "opendv.grounding.unstructured",
        },
        set(),
    ),
    "src/opendv/grounding/unstructured": (
        True,
        {
            "opendv.grounding.providers",
            "opendv.grounding.structured",
            "opendv.parsing",
        },
        set(),
    ),
    "src/opendv/parsing": (
        True,
        {
            "opendv.project",
            "opendv.sources",
            "opendv.grounding",
            "opendv.verifier",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "typer",
            "fastapi",
            "starlette",
            "mcp",
            "httpx",
            "s3fs",
            "fsspec",
            "keyring",
            "duckdb",
            "sqlglot",
            "pyarrow",
            "openpyxl",
            "rdflib",
            "anthropic",
            "google",
            "subprocess",
            "yaml",
            "pypdf",
            "pypdfium2",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/sources": (
        True,
        {
            "opendv.project",
            "opendv.sources.fibo",
            "opendv.parsing",
            "opendv.verifier",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "fastapi",
            "starlette",
            "sqlglot",
            "typer",
            "mcp",
            "rdflib",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/verifier": (
        True,
        {
            "opendv.project",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "duckdb",
            "sqlglot",
            "fastapi",
            "starlette",
            "typer",
            "mcp",
            "rdflib",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/storage": (
        True,
        {
            "opendv.project",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.verifier",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "fastapi",
            "starlette",
            "typer",
            "mcp",
            "rdflib",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "opendv_*",
        },
        {"opendv.verifier.ports"},
    ),
    "src/opendv/agents": (
        True,
        {
            "opendv.project",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "duckdb",
            "sqlglot",
            "fastapi",
            "starlette",
            "typer",
            "rdflib",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/modeling": (
        True,
        {
            "opendv.project",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.storage",
            "opendv.agents",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "duckdb",
            "sqlglot",
            "fastapi",
            "starlette",
            "typer",
            "mcp",
            "rdflib",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/project": (
        True,
        {
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.verifier",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "duckdb",
            "sqlglot",
            "networkx",
            "fastapi",
            "starlette",
            "typer",
            "mcp",
            "rdflib",
            "pyarrow",
            "yaml",
            "httpx",
            "requests",
            "aiohttp",
            "keyring",
            "jinja2",
            "openpyxl",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "anthropic",
            "google",
            "tiktoken",
            "jsonschema",
            "uvicorn",
            "docx",
            "pytesseract",
            "PIL",
            "databricks",
            "urllib",
            "http",
            "socket",
            "subprocess",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/project/core": (
        True,
        {
            "opendv.project.stores",
            "sqlite3",
        },
        set(),
    ),
    "src/opendv/project/stores": (
        True,
        {
            "opendv.project.core",
        },
        set(),
    ),
    "src/opendv/project/_os": (
        True,
        {
            "opendv.project.core",
            "opendv.project.stores",
            "opendv.project.spi",
            "sqlite3",
        },
        set(),
    ),
    "src/opendv/service": (
        True,
        {
            "opendv.sources.fibo",
            "opendv.api",
            "opendv.cli",
            "fastapi",
            "starlette",
            "typer",
            "rdflib",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "sqlite3",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/constraints": (
        True,
        {
            "opendv.scoring",
            "opendv.verifier",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.storage",
            "opendv.project",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "duckdb",
            "sqlglot",
            "networkx",
            "fastapi",
            "starlette",
            "typer",
            "mcp",
            "rdflib",
            "pyarrow",
            "yaml",
            "httpx",
            "requests",
            "aiohttp",
            "keyring",
            "jinja2",
            "openpyxl",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "sqlite3",
            "anthropic",
            "google",
            "tiktoken",
            "jsonschema",
            "uvicorn",
            "docx",
            "pytesseract",
            "PIL",
            "databricks",
            "urllib",
            "http",
            "socket",
            "subprocess",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/scoring": (
        True,
        {
            "opendv.constraints",
            "opendv.verifier",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.storage",
            "opendv.project",
            "opendv.agents",
            "opendv.modeling",
            "opendv.service",
            "opendv.api",
            "opendv.cli",
            "duckdb",
            "sqlglot",
            "networkx",
            "fastapi",
            "starlette",
            "typer",
            "mcp",
            "rdflib",
            "pyarrow",
            "yaml",
            "httpx",
            "requests",
            "aiohttp",
            "keyring",
            "jinja2",
            "openpyxl",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "sqlite3",
            "anthropic",
            "google",
            "tiktoken",
            "jsonschema",
            "uvicorn",
            "docx",
            "pytesseract",
            "PIL",
            "databricks",
            "urllib",
            "http",
            "socket",
            "subprocess",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/api": (
        True,
        {
            "opendv.project",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.verifier",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.agents",
            "opendv.modeling",
            "opendv.cli",
            "typer",
            "duckdb",
            "sqlglot",
            "rdflib",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "opendv_*",
        },
        set(),
    ),
    "src/opendv/cli": (
        True,
        {
            "opendv.project",
            "opendv.grounding",
            "opendv.parsing",
            "opendv.sources",
            "opendv.verifier",
            "opendv.constraints",
            "opendv.scoring",
            "opendv.storage",
            "opendv.agents",
            "opendv.modeling",
            "opendv.api",
            "fastapi",
            "starlette",
            "duckdb",
            "sqlglot",
            "rdflib",
            "liteparse",
            "pypdf",
            "pypdfium2",
            "opendv_*",
        },
        set(),
    ),
}

PER_FILE_IMPORT_EXCEPTIONS: dict[str, set[str]] = {
    "src/opendv/grounding/providers/glossary/loader.py": {"yaml"},
}


def _matches_prefix(mod: str, rule: str) -> bool:
    if rule.endswith("_*"):
        return mod.split(".")[0].startswith(rule[:-1])
    return mod == rule or mod.startswith(f"{rule}.")


@pytest.mark.architecture
@pytest.mark.parametrize("target_rel_dir,rule_spec", V2_LAYER_BANS.items())
def test_v2_import_contracts(
    target_rel_dir: str,
    rule_spec: tuple[bool, set[str], set[str]],
) -> None:
    """Enforce the strict 5-layer V2 DAG across `src/opendv/` without skips."""
    required, banned, exceptions = rule_spec
    target_dir = REPO_ROOT / target_rel_dir
    py_files = sorted(target_dir.rglob("*.py")) if target_dir.is_dir() else []
    if not py_files:
        assert not required, f"Required V2 layer directory missing or empty: {target_dir}"
        return

    src_root = REPO_ROOT / "src"
    violations: list[str] = []
    for py_file in py_files:
        rel_path = py_file.relative_to(REPO_ROOT)
        rel_posix = rel_path.as_posix()
        file_exceptions = exceptions | PER_FILE_IMPORT_EXCEPTIONS.get(rel_posix, set())
        for lineno, mod in get_imports(
            py_file, package_root=src_root, include_from_targets=True
        ):
            if any(_matches_prefix(mod, exc) for exc in file_exceptions):
                continue
            if any(_matches_prefix(mod, b) for b in banned):
                violations.append(f"{rel_posix}:{lineno}: banned V2 import '{mod}'")

    assert not violations, (
        f"V2 layering contract violations detected in '{target_rel_dir}':\n"
        + "\n".join(violations)
    )
