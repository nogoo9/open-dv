# CI/CD Security Hardening, Supply-Chain Integrity & Resilient Release Pipeline

*   **Author:** Eterna2
*   **Status:** Implemented
*   **Date:** 2026-12-11

## Overview

`nogoo9/open-dv` is a public repository maintained by a sole maintainer (`Eterna2`) that accepts external contributions via fork pull requests. It publishes `open-dv-py` (wheel and sdist, bundling prebuilt Web Workbench static assets and an offline `tiktoken` vocabulary) to production PyPI through GitHub Actions OIDC Trusted Publishing (`.github/workflows/workflow.yml`, environment `pypi`).

This design hardens the CI/CD workflows and GitHub repository controls against accidental bad releases, compromised third-party Actions or dependencies, and partial or mismatched PyPI and GitHub releases. It also cuts dual-OS CI turnaround time without dropping any Python test or Web Workbench Playwright E2E check.

**Proposed solution:**
1. Clear the 5 `happy-dom` Dependabot alerts and all 6 CodeQL alerts on `main` (2 already fixed on `release/v2.1.0`; 4 remaining in `pack_loader.py`), removing `.github/codeql/`.
2. Enforce fail-closed local SARIF gating, 40-char SHA-pinned Actions, locked `pip-audit` and `twine` in `pyproject.toml`, tag-scoped Semgrep outage handling, production runtime CVE audits, and grouped monthly Dependabot updates with a 7-day cooldown.
3. Unify distribution verification (`scripts/verify_distribution.py`), post-approval PyPI digest parity checks, SLSA build provenance (`actions/attest-build-provenance`), and `publish-pypi -> publish-release` ordering behind manual `pypi` approval and immutable stable tags.
4. Require `CI Gate`, `CodeQL Gate`, and `Build, Test & Verify Website` on `main`, and speed up CI via `[main]`-scoped push triggers, PR concurrency cancellation, explicit job timeouts, combined per-OS `package-and-e2e`, and 4-way dual-OS file-level `pytest` sharding (`scripts/run_pytest_shard.py`).

## The Problem

The current CI/CD setup leaves concrete enforcement, supply-chain, and operational gaps:

1.  **Enforcement and release-atomicity gaps:**
    *   The `main` branch ruleset (`id: 27201989`) requires no status checks before merging, so failing or in-progress CI, Semgrep, Website, or CodeQL runs do not block merges.
    *   `v*` tags have no GitHub Tag Ruleset protecting stable release tags from deletion or force-updates.
    *   The GitHub `pypi` environment has no deployment tag policy and no manual approval gate.
    *   `workflow.yml`'s `codeql-gate` job runs `github/codeql-action/analyze@v3`, which exits `0` even when high-severity alerts are found (GitHub's fail-on-alert check runs only on PRs, not tag pushes). In addition, `security-events: write` fails with HTTP `403` when external fork PRs attempt SARIF upload.
    *   `publish-release` creates a public GitHub Release before `publish-pypi` executes. A rejected approval or PyPI upload failure leaves a public GitHub Release published with no matching PyPI artifact.
2.  **Supply-chain and prerequisite security debt:**
    *   All third-party GitHub Actions are referenced by mutable major tags (`@v4`, `@v5`, `@v2`, `@release/v1`) instead of 40-character commit SHAs. `actions/checkout` leaves `persist-credentials: true`, `codeql-action@v3` and Node 20 runtimes are nearing deprecation, and `ci.yml` runs unpinned `uv` and `semgrep` in the `semgrep` job.
    *   No `.github/dependabot.yml` and no automated runtime dependency CVE audit exist in CI.
    *   `main` carries 5 open Dependabot alerts (`1 critical, 3 high, 1 medium`) caused by the `"^15.11.7 || ^21.0.4"` range for `happy-dom` in `web/package.json`, even though `web/bun.lock` already resolves `21.0.4`. It also carries 6 open `py/path-injection` CodeQL alerts across `_source_docs.py`, `_discovery_source_ops.py`, and `pack_loader.py` because `.github/codeql/codeql-config.yml` uses an invalid `extension-packs:` key that CodeQL ignores.
    *   `workflow.yml` checks `sdist` filenames with `tarfile` but never builds or installs the `sdist` in an isolated virtual environment, never runs `twine check`, and attaches no `SHA256SUMS.txt` or SLSA build provenance attestation to GitHub Release assets.
3.  **Operational resilience and turnaround bottlenecks:**
    *   Neither `ci.yml` nor `codeql.yml` defines PR `concurrency` cancellation or job `timeout-minutes`, inheriting GitHub's 360-minute default. Pushing rapid commits to a PR stacks multiple 48-minute dual-OS runs. `pages.yml` shares one global `pages` concurrency group across PRs and `main` deploys, allowing PR runs to queue behind or block production deploys.
    *   `validate-v2` (display name `Open-DV V2 CI (<os>)`) runs lint, typecheck, web build/tests, website build/tests, isolated wheel check, 1,420 non-live Python tests, and Playwright E2E sequentially in one job (~25 minutes on Ubuntu, ~48 minutes on Windows). It also omits Playwright failure trace uploads.
    *   `ci.yml` does not trigger on PRs targeting `release/**` (nor does `pages.yml`), while `workflow.yml` duplicates ~150 lines of drifted inline wheel-check Python (out of ~250 lines combined across `ci.yml` and `workflow.yml`), duplicate PEP-440 tag validation, and redundant contract, CLI-reference, docs, and website test re-runs right after `workflow.yml`'s `ci-gate` job.

## Goals

*   **Zero open security debt on `main`:** Fix all 5 `happy-dom` Dependabot alerts and all 6 `py/path-injection` CodeQL alerts on `main` (2 already fixed on `release/v2.1.0`; 4 remaining in `pack_loader.py`) so tag-level SARIF inspection fails closed at zero `error` or high-severity (`>= 7.0`) findings without baseline exemptions.
*   **Fail-closed release governance:** Trigger `workflow.yml` only on explicit `v*` tag pushes. Enforce `origin/main` ancestry for stable tags (allowing prereleases from `release/*`), fail-closed `ci-gate` + `codeql-gate` caller jobs in `workflow.yml`, `twine check` + isolated `wheel` and `sdist` installation checks, sole-maintainer manual approval on the `pypi` environment (`v*` tag policy, self-review permitted), PyPI SHA-256 digest parity verification, post-approval SLSA build provenance attestation, and `publish-pypi` before `publish-release` ordering.
*   **Hardened repository and supply-chain controls:**
    *   Require `CI Gate`, `CodeQL Gate`, and `Build, Test & Verify Website` status checks on `main` ruleset `default`.
    *   Lock stable `vX.Y.Z` tags against deletion and force-updates via a GitHub Tag Ruleset (excluding prereleases).
    *   Pin all third-party GitHub Actions to 40-char commit SHAs (`codeql-action@v4`, Node 24-compatible SHAs) and set `persist-credentials: false` on all `actions/checkout` steps.
    *   Pin `uv` and `semgrep` versions, lock `pip-audit` and `twine` in `pyproject.toml` `[dependency-groups].dev` (`uv.lock`), block CI/releases on unwaived production runtime CVEs (`pip-audit --no-deps --strict` for Python; `bun audit --prod --audit-level=high` for web), and enable monthly grouped Dependabot (`uv`, `bun`, `github-actions`) with a 7-day version-update cooldown.
*   **Faster, resilient CI with zero test reduction:** Preserve all 1,420 non-live Python tests (0-skip gate per shard) and dual-OS Web Workbench Playwright E2E. Target ~2–3 minutes for Ubuntu (`ubuntu-latest`) `static-gate` feedback and ~12–16 minutes for dual-OS wall-clock CI (targeting ~12–16 minutes on Windows, pending first-run shard timing verification) via file-level deterministic `pytest` sharding (`scripts/run_pytest_shard.py`), `[main]`-only push triggers on `ci.yml`, PR concurrency cancellation, explicit `timeout-minutes` on every non-reusable job (excluding `uses:` caller jobs), `"release/**"` PR triggers, and Playwright failure trace uploads.
*   **CI-enforced workflow invariants:** Update `tests/architecture/test_ci_and_wheel_packaging.py` to enforce 40-char SHA pinning, `timeout-minutes`, `persist-credentials: false`, SARIF gating, `sdist` checks, `publish-pypi` before `publish-release`, PyPI digest verification, and file-level `pytest` sharding automatically in CI.

## Non-Goals

*   Moving prerelease (`a/b/rc`: `v*a*`, `v*b*`, `v*rc*`) publishing to TestPyPI or splitting PyPI Trusted Publishing into separate `pypi-rc` and `pypi` environments (production PyPI, single `pypi` environment, and `.github/workflows/workflow.yml` filename remain unchanged).
*   Dropping any existing Python test, relaxing the 0-skip gate, or dropping Web Workbench Playwright E2E on `windows-latest`.
*   Running `apps/opendv-website` checks on `windows-latest` or duplicating `apps/opendv-website` tests inside `ci.yml` (the marketing site is gated, built, and deployed via `pages.yml` on `ubuntu-latest`).
*   Adding OS-conditional Bun or Playwright Chromium browser caches to off-critical-path jobs (~1s–24s `bun install` and 63s–87s Chromium+E2E finish well inside parallel `pytest` shard runtimes).
*   Hard-failing emergency tag releases on transient `semgrep.dev` network/5xx outages or dev-only dependency CVEs.
*   Locking prerelease (`a/b/rc`) tags in the immutable GitHub Tag Ruleset.
*   Introducing external multi-job SLSA builder frameworks (`slsa-framework/slsa-github-generator`) or running live LLM provider tests (`live_provider`) in PR or release CI.

