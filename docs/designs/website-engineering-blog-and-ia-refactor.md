# Open-DV Website Engineering Blog & Information Architecture Refactor

*   **Author:** Eterna2
*   **Status:** Implemented
*   **Date:** 2026-12-06

--------------------------------------------------------------------------------

## Overview

`apps/opendv-website/` is the statically generated Bun and React 19 website for **Open-DV (Open Data Vault)**, deployed to `opendv.nogoo9.xyz` and tested under the GitHub Pages `/open-dv/` subpath. Today it exposes one fixed `/guide/` page rendering the V2 Technical Whitepaper and a `/walkthrough/` page hosting seven recorded Workbench video tutorials.

This design replaces `/guide/` with the **Open-DV Engineering Blog** (`/blog/`, `/blog/<slug>/`, and `/blog/rss.xml`) for architecture deep-dives and feature release announcements. The site launches in one coordinated release with four posts: the existing V2 Technical Whitepaper (single-sourced from `docs/guide/technical-whitepaper.md` so the in-app Workbench at `web/` stays untouched) plus a three-part ontology deep-dive series covering structured data, unstructured data, and their combined unification.

In parallel, this design simplifies top-level navigation and naming: `Walkthrough` (`/walkthrough/`) becomes `Tutorials` (`/tutorials/`), `Whitepaper` (`/guide/`) becomes `Blog` (`/blog/`), and the three homepage section anchor links (`Ontology`, `Vault & Proof`, `Day-2 Ops`) collapse into `Overview` (`/`). Script-free static HTML redirect stubs preserve legacy `/guide/` and `/walkthrough/` paths without entering `sitemap.xml`. Finally, the site adds build-time validated local images (wired to the existing lightbox), registry-keyed YouTube embeds with automatic per-page `<meta http-equiv="Content-Security-Policy">` `frame-src` directives, lifecycle-scoped anti-drift checks (`evergreen` vs. `point-in-time` posts), dynamic build-time version derivation from `pyproject.toml`, a two-job tag-triggered release workflow building `web/` into Python wheels, and a project release guardrail.

### Terminology & Repo Topology

| Term / Path | Plain-English Meaning |
| :--- | :--- |
| `Open-DV` (`Open Data Vault`) | Agentic Data Vault 2.0 platform combining ontology grounding, deterministic vault modeling, multi-loop verification, and Day-2 schema evolution. |
| `apps/opendv-website/` | Statically generated Bun + React 19 marketing and documentation site (zero Python files, zero external CDNs). |
| `web/` | Local-first React 19 Workbench served at `127.0.0.1:8420`, including its offline `/guide?tab=whitepaper` viewer compiled by `web/src/build-static.ts`. |
| `docs/guide/technical-whitepaper.md` | Single-sourced 42 KB V2 architecture specification consumed by both `web/` and the website. Must remain free of website-only YAML frontmatter. |
| `OPENDV_SITE_BASE_PATH` | Build environment variable toggling between GitHub Pages subpath (`/open-dv`, tested in CI) and custom-domain root (`/` for `opendv.nogoo9.xyz`). |
| `OPENDV_SITE_ORIGIN` | Optional build override read by existing `getSiteOrigin` in `apps/opendv-website/src/lib/base-path.ts`, which defaults to `https://opendv.nogoo9.xyz` for `/` and `https://nogoo9.github.io` for `/open-dv`. |
| `YoutubeFacade` | Privacy-preserving click-to-load YouTube component using `youtube-nocookie.com` and a local WebP/PNG poster so zero third-party requests occur before click. |
| `DRIFT_PATTERNS` | Build-time regex checks in `apps/opendv-website/tests/build.test.ts` that fail CI if `evergreen` site HTML references retired V1/legacy terms (such as `pypdf` or `bronze.stg_`). |
| `evergreen` vs. `point-in-time` post | Editorial lifecycle classification. `evergreen` posts describe current V2 architecture and remain gated by `DRIFT_PATTERNS`; `point-in-time` posts record dated snapshots/releases, require an `openDvVersion` or `commitHash`, and display a snapshot banner. |
| `Graph A` / `Graph B` / `BKCC` | `Graph B` is the deterministic structural profile of raw tables; `Graph A` is the approved shared business ontology; `BKCC` (Business Key Collision Code) scopes keys across colliding source namespaces. |
| `FIBO` | Financial Industry Business Ontology, Open-DV's bundled domain pack for financial grounding alongside arbitrary-domain glossary bootstrapping. |
| `src/opendv/cli/export_contracts.py` | CLI and OpenAPI JSON schema contract exporter (`CLI_SPEC_VERSION`) used to keep `schemas/v2/` and generated CLI docs in sync with `opendv`. |

## The Problem

Four structural gaps prevent `apps/opendv-website/` from supporting engineering articles and release announcements:

1.  **No publishing surface for architecture deep-dives or feature releases:** `/guide/` is hardcoded to render a single static file (`docs/guide/technical-whitepaper.md`). Publishing focused articles—such as how Open-DV builds ontologies from structured tables, unstructured policy PDFs, and their combined Step-4 unification—or announcing versioned releases currently has no route structure, index layout, series navigation, RSS feed, or per-article social preview metadata.
2.  **Inconsistent naming and cluttered global navigation:** The top navigation bar mixes three mid-page homepage anchor jumps (`Ontology`, `Vault & Proof`, `Day-2 Ops`) with three full-page routes (`Walkthrough`, `Whitepaper`, `About`). On non-home pages, three of the six primary nav links point back to mid-page sections on `/` that the homepage's own pillar cards already link to. Meanwhile, `Walkthrough` contradicts its own page title (`Workbench Feature Tutorials`) and hero CTA (`Watch 3–5 Min Workbench Walkthrough` despite hosting seven separate tutorials).
3.  **Media, link, and lifecycle gaps for engineering articles:**
    *   *Compiler and renderer gaps:* The Workbench's shared Markdown compiler (`web/src/build-static.ts`) turns Markdown images (`![alt](src)`) into `!` plus `<a>`, lacks YouTube embed directives, and does not rewrite internal root-relative links for `OPENDV_SITE_BASE_PATH=/open-dv`; separately, `apps/opendv-website/src/pages/GuidePage.tsx` silently drops content placed before the first `##` heading.
    *   *Lifecycle and versioning gaps:* Applying `DRIFT_PATTERNS` uniformly to every HTML page prevents dated release or retrospective posts from referencing retired tools or older versions. Meanwhile, the repository has zero git tags while `pyproject.toml` is at `2.0.0`, `src/opendv/__init__.py` and `src/opendv/cli/export_contracts.py` duplicate separate `"2.0.0"` strings, and `SITE_META.version` is hardcoded as `"v2.0"`.
4.  **Link-rot exposure during route cleanup:** Root `README.md`, live `opendv.nogoo9.xyz` bookmarks, and all three homepage interactive diagram disclosures currently link directly to `/guide/` and `/walkthrough/`. Removing those routes without script-free static HTML redirect stubs would produce broken links (`404` responses) on GitHub Pages.

The proposed solution replaces `/guide/` with a typed Engineering Blog (`/blog/`, `/blog/<slug>/`, `/blog/rss.xml`), renames `/walkthrough/` to `/tutorials/`, narrows global navigation to four routes, emits script-free static redirect stubs, and adds lifecycle-scoped drift checks and release automation.

## Goals

*   **Engineering Blog & RSS on Launch:** Provide `/blog/` (index), `/blog/<slug>/` (article pages), and `/blog/rss.xml` (RSS 2.0 feed with alternate link discovery), driven by a typed TypeScript manifest (`apps/opendv-website/src/data/blog-data.ts`) and website-local Markdown files (`apps/opendv-website/content/blog/<slug>.md`).
*   **Single-Sourced Pinned Whitepaper:** Serve `docs/guide/technical-whitepaper.md` at `/blog/technical-whitepaper/` as a pinned (`featured: true`) entry without adding frontmatter to `docs/guide/technical-whitepaper.md` or modifying `web/src/build-static.ts`, `web/src/components/GuideMarkdownView.tsx`, or `web/src/pages/GuidePage.tsx`.
*   **Clear Site Information Architecture & Redirects:** Rename `Walkthrough` (`/walkthrough/`) to `Tutorials` (`/tutorials/`), collapse the three homepage anchors in the header into `Overview` (`/`), fix `aria-current="page"` on `Overview` and `404.html`, update all internal/diagram/README/skill links, and emit script-free static HTML redirect stubs at `dist/guide/index.html` and `dist/walkthrough/index.html` (excluded from `sitemap.xml`).
*   **Validated Rich Media With Zero Client JS Growth:** Support build-time existence and byte-size checks for `.webp`/`.png`/`.svg` plus explicit `width`/`height`/`viewBox` checks for `.svg` (wired to the existing accessible media lightbox), and registry-keyed `[youtube:<key>]` embeds resolved from `youtube-ids.json` and `WORKBENCH_TUTORIALS` with automatic per-page `<meta http-equiv="Content-Security-Policy">` `frame-src` directives—adding `0` bytes to `dist/assets/hydrate.js` (`< 15,360` bytes) and making zero passive external HTTP requests on page load.
*   **Coordinated 4-Post Launch Content:** Publish four posts grounded in source design docs and passing `DRIFT_PATTERNS` together in this release:
    1.  `Open-DV V2 Technical Whitepaper` (`/blog/technical-whitepaper/`, pinned, `evergreen`).
    2.  `Building Shared Ontologies from Structured Data` (`evergreen`, Ontology series `Part 1 of 3`).
    3.  `Building Shared Ontologies from Unstructured Documents` (`evergreen`, Ontology series `Part 2 of 3`).
    4.  `Unifying Structured and Unstructured Data into One Shared Ontology` (`evergreen`, Ontology series `Part 3 of 3`).

    Each ontology post includes custom static SVG diagrams and/or existing Workbench visuals (never raw Mermaid code blocks).
*   **Lifecycle-Scoped Anti-Drift & Release Versioning Guardrails:** Classify every post as `evergreen` (gated by `DRIFT_PATTERNS`) or `point-in-time` (exempt from `DRIFT_PATTERNS`, mandatory `openDvVersion` or `commitHash`, visible dated snapshot banner). Derive `SITE_META.version` dynamically from `pyproject.toml` at website build time, eliminate duplicate `CLI_SPEC_VERSION` hardcoding in `src/opendv/cli/export_contracts.py`, enforce Python/`README.md`/`web/package.json` version parity in Python `tests/docs/`, add a two-job tag-triggered `.github/workflows/release.yml` (building `web/` before `uv build`), and add a project agent rule so every release bumps versions consistently, tags `vX.Y.Z`, and publishes a GitHub Release.
*   **SEO, Accessibility & Existing CI Guardrails:** Emit per-article Open Graph metadata (`og:type="article"`, raster per-post `og:image`, `article:published_time`), dynamic `sitemap.xml` with `<lastmod>`, and keep all existing CI checks passing (`< 12,000` chars per TS/TSX file across `src/`, `tests/`, `e2e/`, zero `innerHTML`/`dangerouslySetInnerHTML`, zero `.mp4`/`.mov`/`.webm` binaries in `public/` and `dist/`, dual `basePath` `/` and `/open-dv`, Semgrep, Biome, Bun unit tests, Playwright E2E).

## Non-Goals

