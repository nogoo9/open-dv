# Engineering Changelog

Non-product engineering milestones for `open-dv` (`apps/opendv-website/`, `tests/`, `docs/`, `.agents/`, and CI/CD workflows). Product and runtime code changes live in [`CHANGELOG.md`](../CHANGELOG.md).

## [v2.4.0] - 2026-12-20

### Release Parity Synchronization (`3f9b04eb..25e9a8f8`)
- Bumped synchronized platform version to `2.4.0` across `pyproject.toml`, `src/opendv/__init__.py`, `web/package.json`, `uv.lock`, `schemas/v2/`, [`docs/16-cli-reference.md`](16-cli-reference.md), [`docs/ARCHITECTURE.md`](ARCHITECTURE.md), [`README.md`](../README.md), [`AGENTS.md`](../AGENTS.md), [`CLAUDE.md`](../CLAUDE.md), `web/e2e/uat_89.pw.ts`, and [`CHANGELOG.md`](../CHANGELOG.md).

### Verification, Benchmarks & Conformance Documentation (`docs/`, `tests/`)
- Delivered Phase `1A`/`1B`/`1C` exam suites and `5,000`-table `@pytest.mark.benchmark` checks (`M1A`, `M1B`, `M1C`) plus full offline pytest (`1,893+` passing), `ruff`, `mypy`, `semgrep` (`0` findings), Web `typecheck`/`test` (`118 pass`), and budget-capped live E2E smoke tests.
- Added the 4-doc `REQ-DOC-01` conformance suite ([`docs/components/conformance/`](components/conformance/README.md) + [`docs/designs/enterprise-100k-table-scaling.md`](designs/enterprise-100k-table-scaling.md)) and completed the 46-doc `/egm-drift-report` remediation pass across all 7 component suites (`25e9a8f8`).

### Website & Engineering Blogs (`apps/opendv-website/`)
- Published `/blog/enterprise-100k-table-scaling-and-federation/` with three custom accessible SVG diagrams comparing Then (`v2.3.0`) vs. Now (`v2.4.0`), tracing single-project 5,000-table scaling & Wave-2 delta overlays, walking through Git Enterprise Conformance Federation & `vw_port_*` views, and explaining key architectural tradeoffs.
- Published `/blog/v2-4-0-release/` release notes and updated HomePage `#whats-new` highlights and blog E2E/unit suites (`23` total posts).
- Overhauled public agent skills (`.agents/skills/opendv-copilot/` ask-first workflows, `references/result-presentation-templates.md`, synced CLI command parity across all `8` wheel-bundled skills) and added starter-prompt copy buttons in `apps/opendv-website` `QuickStartSection`.
- Re-recorded `tut-09-copilot-real-screen` live using Antigravity CLI (`agy v1.6.1`, Gemini Helium High) on the public CC0 Olist dataset (`10:21`, 26 beats, 113 captions, YouTube `XxZgInVZDkQ`), updated `youtube-ids.json` / `TutorialsPage.tsx` / `tutorials-data.json`, and updated `scripts/video/` recording and post-processing tools (clean under `ruff`).
- Added trace-audit regression suites (`tests/agents/test_billing_errors.py`, `tests/modeling/test_batch_b_regressions.py`, mock-free `tests/service/test_trace_audit_regressions.py`), fixed `mypy` narrowing in `src/opendv/verifier/_l1_alg_a2.py`, and synced `119`-command parity across `README.md`, `AGENTS.md`, `CLAUDE.md`, `SECURITY.md`, `ROADMAP.md`, `docs/ARCHITECTURE.md`, and `docs/guide/`.

## [v2.3.0] - 2026-12-16

### Release Parity Synchronization (`#283`, `#284`)
- Bumped synchronized platform version to `2.3.0` across `pyproject.toml`, `src/opendv/__init__.py`, `web/package.json`, `uv.lock`, `schemas/v2/`, [`docs/16-cli-reference.md`](16-cli-reference.md), [`docs/ARCHITECTURE.md`](ARCHITECTURE.md), [`README.md`](../README.md), [`AGENTS.md`](../AGENTS.md), [`CLAUDE.md`](../CLAUDE.md), `web/e2e/uat_89.pw.ts`, and [`CHANGELOG.md`](../CHANGELOG.md).