## Open Questions

*   None — aggregate step durations were measured from run `48450187365`, and all 1,420 non-live tests across 17 directories were collected via `pytest --collect-only` on `release/v2.1.0`. Initial shard timeouts start at 35 minutes, with deterministic file-level shard balance verified on the first CI run.

## Critical User Journeys (CUJs)

### CUJ 1: External Fork Contributor Opens a Pull Request to `main`

*   **Given**: An external contributor forks `nogoo9/open-dv`, opens a PR targeting `main`, and the sole maintainer approves first-time workflow execution.
*   **When**: `ci.yml`, `codeql.yml`, and `pages.yml` execute on the `pull_request` event with a read-only `GITHUB_TOKEN` and no repository secrets.
*   **Then**: `static-gate` returns lint, typecheck, contract, and runtime CVE feedback (target: ~2–3 minutes); `codeql.yml` runs local SARIF inspection and skips SARIF upload (avoiding HTTP `403` errors) while still failing if any `error`/high finding is introduced; dual-OS `pytest` file shards and combined `package-and-e2e` (wheel/sdist checks + Playwright E2E) run to completion without duplicate `push` runs; failure traces upload automatically if E2E fails; and `CI Gate` reports a single pass/fail status required by the `main` ruleset.

### CUJ 2: Maintainer Iterates Rapidly on a PR Targeting `main` or `release/**`

*   **Given**: The maintainer pushes three commits within two minutes to a PR targeting `main` or `release/v2.1.0`.
*   **When**: Each push triggers `pull_request` runs across `ci.yml`, `codeql.yml`, and `pages.yml` (without triggering duplicate branch `push` CI runs).
*   **Then**: Concurrency groups cancel superseded PR runs without cancelling `main` pushes, Pages production deploys, or tagged release workflows; cached `uv` minimizes Python setup time; all jobs enforce explicit `timeout-minutes`; and, for `main` PRs, merge stays blocked until `CI Gate`, `CodeQL Gate`, and `Build, Test & Verify Website` all pass.

### CUJ 3: Maintainer Cuts a Prerelease Candidate (`vX.Y.ZrcN`) from `release/*`

*   **Given**: `release/v2.1.0` has `pyproject.toml` version `2.1.0rc3`, a matching `CHANGELOG.md` section, and green PR checks.
*   **When**: The maintainer explicitly creates and pushes tag `v2.1.0rc3`.
*   **Then**:
    *   `validate-tag` validates PEP-440 format, version parity, and `CHANGELOG.md`, allowing non-`main` ancestry because of the `rc` suffix, and outputs `tag` and `version`.
    *   `workflow.yml`'s `ci-gate` and fail-closed `codeql-gate` caller jobs pass.
    *   `verify-and-build` builds static web assets, wheel, and sdist locally, passes `twine check` plus isolated wheel and sdist venv installs (`scripts/verify_distribution.py --sdist-smoke --twine-check`), and writes `SHA256SUMS.txt` without minting pre-approval attestations.
    *   `publish-pypi` pauses at the `pypi` environment manual approval gate (with no GitHub Release or provenance attestation published yet). Once approved, `publish-pypi` uploads `open-dv-py==2.1.0rc3` via OIDC with PEP 740 attestation.
    *   Only after `publish-pypi` succeeds does `publish-release` verify PyPI digest parity against `SHA256SUMS.txt`, sign SLSA build provenance over `release-dist/*`, and create the GitHub Prerelease with `.whl`, `.tar.gz`, and `SHA256SUMS.txt`.

### CUJ 4: Maintainer Cuts a Stable Release (`vX.Y.Z`) After Merging to `main`

*   **Given**: The release PR has merged into `main`, `pyproject.toml` and `CHANGELOG.md` match `2.1.0`, and the stable Tag Ruleset protects `refs/tags/v*` (excluding `a/b/rc` patterns).
*   **When**: The maintainer pushes `v2.1.0` pointing to a commit on `origin/main` (or pushes `v2.1.0` from an unmerged branch by mistake).
*   **Then**: An unmerged `v2.1.0` tag fails fast in `validate-tag` before CI or publish jobs start. A merged `v2.1.0` tag passes `validate-tag` -> `workflow.yml` `ci-gate` + fail-closed `codeql-gate` -> `verify-and-build` -> sole-maintainer manual approval on `pypi` -> `publish-pypi` -> `publish-release` (digest check + SLSA provenance + non-prerelease GitHub Release). GitHub's stable Tag Ruleset blocks deletion or force-updates of `v2.1.0` while the ruleset is active.

## Technical Plan (Architecture)

### Baseline Telemetry (Run `48450187365`)

Step-level timing from run `48450187365` (`validate-v2`, display name `Open-DV V2 CI (<os>)`) on `release/v2.1.0` shows that over 90% of wall-clock runtime on both platforms comes from serial `pytest` execution (test counts below reflect `pytest --collect-only -q` across the 17 test directories on `release/v2.1.0`):

| Runner | Total Duration | `pytest` (1,420 non-live tests) | Playwright Setup + E2E | Setup / Static / Build / Wheel |
| --- | --- | --- | --- | --- |
| `ubuntu-latest` | 25m 22s (1,522s) | 22m 59s (1,379s — 90.6%) | 1m 03s (63s) | ~1m 20s (80s) |
| `windows-latest` | 48m 19s (2,899s) | 44m 04s (2,644s — 91.2%) | 1m 27s (87s) | ~2m 48s (168s) |

Splitting static checks into an `ubuntu-latest` job, combining `package-and-e2e` into one per-OS job, and sharding `pytest` deterministically across 4 parallel runner jobs on both OSes targets the primary bottleneck without reducing test coverage.

### 1. Phase 0: Clearing Prerequisite Security Debt

Before enabling fail-closed SARIF gating on tag releases, all open alerts on `main` are fixed at their source:

1.  **Clear 5 Dependabot alerts (`happy-dom`):** `web/package.json` currently declares `"happy-dom": "^15.11.7 || ^21.0.4"`, while `web/bun.lock` already resolves and passes tests on `21.0.4`. All 5 open Dependabot advisories have `first_patched_version <= 21.0.0`, so Dependabot flags only the `^15.11.7` union branch. Tightening `web/package.json` to `"^21.0.4"` and refreshing `web/bun.lock` closes all 5 alerts.
2.  **Clear 6 CodeQL `py/path-injection` alerts & delete `.github/codeql/`:**
    *   Alerts `#387` (`src/opendv/service/workflows/_discovery_source_ops.py`) and `#388` (`src/opendv/service/workflows/_source_docs.py`) are already fixed on `release/v2.1.0` using CodeQL's native `os.path.realpath` + `os.path.normpath` + `startswith(base_dir + os.sep)` + `open(full_path, "wb")` pattern (preserving filename stems needed for CSV/Parquet table naming).
    *   Alerts `#306`–`#309` live in `src/opendv/agents/pack_loader.py` (`_read_pack_file`), where `agent_id` is checked only with membership (`in AGENT_PACK_IDS`) rather than a static dictionary lookup, and `verify_workspace_override_trust()` returns only the SHA-256 digest while `_read_pack_file()` continues reading from caller-supplied `workspace_root`.
    *   Structural fix in `pack_loader.py`: resolve `canonical_id` from a static lookup dictionary built from `AGENT_PACK_IDS`, and use an internal helper that returns the matched trusted root `Path` alongside the SHA-256 digest while keeping `verify_workspace_override_trust()`'s public `str | None` signature backward-compatible. `_read_pack_file()` and `load_modeling_guide()` construct paths only from that trusted root (when `None`, falling back only to built-in packs and never raw `workspace_root`) alongside `realpath` + `normpath` + `startswith`. Check `compute_workspace_agents_sha256()` in `src/opendv/models/project.py` during CodeQL PR verification and harden if flagged.
    *   Delete `.github/codeql/` (`.github/codeql/codeql-config.yml`, `.github/codeql/extensions/qlpack.yml`, `.github/codeql/extensions/path-sanitizers.model.yml`), and verify `CodeQL Gate` reports `0` open alerts on the rollout PR before merging to `main`.

### 2. Restructured Dual-OS CI Topology (`.github/workflows/ci.yml`)

```mermaid
flowchart LR
    T["Trigger: pull_request / push main / workflow_call"] --> SG["static-gate (ubuntu-latest, target ~2-3m)\nRuff, Mypy, Contracts, Docs,\nWeb unit/build, Locked CVE Audit"]
    T --> SEM["semgrep (ubuntu-latest, ~40s)\nPinned uv + semgrep\nscripts/run_semgrep_gate.py"]
    T --> PT["pytest matrix (ubuntu & windows x 4 file shards)\nscripts/run_pytest_shard.py (0-skip gate)"]
    SG -->|"web-static-assets"| PK["package-and-e2e matrix (ubuntu & windows)\nWheel + sdist check + Playwright E2E\nTrace upload on failure"]
    SG --> GATE["CI Gate (ubuntu-latest, if: always)\nFails unless all upstream = success"]
    SEM --> GATE
    PT --> GATE
    PK --> GATE
```

*   **Triggers & Concurrency (13 Jobs / 5 Windows Runners per Run):**
    *   Triggers: `workflow_call:`, `push.branches: [main]`, `pull_request.branches: [main, "dev/**", "phase/**", "release/**"]`. Dropping non-`main` `push.branches` eliminates double `push` + `pull_request` 13-job runs on active PR branches.
    *   Top-level `concurrency`: `group: ci-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}` with `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`. Superseded PR runs cancel automatically; `main` pushes and `workflow_call` release gates are never cancelled.