*   Modifying the in-app Workbench Guide (`web/src/pages/GuidePage.tsx`, `web/src/build-static.ts`, `web/src/components/GuideMarkdownView.tsx`) or adding frontmatter to `docs/guide/technical-whitepaper.md`.
*   Building CMS features not needed for a 4-post blog: pagination, tag/category archive routes, client-side blog search bars, empty category tabs (such as `Releases` before a release post exists), author profile pages, or comments.
*   Implementing automated image transcoding/`srcset` pipelines, binary WebP/PNG header decoders, or custom SVG XSS sanitizers (author-committed static SVGs are checked against external URLs and embedded via `<img src>`).
*   Committing `.mp4`, `.mov`, or `.webm` video binaries to git or `dist/`, or loading remote third-party images/thumbnails (`i.ytimg.com`) on passive page load.
*   Adding third-party Markdown, YAML, or client-side syntax-highlighting npm dependencies to `apps/opendv-website/package.json`.
*   Requiring live git-tag queries inside offline/shallow `bun test` runs (which would fail on `actions/checkout` with `fetch-depth: 1`).

## Resolved Design Decisions

*   **OQ-1 — How should Markdown posts declare figures and videos? (Resolved):** Standard Markdown images (`![alt](/images/blog/<slug>/fig.webp "optional caption")`) for figures plus single-token registry-keyed YouTube directives (`[youtube:<key>]`, matching `[diagram:<id>]`) resolving validated 11-character video IDs, local raster posters, and titles from `apps/opendv-website/src/data/youtube-ids.json` and `WORKBENCH_TUTORIALS` (`apps/opendv-website/src/data/walkthrough-data.ts`).
*   **OQ-2 — How should Open-DV enforce release versioning, tagging, and GitHub Releases? (Resolved):**
    *   Derive `SITE_META.version` dynamically from `pyproject.toml` at website build time, keeping `apps/opendv-website` tests scoped to website manifests.
    *   Import `__version__` into `CLI_SPEC_VERSION` in `src/opendv/cli/export_contracts.py` and verify Python, `README.md`, and `web/package.json` version parity inside Python `tests/docs/` (plus a PEP-440 upper-bound check `openDvVersion <= pyproject.toml version` on any `Releases` blog posts).
    *   Run a two-job tag-triggered workflow (`.github/workflows/release.yml` on `push: tags: ["v*"]`) that builds `web/` before `uv build` in a read-only build job and publishes the GitHub Release in a gated publish job.
    *   Add `.agents/rules/release-version-and-tagging.md` (referenced in `AGENTS.md` and `CLAUDE.md`) reminding agents on release PRs to bump versions, regenerate CLI reference docs, tag `vX.Y.Z`, and publish the corresponding GitHub Release.

## Critical User Journeys (CUJs)

### CUJ 1: Visitor Navigates the Refactored Site and Legacy Bookmarks

*   **Given:** A visitor opens `https://opendv.nogoo9.xyz/` (or `/open-dv/` preview) on desktop (`1440×900`), tablet (`861–1024px`), or mobile (`390×844`), or follows an old bookmark to `/guide/` or `/walkthrough/`.
*   **When:** They inspect the global navigation bar, click between `Overview`, `Tutorials`, `Blog`, and `About`, click the Hero primary CTA, or land on `/guide/` or `/walkthrough/`.
*   **Then:** The global header shows 4 primary nav links (`Overview`, `Tutorials`, `Blog`, `About`) plus `GitHub` and `Quick Start` in a single row without overflow; the active route carries `aria-current="page"` (and `404.html` highlights none); the Hero CTA displays `"Watch Workbench Tutorials"` and routes to `/tutorials/`; `/guide/` redirects to `/blog/technical-whitepaper/`; and `/walkthrough/` redirects to `/tutorials/`.

### CUJ 2: Engineer Explores the Blog, Pinned Whitepaper, 3-Part Ontology Series, and RSS

*   **Given:** A data engineer clicks `Blog` in the top header or clicks a formal-spec link inside one of the homepage's three interactive architecture diagrams.
*   **When:** They visit `/blog/`, open the pinned V2 Technical Whitepaper or Part 1 of the 3-part Ontology series, follow Previous/Next series navigation across Parts 1 -> 2 -> 3, jump to sections via the sticky Table of Contents (`ToC`), or copy `/blog/rss.xml` into a feed reader.
*   **Then:** `/blog/` distinguishes the pinned Technical Whitepaper from the numbered 3-part Ontology series (`Part 1 of 3`..`Part 3 of 3`) with reading order and summaries; long-form articles retain a sticky desktop / collapsible mobile `ToC` and preserve all pre-`##` preamble blocks; homepage diagram spec links land on exact `#` chapter headings in `/blog/technical-whitepaper/`; and `/blog/rss.xml` validates as well-formed RSS 2.0 with absolute canonical URLs.

### CUJ 3: Reader Inspects Diagrams, Zooms Figures via Lightbox, and Plays Embedded Videos Privately

*   **Given:** A reader loads any `/blog/<slug>/` post containing static SVG/WebP diagrams and/or a YouTube video embed.
*   **When:** The page loads passively, the reader activates an inline figure with mouse click or keyboard (`Tab` + `Enter`/`Space`), closes the lightbox (`Escape` or Close button), and optionally clicks a YouTube facade play button.
*   **Then:** Passive page load makes zero external HTTP requests; explicit SVG dimensions and CSS `aspect-ratio` containers prevent layout shift during image load and open inside the accessible media lightbox with the figure caption as dialog title; non-video blog pages omit YouTube framing directives while video-bearing pages emit the per-page `<meta http-equiv="Content-Security-Policy">` `frame-src` directive automatically and load the privacy-enhanced iframe only after click.

### CUJ 4: Maintainer Publishes an Evergreen Deep-Dive or Versioned Point-in-Time Release Post

*   **Given:** A maintainer (`Eterna2`) adds a new Markdown file under `apps/opendv-website/content/blog/<slug>.md`, registers its metadata in `apps/opendv-website/src/data/blog-data.ts`, and runs the test/build suite (and release process for a feature release).
*   **When:** They run `bun test` and `bun run build` (under both `OPENDV_SITE_BASE_PATH=/open-dv` and `/`), plus repository verification for a release post (`lifecycle: "point-in-time"`, `category: "Releases"`).
*   **Then:**
    *   Build validation verifies slug format, image existence and byte-size bounds (plus SVG dimensions), zero `.mp4`/`.mov`/`.webm` binaries in `public/` and `dist/`, internal links and lightbox image paths under `basePath`, and `DRIFT_PATTERNS` on `evergreen` posts.
    *   `point-in-time` posts fail the build if `openDvVersion` and `commitHash` are both absent and render a visible snapshot banner when present, while `Releases` posts enforce PEP-440 upper-bound ordering (`openDvVersion <= pyproject.toml version`).
    *   Tagging `vX.Y.Z` triggers `.github/workflows/release.yml` to verify repo version parity, build `web/` + Python wheel/sdist, and publish the GitHub Release, while `web/` Workbench `/guide?tab=whitepaper` continues building and rendering `docs/guide/technical-whitepaper.md` unchanged.

--------------------------------------------------------------------------------

## Technical Plan (Architecture)

### 1. Static Build Pipeline & Component Topology

`apps/opendv-website/` remains a Bun + React 19 static site generator (`renderToStaticMarkup`), keeping `web/src/build-static.ts`, `web/src/components/GuideMarkdownView.tsx`, `web/src/pages/GuidePage.tsx`, and `docs/guide/technical-whitepaper.md` untouched.

```text
  Inputs (Read-Only at Build Time)
  ├── docs/guide/technical-whitepaper.md            (shared with web/ Workbench; no frontmatter)
  ├── apps/opendv-website/content/blog/<slug>.md    (website-local Markdown posts)
  ├── apps/opendv-website/src/data/blog-data.ts     (typed manifest: metadata, series, lifecycle)
  ├── apps/opendv-website/src/data/youtube-ids.json & tutorials-data.json (existing video registry)
  ├── apps/opendv-website/public/                   (fonts, screenshots, video posters, blog SVGs/WebPs)
  └── pyproject.toml                                (read by src/lib/version.ts for SITE_META.version)
                     │
                     ▼
  apps/opendv-website/src/build.ts
  ├── 1. Pre-scan public/ (zero .mp4/.mov/.webm), copy public/ -> dist/, guard generated-output collisions
  ├── 2. Bundle styles (tokens + layout + components + diagrams + blog.css) & client/hydrate.ts (< 15,360 bytes)
  ├── 3. blog-loader.ts: validate slugs, root containment, lifecycle/upper-bound rules, sort deterministically
  ├── 4. blog-compiler.ts: pre/post sentinel adapter around compileGuideMarkdown (web/src/build-static.ts)
  │       ├── Standard blocks delegated to web/ compileGuideMarkdown (strictLocalAssets: false; blog-compiler.ts enforces image/URL rules) & GuideMarkdownView
  │       ├── Image figures: ![alt](/images/blog/... "caption") -> path/size/containment (+ SVG dimensions)
  │       └── YouTube blocks: [youtube:<key>] -> existing resolveYoutubeMap() + WORKBENCH_TUTORIALS + auto CSP
  └── 5. Render static HTML + XML via Layout/SiteFooter, BlogMarkdownView, and site-artifacts.ts
          ├── dist/index.html                       (Overview)
          ├── dist/tutorials/index.html             (Tutorials, renamed from Walkthrough)
          ├── dist/blog/index.html                  (Engineering Blog index)
          ├── dist/blog/<slug>/index.html           (Article pages: whitepaper + 3 ontology posts)
          ├── dist/blog/rss.xml                     (RSS 2.0 feed)
          ├── dist/about/index.html                 (About & Team)
          ├── dist/404.html                         (Not Found; activeRoute = "not-found")
          ├── dist/guide/index.html                 (Script-free redirect -> /blog/technical-whitepaper/; noindex)
          ├── dist/walkthrough/index.html           (Script-free redirect -> /tutorials/; noindex)
          └── dist/sitemap.xml & robots.txt         (Dynamic URLs + <lastmod>; excludes redirect stubs)
```

### 2. Information Architecture, Navigation & Legacy Redirects

*   **Centralized Route Registry (`apps/opendv-website/src/data/site-data.ts`):** Export `SITE_ROUTES` (`overview: "/"`, `tutorials: "/tutorials/"`, `blog: "/blog/"`, `whitepaper: "/blog/technical-whitepaper/"`, `rss: "/blog/rss.xml"`, `about: "/about/"`) and use it everywhere instead of hardcoded `/guide/` and `/walkthrough/` strings.
*   **Global Header (`PRIMARY_NAV_LINKS`):** Narrow from 6 mixed anchor/route items to 4 route links: `Overview` (`/`), `Tutorials` (`/tutorials/`), `Blog` (`/blog/`), and `About` (`/about/`), keeping `GitHub` and `Quick Start` on the right and removing obsolete anchor-routing flags from `NavLinkSpec`.
*   **Document Shell, Footer Extraction & Origin Reuse (`Layout.tsx`, `SiteFooter.tsx`, `base-path.ts`):**
    *   Reuse existing `apps/opendv-website/src/lib/base-path.ts` (`getSiteOrigin` and `withOrigin`) unchanged so `/open-dv` builds preserve their `https://nogoo9.github.io` default origin and `/` builds keep `https://opendv.nogoo9.xyz`. Thread optional `siteOrigin` into `DocumentShell` (exported by `Layout.tsx`), all five page components (`HomePage`, `TutorialsPage`, `BlogIndexPage`, `BlogPostPage`, `AboutPage`), `404.html`, and `site-artifacts.ts`.
    *   Extract `SiteFooter` into `apps/opendv-website/src/components/SiteFooter.tsx` (moving `CatPawMark` there to prevent circular imports) so `Layout.tsx` stays below `CHAR_LIMIT = 12_000`. Keep `<dialog id="media-lightbox">` and existing `allowYoutubeCsp` on `DocumentShell`.
    *   Update `DocumentShell` `activeRoute` to distinguish `"home"`, `"tutorials"`, `"blog"`, `"blog-post"`, `"about"`, and `"not-found"`: apply `aria-current="page"` for exact routes, highlight `Blog` via `data-active="true"` on `"blog-post"`, and highlight none on `"not-found"`. Emit `og:type`, raster `og:image` (default `/video/opendv-intro-poster.webp`), `article:published_time`, `twitter:card`, and site-wide RSS alternate discovery (`SITE_ROUTES.rss`).
