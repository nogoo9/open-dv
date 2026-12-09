# Engineering Changelog

Non-product engineering milestones for `open-dv` (`apps/opendv-website/`, `tests/`, `docs/`, `.agents/`, and CI/CD workflows). Product and runtime code changes live in [`CHANGELOG.md`](../CHANGELOG.md).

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