*   **`static-gate` (`ubuntu-latest`, `timeout-minutes: 15`):**
    *   Uses `astral-sh/setup-uv` with `enable-cache: true`, runs `uv lock --check`, `uv sync --locked --group dev`, `uv run --no-sync ruff check src tests scripts`, `uv run --no-sync mypy src tests/helpers scripts/verify_distribution.py scripts/check_sarif_gate.py scripts/run_semgrep_gate.py scripts/run_pytest_shard.py`, contract/error-code/CLI-reference/website-fixture parity checks, and `web` typecheck/lint/build/unit tests (90 tests). Website `apps/opendv-website` checks stay in `pages.yml` rather than duplicating here.
    *   Runs **production runtime CVE audits**:
        *   Python: `uv export --frozen --no-dev --no-emit-project --no-hashes -o "$RUNNER_TEMP/prod-reqs.txt"` passed to locked `uv run --no-sync pip-audit -r "$RUNNER_TEMP/prod-reqs.txt" --no-deps --strict` (blocking on unwaived production runtime advisories without unpinned `uvx` fetches outside `uv.lock`; `--no-emit-project` excludes local `-e .` and `--no-deps` avoids universal-marker resolution failures).
        *   Web: `bun audit --cwd web --prod --audit-level=high` (blocking on High/Critical production web advisories).
    *   Uploads `src/opendv/api/static` as `web-static-assets` with `retention-days: 7` (allowing delayed **Re-run failed jobs** up to 7 days) so `package-and-e2e` reuses the compiled frontend without rebuilding it.
*   **`semgrep` (`ubuntu-latest`, `timeout-minutes: 15`):**
    *   Pins `astral-sh/setup-uv` (`version: "0.11.11"`, `enable-cache: true`) and executes `python3 scripts/run_semgrep_gate.py --semgrep-version 1.189.0` (passing `--allow-registry-outage` only when `github.ref_type == 'tag' && startsWith(github.ref, 'refs/tags/v')`).
    *   The wrapper runs `semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/` with exponential retry backoff. Exit code `1` (findings) and all local CLI/syntax errors always fail without retrying; PR and branch `push` runs remain fail-closed even on upstream outages; tag release runs (`--allow-registry-outage`) retry up to twice and emit a GitHub Actions warning + exit `0` only if all retries fail due to explicit HTTP `502`/`503`/`504`, `ConnectionError`, `Timeout`, or config-download errors.
*   **`pytest` 4-Shard File Matrix (`[ubuntu-latest, windows-latest]` x `shard_index: [1, 2, 3, 4]`, `timeout-minutes: 35`, `fail-fast: false`):**
    *   Replaces manual directory buckets with `scripts/run_pytest_shard.py --shard-index <1..4> --shard-total 4`.
    *   The helper discovers all `tests/**/test_*.py` excluding `tests/live/**`, sorts paths deterministically so large suites such as `tests/service` spread across all 4 runners via modulo striping (`idx % shard_total == shard_index - 1`), executes `uv run --no-sync pytest <files> -m "not live_provider" -o addopts="" -q -rs`, asserts the shard ran non-empty tests, and enforces the **0-skip gate**.
    *   Because partitioning is computed dynamically from the sorted file tree, new test files or directories (including any placed directly under `tests/`) are automatically included without editing `ci.yml`, guaranteeing zero drops by construction.
*   **`package-and-e2e` (`needs: static-gate`, `[ubuntu-latest, windows-latest]`, `timeout-minutes: 25`):**
    *   Downloads `web-static-assets` into `src/opendv/api/static`, sets up `oven-sh/setup-bun`, installs Python 3.12 + `uv sync --locked --group dev` (`enable-cache: true`), and builds distributions via `uv build`.
    *   Runs `uv run --no-sync python scripts/verify_distribution.py --wheel ... --sdist ...` on both OSes (verifying wheel + sdist archive completeness and isolated wheel venv + `local opendv serve` smoke checks on both OSes, and adding `--sdist-smoke --twine-check` on `ubuntu-latest`).
    *   Installs `web/` dependencies (`bun install --cwd web --frozen-lockfile`) and Playwright Chromium via the existing OS install step without OS-conditional browser cache branching, executes `bun run --cwd web test:e2e`, and uploads `web/test-results/` (`trace.zip` and `error-context.md`, `retention-days: 7`) on `if: failure()`.
*   **`ci-gate` (Job ID `ci-gate`, Display Name `CI Gate`, `ubuntu-latest`, `timeout-minutes: 5`, `if: always()`):**
    *   Depends on `[static-gate, semgrep, pytest, package-and-e2e]`, verifies every entry in `needs.*.result` equals `success` (failing on `failure`, `cancelled`, or `skipped`), and provides one stable check name for the `main` branch ruleset.

### 3. Fail-Closed, Fork-Safe CodeQL (`.github/workflows/codeql.yml` + `scripts/check_sarif_gate.py`)

*   **Triggers & Concurrency:** `workflow_call:`, `push.branches: ["main"]`, `pull_request.branches: ["main", "release/**"]`, `schedule: cron: "23 17 * * 5"`. Top-level `concurrency` uses a static prefix (`group: codeql-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}`, `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`).
*   **Action Upgrade & Permissions:** Sets top-level `permissions: { contents: read }`, upgrades `github/codeql-action/init` and `analyze` to SHA-pinned `v4` (covering existing languages `actions`, `javascript-typescript`, and `python`), removes `config-file: ./.github/codeql/codeql-config.yml`, sets `timeout-minutes: 25` on `analyze`, and sets `persist-credentials: false` on checkout.
*   **Fork-Safe SARIF Upload + Local Fail-Closed Gate:**
    *   Passes `output: sarif-results` and `upload: ${{ (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && 'always' || 'never' }}` to `codeql-action/analyze`. External fork PRs skip SARIF upload (preventing `403` errors) while same-repo PRs, `main` pushes, and tag releases upload SARIF to GitHub Code Scanning.
    *   Executes `python3 scripts/check_sarif_gate.py sarif-results` on all runs (including fork PRs and `workflow_call` tag pushes). The script loads every `.sarif` file, resolves rule metadata across driver and extension rule lists (coercing string-encoded `properties["security-severity"]` values to floats), and exits `1` if any non-suppressed result has `level == "error"` or `security-severity >= 7.0`, printing file, line, rule ID, and severity.
*   **Aggregator Job (`CodeQL Gate`):** Terminal `if: always()` job (`codeql-gate`, display name `CodeQL Gate`, `timeout-minutes: 5`) asserting `needs.analyze.result == 'success'`, registered in the `main` ruleset so fork PRs and same-repo PRs share one origin-independent check.

### 4. Shared Distribution Verifier (`scripts/verify_distribution.py`)

Replaces ~250 lines of duplicated inline Python (~100 lines in `ci.yml` + ~150 lines in `workflow.yml`) with one tracked, Ruff- and Mypy-checked Python script (`scripts/verify_distribution.py`):

*   **CLI interface:** `uv run --no-sync python scripts/verify_distribution.py --wheel <whl> --sdist <tar.gz> [--sdist-smoke] [--twine-check] [--write-checksums <path>]`
*   **Manifest-Driven Archive Inspection:** Parses `pyproject.toml` via `tomllib` to derive expected bundled `opendv/skills/`, `schemas/v2/`, and `force-include`/`only-include` entries without duplicating static file lists, combined with static UI asset checks (`index.html`, `tokens.css`, `elk-worker.js`, `guide/intro.json`, `guide/whitepaper.json`, `>= 2` JS chunks, `4` `.woff2` fonts), bundled `tiktoken` BPE exact SHA-256 (`223921b7...`), FIBO/ISO/glossary assets, and `6` agent `SKILL.md` packs across both `.whl` and `.tar.gz`.
*   **Metadata Validation (`--twine-check`):** Runs `[sys.executable, "-m", "twine", "check", ...]` directly in the locked `uv` environment (`twine` in `pyproject.toml` `[dependency-groups].dev`) to catch invalid PyPI classifiers, Markdown README rendering errors, or broken metadata before upload.
*   **Isolated Wheel Venv Smoke Test:** Creates a temporary venv outside repo root (`$RUNNER_TEMP`) with isolated `OPENDV_HOME`, `XDG_STATE_HOME`, `LOCALAPPDATA`, and `TIKTOKEN_CACHE_DIR` env vars (handling Windows `Scripts/` and POSIX `bin/` venv executables), installs `<wheel>`, and verifies `opendv --help`, `--json doctor`, `agents list` (6), `skills list` (4), `model spec` (`preferences` & `skill`), FIBO/glossary loaders, offline `tiktoken` fallback (`primary_loader` raising `OSError`), and local `opendv serve` HTTP `200` on `/`, `/assets/tokens.css`, `/assets/guide/intro.json`, first compiled JS bundle, and `/api/v1/system/doctor`.
*   **Isolated SDist Venv Smoke Test (`--sdist-smoke`):** Runs on `ubuntu-latest` PRs and tag releases: creates a second temporary venv outside repo root with matching isolated env vars, installs `<sdist>` via `uv pip install` (validating `hatchling` builds from the tarball without `web/` sources), and verifies `opendv --json doctor`, `api/static/index.html`, and offline `tiktoken` fallback.
*   **Checksums (`--write-checksums`):** Emits canonical `<sha256>  <basename>` lines to `SHA256SUMS.txt` sorted by filename.

### 5. Atomic Tag-Only Release & PyPI CD (`.github/workflows/workflow.yml`)

