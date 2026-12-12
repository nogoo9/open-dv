# Open-DV v2.1.2 Changelog

**Released:** `2026-12-12` · Dependency refresh, Web Workbench accessibility & cache-race hardening, and combined monthly Dependabot automation on the `2.1.x` line.

```bash
pip install -U open-dv-py && opendv serve
# Or with uv:
uv tool upgrade open-dv-py
```

## Changed

- **Runtime Dependencies & OpenAPI Contracts (`pyproject.toml`, `web/package.json`, `schemas/v2/openapi.json`):** Upgraded Python runtime floors (`duckdb>=2.0.1`, `sqlglot>=30.38.0`, `pydantic>=2.14.4`, `pyyaml>=6.0.4`, `fastapi>=0.165.1`, `uvicorn>=0.55.0`, `python-multipart>=0.0.34`, `liteparse>=2.22.0,<2.23`, `httpx>=0.29.0`, `typer>=0.29.3`, plus optional `databricks-sql-connector>=4.10.0`, `anthropic>=2.17.0`, and `google-genai>=3.7.0`), upgraded Web Workbench dependencies (`@xyflow/react@^13.0.3`, `elkjs@^0.12.2`), and regenerated `schemas/v2/openapi.json` and `web/src/api/types.generated.ts`.

## Fixed

- **Extracted Evidence Detail Cache Race (`ExtractedEvidenceTree.tsx`):** Updated `detailCacheRef.current` synchronously before clearing `inflightRef` so rapid expand/collapse interactions do not trigger duplicate `getOntologyConceptDetail` requests.
- **Web Workbench Accessibility & Lint Compliance (`web/src/`):** Replaced non-semantic labeled containers with `<section>`, added explicit `role="note"` / `role="document"` and roving `tabIndex` on `role="treeitem"` rows, replaced array-index keys with deterministic content-occurrence keys, and simplified the nested attribute guard in `_mcp_concept_binding_guard.py`.

## Dependencies & Supply Chain

- Resolved all 8 open Dependabot updates across Python (`uv`), Web Workbench (`bun`), Docs Microsite (`bun`), and Biome `2.6.10` / TypeScript tooling (`0` open Dependabot alerts, `0` CodeQL alerts, `0` Semgrep findings, and `0` `pip-audit` / `bun audit` vulnerabilities).
- Reconfigured [`.github/dependabot.yml`](https://github.com/nogoo9/open-dv/blob/main/.github/dependabot.yml) into a combined monthly `multi-ecosystem-groups` schedule (`monthly-dependencies`, 7-day cooldown, `open-pull-requests-limit: 1`) covering `uv`, `bun` (`/web` and `/apps/opendv-website`), and `github-actions`.

## Related References

- [Open-DV v2.1.1 Changelog](/blog/v2-1-1-release/)
- [Open-DV v2.1.0 Changelog](/blog/v2-1-0-release/)
- [Open-DV v2.0.0 Changelog](/blog/v2-0-0-release/)
- [Open-DV Current System Architecture](/blog/architecture/)
