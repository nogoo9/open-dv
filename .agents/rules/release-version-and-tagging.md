---
trigger: model_decision
description: "Mandatory checklist when bumping versions, updating CHANGELOG.md, regenerating lockfiles/contracts, tagging vX.Y.Z GitHub Releases, or deciding whether website/doc changes need a version bump."
---

# Release Versioning, Changelogs & Git Tagging Rules

> Mandatory checklist for **application and platform code releases** (`vX.Y.Z` or PEP-440 prerelease `vX.Y.ZaN` / `vX.Y.ZbN` / `vX.Y.ZrcN`, starting from the `v2.0.0` baseline).

## 1. When to Bump Version vs. Skip

| Change Scope | Version Bump + `CHANGELOG.md` + `vX.Y.Z` Tag? | How It Ships |
| :--- | :--- | :--- |
| **Application / Platform Code:** `src/opendv/**`, `web/**`, `schemas/v2/**`, `pyproject.toml` dependencies/packaging, CLI/HTTP/MCP behavior, or bundled packs/templates (including mixed PRs touching both code and website/docs) | **Yes** | Synchronized version bump + `CHANGELOG.md` release section -> tagged GitHub Release via [`.github/workflows/release.yml`](../../.github/workflows/release.yml) |
| **Website-Only Updates:** `apps/opendv-website/**` (blog posts, tutorials, diagrams, CSS, static copy/routes, website tests) | **No** | Deploys automatically on push to `main` via [`.github/workflows/pages.yml`](../../.github/workflows/pages.yml) without a bump or tag |
| **Pure Documentation / Agent Rules:** `docs/**`, `README.md` prose (excluding line 1 version badge), `.agents/**` rules/skills | **No** | Merged to `main` without a version bump, `CHANGELOG.md` release entry, or git tag |

> **Why `apps/opendv-website/` stays decoupled:** `apps/opendv-website/src/lib/version.ts` dynamically reads `[project].version` from `pyproject.toml` to display the current platform release badge, while `apps/opendv-website/package.json` (`"private": true`) is not tied to the Python/Workbench release version.

## 2. Synchronized Version Bump (Code Release PR)

Keep every version surface in lockstep so [`tests/docs/test_version_parity.py`](../../tests/docs/test_version_parity.py) and [`.github/workflows/release.yml`](../../.github/workflows/release.yml) pass:

1. **`pyproject.toml`:** Update `[project].version` and the inline version inside `[project].description`.
2. **`src/opendv/__init__.py`:** Update `__version__` (`src/opendv/cli/export_contracts.py` imports `CLI_SPEC_VERSION` directly from `opendv.__version__`, and `apps/opendv-website/src/lib/version.ts` reads `[project].version` dynamically from `pyproject.toml`).
3. **`web/package.json`:** Update `"version"` to match `[project].version`.
4. **`README.md`:** Update the trailing `(`X.Y.Z`)` on line 1 to match `[project].version`.
5. **`docs/ARCHITECTURE.md`:** Update `Version` in the System Snapshot table to match `[project].version` (`tests/docs/test_architecture_doc_sync.py`).
6. **`CHANGELOG.md` & `docs/ENGINEERING_CHANGELOG.md` (Dual Changelogs):** Move accumulated product items from `## [Unreleased]` under a new `## [X.Y.Z] - YYYY-MM-DD` heading in [`CHANGELOG.md`](../../CHANGELOG.md) following [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format (verified by [`tests/docs/test_version_parity.py`](../../tests/docs/test_version_parity.py)), leaving an empty `## [Unreleased]` heading for the next cycle. Keep `CHANGELOG.md` strictly product-scoped (`src/opendv/`, `web/`, `schemas/v2/`, packaging), and record non-product engineering milestones (website, tests, docs, agent rules, CI) in [`docs/ENGINEERING_CHANGELOG.md`](../../docs/ENGINEERING_CHANGELOG.md).
7. **Regenerate lockfiles and exported contracts:**
   - `uv lock`
   - `uv run python -m opendv.cli.export_contracts`
   - `uv run python scripts/generate_cli_reference.py`
8. **Optional Release Announcement Blog Post & `vX.Y.Z` Release Notes Extraction:**
   - Add a `category: "Releases"` (`lifecycle: "point-in-time"`) post under `apps/opendv-website/content/blog/<slug>.md` and register it in `apps/opendv-website/src/data/blog-data.ts` with `openDvVersion: "vX.Y.Z"` (must match PEP-440 tag format and satisfy `<= resolveOpenDvVersion()`).
   - `.github/workflows/release.yml` extracts the matching `## [X.Y.Z]` section verbatim from [`CHANGELOG.md`](../../CHANGELOG.md) into the `release-notes` artifact (appending compare and `docs/ENGINEERING_CHANGELOG.md` links) so non-product commits never leak into the GitHub Release body.

## 3. Pre-Merge Verification

Run from the repository root before merging the release PR:

```bash
uv lock --check
uv run python -m opendv.cli.export_contracts --check
uv run pytest tests/docs/ -v
bun run --cwd web build
bun test apps/opendv-website/tests
```

## 4. Post-Merge Tagging & GitHub Release Verification

1. Confirm the `## [X.Y.Z] - YYYY-MM-DD` release section in [`CHANGELOG.md`](../../CHANGELOG.md) is merged on `main`, then create and push an **annotated** PEP-440 git tag:
   ```bash
   git tag -a vX.Y.Z -m "Release vX.Y.Z"
   git push origin vX.Y.Z
   ```
   *(Baseline initial release tag after merging the V2 website refactor PR is `v2.0.0`.)*
2. Confirm [`.github/workflows/release.yml`](../../.github/workflows/release.yml) finishes both `verify-and-build` and `publish-release` jobs cleanly and check the published GitHub Release:
   ```bash
   gh release view vX.Y.Z
   ```