```mermaid
flowchart TD
    TAG["Explicit push: tags v*"] --> VT["validate-tag (10m)\nfetch-depth: 0\nPEP-440 + pyproject + CHANGELOG\nStable tags require origin/main ancestry"]
    VT --> CI["workflow.yml: ci-gate\nuses: ./.github/workflows/ci.yml"]
    VT --> CQL["workflow.yml: codeql-gate\nuses: ./.github/workflows/codeql.yml\nFail-closed SARIF gate"]
    CI --> VB["verify-and-build (20m, contents: read)\nbun build + uv build + verify_distribution.py\n--sdist-smoke --twine-check + SHA256SUMS.txt\nUpload release-dist (.whl/.tar.gz ONLY) + release-meta"]
    CQL --> VB
    VB --> PYPI["publish-pypi (15m, Environment: pypi)\nManual sole-maintainer approval\nOIDC pypa/gh-action-pypi-publish (PEP 740)"]
    PYPI --> REL["publish-release (15m)\nPyPI JSON SHA-256 parity check\nSLSA attest-build-provenance + gh release create\nAttaches release-dist/* + SHA256SUMS.txt"]
```

*   **Local Build & Artifact Separation:** Inside `verify-and-build`, the job consumes `validate-tag` outputs (`tag`, `version`) without re-running duplicate tag/contract/CLI/docs/website checks already verified on the commit, runs `oven-sh/setup-bun`, `bun install --cwd web --frozen-lockfile`, `bun run --cwd web build`, `uv build`, and `scripts/verify_distribution.py --sdist-smoke --twine-check --write-checksums "$META_DIR/SHA256SUMS.txt"`, then uploads two separate artifacts:
    *   `release-dist`: contains only `open_dv_py-*.whl` and `open_dv_py-*.tar.gz` (consumed by `publish-pypi` and `publish-release`).
    *   `release-meta`: contains `release-notes.md` and `SHA256SUMS.txt` (consumed only by `publish-release`, so `pypa/gh-action-pypi-publish` never attempts to upload `.txt` files to PyPI, and `gh release create` attaches `release-dist/* release-meta/SHA256SUMS.txt` without attaching `release-notes.md`).
*   **Least-Privilege Ordering, Digest Parity & Post-Approval Provenance:**
    *   Top-level `permissions: {}` and `concurrency: { group: "release-${{ github.ref }}", cancel-in-progress: false }`.
    *   `verify-and-build` runs outside the `pypi` environment with read-only permissions (`contents: read`) and no OIDC token minting before approval.
    *   `publish-pypi` runs inside `environment: pypi` (`permissions: { id-token: write }`), pausing for sole-maintainer manual approval before uploading `release-dist/*` to PyPI with automatic PEP 740 attestations and `skip-existing: true`.
    *   `publish-release` runs after `publish-pypi` (`needs: [validate-tag, ci-gate, codeql-gate, verify-and-build, publish-pypi]`, `permissions: { contents: write, id-token: write, attestations: write }`). It first queries PyPI (`https://pypi.org/pypi/open-dv-py/<version>/json`) to verify that every file in `release-dist/*` matches PyPI's published SHA-256 digest in `SHA256SUMS.txt` (failing if an overwritten mutable prerelease tag skipped upload in `publish-pypi` with mismatched bytes), then runs `actions/attest-build-provenance` over `release-dist/*` only after release approval has succeeded, and creates the GitHub Release idempotently.

### 6. Website Pipeline (`.github/workflows/pages.yml`), Dependabot & GitHub Repo Controls

*   **`pages.yml`:** Adds `"release/**"` to `pull_request.branches: [main, "release/**"]` (replacing duplicate website tests in `ci.yml` while keeping `deploy` limited to `main` pushes and `workflow_dispatch`), splits concurrency (`pages-pr-<N>` with `cancel-in-progress: true` on `pull_request` vs. `pages-deploy` with `cancel-in-progress: false` for `main` pushes and `workflow_dispatch`), keeps the `build` job display name `Build, Test & Verify Website`, adds `timeout-minutes: 20` (`build`) / `10` (`deploy`), SHA-pins all Actions with `persist-credentials: false`, and uploads `apps/opendv-website/test-results/` on `if: failure()`.
*   **`.github/dependabot.yml`:** Combined monthly multi-ecosystem group (`monthly-dependencies` with `schedule: { interval: "monthly" }`, `open-pull-requests-limit: 1`, `update-types: [major, minor, patch]`) unifying four entries with `patterns: ["*"]` and `cooldown: { default-days: 7 }` (GitHub Dependabot security updates for vulnerable dependencies bypass this version-update cooldown; `/web` ignores `typescript >= 7.0.0` while `openapi-typescript` requires JS `ts.factory`):
    *   `uv` at `/`
    *   `bun` at `/web`
    *   `bun` at `/apps/opendv-website`
    *   `github-actions` at `/` (keeps SHA pins current with `# vX.Y.Z` comments)
*   **GitHub Repository Controls (applied via `gh api` after workflow rollout merges to `main`):**
    1.  **`main` Branch Ruleset (`default`, id `27201989`):** Add `required_status_checks` (`strict_required_status_checks_policy: true`) for `CI Gate`, `CodeQL Gate`, and `Build, Test & Verify Website` (keep `required_approving_review_count: 0`).
    2.  **Stable Tag Ruleset (`stable-release-tags`):** `target: tag`, `enforcement: active`, `conditions.ref_name: { include: ["refs/tags/v*"], exclude: ["refs/tags/v*a*", "refs/tags/v*b*", "refs/tags/v*rc*"] }`, rules: `deletion`, `non_fast_forward`.
    3.  **`pypi` Environment (`repos/nogoo9/open-dv/environments/pypi`):** `deployment_branch_policy: { protected_branches: false, custom_branch_policies: true }` with tag policy `{"name": "v*", "type": "tag"}`, `reviewers: [{ type: "User", id: <owner_id> }]`, `prevent_self_review: false`.
    4.  **Repository Actions SHA-Pinning Enforcement:** Enable `sha_pinning_required: true` (preserving `"enabled": true` and current `"allowed_actions"`) on `nogoo9/open-dv` once all workflows on `main` are SHA-pinned.

## Alternatives Considered

### Alternative A: Keep `publish-release` Before `publish-pypi` (or Draft-Then-Undraft GitHub Release)

*   **Pros**: Minimal diff to the existing `workflow.yml` DAG; draft-then-undraft keeps a preview release page available before approval.
*   **Cons**: Publishing before `publish-pypi` leaks a public GitHub Release if manual `pypi` approval is rejected or PyPI rejects the upload. Draft-then-undraft adds extra state handling because `gh release view` exits `0` on draft releases and requires explicit `isDraft` checks and cleanup logic.
*   **Reason for Rejection**: Running `publish-release` after `publish-pypi` with PyPI digest verification and post-approval SLSA attestation eliminates partial releases, orphaned attestations, and retry edge cases with less code.

### Alternative B: Fix `.github/codeql/codeql-config.yml` Custom Barrier Pack Instead of Editing Python Code

*   **Pros**: Leaves `src/opendv/agents/pack_loader.py` untouched.
*   **Cons**: Requires maintaining a custom CodeQL pack alongside CodeQL CLI upgrades and leaves unvalidated path construction in `pack_loader.py` (`agent_id` membership check and returning only a digest instead of the trusted `Path`).
*   **Reason for Rejection**: Structural fixes in `pack_loader.py` fix path validation in Python directly and allow deleting `.github/codeql/`.

### Alternative C: Migrate `web/` Unit Tests from `happy-dom` to `jsdom` or `linkedom`

*   **Pros**: Removes `happy-dom` from `web/package.json`.
*   **Cons**: Requires rewriting test setup and verifying 90 Web Workbench unit tests (`bun run --cwd web test`, 13 files) against a different DOM engine with subtle API differences.
*   **Reason for Rejection**: `web/bun.lock` already resolves and passes on `happy-dom@21.0.4`, and all 5 Dependabot advisories have `first_patched_version <= 21.0.0`; tightening `"^15.11.7 || ^21.0.4"` to `"^21.0.4"` clears all 5 alerts without test migration.

### Alternative D: Register Individual Matrix & Shard Jobs Directly in the `main` Ruleset

*   **Pros**: Avoids adding terminal `CI Gate` and `CodeQL Gate` aggregator jobs.
*   **Cons**: Tightly couples GitHub branch ruleset configuration to shard counts and OS matrix job names; any shard rebalance or rename blocks PR merges until the ruleset is manually edited, and fork PRs would break if GitHub's native CodeQL check is required.
*   **Reason for Rejection**: Single terminal aggregator jobs (`CI Gate` and `CodeQL Gate`, running with `if: always()`) decouple ruleset enforcement from internal job topology and work identically on fork and same-repo PRs.

### Alternative E: Parallelize `pytest` via `pytest-xdist` (`-n auto`) Inside One Runner Instead of File-Level Runner Sharding

*   **Pros**: Fewer runner VM cold starts and no runner matrix loop.
*   **Cons**: Risks exposing hidden port, SQLite lock, or temp-directory races across tests written for serial execution, adds a new test dependency, and stays capped at a single runner's CPU cores (2 cores on `windows-latest`).
*   **Reason for Rejection**: Deterministic file-level modulo sharding (`scripts/run_pytest_shard.py`) preserves single-process isolation across 4 parallel runner VMs, splits large directories such as `tests/service` evenly, and avoids coupling `ci.yml` to manual directory lists.

### Alternative F: Hard-Fail Tag Releases on All Dev-Dependency CVEs

*   **Pros**: Maximum strictness across every package in `uv.lock` and `bun.lock`.
*   **Cons**: A medium/high CVE in a dev-only linter or test harness (`mypy`, `ruff`, `playwright`) could block an urgent production security patch release.
*   **Reason for Rejection**: Blocking CI and releases only on production runtime dependencies (`pip-audit --no-deps --strict` on exported runtime deps and `bun audit --prod --audit-level=high`) blocks unwaived runtime CVEs from reaching published distributions while Dependabot surfaces dev-dependency advisories without blocking emergency hotfixes.