### Website & Engineering Blogs (`apps/opendv-website/`)
- Published `/blog/vault-lock-in-constraints-and-scoring/` explaining all 13 `CON-*` rules, 4 `BlastRadiusTier`s, `EVO-01..08`, 6-Pillar scoring, and Horizon `V8` anchor promotion with two SVGs and plain-English Stage-3 explainers (`#283`).
- Published `/blog/end-to-end-reasoning-across-stages/` featuring an interactive 6-stage explorer (`StageReasoningExplorer.tsx`, `stage-reasoning-data.ts`), two SVGs, and Playwright E2E coverage (`#284`).

## [v2.2.0] - 2026-12-13

### Release Parity & Issue #279 Multi-Domain Synchronization
- Bumped synchronized platform version to `2.2.0` across `pyproject.toml`, `src/opendv/__init__.py`, `web/package.json`, `uv.lock`, `web/bun.lock`, `schemas/v2/`, [`README.md`](../README.md), [`AGENTS.md`](../AGENTS.md), [`CLAUDE.md`](../CLAUDE.md), [`docs/ARCHITECTURE.md`](ARCHITECTURE.md), [`SECURITY.md`](../SECURITY.md), [`ROADMAP.md`](../ROADMAP.md), [`docs/research/agentic-ontology-dv2-research.md`](research/agentic-ontology-dv2-research.md), `web/e2e/uat_89.pw.ts`, and [`CHANGELOG.md`](../CHANGELOG.md).
- Updated [`ROADMAP.md`](../ROADMAP.md) to record Issue `#279` Phases 1–3 (`Slices 1.1–3.4`) under `Delivered in v2.2.0 (2026-12)` while keeping `2027` milestones focused on OpenSSF Engineering Hardening and ecosystem/scale extensions.

### 5-Domain Evaluation Matrix & Phase 1–3 Verification Suites (`tests/`)
- Added the end-to-end 5-Domain Evaluation Matrix (`tests/benchmarks/test_phase3_five_domain_evaluation_matrix.py` with domain builders and fault/conformal/CQ/critic harnesses under `tests/benchmarks/_five_domain_*.py`) spanning Asset Management (`FIBO`), Healthcare (`FHIR + OMOP`), Manufacturing (`ISA-95 + GS1`), Telecom (`TMF SID`), and SAP ERP (`erp_sap`).
- Added comprehensive Phase 1–3 offline unit and integration suites (`tests/verifier/test_v1b_forward_ontology_alignment.py`, `tests/verifier/test_v5_evolution_hardening.py`, `tests/modeling/test_mmad_critics_and_clusters.py`, `tests/storage/test_prover_hardening_phase1.py`, `tests/storage/test_nested_unnest_linkpit_hal_bom.py`, `tests/grounding/test_domain_packs_phase2.py`, `tests/grounding/test_pack_compiler_and_runtime.py`, `tests/grounding/test_glossary_reasoning_and_check6.py`, `tests/benchmarks/test_phase3_fastrfd_aind_querylog_catalogs.py`, `tests/benchmarks/test_phase3_conformal_and_hybrid_recall.py`, `tests/benchmarks/test_phase3_cq_metamorphic_and_bv_sats.py`) and verified Tier-1/Tier-2 live E2E coverage across provider harnesses.

### Component Docs, Guides & Website (`docs/`, `apps/opendv-website/`)
- Updated `REQ-DOC-01` component suites ([`docs/components/grounding/`](components/grounding/README.md), [`docs/components/modeling/`](components/modeling/README.md)), built-in Workbench guides ([`docs/guide/introduction.md`](guide/introduction.md), [`docs/guide/technical-whitepaper.md`](guide/technical-whitepaper.md), [`docs/guide/ontology-lifecycle-glossary.md`](guide/ontology-lifecycle-glossary.md)), and agent skill catalogs (`.agents/skills/`).
- Updated `apps/opendv-website/` with the `v2.2.0` release announcement post, HomePage `#whats-new` highlights, and deep-dive blog series updates covering Phases 1–3.

## [v2.1.2] - 2026-12-12