*   **Footer, Hero, About & Diagram Cross-Links:**
    *   Align `SiteFooter.tsx`'s `Platform` column with global routes, and replace numeric file prefixes (`docs/29`, `docs/30`) on `DOC_REFS` with required plain-English `label` values (continuing to display the first four specification entries in the footer).
    *   Update `src/sections/HeroSection.tsx` CTA copy to `"Watch Workbench Tutorials"` (`/tutorials/`), and update `src/components/DiagramShell.tsx` and `src/components/DiagramPanels.tsx` spec disclosures to target `${SITE_ROUTES.whitepaper}${formalSpec.whitepaperAnchor}`.
    *   Add a compact `"Go Deeper"` link bar under the three Overview diagram sections: `#how-it-works` (`OntologyDiagramSection`) -> `/blog/ontology-structured-data/`, `#strategy` (`VaultDiagramSection`) -> `/blog/technical-whitepaper/`, and `#resilience` (`Day2DiagramSection`) -> `/blog/technical-whitepaper/`.
    *   Update `AboutPage.tsx`, `404.html` (`buildNotFoundHtml`), root `README.md`, and `.agents/skills/opendv-website-regen/SKILL.md` to reference `/tutorials/` and `/blog/`.
*   **Script-Free Static HTML Redirect Stubs (`src/lib/site-artifacts.ts`):** Emit script-free static redirect pages at `dist/guide/index.html` -> `/blog/technical-whitepaper/` and `dist/walkthrough/index.html` -> `/tutorials/`. Both `<meta http-equiv="refresh">` and fallback `<a>` use `withBase` (preventing off-origin failures in local Playwright tests), `<link rel="canonical">` uses `withOrigin`, `robots` is `noindex, follow`, `site.css` is omitted, and both paths are excluded from `sitemap.xml`. Note that static `<meta http-equiv="refresh">` drops `#chapter` anchors so `/guide/#...` links land at the top of `/blog/technical-whitepaper/` where the sticky `ToC` lists all chapters (edge CDN 301 rules remain optional if `#chapter` preservation is needed later).

### 3. Blog Data Model & Single-Sourcing

All blog metadata lives in one typed `BLOG_POSTS` array in `apps/opendv-website/src/data/blog-data.ts` (avoiding a YAML parser and keeping `docs/guide/technical-whitepaper.md` frontmatter-free for `web/`).

```ts
export type BlogCategory = "Whitepaper" | "Architecture" | "Releases";

export interface BlogSeriesMeta {
  readonly id: string;
  readonly title: string;
  readonly part: number;
  readonly total: number;
}

export type BlogSource =
  | { readonly kind: "local" }
  | { readonly kind: "repo-doc"; readonly repoRelPath: "docs/guide/technical-whitepaper.md" };

export type BlogLifecycleMeta =
  | { readonly lifecycle: "evergreen" }
  | {
      readonly lifecycle: "point-in-time";
      readonly openDvVersion?: string | undefined; // PEP-440 release/prerelease subset (vX.Y.Z[a|b|rcN])
      readonly commitHash?: string | undefined;
    };

export type BlogPostEntry = BlogLifecycleMeta & {
  readonly slug: string;
  readonly title: string;
  readonly summary: string;
  readonly publishedAt: string;   // Validated YYYY-MM-DD calendar date
  readonly author: string;
  readonly category: BlogCategory;
  readonly source: BlogSource;
  readonly featured?: boolean | undefined;
  readonly ogImage?: string | undefined; // Raster .webp or .png only
  readonly series?: BlogSeriesMeta | undefined;
};
```

Validation invariants enforced by `apps/opendv-website/src/lib/blog-loader.ts`:
*   **Slug & Path Containment:** Every `slug` must be unique lowercase kebab-case resolving inside `apps/opendv-website/content/blog/` (canonical root-containment check); `repo-doc` paths use an explicit allowlist.
*   **Lifecycle & Release Rules:** Every `point-in-time` post requires at least one valid PEP-440 `openDvVersion` or `commitHash`. Every `Releases` post must be `point-in-time`, supply a unique PEP-440 `openDvVersion`, and satisfy the upper-bound check `openDvVersion <= pyproject.toml version`.
*   **Raster-Only `ogImage`:** Custom `ogImage` overrides must pass local image validation and end with `.webp` or `.png` (social crawlers ignore `.svg`).
*   **Deterministic Ordering & Reading Time:** Sort posts deterministically by `featured DESC`, `publishedAt DESC`, `series.part ASC`, `slug ASC`, and compute `readingTimeMinutes` from compiled prose word count.

### 4. Thin Sentinel Compiler, Media Validation & No-Client-JS Renderer

Keep `web/src/build-static.ts` (which exports `compileGuideMarkdown` and `KNOWN_GUIDE_DIAGRAM_IDS`), `web/src/components/GuideMarkdownView.tsx` (`strict` prop and `sanitizeGuideUrl` allowing `https:`, `http:`, `/`, `#` and rejecting `mailto:`), and `web/src/pages/GuidePage.tsx` untouched. Implement three modules in `apps/opendv-website/src/`:

1.  **`src/lib/image-meta.ts` (Local Image Validator):**
    *   Validates root-relative asset paths (`/images/`, `/screenshots/`, `/video/`), rejecting traversal segments, remote URLs, and extensions outside `.webp`, `.png`, `.svg` (matching `src/preview.ts`).
    *   Verifies canonical root containment inside `public/` and enforces byte ceilings (`<= 512 KB` raster, `<= 256 KB` `.svg`).
    *   Requires explicit numeric `width`/`height` and `viewBox` on `.svg` files while leaving raster `.webp`/`.png` dimensions optional (`width?: number | undefined; height?: number | undefined`). Author-committed static SVGs are verified for zero external URLs in build tests rather than parsed with ad-hoc sanitizers.