### Alternative G: Configure Dependabot with `npm` Ecosystem for `web/` and `apps/opendv-website/`

*   **Pros**: Uses existing npm ecosystem configuration.
*   **Cons**: Dependabot's `npm` ecosystem does not update `bun.lock`, causing every automated dependency PR to fail `bun install --frozen-lockfile`.
*   **Reason for Rejection**: Dependabot supports `package-ecosystem: "bun"` directly for Bun text lockfiles (`1.3.13`), keeping lockfile updates valid.

### Alternative H: Lock All `v*` Tags (Including Prereleases) in the GitHub Tag Ruleset

*   **Pros**: Enforces uniform immutability on both RCs and stable releases.
*   **Cons**: Prevents cleaning up or adjusting an unpublished/failed prerelease tag before stable release.
*   **Reason for Rejection**: Lock stable `vX.Y.Z` tags only (`include: refs/tags/v*`, `exclude: refs/tags/v*a*, refs/tags/v*b*, refs/tags/v*rc*`) so prerelease tags stay flexible prior to stable release while stable tags remain immutable.

### Alternative I: Hard-Fail Emergency Tag Releases on `semgrep.dev` Network or HTTP 5xx Outages

*   **Pros**: Strict fail-closed behavior regardless of upstream availability.
*   **Cons**: An external `semgrep.dev` outage would block an urgent security release even when local Ruff, Mypy, CodeQL, runtime CVE audits, and all 1,420 non-live tests pass.
*   **Reason for Rejection**: Semgrep retries transient registry fetch errors on tag releases via `scripts/run_semgrep_gate.py --allow-registry-outage`, keeps PR and branch `push` scans fail-closed, and fails on actual findings (exit code `1`) or local invocation errors rather than letting an external outage block an emergency patch.

### Alternative J: Keep Running `apps/opendv-website` Checks on `windows-latest` Inside `ci.yml`

*   **Pros**: Identical step list across both OSes.
*   **Cons**: Wastes Windows runner minutes verifying a static site that builds and deploys only on `ubuntu-latest` via `pages.yml`.
*   **Reason for Rejection**: Moving `apps/opendv-website` verification exclusively into `pages.yml` (covering `main` and `release/**` PRs) avoids duplicate runs on `main` PRs and decouples PyPI package releases from marketing website checks.

## Non-Functional Requirements

*   **Security & Privacy:**
    *   Top-level permissions use `permissions: {}` on `workflow.yml` and `contents: read` on `ci.yml`, `codeql.yml`, and `pages.yml`. Job-level elevations are limited to `id-token: write` on `publish-pypi` (inside `pypi` environment), `contents: write` + `id-token: write` + `attestations: write` on `publish-release` (post-approval), `pages: write` + `id-token: write` on `pages.yml` deploy, and `security-events: write` on `codeql.yml` analyze. `verify-and-build` stays read-only (`contents: read`).
    *   All third-party GitHub Actions are pinned to 40-char commit SHAs with `# vX.Y.Z` comments; all `actions/checkout` steps set `persist-credentials: false`; `uv` and `semgrep` versions are pinned explicitly; and `pip-audit` + `twine` are hash-locked in `uv.lock`.
    *   Zero `pull_request_target` triggers are used; external fork PRs run with read-only tokens, no secrets, and local SARIF verification (avoiding SARIF upload `403`).
    *   Manual `pypi` environment approval sets `prevent_self_review: false` so sole maintainer `Eterna2` can approve releases, with `deployment_branch_policy` restricted to `{"name": "v*", "type": "tag"}`.
*   **Performance & Latency:**
    *   `static-gate` (`ruff`, `mypy`, contracts, docs, web unit+build, runtime CVE audits) targets ~2–3 minutes on `ubuntu-latest` for fast PR feedback.
    *   Dual-OS full CI wall-clock time targets ~12–16 minutes (Windows) / ~8–10 minutes (Ubuntu) via 4-way deterministic file-level `pytest` sharding plus `setup-uv` caching, pending first-run shard timing verification.
    *   Every non-reusable job (excluding `uses:` caller jobs) declares explicit `timeout-minutes` (`5`–`35` minutes) so hung processes cannot burn GitHub's 360-minute default.
*   **Rollout & Rollback:**
    *   **Rollout Sequence (Prevents Self-Lockout):**
        1.  Apply Phase 0 fixes (`web/package.json`, `web/bun.lock`, `pack_loader.py`, delete `.github/codeql/`), new scripts (`scripts/verify_distribution.py`, `scripts/check_sarif_gate.py`, `scripts/run_semgrep_gate.py`, `scripts/run_pytest_shard.py`), updated workflows (`ci.yml`, `codeql.yml`, `pages.yml`, `workflow.yml`), `.github/dependabot.yml`, `pyproject.toml` + `uv.lock`, and `tests/architecture/test_ci_and_wheel_packaging.py` on a PR targeting `main` (or `release/v2.1.0` -> `main`).
        2.  Confirm the PR passes with the new `CI Gate`, `CodeQL Gate`, and `Build, Test & Verify Website` check names and `0` open CodeQL/Dependabot alerts before merging to `main`.
        3.  After merge to `main`, apply GitHub repository controls via `gh api`: (a) update `main` ruleset `default` (`id: 27201989`) via `GET` -> merge `required_status_checks` -> `PUT` for `CI Gate`, `CodeQL Gate`, and `Build, Test & Verify Website`, (b) create the `stable-release-tags` Tag Ruleset, (c) configure `pypi` environment tag policy `{"name": "v*", "type": "tag"}` + Required Reviewer (`prevent_self_review: false`), and (d) enable `sha_pinning_required: true`.
    *   **Rollback:** Any GitHub repository control (ruleset, environment reviewer, `sha_pinning_required`) reverts via `gh api` or GitHub Settings by the repo owner; workflow changes revert via a `git revert` PR (temporarily relaxing `sha_pinning_required` only if reverting to unpinned tags).

## Risks, Limits & Mitigations

*   **Windows `pytest` shard skew & 13-job runner concurrency:** Expanding PR pushes from 3 jobs (`semgrep` + 2 `validate-v2`) to 13 jobs (including 5 concurrent Windows runners vs. 1 previously) increases runner-minute consumption and may hit GitHub's concurrent Windows job cap on rapid pushes. *Mitigation:* Removing non-`main` `push.branches` prevents duplicate 13-job runs on PR commits; initial shard `timeout-minutes: 35` prevents premature aborts; and `scripts/run_pytest_shard.py` interleaves files evenly across 4 shards. Measure actual shard durations on the first CI run and add optional duration-weighted striping if any Windows shard exceeds `18` minutes.
*   **CodeQL taint persistence across `TrustedWorkspaceSpec`:** CodeQL's taint analysis might continue tracing taint from `TrustedWorkspaceSpec` JSON fields or flag `compute_workspace_agents_sha256()` in `src/opendv/models/project.py` even after refactoring `pack_loader.py`. *Mitigation:* Verify `CodeQL Gate` reports `0` alerts on the rollout PR before merging `.github/codeql/` deletion to `main`; if taint persists, constrain trusted workspace roots against an explicit server-configured root allowlist or keep a CodeQL v4-compatible scoped query filter.
*   **Unpatched or low-severity runtime CVEs and upstream audit outages:** `pip-audit --no-deps --strict` exits non-zero on *any* production Python advisory and queries live OSV/PyPI metadata on `ubuntu-latest` (evaluating Linux markers, so `win32`-only runtime dependencies such as `pywin32` rely on Dependabot alerts), while `bun audit` queries npm's advisory API. Note that GitHub Dependabot *security updates* bypass the 7-day `version-updates` cooldown so CVE fix PRs are not delayed. *Mitigation:* Record temporary, time-bounded `--ignore-vuln <id>` exceptions (with CVE ID, justification, and expiration date reviewed per PR) in `ci.yml` when an unpatched or non-exploitable advisory blocks a patch release; rerun transient 5xx advisory endpoint failures manually.
*   **Partial release or mutable prerelease tag recovery:** If API errors interrupt `publish-release` after `publish-pypi` succeeds, or if a prerelease tag `vX.Y.ZrcN` is re-pushed after an earlier upload, `skip-existing: true` can leave PyPI on older bits while `publish-release` builds newer bits. *Mitigation:* `publish-release` queries `/pypi/open-dv-py/<version>/json` and fails if PyPI SHA-256 digests disagree with `SHA256SUMS.txt`; legitimate `publish-release` network retries re-run safely before `actions/attest-build-provenance` and `gh release create` complete idempotently.
*   **Artifact expiration on delayed re-runs:** Clicking **Re-run failed jobs** after `web-static-assets` expires breaks downstream artifact download. *Mitigation:* Retain `web-static-assets` for `7` days (matching Playwright trace retention) and re-run all jobs if an artifact is older than 7 days.

## Additional Resources

*   Brainstorm intake brief: `concepts_brief.md` (conversation artifact)
*   Existing workflow files: `.github/workflows/ci.yml`, `.github/workflows/codeql.yml`, `.github/workflows/pages.yml`, `.github/workflows/workflow.yml`
*   Architecture workflow gate test suite: `tests/architecture/test_ci_and_wheel_packaging.py`
*   Baseline CI telemetry run: `https://github.com/nogoo9/open-dv/actions/runs/48450187365`

## Future Improvements

