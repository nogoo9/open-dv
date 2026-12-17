---
name: opendv-website-regen
description: >-
  Analyze the current open-dv codebase, documentation, and UI to identify what
  changed, clarify scope and narrative updates with the user, and regenerate the
  opendv-website static site, README showcase, diagrams, and optional tutorials
  without relying on hardcoded copy or counts.
---

# Open-DV Website & Documentation Regeneration Skill

Use this workflow whenever regenerating or updating [`apps/opendv-website/`](../../../apps/opendv-website/) and [`README.md`](../../../README.md). Never trust remembered numbers, route lists, or feature descriptions from earlier runs—always inspect the live repository first and align with the human before overwriting pages or re-recording media.

---

## Phase 1: Codebase & Site Reconnaissance (Read-Only)

Gather live facts from the primary sources of truth across `open-dv`:

1. **Backend & Contracts:**
   - Inspect [`src/opendv/`](../../../src/opendv/) layers (`core`, `parsing`, `grounding`, `modeling`, `storage`, `project`, `api`, `cli`, `mcp`) to discover new verifiers, Horizon Critic rules, storage emitters, CLI subcommands, and MCP tools.
   - Read [`schemas/v2/`](../../../schemas/v2/) (`cli-spec.json`, `error-codes.json`, OpenAPI schemas) to verify exact command counts, error codes, and IR fields.
2. **Workbench Web App & Visual Tokens:**
   - Inspect [`web/src/`](../../../web/src/) routes, stages, and components (e.g., `App.tsx`, `Stage*`, `Guide*`, `RunExplorer`) plus [`DESIGN.md`](../../../DESIGN.md) tokens.
3. **Whitepaper, Docs & Website Source:**
   - Inspect [`docs/guide/introduction.md`](../../../docs/guide/introduction.md) and [`docs/guide/technical-whitepaper.md`](../../../docs/guide/technical-whitepaper.md).
   - Inspect [`apps/opendv-website/src/`](../../../apps/opendv-website/src/) (`build.ts`, `data/*.ts`, `pages/*.tsx`, `sections/*.tsx`, `components/Layout.tsx`, `styles/*.css`), [`apps/opendv-website/public/`](../../../apps/opendv-website/public/), and [`README.md`](../../../README.md).
   - Inspect [`scripts/video/`](../../../scripts/video/) and [`.github/workflows/pages.yml`](../../../.github/workflows/pages.yml) to check how screenshots, tutorials, and GitHub Pages base paths are wired.

---

## Phase 2: Drift & Delta Audit

Produce a concise delta summary comparing the **current codebase** against **what the website and `README.md` currently show**:

- Capabilities or UI workflows present in `src/opendv/` / `web/` that are missing, understated, or outdated on `/`, `/tutorials/`, `/blog/`, `/blog/technical-whitepaper/`, `/about/`, or in `README.md`.
- Stale counts, renamed routes/flags, or forbidden drift literals (check `DRIFT_PATTERNS` in [`tests/build.test.ts`](../../../apps/opendv-website/tests/build.test.ts)).
- Screenshots, architecture diagrams, or tutorial videos that no longer match the current Workbench UI or logo/branding.

---

## Phase 3: Clarify With the Human Before Editing

Stop after Phase 2, share your concise delta findings, and confirm these decisions with the user (via interactive questions or direct prompt):

1. **Target Scope:** Which pages/files should be regenerated (`/`, `/tutorials/`, `/blog/`, `/blog/<slug>/`, `/about/`, `README.md`), and should any new sections or posts be added?
2. **Narrative & Emphasis:** Which newly discovered features, architectural diagrams, or case-study snippets should be highlighted?
3. **Media & Branding Policy:**
   - Keep existing videos as-is (default unless a major UI/workflow release requires re-recording).
   - Recapture static Workbench screenshots (`apps/opendv-website/public/screenshots/`) vs re-record narrated/subtitled tutorials (`scripts/video/`), keeping rendered `.mp4` binaries (and upload companions) in gitignored `open-dv/.dev/youtube-upload-pack/` (shared across main repo and worktrees via `git rev-parse --git-common-dir`) and uploading via the [youtube-uploader](../youtube-uploader/SKILL.md) skill (Remote Chrome `chrome-devtools-mcp` + YouTube Studio).
   - Any brand mark, favicon, or team/collective updates.
