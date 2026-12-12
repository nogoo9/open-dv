# Contributing to `open-dv`

Thank you for helping improve `open-dv`! Please keep pull requests focused, verified, and aligned with [`AGENTS.md`](AGENTS.md) and [`DESIGN.md`](DESIGN.md).

## Reporting Bugs & Suggesting Features

- **Bugs & Enhancements:** Open an issue on [GitHub Issues](https://github.com/nogoo9/open-dv/issues/new/choose) using the bug report or feature request template.
- **Security Vulnerabilities:** Do **not** file public issues for security vulnerabilities. Report them privately via [GitHub Security Advisories](https://github.com/nogoo9/open-dv/security/advisories/new) as described in [`SECURITY.md`](SECURITY.md).

## Development Environment Setup

```bash
# Python 3.12+ (locked dev environment)
uv sync --locked --group dev

# React 19 Web Workbench UI (when modifying web/)
bun install --cwd web --frozen-lockfile
bun run --cwd web build

# Launch local Workbench & API (127.0.0.1:8420)
uv run opendv serve
```

## Automated Testing & Quality Policy

All major new features and bug fixes **must include automated regression tests** (and pass CI across Linux and Windows before merge):

- **Static & Contract Gates:**
  ```bash
  uv run ruff check src tests scripts
  uv run mypy src
  uv run python -m opendv.cli.export_contracts --check
  ```
- **Architecture & Docs Sync:**
  ```bash
  uv run python -m pytest tests/architecture/ tests/docs/ -v
  ```
- **Offline Runtime Tests:**
  ```bash
  uv run python -m pytest tests/ -m "not live_provider" -q
  ```
- **Web Workbench (`web/`) & Docs Site (`apps/opendv-website/`):**
  ```bash
  bun run --cwd web typecheck && bun run --cwd web lint && bun run --cwd web test
  bun run --cwd apps/opendv-website lint && bun run --cwd apps/opendv-website typecheck && bun test apps/opendv-website/tests
  ```

Modules under `src/opendv/` must stay strictly within their 5-layer downward import DAG and under the `5,000`-token per-module budget (`tests/architecture/`).

## Code Review Standards

Pull requests target `main` (or active `release/**` branches) and must satisfy the following checks before approval and merge:

1. **Automated Gates Green:** `CI Gate` (`static-gate`, Semgrep SAST, dual-OS `pytest` shards, Web Workbench build/E2E), `CodeQL Gate`, and `Build, Test & Verify Website` pass with zero skipped security gates or unwaived CVEs.
2. **Scope & Minimalism:** Changes are tightly scoped to the task, follow [`GOVERNANCE.md`](GOVERNANCE.md) and [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md), preserve existing comments/contracts, and avoid unnecessary abstractions.
3. **Architecture & Token Budgets:** Code under `src/opendv/` obeys the 5-layer downward DAG and stays under `5,000` tokens per module (`tests/architecture/`).
4. **Security & Validation Checklist:** All untrusted inputs use `StrictModel` (`extra="forbid"`), path confinement (`realpath` + `startswith`), and TLS certificate verification (never `verify=False`, raw shell interpolation, or secrets in project stores). Security architecture is detailed in [`docs/SECURITY_ASSURANCE.md`](docs/SECURITY_ASSURANCE.md).
5. **Tests & Contract Parity:** Behavior changes add regression tests alongside implementation changes and update generated `schemas/v2/` contracts and [`docs/16-cli-reference.md`](docs/16-cli-reference.md) when CLI/API surfaces change.

## Pull Requests & Licensing

1. Keep `CHANGELOG.md` product-scoped (`src/opendv/`, `web/`, `schemas/v2/`, packaging) and record website/test/docs/CI milestones in `docs/ENGINEERING_CHANGELOG.md`.
2. Regenerate contracts (`uv run python -m opendv.cli.export_contracts`) and CLI reference docs (`uv run python scripts/generate_cli_reference.py`) whenever CLI options or wire DTOs change.
3. Align new feature work with the 1-year [`ROADMAP.md`](ROADMAP.md). Signing commits off with DCO (`git commit -s`) is encouraged where applicable.
4. Contributions submitted to this repository are licensed under the [Apache License 2.0](LICENSE).