*   **Duration-weighted `pytest` file striping:** If future test additions push any shard past 18 minutes on `windows-latest`, add a committed duration weight table consumed by `scripts/run_pytest_shard.py` (`--store-durations` / greedy LPT bin-packing) without changing workflow YAML.
*   **Scheduled dev-dependency CVE digest:** Add a weekly non-blocking workflow running `pip-audit` (with dev group) and `bun audit` (all deps) alongside Dependabot alerts if consolidated weekly CVE reports are desired later.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

All changes execute in one ordered rollout sequence: Phase 0 security debt fixes, shared CI/release scripts, workflow hardening + Dependabot, workflow architecture and script unit tests + engineering changelog, and (after merge to `main`) GitHub repository control updates via `gh api`.

### Pinned External GitHub Actions Reference Table

All external `uses:` entries across `.github/workflows/{ci,codeql,pages,workflow}.yml` must use these 40-character commit SHAs and version comments:

| Action | Tag Comment | 40-Char Commit SHA |
| --- | --- | --- |
| `actions/checkout` | `# v7.0.1` | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/setup-python` | `# v7.1.0` | `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` |
| `astral-sh/setup-uv` | `# v10.4.2` (`version: "0.11.11"`) | `36300bab3f61b84e19f32b6bd26b7897f3c7e951` |
| `oven-sh/setup-bun` | `# v2.2.0` | `0c5077e51419868618aeaa5fe8019c62421857d6` |
| `actions/upload-artifact` | `# v7.0.2` | `cf430e030ddbb5b0abf93d22962f4752f3646cd9` |
| `actions/download-artifact` | `# v8.0.2` | `9000827ccba6bdab643e8b6fd33ac0654aef8333` |
| `github/codeql-action/init` | `# v4.39.6` | `819595899d1cfe1cc8699600736abce75d59edb3` |
| `github/codeql-action/analyze` | `# v4.39.6` | `819595899d1cfe1cc8699600736abce75d59edb3` |
| `actions/upload-pages-artifact` | `# v5.0.0` | `fc324d3547104276b827a68afc52ff2a11cc49c9` |
| `actions/deploy-pages` | `# v5.0.1` | `368f82528645a54fb793d4d04e342629a3f51346` |
| `pypa/gh-action-pypi-publish` | `# v1.14.3` | `7245906fb61fa33a13554f9d5fb856fe61758086` |
| `actions/attest-build-provenance` | `# v4.2.2` | `4d101475d8b20a2381f78447822ac1eab6504dd8` |

### Target Files to Create, Modify, or Delete

#### 1. `web/package.json` (Modify)

*   **Type / Scope**: Frontend Dev-Dependency Manifest (Phase 0 Debt Clearance)
*   **Proposed Changes**: Tighten `"happy-dom": "^15.11.7 || ^21.0.4"` (line 35) to `"^21.0.4"`. All 5 open Dependabot advisories have `first_patched_version <= 21.0.0`, and `web/bun.lock` already resolves `21.0.4`, so dropping the `^15.11.7` union branch clears all 5 alerts without altering the installed test runtime.

#### 2. `web/bun.lock` (Modify, if updated by `bun install`)

*   **Type / Scope**: Bun Lockfile
*   **Proposed Changes**: Run `bun install --cwd web` to refresh the recorded spec for `happy-dom` (`^21.0.4`) while keeping `happy-dom@21.0.4` locked, then confirm `bun install --cwd web --frozen-lockfile` exits `0`.

#### 3. `pyproject.toml` & `uv.lock` (Modify)

*   **Type / Scope**: Python Project & Dev Dependencies Manifest + Lockfile
*   **Proposed Changes**: Add `"pip-audit>=2.10.1,<3"` and `"twine>=7.0.0,<8"` to `[dependency-groups].dev` and update `uv.lock` via `uv lock` so both runtime CVE auditing (`pip-audit`) and `--twine-check` (`sys.executable -m twine check`) run hash-locked via `uv run --no-sync` without unpinned `uvx` fetches outside `uv.lock`.

#### 4. `src/opendv/agents/pack_loader.py` (Modify)

*   **Type / Scope**: Python Core Module (Phase 0 CodeQL Debt Clearance — Alerts `#306`–`#309`)
*   **Proposed Changes**:
    *   Map `agent_id` through a static lookup dictionary built from `AGENT_PACK_IDS` in `_read_pack_file()` (raising `RESOURCE_NOT_FOUND` on miss) so downstream path joins use an untainted static string.
    *   Extract an internal helper resolving the matched `(Path(spec.workspace_root).resolve(), digest)` pair from `trusted_workspaces` while keeping public `verify_workspace_override_trust(...) -> str | None` backward-compatible (`tests/modeling/test_governance_preferences.py:882`).
    *   Update `_read_pack_file()` and `load_modeling_guide()` to construct `agents_root` and `override_file` only from the trusted root returned by the internal helper (when `None`, falling back only to built-in packs and never raw `workspace_root`) alongside `os.path.realpath` + `os.path.normpath` + `startswith(agents_root + os.sep)`.

#### 5. `.github/codeql/codeql-config.yml`, `.github/codeql/extensions/qlpack.yml`, `.github/codeql/extensions/path-sanitizers.model.yml` (Delete)

*   **Type / Scope**: Obsolete CodeQL Config & Extension Pack
*   **Proposed Changes**: Delete `.github/codeql/` after verifying `pack_loader.py` clears alerts `#306`–`#309` on PR CI (treating any unexpected finding on `compute_workspace_agents_sha256()` in `src/opendv/models/project.py` as a follow-up per `## Risks, Limits & Mitigations`).

#### 6. `scripts/verify_distribution.py` (Create)

*   **Type / Scope**: Python CI/Release Verification Script
*   **Proposed Changes**: Single tracked, Ruff- and Mypy-checked CLI replacing the drifted inline wheel-check Python in `ci.yml` and `workflow.yml`.
    *   CLI flags: `--wheel <path-or-glob>` (required), `--sdist <path-or-glob>` (required), `--sdist-smoke` (optional boolean), `--twine-check` (optional boolean), `--write-checksums <path>` (optional path to write `SHA256SUMS.txt`). Both `--wheel` and `--sdist` resolve wildcard globs internally and fail if match count `!= 1` (preventing Windows PowerShell unexpanded-glob failures).
    *   Stages:
        1.  Parse `pyproject.toml` via `tomllib` to derive expected wheel `force-include` / `artifacts` entries (`opendv/skills/*`, `schemas/v2/*`) and sdist `only-include` directory entries (expanding directory paths relative to repo root, skipping `__pycache__`, `*.py[cod]`, and `.DS_Store`, and matching `<pkg>-<ver>/...` inside the sdist tarball) instead of duplicating hardcoded file lists; also inspect required static UI files (`index.html`, `tokens.css`, `elk-worker.js`, `guide/intro.json`, `guide/whitepaper.json`, `>= 2` JS chunks, `4` `.woff2` fonts), `_tiktoken_data` BPE file + exact SHA-256 `223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7`, FIBO/ISO/glossary assets, `6` agent `SKILL.md` packs, and `"opendv/agents/packs/dv2-modeling-guide.md"` across wheel and sdist.
        2.  When `--twine-check` is set, invoke `[sys.executable, "-m", "twine", "check", str(wheel), str(sdist)]` inside the locked `uv` environment.
        3.  Create isolated venv #1 outside repo root with separate `OPENDV_HOME`, `XDG_STATE_HOME`, `LOCALAPPDATA`, `TIKTOKEN_CACHE_DIR`, `PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring`, and `NO_PROXY=127.0.0.1,localhost,::1` env vars (resolving `Scripts/` on Windows and `bin/` on POSIX), install `<wheel>`, and verify `opendv --help`, `--json doctor`, `agents list` (6), `skills list` (4), `model spec` (`preferences`, `skill`), FIBO/glossary loaders, offline `tiktoken` fallback, and local `opendv serve` HTTP `200` on `/`, `/assets/tokens.css`, `/assets/guide/intro.json`, compiled JS bundle, and `/api/v1/system/doctor`.
        4.  When `--sdist-smoke` is set, create isolated venv #2 outside repo root with matching env vars, install `<sdist>` via `uv pip install`, and verify `opendv --json doctor`, `api/static/index.html`, and offline `tiktoken` fallback.
        5.  When `--write-checksums` is set, write sorted `<sha256>  <basename>` entries for `<wheel>` and `<sdist>`.

#### 7. `scripts/run_pytest_shard.py` (Create)

*   **Type / Scope**: Python CI Shard Runner & 0-Skip Gate (stdlib-only)
*   **Proposed Changes**: CLI taking `--shard-index <1..N>` and `--shard-total <N>` (`uv run --no-sync python scripts/run_pytest_shard.py --shard-index 1 --shard-total 4`).
    *   Recursively collects `tests/**/test_*.py` excluding `tests/live/**`, sorts paths deterministically, selects files where `index % shard_total == shard_index - 1`, fails if zero files are selected, invokes `[sys.executable, "-m", "pytest", *files, "-m", "not live_provider", "-o", "addopts=", "-q", "-rs"]`, fails if exit code is non-zero or any skipped test is reported (`0`-skip gate), and streams test output.

#### 8. `scripts/check_sarif_gate.py` (Create)

*   **Type / Scope**: Python CodeQL SARIF Gate Script (stdlib-only)
*   **Proposed Changes**: CLI taking one or more SARIF directories or `.sarif` file paths (`python3 scripts/check_sarif_gate.py sarif-results [--min-severity 7.0]`).
    *   Parses every `*.sarif` JSON document, extracts rule metadata from `runs[].tool.driver.rules` and `runs[].tool.extensions[].rules` (coercing string-encoded `properties["security-severity"]` values via `float(str(val))`), ignores results with non-empty `suppressions`, and flags any remaining result where `level == "error"` or rule `security-severity >= 7.0` (falling back to rule `defaultConfiguration.level == "error"` when result `level` is omitted).
    *   Exits `0` if zero blocking findings exist and at least one `.sarif` file was scanned; exits `1` with structured file/line/rule/severity diagnostics otherwise.