4. **Hosting Target:** Root custom domain (`OPENDV_SITE_BASE_PATH=/`, e.g., `opendv.nogoo9.xyz`) vs subpath preview (`OPENDV_SITE_BASE_PATH=/open-dv`).

Do **not** launch expensive video renders or delete existing media without explicit user sign-off.

---

## Phase 4: Regenerate Content Within Engineering Guardrails

Apply approved updates while enforcing every project constraint:

- **Visual System:** Follow [`DESIGN.md`](../../../DESIGN.md) light warm editorial tokens (`#faf9f5` canvas, `#141413` ink, `#cc785c` / `#8f442d` accent, `Instrument Serif` + `DM Sans` + `JetBrains Mono`, WCAG AA contrast, `>= 44px` interactive controls).
- **Per-File Size & Hygiene (`tests/build.test.ts`):**
  - Keep every `.ts`/`.tsx` file under `apps/opendv-website/{src,tests,e2e}/` **strictly under `12,000` characters** (split data arrays into cohesive modules when needed).
  - Keep **zero `.py` files** inside `apps/opendv-website/` and **zero `innerHTML` / `dangerouslySetInnerHTML`** in `src/`.
  - Keep bundled client hydration (`dist/assets/hydrate.js`) under **`15,360` bytes**.
- **Zero Passive External Requests (`e2e/website.pw.ts`):**
  - Localize all images, portraits, logos/SVGs, fonts, and CSS/JS under `apps/opendv-website/public/` or inline SVG. Passive page loads must trigger zero external HTTP requests.
  - Keep zero self-hosted MP4/WebM videos inside `public/video/` (keep `.mp4` renders in gitignored `open-dv/.dev/youtube-upload-pack/`, keep `.vtt`/`.srt` tracks and `.webp` posters local in `public/video/` while mirroring upload copies to `youtube-upload-pack/`, upload videos via Remote Chrome + YouTube Studio per [youtube-uploader](../youtube-uploader/SKILL.md), and embed via privacy-enhanced `youtube-nocookie.com` facades resolved from `src/lib/youtube.ts` / `src/data/youtube-ids.json`).
- **No Version Bump for Website-Only Updates:** Regenerating `apps/opendv-website/` or publishing non-release blog posts deploys via [`.github/workflows/pages.yml`](../../../.github/workflows/pages.yml) and does **not** require bumping `pyproject.toml`, `web/package.json`, or `README.md:1`, adding a [`CHANGELOG.md`](../../../CHANGELOG.md) release entry, or creating a git tag (see [`.agents/rules/release-version-and-tagging.md`](../../../.agents/rules/release-version-and-tagging.md)).
- **Sync Repository Entrypoints:**
  - Keep `README.md` aligned with the website headline capabilities, screenshots, links, and skill catalog.
  - Keep `tests/build.test.ts`, `tests/blog.test.ts`, `e2e/website.pw.ts`, and `e2e/blog.pw.ts` aligned with all routes, nav link counts, blog assertions, and media budgets.

---

## Phase 5: Build, Test, & Visually Audit

Run every check from `open-dv/apps/opendv-website/` before finishing:

1. **Format, Typecheck, & Lint:**
   ```bash
   bunx biome check --write src tests e2e
   bun run typecheck
   bun run lint
   ```
2. **Unit & Root-Build Verification:**
   ```bash
   bun test
   ```
3. **End-to-End & Responsive Check (`1440px`, `900px` tablet, `390px` mobile):**
   ```bash
   bunx playwright test
   ```
4. **Target Build & Visual Inspection:**
   - Build with the requested `OPENDV_SITE_BASE_PATH` (`/` for custom-domain production or `/open-dv` for GitHub Pages subpath preview).
   - Preview locally (`bun run preview`), capture desktop + mobile screenshots across modified routes, and inspect them visually to catch clipping, nav wrapping, or broken imagery.