### Release Parity & Dependabot Monthly Automation
- Bumped synchronized platform version to `2.1.2` across `pyproject.toml`, `src/opendv/__init__.py`, `web/package.json`, `uv.lock`, `web/bun.lock`, `schemas/v2/`, [`docs/16-cli-reference.md`](16-cli-reference.md), [`docs/ARCHITECTURE.md`](ARCHITECTURE.md), [`README.md`](../README.md), [`AGENTS.md`](../AGENTS.md), [`CLAUDE.md`](../CLAUDE.md), `web/e2e/uat_89.pw.ts`, and [`CHANGELOG.md`](../CHANGELOG.md).
- Reconfigured [`.github/dependabot.yml`](../.github/dependabot.yml) to a single combined monthly `multi-ecosystem-groups` schedule (`monthly-dependencies` across `uv`, `bun` `/web` and `/apps/opendv-website`, and `github-actions`, with 7-day cooldown, `open-pull-requests-limit: 1`, and `typescript >=7.0.0` ignored in `/web` while `openapi-typescript` requires JS `ts.factory`), resolving open Dependabot PRs `#270`–`#277` and updating [`tests/architecture/test_ci_and_wheel_packaging.py`](../tests/architecture/test_ci_and_wheel_packaging.py) and [`docs/designs/cicd-security-and-resilience.md`](designs/cicd-security-and-resilience.md).
- Upgraded dev/test/website tooling (`pypdf>=7.2.0`, `ruff>=0.17.6`, `pylint>=4.1.5`, `pytest-asyncio>=1.5.0`, `@biomejs/biome@^2.6.10` across `web/` and `apps/opendv-website/`, `typescript@^6.0.3` in `web/` and `^7.0.2` in `apps/opendv-website/`, `@playwright/test` `^1.65.2` / `1.65.2`, `@types/react@^19.3.3`), resolved Ruff `SIM102` diagnostics (`scripts/check_sarif_gate.py`, `tests/live/_harnesses.py`), aligned `tests/storage/test_11_target_eval_gate.py` with DuckDB `2.0.1` parser semantics, fixed the `web/tests/guide.test.ts` cross-file `currentUrl` leak, and published the `v2.1.2` release post on `apps/opendv-website/`.

## [v2.1.1] - 2026-12-12

### Release Parity & Security Posture
- Bumped synchronized platform version to `2.1.1` across `pyproject.toml`, `src/opendv/__init__.py`, `web/package.json`, `uv.lock`, `schemas/v2/`, [`docs/16-cli-reference.md`](16-cli-reference.md), [`docs/ARCHITECTURE.md`](ARCHITECTURE.md), [`README.md`](../README.md), [`AGENTS.md`](../AGENTS.md), [`CLAUDE.md`](../CLAUDE.md), `web/e2e/uat_89.pw.ts`, and [`CHANGELOG.md`](../CHANGELOG.md).
- Added root [`SECURITY.md`](../SECURITY.md) (vulnerability disclosure policy, credit policy, and `gh attestation verify` / `SHA256SUMS.txt` / PyPI PEP 740 release verification), [`CONTRIBUTING.md`](../CONTRIBUTING.md) (automated test policy and **Code Review Standards**), [`GOVERNANCE.md`](../GOVERNANCE.md), [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md), [`ROADMAP.md`](../ROADMAP.md), [`docs/SECURITY_ASSURANCE.md`](SECURITY_ASSURANCE.md), `.github/ISSUE_TEMPLATE/{bug_report,feature_request}.md`, SHA-pinned [`.github/workflows/scorecard.yml`](../.github/workflows/scorecard.yml) (`ossf/scorecard-action` `v2.6.0` covered by [`tests/architecture/test_ci_and_wheel_packaging.py`](../tests/architecture/test_ci_and_wheel_packaging.py)), and PyPI (`open-dv-py`), OpenSSF Scorecard, OpenSSF Best Practices (`#18040`), and Semgrep SAST shields in [`README.md`](../README.md).

### Website (`apps/opendv-website/`)
- Refactored the 4-part Ontology and 3-part Agentic Modeling deep-dive series into conceptual narratives with bottom implementation footnotes and 15 cleaned `1120x630` SVG diagrams.
- Added a dedicated `Releases` section (`data-blog-section="releases"`) on `/blog/`, standardized release posts into Keep-a-Changelog engineering format (`v2.1.1`, `v2.1.0`, `v2.0.0`), and updated HomePage `#whats-new` to highlight `v2.1.1`.