#### 9. `scripts/run_semgrep_gate.py` (Create)

*   **Type / Scope**: Python Semgrep Resilience Wrapper (stdlib-only)
*   **Proposed Changes**: CLI taking `--semgrep-version <ver>` (default `"1.189.0"`), `--max-retries 2` (exponential backoff `5s`, `15s`), and `--allow-registry-outage` (used only on tag releases), wrapping `uvx --from semgrep==<ver> semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/`.
    *   Exit `0`: scan passes, exit `0`.
    *   Exit `1`: findings reported -> fail without retrying (exit `1`).
    *   Exit `>= 2`: without `--allow-registry-outage` (all PR and branch `push` runs), fail without retrying on upstream failures. With `--allow-registry-outage` (tag release runs only), inspect stderr for explicit remote registry outage signatures (`ConnectionError`, `Timeout`, `502`, `503`, `504`, `Failed to download config` — omitting bare `semgrep.dev` URL strings), retry up to `--max-retries`, emit `::warning::` and exit `0` only on persistent remote outage, and fail without retrying on local CLI/syntax errors.

#### 10. `.github/workflows/ci.yml` (Modify)

*   **Type / Scope**: GitHub Actions CI Workflow (Reusable via `workflow_call`)
*   **Proposed Changes**:
    *   Set `push.branches: [main]` and `pull_request.branches: [main, "dev/**", "phase/**", "release/**"]` (preventing double CI runs on PR branches).
    *   Add top-level `concurrency: { group: "ci-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}", cancel-in-progress: ${{ github.event_name == 'pull_request' }} }`.
    *   Pin every external `uses:` to its 40-char commit SHA from `Pinned External GitHub Actions Reference Table`, enable `enable-cache: true` on `astral-sh/setup-uv`, and set `persist-credentials: false` on all `actions/checkout` steps.
    *   Replace monolithic `validate-v2` (`Open-DV V2 CI (<os>)`) with 5 scoped job definitions (13 runner jobs total), each declaring explicit `timeout-minutes`:
        1.  `static-gate` (`ubuntu-latest`, `timeout-minutes: 15`): sets up `actions/setup-python`, `astral-sh/setup-uv`, and `oven-sh/setup-bun`, runs `uv lock --check`, `uv sync --locked --group dev`, `uv run --no-sync ruff check src tests scripts`, `uv run --no-sync mypy src tests/helpers scripts/verify_distribution.py scripts/check_sarif_gate.py scripts/run_semgrep_gate.py scripts/run_pytest_shard.py`, contracts/error-codes/CLI-ref/website-fixtures checks, `bun install --cwd web --frozen-lockfile` + `web` typecheck/lint/build/unit (90 tests), runtime CVE audits (`uv export --frozen --no-dev --no-emit-project --no-hashes -o "$RUNNER_TEMP/prod-reqs.txt"` passed to `uv run --no-sync pip-audit -r "$RUNNER_TEMP/prod-reqs.txt" --no-deps --strict`; `bun audit --cwd web --prod --audit-level=high`), upload `src/opendv/api/static` as `web-static-assets` (`retention-days: 7`).
        2.  `semgrep` (`ubuntu-latest`, `timeout-minutes: 15`): pinned `setup-uv` + `python3 scripts/run_semgrep_gate.py --semgrep-version 1.189.0` (passing `--allow-registry-outage` only when `github.ref_type == 'tag' && startsWith(github.ref, 'refs/tags/v')`).
        3.  `pytest` (`[ubuntu-latest, windows-latest]` x `shard_index: [1, 2, 3, 4]`, `timeout-minutes: 35`, `fail-fast: false`): runs `uv run --no-sync python scripts/run_pytest_shard.py --shard-index ${{ matrix.shard_index }} --shard-total 4` across all non-live `tests/**/test_*.py` files with 0-skip enforcement.
        4.  `package-and-e2e` (`needs: static-gate`, `[ubuntu-latest, windows-latest]`, `timeout-minutes: 25`, `shell: bash` on build/verify steps): downloads `web-static-assets`, installs Python + `uv sync --locked --group dev`, runs `uv build`, runs `uv run --no-sync python scripts/verify_distribution.py --wheel "dist/open_dv_py-*.whl" --sdist "dist/open_dv_py-*.tar.gz"` (appending `--sdist-smoke --twine-check` when `runner.os == 'Linux'`), installs `web/` dependencies (`bun install --cwd web --frozen-lockfile`) and Playwright Chromium via standard OS install, runs `bun run --cwd web test:e2e`, and uploads `web/test-results/` on `if: failure()` (`retention-days: 7`).
        5.  `ci-gate` (name: `CI Gate`, `ubuntu-latest`, `timeout-minutes: 5`, `if: always()`, `needs: [static-gate, semgrep, pytest, package-and-e2e]`): fails unless every `needs.*.result == 'success'`.

#### 11. `.github/workflows/codeql.yml` (Modify)

*   **Type / Scope**: GitHub Actions Security Workflow (Reusable via `workflow_call`)
*   **Proposed Changes**:
    *   Add `"release/**"` to `pull_request.branches` and add top-level `permissions: { contents: read }` plus static-prefix `concurrency: { group: "codeql-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}", cancel-in-progress: ${{ github.event_name == 'pull_request' }} }`.
    *   Pin all Actions to their 40-char commit SHAs from `Pinned External GitHub Actions Reference Table` (upgrading `github/codeql-action/init` and `analyze` to `# v4.39.6`), preserve job-level `permissions: { actions: read, contents: read, security-events: write }` on `analyze`, set `persist-credentials: false`, keep language matrix (`actions`, `javascript-typescript`, `python`), and set `timeout-minutes: 25` on `analyze`.
    *   Remove `config-file: ./.github/codeql/codeql-config.yml`.
    *   Configure `codeql-action/analyze` with `output: sarif-results` and conditional fork-safe `upload: ${{ (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && 'always' || 'never' }}`.
    *   Add step running `python3 scripts/check_sarif_gate.py sarif-results`.
    *   Add terminal aggregator job `codeql-gate` (name: `CodeQL Gate`, `ubuntu-latest`, `timeout-minutes: 5`, `if: always()`, `needs: analyze`) asserting `needs.analyze.result == 'success'`.

#### 12. `.github/workflows/pages.yml` (Modify)

*   **Type / Scope**: GitHub Actions Website & Pages Workflow
*   **Proposed Changes**:
    *   Add `"release/**"` to `pull_request.branches` (keeping `deploy` scoped to `main` pushes and `workflow_dispatch`).
    *   Replace global `group: "pages"` concurrency with PR-vs-deploy split (`pages-pr-<N>` with `cancel-in-progress: true` on `pull_request`; `pages-deploy` with `cancel-in-progress: false` for `main` pushes and `workflow_dispatch`).
    *   Keep `build` job display name `Build, Test & Verify Website` and add `timeout-minutes: 20` on `build` and `10` on `deploy`.
    *   Pin all Actions to their 40-char commit SHAs from `Pinned External GitHub Actions Reference Table`, set `persist-credentials: false`, and upload `apps/opendv-website/test-results/` on `if: failure()` (`retention-days: 7`).

#### 13. `.github/workflows/workflow.yml` (Modify)

*   **Type / Scope**: GitHub Actions Explicit Tag Release & PyPI OIDC CD Workflow (Keep exact filename `workflow.yml` for PyPI Trusted Publisher binding)
*   **Proposed Changes**:
    *   Add top-level `concurrency: { group: "release-${{ github.ref }}", cancel-in-progress: false }` and `timeout-minutes` on every non-reusable job (excluding `uses:` caller jobs `ci-gate` and `codeql-gate`: `validate-tag: 10`, `verify-and-build: 20`, `publish-pypi: 15`, `publish-release: 15`).
    *   Pin all third-party Actions to their 40-char commit SHAs from `Pinned External GitHub Actions Reference Table` (`persist-credentials: false` on all checkouts; `validate-tag` retains `fetch-depth: 0` and anonymous public `git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main`, exporting `tag` and `version` outputs).
    *   In `verify-and-build` (`permissions: { contents: read }`): consume `needs.validate-tag.outputs.tag` and `needs.validate-tag.outputs.version` (updating `Extract product-scoped release notes` to read those outputs and removing duplicate PEP-440 tag check and duplicate contract/CLI/docs/website test re-runs); retain `uv lock --check` + `uv sync --locked --group dev`, build locally (`oven-sh/setup-bun`, `bun install --cwd web --frozen-lockfile`, `bun run --cwd web build`, `uv build`), run `uv run --no-sync python scripts/verify_distribution.py --wheel "dist/open_dv_py-*.whl" --sdist "dist/open_dv_py-*.tar.gz" --sdist-smoke --twine-check --write-checksums "$META_DIR/SHA256SUMS.txt"`; upload `release-dist` passing explicit `dist/*.whl` and `dist/*.tar.gz` paths (excluding `dist/.gitignore`), and upload `release-meta` containing `release-notes.md` and `SHA256SUMS.txt`.
    *   Reorder publishing & provenance:
        *   `publish-pypi` (`needs: [validate-tag, ci-gate, codeql-gate, verify-and-build]`, `environment: pypi`, `permissions: { id-token: write }`): downloads `release-dist` only and runs SHA-pinned `pypa/gh-action-pypi-publish` (`skip-existing: true`).
        *   `publish-release` (`needs: [validate-tag, ci-gate, codeql-gate, verify-and-build, publish-pypi]`, `permissions: { contents: write, id-token: write, attestations: write }`): downloads `release-dist` and `release-meta`, queries PyPI JSON API (`https://pypi.org/pypi/open-dv-py/${{ needs.validate-tag.outputs.version }}/json`, retrying briefly on CDN `404`/`5xx` while failing fast on SHA-256 mismatch) to verify digests match `release-meta/SHA256SUMS.txt`, signs SLSA build provenance over `release-dist/*` via SHA-pinned `actions/attest-build-provenance`, and creates the GitHub Release idempotently (with `--prerelease` for `a/b/rc` tags) passing `--notes-file release-meta/release-notes.md` and `release-dist/* release-meta/SHA256SUMS.txt` explicitly.

