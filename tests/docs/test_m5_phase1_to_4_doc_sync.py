"""V2 documentation synchronization & link integrity verification (`docs/`, root docs, `.agents/`)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = REPO_ROOT / "docs"
MAX_SITEMAP_BYTES = 15_360

ACTIVE_V2_DOCS = [
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    "DESIGN.md",
    "docs/ARCHITECTURE.md",
    "docs/16-cli-reference.md",
    "docs/29-discovery-grounding-and-evolution-scenarios.md",
    "docs/30-enterprise-dv2-modeling-and-loop-engineering.md",
    "docs/31-v2-e2e-requirements-gaps-and-uat-spec.md",
    "docs/32-v2-user-experience-and-scenario-guide.md",
    "docs/components/grounding/README.md",
    "docs/components/grounding/user-guide.md",
    "docs/components/grounding/contributor-guide.md",
    "docs/components/modeling/README.md",
    "docs/components/modeling/user-guide.md",
    "docs/components/modeling/contributor-guide.md",
    "docs/components/parsing/README.md",
    "docs/components/parsing/user-guide.md",
    "docs/components/parsing/contributor-guide.md",
    "docs/components/project/README.md",
    "docs/components/project/user-guide.md",
    "docs/components/project/contributor-guide.md",
    "docs/components/constraints/README.md",
    "docs/components/constraints/user-guide.md",
    "docs/components/constraints/contributor-guide.md",
    "docs/components/scoring/README.md",
    "docs/components/scoring/user-guide.md",
    "docs/components/scoring/contributor-guide.md",
    "docs/components/conformance/README.md",
    "docs/components/conformance/user-guide.md",
    "docs/components/conformance/contributor-guide.md",
    "docs/designs/SITEMAP.md",
    "docs/designs/platform-workflow-vision.md",
    "docs/designs/project-state-component.md",
    "docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md",
    "docs/designs/ontology-grounding-engine-and-fibo-pack.md",
    "docs/designs/unstructured-ontology-grounding-and-step4-unification.md",
    "docs/designs/unstructured-parsing-engine.md",
    "docs/designs/v2-clean-sheet-architecture.md",
    "docs/designs/v2-workbench-ui-design.md",
    "docs/designs/app-e2e-experience-redesign.md",
    "docs/designs/harness-readiness-and-cli-parity-design.md",
    "docs/guide/introduction.md",
    "docs/guide/technical-whitepaper.md",
    "docs/guide/ontology-lifecycle-glossary.md",
    "examples/v2_asset_management/README.md",
]

ALL_DESIGN_DOCS = (
    "docs/designs/dv2-modeling-engine-and-governance.md",
    "docs/designs/educational-website-and-dual-video-redesign.md",
    "docs/designs/generalize-unstructured-document-enrichment.md",
    "docs/designs/website-engineering-blog-and-ia-refactor.md",
    "docs/designs/stage1-upload-ocr-queue-and-catalog.md",
    "docs/designs/stage-2-business-concepts-enhancements.md",
    "docs/designs/stage2-binding-grounding-accountability-and-ui-fixes.md",
    "docs/designs/stage-3-modeling-visibility-and-interrupts.md",
    "docs/designs/structured-anchored-unstructured-enrichment.md",
    "docs/designs/v2.1.0-release-readiness-and-consolidation.md",
    "docs/designs/cicd-security-and-resilience.md",
    "docs/designs/v2.1.0-final-docs-glossary-and-blog-overhaul.md",
    "docs/designs/vault-constraints-and-scoring-components.md",
    "docs/designs/enterprise-100k-table-scaling.md",
)

HISTORICAL_AND_THEORY_DOCS = [
    *[
        p.relative_to(REPO_ROOT).as_posix()
        for p in sorted(DOCS_DIR.glob("[0-2][0-9]*.md"))
        if p.name != "16-cli-reference.md" and int(p.name[:2]) <= 28
    ],
    *[
        p.relative_to(REPO_ROOT).as_posix()
        for p in sorted((DOCS_DIR / "archive" / "legacy-v1").glob("*.md"))
    ],
    "docs/DV2_AGENT_REFERENCE_GUIDE.md",
]

_SUPERSESSION_CONTEXT_RE = re.compile(
    r"(?:supersed|removed|replac|retir|delet|no longer|without\b|zero\b|"
    r"eliminat|historical|legacy\b|obsolete|deprecat|clean-sheet|alignment)",
    re.IGNORECASE,
)

_ACTIVE_STALE_TOKEN_PATTERNS = [
    ("local_token", re.compile(r"\.local_token\b")),
    ("#token=", re.compile(r"#token=")),
    ("X-OpenDV-Workbench", re.compile(r"X-OpenDV-Workbench")),
    ("OPENDV_WAIVER_KEY", re.compile(r"\bOPENDV_WAIVER_KEY\b")),
    ("STUDIO_ALREADY_INITIALIZED", re.compile(r"\bSTUDIO_ALREADY_INITIALIZED\b")),
    ("SESSION_JOB_ACTIVE", re.compile(r"\bSESSION_JOB_ACTIVE\b")),
    ("OntologyStudioApp", re.compile(r"\bOntologyStudioApp(?:\.tsx)?\b")),
    ("PipelineBuilderView", re.compile(r"\bPipelineBuilderView(?:\.tsx)?\b")),
    ("3-Level Explorer Overview", re.compile(r"3-Level Explorer Overview")),
]


def _read_doc(rel_path: str) -> str:
    path = REPO_ROOT / rel_path
    assert path.is_file(), f"Missing documentation file: {rel_path}"
    return path.read_text(encoding="utf-8")


def _strip_fenced_blocks(text: str, *, strip_inline_code: bool = False) -> str:
    stripped = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    if strip_inline_code:
        stripped = re.sub(r"``[^\n]*?``|`[^`\n]+`", "", stripped)
    return stripped


def _find_broken_relative_links(
    rel_paths: list[str] | tuple[str, ...],
    *,
    strip_inline_code: bool = False,
) -> list[str]:
    broken: list[str] = []
    for rel_path in rel_paths:
        doc_path = REPO_ROOT / rel_path
        assert doc_path.is_file(), f"Missing documentation file: {rel_path}"
        stripped = _strip_fenced_blocks(
            doc_path.read_text(encoding="utf-8"),
            strip_inline_code=strip_inline_code,
        )
        for raw_target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", stripped):
            clean = raw_target.split("#", 1)[0].strip()
            if not clean or clean.startswith(("http://", "https://", "mailto:", "file:")):
                continue
            resolved = (doc_path.parent / clean).resolve()
            if not resolved.exists():
                broken.append(f"{rel_path}: {raw_target} -> {resolved}")
    return broken


def _extract_python_blocks(text: str) -> list[str]:
    return re.findall(r"```python\r?\n(.*?)```", text, flags=re.DOTALL)


@pytest.mark.parametrize("rel_path", ACTIVE_V2_DOCS)
def test_active_v2_docs_no_localhost_8000(rel_path: str) -> None:
    """Active V2 guides must use 127.0.0.1:8420 rather than legacy localhost:8000."""
    text = _read_doc(rel_path)
    assert "localhost:8000" not in text.lower(), (
        f"{rel_path} still cites legacy 'localhost:8000' instead of 127.0.0.1:8420"
    )


@pytest.mark.parametrize("rel_path", ACTIVE_V2_DOCS)
def test_active_v2_docs_no_stale_v1_instructions(rel_path: str) -> None:
    """Active V2 docs must not instruct legacy V1 auth/token/UI flows."""
    text = _read_doc(rel_path)
    violations: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if _SUPERSESSION_CONTEXT_RE.search(line):
            continue
        for label, pat in _ACTIVE_STALE_TOKEN_PATTERNS:
            if pat.search(line):
                violations.append(f"L{lineno} ({label}): {line.strip()[:100]}")

    assert not violations, f"{rel_path} contains stale V1 references:\n" + "\n".join(violations)


def test_agents_claude_readme_design_v2_sync() -> None:
    """Root docs (AGENTS.md, CLAUDE.md, README.md, DESIGN.md) reflect V2 architecture & AA tokens."""
    for rel_path in ("AGENTS.md", "CLAUDE.md", "README.md"):
        text = _read_doc(rel_path)
        for token in (
            "DESIGN.md",
            "src/opendv/",
            "web/",
            "schemas/v2/",
            "VaultSchemaIR v2.0",
            "Budget Meter",
            "Run Explorer",
            "Project Hub",
            "Guide",
            "5-Zone",
        ):
            assert token in text, f"{rel_path} missing V2 token '{token}'"
        assert re.search(r"\b4-[Ss]tage\b", text), f"{rel_path} missing 4-Stage workflow mention"
        for lineno, line in enumerate(text.splitlines(), 1):
            if "opendvctl" in line and not _SUPERSESSION_CONTEXT_RE.search(line):
                pytest.fail(
                    f"{rel_path}:L{lineno} cites removed opendvctl outside supersession note: {line}"
                )

    claude_text = _read_doc("CLAUDE.md")
    for token in ("#57554f", "#8f442d", "5,000", "--allow-remote-unauthenticated", "AGENT_NOT_CONFIGURED"):
        assert token in claude_text, f"CLAUDE.md missing '{token}'"

    design_text = _read_doc("DESIGN.md")
    for token in (
        "#57554f",
        "#8f442d",
        "--sal-ink",
        "--sat-ink",
        "--pii-ink",
        "--pass-ink",
        "--danger-ink",
        ":focus-visible",
        "@xyflow/react",
        "Project Hub",
        "Run Explorer",
        "Guide",
        "Settings",
        "4-Stage",
        "Budget Meter",
        ".opendv.zip",
        "web/src/styles/tokens.css",
        "apps/opendv-website/src/styles/tokens.css",
    ):
        assert token in design_text, f"DESIGN.md missing V2 token/chrome item '{token}'"


@pytest.mark.parametrize("rel_path", HISTORICAL_AND_THEORY_DOCS)
def test_all_historical_and_reference_docs_have_v2_notice(rel_path: str) -> None:
    """Every `docs/00..28`, `docs/33`, and `DV2_AGENT_REFERENCE_GUIDE.md` carries a V2 header notice."""
    text = _read_doc(rel_path)
    header_window = "\n".join(text.splitlines()[:15])
    assert "V2" in header_window, f"{rel_path} missing top V2 alignment/supersession notice"
    assert "SITEMAP.md" in header_window or "v2-clean-sheet-architecture.md" in header_window, (
        f"{rel_path} top notice must link docs/designs/SITEMAP.md or v2-clean-sheet-architecture.md"
    )


def test_all_docs_python_blocks_compile() -> None:
    """Every fenced ```python block across `docs/**/*.md` must compile cleanly."""
    total_blocks = 0
    for md_path in sorted(DOCS_DIR.rglob("*.md")):
        text = md_path.read_text(encoding="utf-8")
        for idx, block in enumerate(_extract_python_blocks(text), 1):
            total_blocks += 1
            try:
                compile(block, f"{md_path.relative_to(REPO_ROOT)}:block_{idx}", "exec")
            except SyntaxError as err:
                pytest.fail(f"Python syntax error in {md_path} block #{idx}: {err}")
    assert total_blocks >= 11, f"Expected >= 11 python blocks in docs/, found {total_blocks}"


def test_active_v2_docs_relative_markdown_links_resolve() -> None:
    """All relative markdown links in active V2 docs must resolve cleanly on disk."""
    broken = _find_broken_relative_links(ACTIVE_V2_DOCS)
    assert not broken, "Broken relative markdown links in active V2 docs:\n" + "\n".join(broken)


def test_all_design_docs_links_and_sitemap_registration() -> None:
    """Remaining `docs/designs/*.md` specs resolve links, register in SITEMAP, and stay indexed."""
    broken = _find_broken_relative_links(ALL_DESIGN_DOCS, strip_inline_code=True)
    assert not broken, "Broken relative markdown links in ALL_DESIGN_DOCS:\n" + "\n".join(broken)

    sitemap_path = DOCS_DIR / "designs" / "SITEMAP.md"
    sitemap_bytes = sitemap_path.read_bytes()
    assert len(sitemap_bytes) <= MAX_SITEMAP_BYTES, (
        f"docs/designs/SITEMAP.md is {len(sitemap_bytes)} bytes; ceiling is {MAX_SITEMAP_BYTES}"
    )

    sitemap_text = sitemap_bytes.decode("utf-8")
    indexed_specs = {
        p for p in ACTIVE_V2_DOCS if p.startswith("docs/designs/") and p != "docs/designs/SITEMAP.md"
    } | set(ALL_DESIGN_DOCS)
    disk_specs = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in sorted((DOCS_DIR / "designs").glob("*.md"))
        if p.name != "SITEMAP.md"
    }
    assert indexed_specs == disk_specs, (
        f"Design doc inventory drift: missing={disk_specs - indexed_specs}, extra={indexed_specs - disk_specs}"
    )

    unregistered = [Path(p).name for p in sorted(disk_specs) if f"({Path(p).name})" not in sitemap_text]
    assert not unregistered, f"Specs missing from docs/designs/SITEMAP.md: {unregistered}"