### Research & Architecture Notes
- Added [`docs/research/agentic-ontology-dv2-research.md`](research/agentic-ontology-dv2-research.md) (indexed in [`docs/designs/SITEMAP.md`](designs/SITEMAP.md)) capturing remaining Phases 1–3 research after resolving Phase-0 soundness fixes.

## [v2.1.0 Final] - 2026-12-11

### Release Parity, Glossary & Workbench (`/guide`)
- Finalized `2.1.0` version parity across `pyproject.toml`, `src/opendv/__init__.py`, `web/package.json`, `uv.lock`, `schemas/v2/`, `docs/16-cli-reference.md`, and `CHANGELOG.md` (`## [2.1.0]` consolidated above `## [2.0.0]`).
- Added canonical [`docs/guide/ontology-lifecycle-glossary.md`](guide/ontology-lifecycle-glossary.md) compiled into offline Workbench `/guide?tab=glossary` (`web/src/store/guideTabs.ts`, `web/tests/guide.test.ts`, [`scripts/verify_distribution.py`](../scripts/verify_distribution.py)) and fixed `v6b_blocks` (`DV-AP-001..012`) in `web/src/components/termGlossary.ts`.
- Synced `README.md`, `docs/ARCHITECTURE.md`, `docs/guide/{introduction,technical-whitepaper}.md`, `docs/32-v2-user-experience-and-scenario-guide.md`, the 5 drifted `docs/components/` guides, `docs/designs/SITEMAP.md`, `examples/v2_asset_management/README.md`, `AGENTS.md`, `CLAUDE.md`, and `.agents/skills/{open-dv-workflow,open-dv-elephant}/`.

### Website (`apps/opendv-website/`)
- Launched the 4-part *Ontology Construction Deep Dive* series (`/blog/ontology-concepts-attributes-enums/`, `/blog/ontology-structured-profiling/`, `/blog/ontology-document-enrichment/`, `/blog/ontology-contradictions-stage3-handoff/`), published `/blog/ontology-lifecycle-glossary/` (`Ontology Lifecycle Glossary`), updated `/blog/v2-1-0-release/` (`openDvVersion: "v2.1.0"`), retired the two legacy ontology posts, and refreshed system diagrams and `v2.1.0` Workbench screenshots.

### CI/CD Security & Resilience
- Hardened CI/CD workflows and repository release governance (`docs/designs/cicd-security-and-resilience.md`): cleared `happy-dom` Dependabot alerts (`^21.0.4`), eliminated CodeQL `py/path-injection` taint paths in `pack_loader.py` and removed `.github/codeql/`, pinned all external Actions to 40-char commit SHAs (`persist-credentials: false`, explicit `timeout-minutes`, PR concurrency cancellation), locked `pip-audit` and `twine` in `pyproject.toml`, and added weekly grouped Dependabot updates (`uv`, `bun`, `github-actions`).
- Restructured `.github/workflows/ci.yml` (`static-gate`, fail-closed `semgrep` via `scripts/run_semgrep_gate.py`, 4x2 deterministic file-level `pytest` shards via `scripts/run_pytest_shard.py`, unified dual-OS `package-and-e2e` with `scripts/verify_distribution.py` and failure trace uploads, terminal `CI Gate`), upgraded `codeql.yml` to `@v4` with fork-safe SARIF inspection (`scripts/check_sarif_gate.py`, `CodeQL Gate`), split `pages.yml` concurrency/added `release/**` PR verification, and reordered `workflow.yml` to atomic `publish-pypi` -> PyPI digest parity verification -> SLSA build provenance (`actions/attest-build-provenance`) -> `publish-release` (`tests/scripts/test_ci_release_scripts.py`).

## [v2.1.0rc2] - 2026-12-10

### Website (`apps/opendv-website/`)
- Updated *Building Shared Ontologies from Unstructured Documents* (historical; retired in v2.1.0), *Unifying Structured and Unstructured Data into One Shared Ontology* (historical; retired in v2.1.0), [Open-DV v2.1.0 Release Notes](../apps/opendv-website/content/blog/v2-1-0-release.md), and [`blog-data.ts`](../apps/opendv-website/src/data/blog-data.ts) (`openDvVersion: "v2.1.0rc2"`) to document structured-anchored block retrieval, `--steward-control` tiers, unified Layer-2 Gate `V4`, Mode-1 `--profile --doc` / `--enrichment-deltas`, and citation-stripped `_compact_ont()` Stage-3 handoffs.