#### 14. `.github/dependabot.yml` (Create)

*   **Type / Scope**: GitHub Dependabot Supply-Chain Configuration
*   **Proposed Changes**: Configure a combined `monthly-dependencies` multi-ecosystem group (`schedule: { interval: "monthly" }`, `open-pull-requests-limit: 1`, `update-types: [major, minor, patch]`) covering 4 entries (`uv` at `/`, `bun` at `/web` with `typescript >= 7.0.0` ignored for `openapi-typescript`, `bun` at `/apps/opendv-website`, `github-actions` at `/`), each with `patterns: ["*"]` and `cooldown: { default-days: 7 }`.

#### 15. `tests/architecture/test_ci_and_wheel_packaging.py` (Modify)

*   **Type / Scope**: Architecture Gate Test Suite
*   **Proposed Changes**: Update structural assertions to match the refactored workflows and add CI-enforced security regression checks:
    *   Verify every external `uses:` across all 4 `.github/workflows/*.yml` files is pinned to a 40-char hex SHA (`@[0-9a-f]{40}`).
    *   Verify every `actions/checkout` sets `persist-credentials: false`, every non-reusable job (excluding `uses:` caller jobs) defines `timeout-minutes`, and all 4 workflows define `concurrency`.
    *   Verify `ci.yml` limits `push.branches` to `["main"]`, omits duplicate `apps/opendv-website` checks, and defines `static-gate` (locked `pip-audit`), `semgrep`, `pytest` (`shard_index: [1, 2, 3, 4]` invoking `scripts/run_pytest_shard.py`), `package-and-e2e` (wheel/sdist + Playwright E2E + failure trace upload), and `CI Gate` (`if: always()`).
    *   Verify `codeql.yml` uses `codeql-action` v4 SHA, sets `output: sarif-results` + conditional fork-safe `upload`, invokes `scripts/check_sarif_gate.py`, omits deleted `codeql-config.yml`, and exposes `CodeQL Gate`.
    *   Verify `pages.yml` includes `"release/**"` on `pull_request.branches`, uses separate PR and deploy concurrency groups, runs `apps/opendv-website` build/unit/E2E checks + trace upload, and exposes `Build, Test & Verify Website`.
    *   Verify `.github/codeql/` no longer exists and `.github/dependabot.yml` configures `uv`, `bun` (not `npm`), and `github-actions` in a combined monthly `multi-ecosystem-groups` schedule with 7-day cooldown.
    *   Verify `workflow.yml` invokes `scripts/verify_distribution.py`, keeps `verify-and-build` read-only, runs `publish-pypi` before `publish-release`, verifies PyPI digest parity and runs `actions/attest-build-provenance` in `publish-release`, and keeps `validate-tag` stable-tag `origin/main` ancestry check intact.

#### 16. `tests/scripts/test_ci_release_scripts.py` (Create)

*   **Type / Scope**: Python Unit Test Suite for CI/Release Scripts
*   **Proposed Changes** (load `scripts/*.py` modules via `importlib.util` since `pyproject.toml:215` sets `pythonpath = ["src"]`):
    *   Test `scripts/run_pytest_shard.py`: verifies shards `1..4` partition all non-live `tests/**/test_*.py` files (excluding `tests/live/**`) with zero overlap and zero drops, fails on empty selection, and fails on skipped tests (`0`-skip gate).
    *   Test `scripts/check_sarif_gate.py`: passes on clean SARIF and suppressed/warning-only SARIF; fails on `level: "error"`; fails on rule `security-severity >= 7.0` including string-encoded `"7.5"` values across `driver.rules` and `extensions[].rules`; fails on empty directory with zero `.sarif` files.
    *   Test `scripts/run_semgrep_gate.py`: fails without retrying on exit code `1` (findings) and on any remote error without `--allow-registry-outage`; with `--allow-registry-outage`, retries and warns (exit `0`) on mocked HTTP 503/timeout stderr while ignoring bare `semgrep.dev` URLs in local CLI errors.
    *   Test `scripts/verify_distribution.py`: verifies `pyproject.toml`-derived manifest checks, `SHA256SUMS.txt` format, archive assertion errors when a required asset or BPE SHA-256 is missing/corrupted, and CLI argument handling.

#### 17. `docs/ENGINEERING_CHANGELOG.md` (Modify)

*   **Type / Scope**: Engineering & Infrastructure Changelog
*   **Proposed Changes**: Document CI/CD hardening, Phase 0 debt clearance, Action SHA pinning, sharded CI topology, and atomic PyPI-first release pipeline under the `2.1.0` engineering log (leaving product-scoped `CHANGELOG.md` unchanged).

### Post-Merge GitHub Repository Controls

Executed via `gh api` after the rollout PR merges to `main`:

1.  Update `main` ruleset `default` (`id: 27201989`) via `GET repos/nogoo9/open-dv/rulesets/27201989` -> merge `required_status_checks` (`strict_required_status_checks_policy: true`) for `CI Gate`, `CodeQL Gate`, and `Build, Test & Verify Website` while preserving all existing rules/actors (`required_approving_review_count: 0`) -> `PUT repos/nogoo9/open-dv/rulesets/27201989`.
2.  Create Tag Ruleset `stable-release-tags` via `gh api -X POST repos/nogoo9/open-dv/rulesets` (`target: "tag"`, `enforcement: "active"`, `include: ["refs/tags/v*"]`, `exclude: ["refs/tags/v*a*", "refs/tags/v*b*", "refs/tags/v*rc*"]`, rules: `deletion`, `non_fast_forward`).
3.  Update `pypi` environment via `gh api -X PUT repos/nogoo9/open-dv/environments/pypi` setting `reviewers: [{ type: "User", id: <owner_id> }]`, `prevent_self_review: false`, and `deployment_branch_policy: { protected_branches: false, custom_branch_policies: true }`, then add custom tag policy `{"name": "v*", "type": "tag"}` via `POST .../deployment-branch-policies`.
4.  Enable Actions SHA-pinning enforcement via `GET` -> merge `"sha_pinning_required": true` preserving `"enabled": true` and current `"allowed_actions"` -> `gh api -X PUT repos/nogoo9/open-dv/actions/permissions`.

### Verification Plan

*   **Static Analysis & Linting:**
    *   `uv lock --check`
    *   `uv run --no-sync ruff check src tests scripts` (0 errors)
    *   `uv run --no-sync mypy src tests/helpers scripts/verify_distribution.py scripts/check_sarif_gate.py scripts/run_semgrep_gate.py scripts/run_pytest_shard.py` (0 errors)
    *   `bun install --cwd web --frozen-lockfile; bun run --cwd web typecheck; bun run --cwd web lint; bun run --cwd web test` (confirm `happy-dom@21.0.4` passes all 90 Web Workbench unit tests across 13 files)
*   **Unit & Architecture Tests:**
    *   `uv run --no-sync pytest tests/architecture/test_ci_and_wheel_packaging.py tests/scripts/test_ci_release_scripts.py tests/modeling/test_governance_preferences.py tests/agents/ -o addopts="" -q` (0 failed, 0 skipped)
*   **Local Distribution & SARIF Verification:**
    *   Build `web` static assets + `uv build`, then run `uv run --no-sync python scripts/verify_distribution.py --wheel dist/open_dv_py-*.whl --sdist dist/open_dv_py-*.tar.gz --sdist-smoke --twine-check --write-checksums dist/SHA256SUMS.txt` and confirm exit `0`.
*   **PR & Dual-OS CI Verification:**
    *   Push branch commit to PR targeting `main` and confirm all new checks (`static-gate`, `semgrep`, all 8 `pytest` file shards across Ubuntu/Windows with 0 skips, dual-OS `package-and-e2e`, `CI Gate`, `CodeQL Gate` with 0 error/high-severity findings plus 0 open Code Scanning alerts on the PR across `actions`/`javascript-typescript`/`python`, and `Build, Test & Verify Website`) pass.
    *   Record actual wall-clock runtime of each of the 4 `pytest` shards on `ubuntu-latest` and `windows-latest`; add optional duration-weighted striping if any shard exceeds 18 minutes on Windows.
*   **Post-Merge Verification:**
    *   Confirm `gh api repos/nogoo9/open-dv/code-scanning/alerts?state=open` returns `[]` (`0` alerts) and `gh api repos/nogoo9/open-dv/dependabot/alerts?state=open` returns `[]` (`0` alerts).
    *   Verify GitHub rulesets (`main` required checks + `stable-release-tags`), `pypi` environment policy (`{"name": "v*", "type": "tag"}` + manual reviewer + `prevent_self_review: false`), and `sha_pinning_required: true` via read-only `gh api` queries.
    *   Verify the end-to-end tag release flow on the next explicit RC tag (confirming `publish-pypi` pauses for manual approval before `publish-release` verifies PyPI digest parity, emits SLSA attestation, and publishes GitHub Release + `SHA256SUMS.txt` without errors).