2.  **`src/lib/blog-compiler.ts` (Pre/Post Sentinel Adapter):**
    *   **Pre-pass (fence-aware):** Tracks code fences identically to `compileGuideMarkdown`, rejects unanchored sentinel collisions anywhere outside fences, strips inline backtick spans before failing closed on non-fenced inline images or malformed YouTube directives, validates standalone image lines via `image-meta.ts` and standalone `[youtube:<key>]` directives via existing `resolveYoutubeMap()` (`src/lib/youtube.ts`) + video poster/title registry (`WORKBENCH_TUTORIALS` / `"intro"`), and substitutes sequential diagram sentinel tokens.
    *   **Delegate pass:** Calls `compileGuideMarkdown(..., { strictDiagrams: false, strictLocalAssets: false })` (reusing `web/`'s heading slugging, tables, code fences, and chapter partitioning, while enforcing fence/backtick-aware image and URL-scheme allowlists inside `blog-compiler.ts`).
    *   **Post-pass:** Swaps registered sentinels back into `BlogImageBlock` / `BlogYoutubeBlock`, asserts zero sentinel tokens leaked inside blockquotes or lists, validates real diagram IDs against `KNOWN_GUIDE_DIAGRAM_IDS`, rejects `mailto:` links to match `GuideMarkdownView.sanitizeGuideUrl`, sets `hasYoutubeEmbeds` & `readingTimeMinutes`, exposes full `blocks` alongside stripped `preamble`/`chapters`/`toc`, and extracts `heroLead` solely when `source.kind === "repo-doc"`.
3.  **`src/components/BlogMarkdownView.tsx` (BasePath-Safe Renderer):**
    *   Purely clones and rewrites root-relative links across standard `GuideBlock` runs with `withBase` at render time (leaving cached ASTs immutable) and returns a React Fragment interleaving `<GuideMarkdownView blocks={run} strict />` runs with keyboard-accessible lightbox `<figure>` triggers (zero bytes added to `hydrate.js`) and `YoutubeFacade` embeds.

### 5. Blog Index, Article Layout, Series UX & Consolidated Site Artifacts

*   **Blog Index (`src/pages/BlogIndexPage.tsx` at `/blog/`):**
    *   Hero band with `eyebrow`, `h1.display-title`, plain-English `.lede` summary, and direct `/blog/rss.xml` link.
    *   **Tier 1 — Pinned Card:** Renders `featured: true` (V2 Technical Whitepaper) in a full-width card with `"Architecture Specification"` badge, reading time, and direct CTA.
    *   **Tier 2 — Series & Articles Feed:** Groups series posts by `series.id` (ordered by `series.part ASC` regardless of staggered publication dates) with a 1-sentence reading-order guide (`Part X of Y` badges) alongside standalone chronological articles, omitting empty category UI.
*   **Article Page (`src/pages/BlogPostPage.tsx` at `/blog/<slug>/`):**
    *   Reuses existing `.guide-*` article layout styles from `components.css` (adding `.guide-chapter` flex spacing, `.guide-layout--single`, blockquote/H4 spacing, and `[data-active="true"]` contrast/forced-colors rules in `src/styles/blog.css`).
    *   Renders `BlogPostEntry.title`/`summary` (`ast.heroLead ?? entry.summary`) + typed `<dl>` metadata rail (`Published`, `Category`, `Reading Time`, optional `Series`, optional `Open-DV Snapshot`, and direct GitHub source link), conditional `point-in-time` snapshot banner, sticky desktop / collapsible mobile `ToC` when H2 count >= 2, compact Series Context box, and bottom Previous/Next series nav outside `article.guide-content`.
*   **Consolidated Site Artifacts (`src/lib/site-artifacts.ts`):**
    *   Generates chronological RSS 2.0 XML (`publishedAt DESC, slug ASC`, Atom self-link namespace, absolute canonical links via `withOrigin`, UTC RFC 2822 `<pubDate>`), script-free static HTML redirect stubs, dynamic `sitemap.xml`, and `robots.txt` cleanly in one module.

### 6. Coordinated 4-Post Launch Content & Visual Asset Plan

| # | Slug | Title | Category / Lifecycle | Raster `ogImage` | Source Docs & Visual Assets |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `technical-whitepaper` | Open-DV V2 Technical Whitepaper | `Whitepaper` / `evergreen` (pinned) | `/video/opendv-intro-poster.webp` | `docs/guide/technical-whitepaper.md` (single-sourced, unchanged); existing 8 `[diagram:*]` React SVGs |
| 2 | `ontology-structured-data` | Building Shared Ontologies from Structured Data | `Architecture` / `evergreen` (`Part 1 of 3`) | `/screenshots/stage-2-ontology.webp` | `docs/components/grounding/*`, `docs/designs/{ontology-grounding-engine-and-fibo-pack,arbitrary-domain-grounding-and-glossary-bootstrap}.md`; `/images/blog/ontology-structured-data/structured-grounding-pipeline.svg` + `/screenshots/stage-2-ontology.webp` |
| 3 | `ontology-unstructured-data` | Building Shared Ontologies from Unstructured Documents | `Architecture` / `evergreen` (`Part 2 of 3`) | `/video/opendv-intro-poster.webp` | `docs/components/parsing/*`, `docs/designs/{unstructured-parsing-engine,unstructured-ontology-grounding-and-step4-unification}.md`; `/images/blog/ontology-unstructured-data/unstructured-parsing-redaction-flow.svg` (copy avoids `DRIFT_PATTERNS`) |
| 4 | `ontology-unification` | Unifying Structured and Unstructured Data into One Shared Ontology | `Architecture` / `evergreen` (`Part 3 of 3`) | `/video/tutorials/tut-02-ontology-holds-poster.webp` | `docs/designs/unstructured-ontology-grounding-and-step4-unification.md`, `docs/29-discovery-grounding-and-evolution-scenarios.md`; `/images/blog/ontology-unification/step4-unification-overlay.svg` + `[diagram:ontology-grounding]` + `[youtube:tut-02-ontology-holds]` |

Section outlines for the three new Ontology posts (Open-DV runs in 7 workflow stages — data setup/Step-2 profiling, Step-4 agentic ontology discovery, Step-5 verification, vault compilation, and multi-wave evolution — with project terms glossed in plain English inside each article):
*   **Part 1 (`ontology-structured-data`):** (1) Why column-name matching fails across real tables (silent `cik` [SEC Central Index Key] collisions, shorthand column names, masked PII); (2) Step-2 deterministic profiling (capturing pre-masking statistical profiles `ColumnShapeStats`, catalog/sidecar descriptions, composite PK/FK containment across arity 2–4); (3) Pluggable `KnowledgeSource` interface (`FIBO Pack v2` static JSON vs. YAML Glossary vs. arbitrary-domain cold start using Draft Preview -> human clarification pause `HOLD_CHECKPOINTED` -> grounded approval); (4) Calibrated Logit-Normal confidence intervals (`MATCHED`/`AMBIGUOUS`/`NO_MATCH`), `BKCC` namespace scopes, and tamper-evident `GroundingReceipt` records.
*   **Part 2 (`ontology-unstructured-data`):** (1) Why policy PDFs, custody guides, and governance notes hold business rules missing from SQL schemas; (2) Deterministic local parsing (`opendv.parsing` using `LiteParse`, `Pillow`, and `.docx`/Markdown parsers to build immutable `ParsedDocumentIR` and `DocumentMap` indexes); (3) Sink-class PII isolation separating local human preview (`LOCAL_HUMAN_IO`) from model-bound redaction (`MODEL_EGRESS` + visual blackout boxes) while keeping raw page text locally so exact-substring citation check `Gate V4` verifies grounded evidence; (4) Layer-2a deterministic unstructured grounding (`src/opendv/grounding/unstructured/`) linking document mentions and embedded PDF tables to `DocumentCitationRef` spans.
*   **Part 3 (`ontology-unification`):** (1) Avoiding mixed-source duplication across tables and PDFs (duplicate-Hub anti-pattern `AP-11` and unifying agent runtime permissions); (2) Overlaying `OverlayKnowledgeSource` + `CompositeKnowledgeSource` across committed `Graph A`, staged tabular candidates, YAML glossaries, and `FIBO Pack v2`; (3) Unified Step-4 Model Context Protocol (`MCP`) broker serving `agy` (Antigravity agent CLI), `claude-cli`, `claude`, and `gemini` (`ground_columns`, `ground_documents`, isolated `dispatch_scout`, and document-only concepts); (4) Step-5 receipt/citation verification, multi-wave additive evolution across canonical discovery/evolution scenarios `SCEN-01..09`, and direct handoff to `/blog/technical-whitepaper/` and `/tutorials/`.

### 7. Lifecycle Anti-Drift, Version Parity, Two-Job Release Workflow & Agent Rule

*   **Lifecycle-Scoped `DRIFT_PATTERNS` (`apps/opendv-website/tests/`):**
    *   Scan every non-blog page and every `lifecycle: "evergreen"` blog page against `DRIFT_PATTERNS`, exempting `point-in-time` posts while retaining broken-link, image, zero-video, CSP, and snapshot-banner checks on all posts.
*   **Decoupled Version Derivation & Structural Cross-Repo Parity:**
    *   `apps/opendv-website/src/lib/version.ts` reads `[project]` `version` from repo-root `pyproject.toml` at website build time (with `OPENDV_VERSION` override), eliminating hardcoded `SITE_META.version` drift while keeping `apps/opendv-website/tests/blog.test.ts` focused strictly on website contracts and `Releases` upper-bound ordering (`openDvVersion <= pyproject.toml version`).
    *   Eliminate code-level duplication in `src/opendv/cli/export_contracts.py` by aliasing `from opendv import __version__ as _opendv_version` and assigning `CLI_SPEC_VERSION = _opendv_version` (satisfying Ruff `N812`), and place Python/`README.md`/`web/package.json` version parity assertions in Python `tests/docs/test_version_parity.py`.
*   **Two-Job Tag-Triggered Release Workflow (`.github/workflows/release.yml`):**
    *   Triggered on `push: tags: ["v*"]`. Separates privileges cleanly matching `.github/workflows/pages.yml`:
        1. `verify-and-build` (`permissions: contents: read`): installs `web/` dependencies *before* running `apps/opendv-website` tests, runs Python lock/contract/CLI-reference/`tests/docs/` checks, validates pushed PEP-440 tag matches `pyproject.toml`, builds `web/` + Python wheel/sdist into an isolated temp dist directory, reuses `ci.yml`'s full wheel-contents and isolated-venv smoke verification, and uploads the built distributions as a workflow artifact.
        2. `publish-release` (`needs: verify-and-build`, `permissions: contents: write`): downloads the verified distributions, exits cleanly if the GitHub Release already exists (`gh release view`), or publishes via `gh release create` with `--verify-tag`, `--generate-notes`, and `--prerelease` for `a`/`b`/`rc` tags.
*   **Project Agent Rule (`.agents/rules/release-version-and-tagging.md`, referenced in `AGENTS.md` and `CLAUDE.md`):**
    *   Checklist reminding agents preparing a release PR to:
        1.  Bump versions consistently across `pyproject.toml` (`version` and `description`), `src/opendv/__init__.py` (`__version__`), `web/package.json`, `README.md:1`, `uv lock`, `uv run python -m opendv.cli.export_contracts`, and `uv run python scripts/generate_cli_reference.py` (re-exporting `docs/16-cli-reference.md`).
        2.  Add or update a `category: "Releases"` (`lifecycle: "point-in-time"`) blog post in `apps/opendv-website/` when shipping release notes.
        3.  Create and push an annotated `vX.Y.Z` tag post-merge to run `.github/workflows/release.yml` and confirm the published GitHub Release via `gh release view vX.Y.Z` (starting from the `v2.0.0` baseline).

--------------------------------------------------------------------------------

## Alternatives Considered

### Alternative A: Merge Walkthrough Video Tutorials Into the Engineering Blog

*   **Pros:** Removes one top-level navigation destination and prevents a sparse blog index at launch.
*   **Cons:** Mixes seven sequential Workbench tutorials (ordered 01->07 with unified transcript filtering and chapter-seek controls) into a chronological article feed, breaking the guided learning sequence and diluting technical essays.
*   **Reason for Rejection:** Rejected because product tutorials and engineering essays serve different reader intents and shelf lives; keeping them separate and renaming `Walkthrough` to `Tutorials` resolves the naming ambiguity directly.

### Alternative B: Store New Blog Posts Under `docs/blog/` Instead of `apps/opendv-website/content/blog/`

*   **Pros:** Keeps all Markdown prose under `docs/` so contributors browsing GitHub see architecture specs and blog posts in one directory tree.
*   **Cons:** Website-only `[diagram:<id>]` and `[youtube:<key>]` directives render as raw text on GitHub, and mixing release announcements into `docs/` clutters the normative engineering specification tree.
*   **Reason for Rejection:** Rejected because keeping standalone posts under `apps/opendv-website/content/blog/` isolates website-specific media syntax from `docs/`, while single-sourcing `docs/guide/technical-whitepaper.md` preserves Workbench compatibility.

### Alternative C: YAML Frontmatter in Markdown Files (or Adding Frontmatter to `technical-whitepaper.md`)

*   **Pros:** Co-locates post metadata at the top of each `.md` file, which is familiar to static-site authors.
*   **Cons:** `web/src/build-static.ts` does not strip YAML frontmatter, so adding `---` blocks to `docs/guide/technical-whitepaper.md` would render raw YAML inside the Workbench UI. Even using a pointer stub for the whitepaper still introduces a custom YAML parser (or new npm dependency) and path indirection for four initial posts.
*   **Reason for Rejection:** Rejected in favor of a single typed `BLOG_POSTS` manifest (`apps/opendv-website/src/data/blog-data.ts`), which gives uniform `tsc`-checked validation across both single-sourced docs and local Markdown posts with zero parser dependencies.

### Alternative D: Extend `web/` or Fork `compileGuideMarkdown` & `GuideMarkdownView`

*   **Pros:** Extending `web/` avoids writing an adapter; forking `compileGuideMarkdown` and `GuideMarkdownView` avoids calling across workspaces.
*   **Cons:** Extending `web/` couples website-only concerns (`YoutubeFacade`, lightbox `<button>` triggers, dual `basePath` rewriting) into the Workbench codebase. Forking ~340 lines of parser and JSX code into `apps/opendv-website/` duplicates slugging/formatting logic and creates ongoing drift risk.
*   **Reason for Rejection:** Rejected because a sentinel adapter (`blog-compiler.ts` + pure link-rewriting `BlogMarkdownView.tsx`) delegates standard blocks directly to untouched `compileGuideMarkdown` and `<GuideMarkdownView blocks={run} strict />`, preserving exact anchor parity without modifying or duplicating `web/`.

### Alternative E: 3-Part Inline `[youtube:<id-or-key> | <poster> | <title>]` Pipe DSL (`OQ-1`)

*   **Pros:** Keeps ad-hoc YouTube poster paths and titles inline inside Markdown without touching JSON or TypeScript registries.
*   **Cons:** Requires pipe-delimited parsing, syntax error handling, and a key-vs-ID disambiguation heuristic for only **1** launch embed (`tut-02-ontology-holds`), duplicating poster paths and titles that already exist in `youtube-ids.json` and `tutorials-data.json`.
*   **Reason for Rejection:** Rejected in favor of single-token `[youtube:<key>]` (matching `[diagram:<id>]` 1:1), eliminating pipe parsing and prefix heuristics while keeping media metadata typed and centralized; inline overrides can be added additively later if non-registry embeds are needed.

### Alternative F: Keep Three Homepage Anchors in Global Nav and Hard-Delete `/guide/` and `/walkthrough/`

*   **Pros:** Keeps one-click header jumps to homepage diagrams and removes two legacy directories from `dist/` (matching how `/tour/` was previously retired).
*   **Cons:** Three of the six header links on `/blog/`, `/tutorials/`, and `/about/` point back to mid-page homepage sections already linked by `WhyOpenDvSection` (the homepage's pillar cards section), while hard-deleting `/guide/` and `/walkthrough/` causes broken links (`404` responses) for existing `opendv.nogoo9.xyz` bookmarks.
*   **Reason for Rejection:** Rejected because collapsing the anchors into `Overview` simplifies cross-page navigation, and emitting script-free static HTML redirect stubs preserves legacy `/guide/` and `/walkthrough/` URLs without including redirect URLs in `sitemap.xml`.

### Alternative G: Split Infrastructure (PR 1) From the 3-Part Ontology Series (PR 2)

*   **Pros:** Produces a smaller initial PR diff and decouples template review from editorial writing.
*   **Cons:** Launches `/blog/` with only a single reference whitepaper post, leaving the new two-tier index and series navigation unpopulated on day 1.
*   **Reason for Rejection:** Rejected because shipping the site refactor together with all four posts delivers a populated Engineering Blog and verified series navigation at launch.

### Alternative H: Defer `/blog/rss.xml` Until Post-Launch

*   **Pros:** Eliminates RSS XML generation and validation from the initial milestone.
*   **Cons:** Delays feed syndication for early readers who follow the whitepaper and Ontology series launch without bookmarking `/blog/`.
*   **Reason for Rejection:** Rejected because RSS 2.0 emission is a small, self-contained helper inside `src/lib/site-artifacts.ts` that is inexpensive to test and ship at launch.

### Alternative I: Apply `DRIFT_PATTERNS` Uniformly to Every HTML Page

*   **Pros:** Keeps one flat regex scan across all generated HTML pages without lifecycle branching.
*   **Cons:** Prevents future release notes or architecture retrospectives from accurately citing older versions or retired V1 tools without tripping CI.
*   **Reason for Rejection:** Rejected because scoping `DRIFT_PATTERNS` to non-blog pages and `evergreen` posts protects current architecture pages while permitting dated `point-in-time` snapshots.

### Alternative J: Local Bump Script Only or Auto-Tagging on `main` Merges (`OQ-2`)

*   **Pros:** A local script adds zero GitHub Actions workflows; an auto-tagging `main` workflow guarantees tags without manual commands.
*   **Cons:** A local script alone provides no CI wheel/version verification when cutting a GitHub Release, while auto-tagging on `main` requires granting `contents: write` to a `main` workflow and risks tagging commits before release notes are finalized.
*   **Reason for Rejection:** Rejected because a two-job tag-triggered `.github/workflows/release.yml` (enforcing version-parity, `web/` build, and wheel-packaging checks on every pushed `v*` tag) paired with `tests/docs/` parity tests and `.agents/rules/release-version-and-tagging.md` keeps tagging deliberate.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy:**
    *   Zero passive third-party HTTP requests on page load (verified by Playwright `trackHealth`): every blog YouTube embed uses a validated local raster poster (never `i.ytimg.com`), and the `<meta http-equiv="Content-Security-Policy">` `frame-src https://www.youtube-nocookie.com` directive is emitted only on pages containing a compiled `BlogYoutubeBlock`.
    *   Zero `innerHTML` or `dangerouslySetInnerHTML` in `apps/opendv-website/src/`.
    *   Semgrep OSS compliance (`p/typescript`, `p/security-audit`): lowercase kebab-case slug validation, allowlisted `repo-doc` paths, and canonical root-containment checks (`resolved.startsWith(root + sep)`) on all filesystem reads.
    *   `.github/workflows/release.yml` isolates build/tests inside `permissions: contents: read` and restricts `permissions: contents: write` strictly to the downstream `publish-release` job on `push: tags: ["v*"]` events.
*   **Performance, Footprint & CI Budgets:**
    *   Every `.ts`/`.tsx` file across `apps/opendv-website/{src,tests,e2e}/` stays under `12,000` characters (`CHAR_LIMIT = 12_000`; CSS files have no CI character cap).
    *   `dist/assets/hydrate.js` remains under `15,360` bytes (`0` bytes added by blog lightbox/YouTube reuse).
    *   Zero `.mp4`, `.mov`, or `.webm` files in `apps/opendv-website/public/` or `dist/`.
    *   Blog images capped at `<= 512 KB` (`.webp`/`.png`) and `<= 256 KB` (`.svg`), with explicit SVG `width`/`height` + `viewBox` and CSS `aspect-ratio` containers preventing layout shift during image load.
    *   Target: SSG build completes under 2 seconds across dual `basePath` targets (`/open-dv` and `/`).
*   **Accessibility & Rollout/Rollback:**
    *   Accessible contrast tokens, `:focus-visible` outlines, keyboard-operable `<button type="button">` image lightbox triggers (`>= 44×44px` hit areas), and zero horizontal overflow at `390×844` and `861–1024px`.
    *   Script-free static HTML redirect stubs at `/guide/` and `/walkthrough/` preserve legacy paths on rollout; rollback is a single git revert with zero persistent state migrations.

## Risks & Mitigations

| Risk / Failure Mode | Impact | Mitigation |
| :--- | :--- | :--- |
| Upstream `compileGuideMarkdown` formatting changes shift sentinel splitting | Broken media substitution or whitepaper anchor drift | Keep unit tests asserting exact AST parity on `technical-whitepaper.md` plus fail-closed post-pass check for unconsumed sentinel tokens in blockquotes/lists |
| Dual `basePath` (`/open-dv` vs. `/`) breaks origins or `data-lightbox-image` attributes | Wrong canonical/RSS origin on GitHub Pages or broken zoom images | Leave `getSiteOrigin`/`withOrigin` in `base-path.ts` unchanged; run render-time `withBase` AST rewrite and assert `data-lightbox-image` in `collectUrls()` |
| `CHAR_LIMIT = 12_000` ceiling on `Layout.tsx`, `build.ts`, `tests/`, and `blog-data.ts` | CI failure once `blog-data.ts` grows past ~20–25 posts or test files bloat | Extract `SiteFooter.tsx` & `site-artifacts.ts`; keep tests modular (`tests/blog-release.test.ts` if needed); split `BLOG_POSTS` by year/series when approaching ~20 posts |
| Social crawler `.svg` rejection + direct `.svg` navigation | Blank social preview cards; un-sandboxed direct SVG tab loads | Restrict `ogImage` to `.webp`/`.png` (fallback `/video/opendv-intro-poster.webp`); keep `.svg` assets first-party git-committed and check for zero external URLs |
| Static `<meta http-equiv="refresh">` drops `#chapter` anchors on legacy `/guide/#...` links | Deep bookmarks land at top of Whitepaper instead of target chapter | Document trade-off in Technical Plan §2; expose sticky `ToC` at top of `/blog/technical-whitepaper/` under zero-inline-JS policy (edge CDN 301 rules optional later) |
| `evergreen` blog prose drifts beyond `DRIFT_PATTERNS` 5-regex allowlist | Stale V2 symbol names on Ontology posts without failing `build.test.ts` | Pair `DRIFT_PATTERNS` with periodic audits against `docs/` + `tests/docs/` doc-sync suites |
| Release tag workflow privilege & supply-chain boundary (`v*`) | Build script tamper or accidental release publish | Separate `verify-and-build` (`contents: read`) -> `publish-release` (`contents: write`), reuse `ci.yml` wheel/venv checks, and configure GitHub tag protection rules on `v*` |

--------------------------------------------------------------------------------

## Additional Resources

*   [`DESIGN.md`](../../DESIGN.md) — Canonical light-only color palette, typography, and WCAG 2.1 AA contrast tokens.
*   [`docs/designs/educational-website-and-dual-video-redesign.md`](educational-website-and-dual-video-redesign.md) — Baseline `apps/opendv-website/` architecture, dual-video pipeline, and CI invariants.
*   [`docs/designs/ontology-grounding-engine-and-fibo-pack.md`](ontology-grounding-engine-and-fibo-pack.md) & [`docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md`](arbitrary-domain-grounding-and-glossary-bootstrap.md) — Primary grounding sources for Ontology Series Part 1.
*   [`docs/designs/unstructured-parsing-engine.md`](unstructured-parsing-engine.md) & [`docs/components/parsing/README.md`](../components/parsing/README.md) — Primary parsing and redaction sources for Ontology Series Part 2.
*   [`docs/designs/unstructured-ontology-grounding-and-step4-unification.md`](unstructured-ontology-grounding-and-step4-unification.md) & [`docs/components/grounding/README.md`](../components/grounding/README.md) — Primary Step-4 unification and overlay sources for Ontology Series Parts 2–3.
*   [`docs/29-discovery-grounding-and-evolution-scenarios.md`](../29-discovery-grounding-and-evolution-scenarios.md) — Canonical 9-scenario discovery, grounding, and multi-wave evolution matrix (`SCEN-01..09`) cited in Ontology Series Part 3.
*   [`docs/guide/technical-whitepaper.md`](../guide/technical-whitepaper.md) — Single-sourced V2 Technical Whitepaper shared with `web/`.

## Future Improvements

*   **Client-side category/search filtering on `/blog/`:** Once the blog grows beyond ~8–10 posts across multiple categories (including `Releases`), add category filter chips and lightweight search by extending `hydrate.ts`'s `[data-transcript-filter]` selector to also match `[data-blog-card]` (~18 bytes).
*   **Additional deep-dive series:** Follow the 3-part Ontology series with architecture deep-dives on the 3-Loop CEGAR (Counterexample-Guided Abstraction Refinement) Verifier (`V1`–`V8`), Day-2 Multi-Wave Evolution (`LOCK-W001` wave schema freeze, `EXT` additive extension satellites, `sal_*` Same-As Link tables), and 11-Target SQL/dbt compilation, plus `point-in-time` `Releases` posts for future minor versions.
*   **Dedicated ontology tutorial video embeds:** Replace or supplement the reused `tut-02-ontology-holds` YouTube embed in Part 3 with dedicated recorded deep-dive demos as they are produced.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Each phase below leaves `apps/opendv-website/` compilable, lint-clean, and passing its verification gate before the next phase begins. Every `.ts`/`.tsx` file created or edited under `apps/opendv-website/{src,tests,e2e}/` must stay under `12,000` characters (`CHAR_LIMIT = 12_000`).

### Phase 1: Standalone Libraries, Data Manifest & Blog Unit Tests

Add standalone modules and unit tests without modifying existing routes so the existing build stays green throughout Phase 1. *(Note: `apps/opendv-website/src/lib/youtube.ts` already exists and exports `resolveYoutubeMap()`.)*

#### 1. `apps/opendv-website/src/lib/version.ts` (Create)
*   **Type / Scope:** Build-Time Open-DV Version Reader (`< 12,000` chars).
*   **Proposed Changes:** Export `VersionLookupOptions` (`{ readonly pyprojectPath?: string | undefined; readonly envVersion?: string | undefined }`) and `resolveOpenDvVersion(opts?: VersionLookupOptions): string`:
    *   Validate `opts?.envVersion ?? process.env.OPENDV_VERSION` when present against `/^v?\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$/`, strip any leading `"v"`, and return `"v" + raw`.
    *   Otherwise default `pyprojectPath` to `resolve(import.meta.dir, "../../../..", "pyproject.toml")`, parse with `Bun.TOML.parse` (or section-bounded `[project]` parsing stopping at the next `[...]` header), validate PEP-440 release/prerelease format, and return `"v" + version`. Throw explicitly if missing or malformed.

#### 2. `apps/opendv-website/src/lib/image-meta.ts` (Create)
*   **Type / Scope:** Local Image Validator & SVG Dimension Reader (`< 12,000` chars, zero npm dependencies).
*   **Proposed Changes:** Export `ImageValidationOptions` (`{ readonly maxRasterBytes?: number | undefined; readonly maxSvgBytes?: number | undefined; readonly allowSvg?: boolean | undefined }`), `ValidatedPublicImage` (`{ readonly webPath: string; readonly ext: ".webp" | ".png" | ".svg"; readonly bytes: number; readonly width?: number | undefined; readonly height?: number | undefined }`), and `validateAndMeasurePublicImage(publicDir: string, webPath: string, opts?: ImageValidationOptions)`:
    *   Enforce root-relative paths under `/images/`, `/screenshots/`, or `/video/`, rejecting `..` segments and remote/data URLs.
    *   Enforce `.webp`/`.png`/`.svg` extensions (`allowSvg: false` rejects `.svg` for `ogImage` and YouTube posters), matching `src/preview.ts` MIME types.
    *   Verify canonical root containment (`resolved.startsWith(publicRoot + sep)`) via `statSync` and enforce byte ceilings (`<= 512 KB` raster, `<= 256 KB` `.svg`).
    *   For `.svg`, parse explicit numeric `width`/`height` and `viewBox` attributes (fail fast on missing/non-numeric dimensions). Omit `width` and `height` for raster images rather than parsing binary headers; do not add SVG XSS sanitizers.

#### 3. `apps/opendv-website/src/lib/blog-compiler.ts` (Create)
*   **Type / Scope:** Pre/Post Sentinel Adapter Over Unmodified `web/src/build-static.ts` (`< 12,000` chars).
*   **Proposed Changes:**
    *   Import `compileGuideMarkdown` and `KNOWN_GUIDE_DIAGRAM_IDS` from `../../../../web/src/build-static` (no `.ts` extension), `resolveYoutubeMap` from `./youtube`, and `WORKBENCH_TUTORIALS` from `../data/walkthrough-data`.
    *   Export explicit types (with `| undefined` for optional fields):
        *   `BlogImageBlock` (`kind: "image"`, `src`, `alt`, optional `caption`, optional numeric `width`/`height`).
        *   `BlogYoutubeBlock` (`kind: "youtube"`, `ytId`, `posterPath`, `posterAlt`, `title` — `posterAlt` computed as `` `${title} video poster` `` for `YoutubeFacade.tsx`).
        *   `BlogBlock` (`GuideBlock | BlogImageBlock | BlogYoutubeBlock`), `BlogChapter` (`id`, `title`, `blocks: readonly BlogBlock[]`), and `BlogDocAst` (`blocks` [full compiled block list], `heroTitle?`, `heroLead?`, `preamble: readonly BlogBlock[]`, `chapters: readonly BlogChapter[]`, `toc`, `hasYoutubeEmbeds`, `readingTimeMinutes`).
        *   `CompileBlogOptions` (`{ readonly publicDir: string; readonly sourceKind: "local" | "repo-doc"; readonly youtubeMap?: Record<string, string> | undefined }`).
    *   **Pre-pass (line scanner tracking fences with `trimmed.startsWith("```")`):**
        *   Reject unanchored sentinel collisions matching `/\[diagram:__blog_media_\d+\]/` anywhere outside code fences.
        *   Strip inline code spans (`` /`[^`]*`/g ``) before scanning non-fenced lines; fail closed on non-fenced inline `![alt](src)` inside prose, lists, or tables.
        *   Parse standalone image lines (`/^!\[([^\]]+)\]\(([^)\s]+)(?:\s+"([^"]+)")?\)$/`) requiring non-empty `alt` and validating via `image-meta.ts`.
        *   Parse standalone 1-part YouTube lines (`/^\[youtube:([A-Za-z0-9_-]+)\]$/`) and fail closed on malformed `[youtube:...]` lines; look up `<key>` in `resolveYoutubeMap()`, reject missing or empty/non-11-char IDs, resolve `{ title, posterPath }` from `WORKBENCH_TUTORIALS` (or `"intro"` -> `{ title: "Open-DV V2 Voiced Introduction", posterPath: "/video/opendv-intro-poster.webp" }`), and validate `posterPath` via `validateAndMeasurePublicImage(..., { allowSvg: false })`.
        *   Replace validated standalone image and YouTube lines with `[diagram:__blog_media_<n>]`.
    *   **Delegate pass:** Call `compileGuideMarkdown(preprocessed, { strictDiagrams: false, strictLocalAssets: false })` while enforcing fence- and backtick-aware local image validation and strict URL-scheme allowlists inside `blog-compiler.ts` (avoiding `checkStrictImages()` raw-string false positives on fenced/backticked Markdown examples).
    *   **Post-pass:**
        *   Swap registered `[diagram:__blog_media_<n>]` blocks back into `BlogImageBlock`/`BlogYoutubeBlock`, and assert every sentinel `0..N-1` resolved with zero remaining `__blog_media_` text in non-code blocks.
        *   Validate all remaining `[diagram:<id>]` blocks against `KNOWN_GUIDE_DIAGRAM_IDS`.
        *   Reject `mailto:` links across all span-bearing block kinds (`paragraph`, `blockquote`, `list.items`, `table.headers`, `table.rows`) to match `GuideMarkdownView.sanitizeGuideUrl`.
        *   Partition `{ heroTitle, heroLead, preamble, chapters, toc }`: always retain full compiled `blocks`, strip leading `H1`, extract `heroLead` (stripping first paragraph from `preamble`) solely when `sourceKind === "repo-doc"`, set `hasYoutubeEmbeds`, and compute `readingTimeMinutes = Math.max(1, Math.ceil(wordCount / 220))`.

#### 4. `apps/opendv-website/src/data/blog-data.ts` (Create Initial Manifest)
*   **Type / Scope:** Typed Blog Post Manifest (`< 12,000` chars).
*   **Proposed Changes:** Export `BlogCategory`, `BlogSeriesMeta`, `BlogSource`, `BlogLifecycleMeta`, `BlogPostEntry`, and `BLOG_POSTS`. Register `technical-whitepaper` (`repo-doc: "docs/guide/technical-whitepaper.md"`, `category: "Whitepaper"`, `featured: true`, `lifecycle: "evergreen"`, `publishedAt: "2026-12-06"`, `author: "Eterna2"`, `ogImage: "/video/opendv-intro-poster.webp"`). *(Phase 3 appends the 3 Ontology posts.)*

#### 5. `apps/opendv-website/src/lib/blog-loader.ts` (Create)
*   **Type / Scope:** Blog Manifest Validation & File Loader (`< 12,000` chars).
*   **Proposed Changes:** Export `CompiledBlogPost` (including `urlPath: \`/blog/${slug}/\``, `sourceRepoPath: string`), `LoadBlogPostsOptions` (`| undefined` on all optional fields), `validateBlogEntry`, `parsePep440Tuple` (ordering prerelease ranks `a=0 < b=1 < rc=2 < final=3`), and `loadPublishedBlogPosts(opts?)`:
    *   Validate strict slug regex (`/^[a-z0-9]+(?:-[a-z0-9]+)*$/`), uniqueness, and UTC calendar date round-trip (`new Date(\`${publishedAt}T00:00:00Z\`).toISOString().slice(0, 10) === publishedAt`).
    *   Enforce canonical root containment inside `apps/opendv-website/content/blog/` (or allowlist for `docs/guide/technical-whitepaper.md`).
    *   Require `openDvVersion` (`/^v\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$/`) or `commitHash` (`/^[0-9a-f]{7,40}$/`) on `point-in-time` posts; require unique `openDvVersion` on `category: "Releases"` posts and enforce upper-bound ordering `parsePep440Tuple(openDvVersion) <= parsePep440Tuple(resolveOpenDvVersion(...))`.
    *   Validate `ogImage` (if present) via `validateAndMeasurePublicImage(..., { allowSvg: false })`.
    *   Sort posts deterministically: `featured DESC`, `publishedAt DESC`, `series.part ASC`, `slug ASC`.

#### 6. `apps/opendv-website/src/lib/site-artifacts.ts` (Create)
*   **Type / Scope:** Consolidated RSS 2.0, Script-Free Redirect, Sitemap & Robots Emitter (`< 12,000` chars).
*   **Proposed Changes:** Export `SitemapUrlEntry` (`{ readonly path: string; readonly lastmod?: string | undefined; readonly changefreq: "weekly" | "monthly"; readonly priority: string }`), `buildRssXml(posts, opts)`, `buildRedirectHtml(opts)`, `buildSitemapXml(entries, opts)`, and `buildRobotsTxt(opts)` (taking string paths directly without importing `SITE_ROUTES` in Phase 1, and calling existing `withBase`/`withOrigin` from `./base-path`):
    *   `buildRssXml`: sort strictly chronologically (`publishedAt DESC`, `slug ASC` — never `featured DESC`), declare `xmlns:atom="http://www.w3.org/2005/Atom"`, emit `<atom:link rel="self">`, absolute `<link>` / `<guid isPermaLink="true">` via `withOrigin`, XML-escaped fields, `<category>`, and UTC RFC 2822 `<pubDate>` computed with `` new Date(`${publishedAt}T00:00:00Z`).toUTCString() ``.
    *   `buildRedirectHtml`: script-free static HTML (zero inline `<script>`, excludes `site.css`), emits `<meta http-equiv="refresh" content="0; url=...">` and fallback `<a href="...">` using `withBase(toPath, basePath)`, `<link rel="canonical" href="...">` using `withOrigin(toPath, basePath, siteOrigin)`, and `<meta name="robots" content="noindex, follow">`.

#### 7. `apps/opendv-website/tests/blog.test.ts` (Create)
*   **Type / Scope:** Blog Unit Tests (`< 12,000` chars).
*   **Proposed Changes:** Verify:
    *   *Whitepaper AST parity:* `compileBlogMarkdown` produces identical chapter count, `toc` IDs, and unstripped `GuideBlock` output to `compileGuideMarkdown` on `docs/guide/technical-whitepaper.md`.
    *   *Preamble & lead extraction:* Pre-`##` `preamble` blocks are preserved; `strip` behavior removes leading H1 and sets `heroLead` without duplicating the first paragraph inside `preamble` when `sourceKind === "repo-doc"`.
    *   *Fences, `[youtube:<key>]`, & negative validation:* Code fences and inline backticks isolate image/YouTube/sentinel text; non-fenced inline `![alt](src)`, unconsumed blockquoted sentinels, `mailto:` links, unmapped/empty `[youtube:<key>]` tokens, bad slugs, traversal paths, remote image URLs, missing/oversized/SVG-in-`ogImage` files, missing `point-in-time` metadata, and non-PEP-440 `Releases` tags fail closed.
    *   *Version reader & ordering:* `resolveOpenDvVersion()` parses `[project]` `version` from `pyproject.toml` via `readFileSync` (ignoring downstream TOML tables); synthetic `Releases` fixtures validate upper-bound `<=` ordering and `parsePep440Tuple` ordering (`v2.1.0rc1 <= v2.1.0 < v2.1.1`).
    *   *Artifacts:* `buildRssXml` sorts chronologically without `featured` pinning and emits `xmlns:atom` + UTC `<pubDate>`; `buildRedirectHtml` emits `noindex, follow` and `withBase` targets under `/` and `/open-dv` (`https://nogoo9.github.io/open-dv/...`).
*   **Phase 1 Checkpoint:**
    *   `bun run --cwd apps/opendv-website typecheck`
    *   `bun run --cwd apps/opendv-website lint`
    *   `bun test apps/opendv-website/tests/blog.test.ts`

---

### Phase 2: Site IA Refactor, Blog Pages, Redirects & Core Test Alignment

#### 8. `apps/opendv-website/src/data/types.ts` (Modify)
*   **Type / Scope:** Navigation & Metadata Type Contracts (`< 12,000` chars).
*   **Proposed Changes:** Update `NavLinkSpec` to `{ readonly label: string; readonly target: string; readonly routeKey: "home" | "tutorials" | "blog" | "about" }` (dropping `isRoute`); change `DocRef.label` to required `readonly label: string` (avoiding a separate `SiteRoutes` interface).

#### 9. `apps/opendv-website/src/data/site-data.ts` (Modify)
*   **Type / Scope:** Centralized Route & Metadata Registry (`< 12,000` chars).
*   **Proposed Changes:**
    *   Export `SITE_ROUTES = { overview: "/", tutorials: "/tutorials/", blog: "/blog/", whitepaper: "/blog/technical-whitepaper/", rss: "/blog/rss.xml", about: "/about/" } as const`.
    *   Resolve `SITE_META.version` via `resolveOpenDvVersion()` and export `getSiteVersion(opts?: VersionLookupOptions)` so per-build / test calls never freeze module-load state.
    *   Narrow `PRIMARY_NAV_LINKS` from 6 items to 4 route entries (`Overview` -> `/`, `Tutorials` -> `/tutorials/`, `Blog` -> `/blog/`, `About` -> `/about/`).
    *   Add required plain-English `label` values to all 7 `DOC_REFS` entries (`"V2 Clean-Sheet Architecture"`, `"V2 Workbench UI Design"`, `"Discovery, Grounding & Evolution Scenarios"`, `"Enterprise DV 2.0 Modeling & CEGAR Loops"`, `"V2 E2E Requirements & UAT Matrix"`, `"Steps 1–7 User Experience Guide"`, and `"Unified CLI & MCP Reference"`).

#### 10. `apps/opendv-website/src/components/SiteFooter.tsx` & `apps/opendv-website/src/components/Layout.tsx` (Create / Modify)
*   **Type / Scope:** Shared Document Shell & Footer (each `< 12,000` chars).
*   **Proposed Changes:**
    *   Create `SiteFooter.tsx`, exporting `CatPawMark` (avoiding circular imports with `Layout.tsx`) and `SiteFooter`:
        *   Receive `basePath` and `quickstartHref` as props (removing both footer `resolveNavHref` calls from `Layout.tsx:238–241` and `305–308`).
        *   Align `Platform` column with `SITE_ROUTES` (`Overview`, `Tutorials`, `Blog`, `V2 Technical Whitepaper`, `RSS Feed`, `About & Team`, `Quick Start`) and render `DOC_REFS.slice(0, 4)` using `doc.label`.
    *   Modify `Layout.tsx` (`DocumentShell`):
        *   Update `activeRoute` union (`"home" | "tutorials" | "blog" | "blog-post" | "about" | "not-found"`), set `aria-current="page"` via `NavLinkSpec.routeKey` and `data-active="true"` on `Blog` when `activeRoute === "blog-post"`, and delete obsolete `#anchor` branching in `resolveNavHref`.
        *   Pass `readonly siteOrigin?: string | undefined` straight to existing `withOrigin(path, basePath, siteOrigin)` (leaving `apps/opendv-website/src/lib/base-path.ts` untouched).
        *   Keep `<dialog id="media-lightbox">` and existing `allowYoutubeCsp` on `DocumentShell`; add optional `ogType?: "website" | "article" | undefined`, raster `ogImage?: string | undefined` (default `/video/opendv-intro-poster.webp`), `publishedTime?: string | undefined`, `twitter:card="summary_large_image"`, and RSS `<link rel="alternate">` on every page.

#### 11. `apps/opendv-website/src/components/BlogMarkdownView.tsx` (Create)
*   **Type / Scope:** BasePath-Safe React Renderer (zero client-side JS, `< 12,000` chars).
*   **Proposed Changes:**
    *   Import `GuideMarkdownView` from `../../../../web/src/components/GuideMarkdownView` and `YoutubeFacade` from `./YoutubeFacade`.
    *   Purely clone and rewrite root-relative `/...` links across all 4 span-bearing `GuideBlock` variants (`paragraph`, `blockquote`, `list.items`, `table.headers` + `table.rows`) using `withBase(href, basePath)` into fresh mutable `GuideBlock[]` arrays at render time.
    *   Return a React Fragment interleaving `<GuideMarkdownView blocks={run} strict />` runs with:
        *   `BlogImageBlock` inside `<figure className="blog-figure"><button type="button" className="blog-figure-trigger" data-lightbox-image={...} data-lightbox-title={...}><img ... loading="lazy" /></button>{caption && <figcaption>{caption}</figcaption>}</figure>`.
        *   `BlogYoutubeBlock` rendered via `YoutubeFacade` with explicit `title`, `posterAlt`, 16:9 poster container, and trigger label `"Play Video (privacy-enhanced YouTube)"`.

#### 12. `apps/opendv-website/src/pages/BlogIndexPage.tsx`, `src/pages/BlogPostPage.tsx`, & `src/styles/blog.css` (Create)
*   **Type / Scope:** Blog Index, Article Layout & Editorial Styles (TSX files `< 12,000` chars).
*   **Proposed Changes:**
    *   `BlogIndexPage.tsx` (`/blog/`): render inside `DocumentShell` (`activeRoute="blog"`, passing `siteOrigin`):
        *   Hero band with `.lede` subtitle and `/blog/rss.xml` subscribe link; Tier 1 full-width pinned card (`featured: true`, `"Architecture Specification"`, reading time, CTA).
        *   Tier 2 series/articles feed grouping `series.id` posts ordered by `series.part ASC` (`Part ${series.part} of ${series.total}` badges) alongside standalone chronological posts (omitting empty category UI).
    *   `BlogPostPage.tsx` (`/blog/<slug>/`): render inside `DocumentShell` (`activeRoute="blog-post"`, `allowYoutubeCsp={post.ast.hasYoutubeEmbeds}`, `ogType="article"`, `ogImage`, `publishedTime`, `siteOrigin`):
        *   Render `entry.title` and `ast.heroLead ?? entry.summary`, typed `<dl>` metadata rail (`Published`, `Category`, `Reading Time`, optional `Series`, optional `Open-DV Snapshot`, and `${SITE_META.repoUrl}/blob/main/${post.sourceRepoPath}`).
        *   Preserve `components.css` editorial classes (`.guide-layout`, `.guide-toc-mobile`, `.guide-toc-desktop`, `.guide-content`, `.guide-chapter`, wrapping `preamble` in `.guide-chapter`, adding `.guide-layout--single` when `chapterToc.length < 2` where `chapterToc = post.ast.toc.filter((i) => i.level === 2)`).
        *   Render conditional `point-in-time` snapshot banner (`${SITE_META.repoUrl}/releases/tag/${openDvVersion}` or `${SITE_META.repoUrl}/commit/${commitHash}`), Series Context box (`aria-current="page"` on active part), and bottom Prev/Next series nav outside `<article className="guide-content">` (preserving the whitepaper `article.guide-content svg` count of `8`).
    *   `blog.css`: define contrast tokens, `:focus-visible`, `>= 44×44px` trigger hit areas, `.guide-chapter` flex column + `gap: var(--space-para)`, `.guide-chapter .stack-md` + `blockquote`/`h4`, `.guide-layout--single`, `.site-menu a[data-active="true"]` (matching `layout.css` `@media (forced-colors: active)`), `.blog-snapshot-banner`, `.blog-series-box`, `.blog-series-nav`, `.blog-figure`, `.blog-figure-trigger`, and `.blog-go-deeper`.

#### 13. `apps/opendv-website/src/pages/HomePage.tsx` (Modify), `WalkthroughPage.tsx` -> `TutorialsPage.tsx` (Rename), `GuidePage.tsx` (Delete), & `src/build.ts` (Modify)
*   **Type / Scope:** Route Cleanup, Origin Threading & Build Orchestrator (`build.ts < 12,000` chars).
*   **Proposed Changes:**
    *   Add `readonly siteOrigin?: string | undefined` to `HomePage.tsx` (forwarding to `DocumentShell`), `TutorialsPage.tsx`, `AboutPage.tsx`, and `buildNotFoundHtml(basePath, siteOrigin)`.
    *   Delete `GuidePage.tsx`; rename `WalkthroughPage.tsx` -> `TutorialsPage.tsx` (`canonicalPath="/tutorials/"`, `activeRoute="tutorials"`, updating `"walkthroughs"` -> `"tutorials"`, `"public_am"` -> `"SEC Asset-Management Sample Dataset"`, and `"Play Tutorial Video (privacy-enhanced YouTube)"`).
    *   Update `buildNotFoundHtml` (`build.ts:110–167`): replace hardcoded `/walkthrough/` (`"Open Workbench Walkthrough"`), `/guide/` (`"Read Whitepaper"`), and `"narrated technical walkthrough"` copy with `SITE_ROUTES.tutorials` / `SITE_ROUTES.blog`.
    *   Update `build.ts`: append `"blog.css"` to `STYLE_FILES`; recursively scan `public/` for `.mp4`/`.mov`/`.webm` *before* copying `public/` -> `dist/` first; verify the full generated-output path set (`*.html`, `sitemap.xml`, `robots.txt`, `blog/rss.xml`, `assets/*`, `favicon.svg`) has zero collisions with `public/`; wire `loadPublishedBlogPosts()` and `site-artifacts.ts` to emit all pages, RSS, redirect stubs, dynamic `sitemap.xml`, `robots.txt`, and `404.html`.

#### 14. `apps/opendv-website/src/sections/HeroSection.tsx`, `src/components/DiagramShell.tsx`, `src/components/DiagramPanels.tsx`, & `src/pages/AboutPage.tsx` (Modify)
*   **Type / Scope:** Overview CTA, Diagram Disclosures & About Links (each `< 12,000` chars).
*   **Proposed Changes:**
    *   `HeroSection.tsx`: route primary CTA to `SITE_ROUTES.tutorials` with exact label `"Watch Workbench Tutorials"`.
    *   `DiagramShell.tsx` & `DiagramPanels.tsx`: replace `/guide/${formalSpec.whitepaperAnchor}` with `${SITE_ROUTES.whitepaper}${formalSpec.whitepaperAnchor}`.
    *   `AboutPage.tsx`: accept `siteOrigin?: string | undefined` and update bottom CTAs to `SITE_ROUTES.tutorials` (`"Watch Tutorials"`) and `SITE_ROUTES.blog` (`"Read Engineering Blog"`).

#### 15. `apps/opendv-website/tests/build.test.ts`, `tests/blog.test.ts`, & `e2e/website.pw.ts` (Modify)
*   **Type / Scope:** Core Unit & E2E Alignment (each `< 12,000` chars; split `tests/blog-release.test.ts` if `blog.test.ts` approaches `12,000` chars).
*   **Proposed Changes:**
    *   `tests/blog.test.ts`: add `SITE_META.version === resolveOpenDvVersion()` check now that `site-data.ts` uses `resolveOpenDvVersion()`.
    *   `tests/build.test.ts`:
        *   Update `REQUIRED_FILES`, `sitemap.xml` route assertions, `tutorials/index.html` checks, `idsByRoute` (built dynamically from `BLOG_POSTS` so Phase 3 stays additive), `DV-AP-007` check on `blog/technical-whitepaper/index.html`, and root `/` checks (excluding static redirect stubs from `site.css`, asserting valid `meta[http-equiv="refresh"]` URLs under `/` and `/open-dv`).
        *   Assert zero `.html` files exist inside `public/`, widen zero-video binary check across `public/` and `dist/`, extract `data-lightbox-image` in `collectUrls()`, compare raw `id="..."` match count against `Set.size` (because `collectIds()` returns a deduplicated `Set`), and scope `DRIFT_PATTERNS` dynamically (`non-blog` + `lifecycle === "evergreen"`).
    *   `e2e/website.pw.ts`:
        *   Update theme-loop routes to `["/open-dv/", "/open-dv/tutorials/", "/open-dv/blog/", "/open-dv/blog/technical-whitepaper/", "/open-dv/about/"]`.
        *   Update `tabletNav` assertion to `count: 4`, assert `Overview` carries `aria-current="page"` on `/`, update diagram disclosures + direct chapter navigation target to `/open-dv/blog/technical-whitepaper/#3-3-loop-cegar-synthesis-verification-stack`, update `/open-dv/walkthrough/` checks to `/open-dv/tutorials/`, and navigate `/open-dv/blog/` -> `/open-dv/blog/technical-whitepaper/` before asserting `details.guide-toc-mobile`.
*   **Phase 2 Checkpoint:**
    *   `bun run --cwd apps/opendv-website typecheck`
    *   `bun run --cwd apps/opendv-website lint`
    *   `OPENDV_SITE_BASE_PATH=/open-dv bun run --cwd apps/opendv-website build`
    *   `OPENDV_SITE_BASE_PATH=/ OPENDV_SITE_ORIGIN=https://opendv.nogoo9.xyz bun run --cwd apps/opendv-website build`
    *   `bun test apps/opendv-website/tests`
    *   `bun run --cwd apps/opendv-website test:e2e e2e/website.pw.ts`

---

### Phase 3: 3-Part Ontology Series Content, Custom SVGs & Blog E2E Suite

#### 16. `apps/opendv-website/src/data/blog-data.ts`, `src/sections/OntologyDiagramSection.tsx`, `src/sections/VaultDiagramSection.tsx`, & `src/sections/Day2DiagramSection.tsx` (Modify)
*   **Type / Scope:** Complete Launch Manifest & Overview Bridge Bars (each `< 12,000` chars).
*   **Proposed Changes:**
    *   Append the 3 Ontology posts to `BLOG_POSTS` (`publishedAt: "2026-12-06"`, `author: "Eterna2"`, `category: "Architecture"`, `lifecycle: "evergreen"`, `series: { id: "ontology-deep-dive", title: "Ontology Construction Deep Dive", part: 1|2|3, total: 3 }`) with existing raster `ogImage` paths in `public/` (validated by `validateAndMeasurePublicImage`):
        *   `ontology-structured-data` -> `ogImage: "/screenshots/stage-2-ontology.webp"`
        *   `ontology-unstructured-data` -> `ogImage: "/video/opendv-intro-poster.webp"`
        *   `ontology-unification` -> `ogImage: "/video/tutorials/tut-02-ontology-holds-poster.webp"`
    *   Wire compact `"Go Deeper"` link bars under `OntologyDiagramSection.tsx` -> `/blog/ontology-structured-data/` and `VaultDiagramSection.tsx` / `Day2DiagramSection.tsx` -> `/blog/technical-whitepaper/`.

#### 17. Launch Markdown Posts & Static SVG Diagrams (Create — 6 Exact Paths)
*   **Type / Scope:** 3-Part Ontology Series Content & Custom Diagrams.
*   **Exact Files to Create:**
    1.  `apps/opendv-website/content/blog/ontology-structured-data.md`
    2.  `apps/opendv-website/public/images/blog/ontology-structured-data/structured-grounding-pipeline.svg` (post also references `/screenshots/stage-2-ontology.webp`)
    3.  `apps/opendv-website/content/blog/ontology-unstructured-data.md` (copy avoids retired `DRIFT_PATTERNS` tokens)
    4.  `apps/opendv-website/public/images/blog/ontology-unstructured-data/unstructured-parsing-redaction-flow.svg`
    5.  `apps/opendv-website/content/blog/ontology-unification.md` (references `[diagram:ontology-grounding]` and `[youtube:tut-02-ontology-holds]`)
    6.  `apps/opendv-website/public/images/blog/ontology-unification/step4-unification-overlay.svg`
*   All SVGs follow [`DESIGN.md`](../../DESIGN.md) light-only contrast tokens, declare explicit `viewBox` + numeric `width`/`height`, stay under `256 KB`, and contain zero external font or image references.

#### 18. `apps/opendv-website/e2e/helpers.ts` (Create), `e2e/website.pw.ts` (Modify), & `e2e/blog.pw.ts` (Create)
*   **Type / Scope:** Blog & Redirect Playwright E2E Suite (each `< 12,000` chars).
*   **Proposed Changes:**
    *   Extract shared `trackHealth` helper from `e2e/website.pw.ts` into `e2e/helpers.ts` and import it in both specs.
    *   Create `e2e/blog.pw.ts` covering `/open-dv/blog/`, all 4 `/open-dv/blog/<slug>/` routes, series Prev/Next navigation, `trackHealth`, lightbox click & keyboard (`Enter`/`Space`/`Escape`), Part 3 YouTube facade click mount (and CSP absence on non-video posts), legacy `/open-dv/guide/` and `/open-dv/walkthrough/` redirects using `await page.waitForURL(...)`, and zero horizontal overflow at `390×844` and `1024×768`.
*   **Phase 3 Checkpoint:**
    *   `bun run --cwd apps/opendv-website typecheck`
    *   `bun run --cwd apps/opendv-website lint`
    *   `OPENDV_SITE_BASE_PATH=/open-dv bun run --cwd apps/opendv-website build`
    *   `OPENDV_SITE_BASE_PATH=/ OPENDV_SITE_ORIGIN=https://opendv.nogoo9.xyz bun run --cwd apps/opendv-website build`
    *   `bun test apps/opendv-website/tests`
    *   `bun run --cwd apps/opendv-website test:e2e`
    *   `bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test`
    *   `uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/`

---

### Phase 4: Structural Version Parity, Two-Job Release Workflow & Repository Docs

#### 19. `src/opendv/cli/export_contracts.py` (Modify) & `tests/docs/test_version_parity.py` (Create)
*   **Type / Scope:** Authoritative Python & Repo Doc Version Parity.
*   **Proposed Changes:**
    *   In `src/opendv/cli/export_contracts.py`, replace hardcoded `CLI_SPEC_VERSION = "2.0.0"` with `from opendv import __version__ as _opendv_version` and `CLI_SPEC_VERSION = _opendv_version`.
    *   Create `tests/docs/test_version_parity.py` asserting exact bare version equality across `pyproject.toml` `[project].version`, `src/opendv/__init__.py` (`__version__`), `CLI_SPEC_VERSION`, `web/package.json` (`version`), and `README.md:1` (matching `` /\(`(\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?)`\)\s*$/ ``), keeping Python parity inside Python's own `tests/docs/` suite rather than `apps/opendv-website/tests/`.

#### 20. `.github/workflows/release.yml` (Create)
*   **Type / Scope:** Two-Job Tag-Triggered Release Verification & GitHub Release Workflow.
*   **Proposed Changes:** Trigger on `push: tags: ["v*"]`:
    *   **Job 1 — `verify-and-build` (`permissions: contents: read`):**
        *   Set up `oven-sh/setup-bun@v2` (`1.3.13`), `astral-sh/setup-uv@v5` (`version: "0.11.11"`, `enable-cache: true`), `actions/setup-python@v5` (`3.12`), run `uv sync --locked`, verify `uv lock --check`, `uv run python -m opendv.cli.export_contracts --check`, `uv run python scripts/generate_cli_reference.py && git diff --exit-code docs/16-cli-reference.md`, and `uv run pytest tests/docs/ -v`.
        *   Validate `GITHUB_REF_NAME` matches `/^v\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$/` and `"v" + pyproject.toml version`.
        *   Install `web/` dependencies **before** website checks (`bun install --cwd web --frozen-lockfile && bun install --cwd apps/opendv-website --frozen-lockfile`), run `bun test apps/opendv-website/tests`, build Workbench (`bun run --cwd web build`), run `uv build --out-dir "$RUNNER_TEMP/release-dist"`, reuse `ci.yml`'s full wheel-contents + isolated-venv smoke verification, and upload the built distributions artifact.
    *   **Job 2 — `publish-release` (`needs: verify-and-build`, `permissions: contents: write`):**
        *   Download the built distributions artifact and set `GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}`.
        *   Run `gh release view "$GITHUB_REF_NAME"` and exit `0` if already published; otherwise publish via `gh release create "$GITHUB_REF_NAME" release-dist/* --verify-tag --generate-notes` (adding `--prerelease` for `a`/`b`/`rc` tags).

#### 21. `.agents/rules/release-version-and-tagging.md` (Create), `AGENTS.md`, `CLAUDE.md`, `README.md`, & `.agents/skills/opendv-website-regen/SKILL.md` (Modify)
*   **Type / Scope:** Project Agent Rules & Repository Documentation.
*   **Proposed Changes:**
    *   Create `.agents/rules/release-version-and-tagging.md` with the release PR checklist:
        *   Bump version consistently across `pyproject.toml` (`version` and `description`), `src/opendv/__init__.py` (`__version__`), `web/package.json`, `README.md:1`, `uv lock`, `uv run python -m opendv.cli.export_contracts`, and `uv run python scripts/generate_cli_reference.py`.
        *   Optionally add a `Releases` (`point-in-time`) blog post with matching PEP-440 `openDvVersion: "vX.Y.Z"`.
        *   Publish annotated git tag (`git tag -a vX.Y.Z -m "Release vX.Y.Z"`) post-merge and verify `.github/workflows/release.yml` creates the GitHub Release (`gh release view vX.Y.Z`), starting from baseline `v2.0.0`.
    *   Reference `.agents/rules/release-version-and-tagging.md` in `AGENTS.md` and `CLAUDE.md`.
    *   Update `README.md` (`lines 13, 173`), `.agents/skills/opendv-website-regen/SKILL.md` (`lines 36, 46`), `docs/29-discovery-grounding-and-evolution-scenarios.md` (`line 86`), and `docs/designs/v2-clean-sheet-architecture.md` (`line 780`) from `/walkthrough/`, `/guide/`, and `WalkthroughPage.tsx` to `/tutorials/`, `/blog/`, `/blog/technical-whitepaper/`, and `TutorialsPage.tsx`; update `SKILL.md:72` to list `tests/blog.test.ts` and `e2e/blog.pw.ts`; and remove `SKILL.md:69`'s stale self-hosted MP4/WebM allowance.

### Final Verification Plan

*   **Website Checks (`apps/opendv-website/`):**
    *   `bun run --cwd apps/opendv-website typecheck`
    *   `bun run --cwd apps/opendv-website lint`
    *   `OPENDV_SITE_BASE_PATH=/open-dv bun run --cwd apps/opendv-website build`
    *   `OPENDV_SITE_BASE_PATH=/ OPENDV_SITE_ORIGIN=https://opendv.nogoo9.xyz bun run --cwd apps/opendv-website build`
    *   `bun test apps/opendv-website/tests` (runs `base-path.test.ts`, `build.test.ts`, and `blog.test.ts`)
    *   `bun run --cwd apps/opendv-website test:e2e` (runs `website.pw.ts` and `blog.pw.ts`)
*   **Workbench Regression Check:**
    *   `bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web build && bun run --cwd web test`
*   **Repo-Wide Python & Security CI Gates:**
    *   `uvx semgrep scan --config p/python --config p/security-audit --config p/typescript --error --metrics=off src/ web/src/ apps/opendv-website/src/`
    *   `uv run ruff check src tests scripts`
    *   `uv lock --check`
    *   `uv run python -m opendv.cli.export_contracts --check`
    *   `uv run python scripts/generate_cli_reference.py && git diff --exit-code docs/16-cli-reference.md`
    *   `uv run pytest tests/docs/ -v`
*   **Release Baseline Verification (Post-Merge):**
    *   Create and push baseline tag `v2.0.0` (`git tag -a v2.0.0 -m "Release v2.0.0" && git push origin v2.0.0`) and confirm `.github/workflows/release.yml` passes and publishes the `v2.0.0` GitHub Release.

---

*Drafted with Elephant-Goldfish Model (EGM)*