### Documentation, Skills & Tests
- Added [`docs/designs/structured-anchored-unstructured-enrichment.md`](designs/structured-anchored-unstructured-enrichment.md) (`ALL_DESIGN_DOCS`, `SITEMAP.md`), updated grounding docs and [`docs/16-cli-reference.md`](16-cli-reference.md), and synced version references (`pyproject.toml`, `src/opendv/__init__.py`, `web/package.json`, `README.md`, `docs/ARCHITECTURE.md`) to `2.1.0rc2`.
- Consolidated live E2E verification into [`tests/live/test_live_structured_anchored_enrichment.py`](../tests/live/test_live_structured_anchored_enrichment.py) (`@pytest.mark.live_provider` + `@pytest.mark.live_e2e`) paired with the cryptic 4-table `am_enrichment_benchmark` fixture, and eliminated internal mocks (`Guard 5`) in `tests/api/test_enrichment_api.py` and `tests/cli/test_enrichment_cli.py`.

## [v2.1.0 Window] - 2026-12-09

### Documentation & Architecture
- Created living [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) backed by automated contract synchronization tests in [`tests/docs/test_architecture_doc_sync.py`](../tests/docs/test_architecture_doc_sync.py) and published it as an evergreen `Resources` guide on the website (`/blog/architecture/`).
- Slimmed [`docs/designs/SITEMAP.md`](designs/SITEMAP.md) below `12 KiB` (`MAX_SITEMAP_BYTES = 15_360` CI guard in [`tests/docs/test_m5_phase1_to_4_doc_sync.py`](../tests/docs/test_m5_phase1_to_4_doc_sync.py)), updated stale `Status:` headers across shipped design records, updated [`docs/components/project/README.md`](components/project/README.md) counts (`97` leaf CLI subcommands across `14` entries, `23` `ArtifactKind`s, `7` runtime SQLite tables, `22` `RuntimeCoordinationStore` methods), and added the 4-Stage Workbench mapping table to [`docs/designs/platform-workflow-vision.md`](designs/platform-workflow-vision.md).
- Refocused [`README.md`](../README.md) around Workbench engineers (`uv sync && uv run opendv serve`), updated CLI counts (`97` subcommands), added `opendv skills` standalone instructions, and framed the Core 4-Stage Workflow Overview media.
- Added Antigravity workspace rule frontmatter, a session-end Stop consolidation hook, and trimmed [`AGENTS.md`](../AGENTS.md) below `24 KB`.

### Website (`apps/opendv-website/`)
- Published the 3-part *Agentic Data Vault 2.0 Modeling Deep Dive* blog series, [`docs/DV2_AGENT_REFERENCE_GUIDE.md`](DV2_AGENT_REFERENCE_GUIDE.md) as a `Resources` entry, marked/KaTeX/Mermaid rendering support, and the `v2.1.0` release announcement post (`/blog/v2-1-0-release/`).
- Updated the HomePage splash copy for Workbench engineers, added the 3-card `WhatsNewSection` callout band directly below `HeroSection`, and expanded `QuickStartSection` from 3 to 4 tabs (`Standalone Skills`).

### Testing & Release CI/CD
- Streamlined the offline pytest suite (`#266`) into consolidated domain modules and 9 Golden Journeys, unified test doubles, removed internal mocks, and added Guard 5 AST mock scanning.
- Consolidated 17 scattered live tests into the situationally triggered 3-tier `tests/live/` suite (`live_smoke`, `live_e2e`, `live_parity` across `agy`, `claude-cli`, `claude`, and `gemini`), retired 6 legacy live test modules plus orphan `live_agy`, and demoted deterministic `fibo-sync`, `.xlsx`/MIMIC, and 4 public parsing checks to the offline suite.
- Configured [`.github/workflows/workflow.yml`](../.github/workflows/workflow.yml) (`open-dv-py` PyPI OIDC Trusted Publishing via the `pypi` environment) to build Web Workbench static assets, package wheel and sdist archives (with static UI and bundled `tiktoken` `cl100k_base` BPE), verify all 4 bundled public `opendv/skills/*/SKILL.md` files and offline `opendv serve` in an isolated venv, and extract product-scoped release notes directly from [`CHANGELOG.md`](../CHANGELOG.md).
