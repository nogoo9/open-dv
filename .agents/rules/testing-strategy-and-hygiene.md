---
trigger: always_on
description: "4-layer offline testing pyramid, DV 2.0 invariant-first verification, strict IO/env/provider-only mock boundary, canonical Windows/POSIX test commands, and mandatory post-big-implementation test consolidation prompt."
---

# Testing Strategy, Intentional Coverage & Suite Hygiene Rules

> Mandatory playbook for organizing, writing, running, and periodically consolidating offline tests in `open-dv` so the suite stays fast, honest, and anchored in Data Vault 2.0 correctness.

## 1. Four-Layer Testing Pyramid & Ownership Boundaries

Place every test at the **lowest faithful layer** that exercises the contract under test. Do **not** create parallel per-milestone `e2e_*` suites or historical migration test files (`*_cutover.py`, `*_v7_v8_horizon.py`).

| Layer | Owned Directories | Execution Substrate | What Belongs Here |
| :--- | :--- | :--- | :--- |
| **1. Architecture, Contracts & Models** | `tests/architecture/`, `tests/models/`, `tests/docs/` | Pure in-memory Python (milliseconds) | Layer-DAG import boundaries, `< 5,000`-token ceiling, AST mock guards (production + tests), `StrictModel` (`extra="forbid"`), RFC 8785 JCS hashing, `36` `ErrorCode`s, `8` `CliExitCode`s, [`schemas/v2/`](../../schemas/v2/) parity, doc & scenario-matrix sync. |
| **2. Core Engine & DV 2.0 Correctness** | `tests/verifier/`, `tests/storage/`, `tests/grounding/`, `tests/sources/`, `tests/parsing/`, `tests/project/`, `tests/modeling/`, `tests/agents/` | Real SQLite WAL, `:memory:` DuckDB prover, real CSV/Parquet/XLSX/DOCX/PDF fixtures, real FIBO Pack v2 & YAML glossaries | Core Data Vault 2.0 & Open-DV invariants: `V1–V5`, `L1`, `INV-01..06`, `EVO-01..08`, `ONT-AP-001..005`, `DV-AP-001..010,012`, `DV-DYN-01..15`, `ONT-ACCOUNTABILITY`, `Algorithms A.4/A.5/A.7`, all `11` Step 7 dialect emitters, PII taint containment, CAS/lease/ACL/zip-guard security, CEGAR repair loops. |
| **3. Thin Surface Contracts** | `tests/api/`, `tests/cli/`, [`tests/cli/test_mcp_stdio.py`](../../tests/cli/test_mcp_stdio.py) | FastAPI `TestClient`, Typer `CliRunner`, `opendv mcp serve` over **real** `OpenDVService` + `tmp_path` SQLite | HTTP status codes, RFC 9457 `ProblemDetails` `error_code`, CLI exit codes, JSON envelopes, SSE framing, MCP capability gating, OpenAPI/CLI-spec conformance. **Never** re-test deep DV 2.0 or grounding permutations here. Reserve subprocess `opendv` spawns and live loopback `uvicorn` servers strictly for `2–3` transport/process smoke tests (startup, `--host` remote guard exit `40`, real SSE/stdio pipe framing). |
| **4. Golden E2E Journeys** | [`tests/e2e/`](../../tests/e2e/), [`tests/parity/test_v2_scenarios_registry.py`](../../tests/parity/test_v2_scenarios_registry.py) | Full real-data workflows (single shared agent provider double + real CLI/API/SQLite/DuckDB) | `8–10` high-signal end-to-end journeys covering the complete platform lifecycle and maintaining sync with [`tests/architecture/test_scenario_matrix_sync.py`](../../tests/architecture/test_scenario_matrix_sync.py) (`SCEN-01..09`, `MOD-01..07`, `OPS-01..04`, `TRAP-01..12`). |

---

## 2. Writing Intentional Tests (DV 2.0 First, Zero Internal Mocks)

### 2.1 Assert Observable Outcomes, Not Internals
- **Bug fixes & new features:** Add focused assertions at the lowest faithful layer (e.g., unit/prover/service test for domain logic; `TestClient`/`CliRunner` for surface error mapping). Only add to Layer 4 when a brand-new cross-stage user journey exists.
- **Data Vault 2.0 proofs:** Prefer running generated DDL/DML in `:memory:` DuckDB and inspecting row counts (`Δrows = 0` idempotency, dual zero-keys `0x00..00` / `0xFF..FF`, `hash_diff` immutability) or parsing SQLGlot ASTs over fragile regex/substring SQL checks.
- **Contract checks:** Assert concrete observable state—SQLite rows, DuckDB query results, `.opendv.zip` archive contents, RFC 8785 SHA-256 digests, HTTP status + `ProblemDetails.error_code`, CLI JSON envelopes, or `VaultSchemaIR`—never mock call assertions (`assert_called_once_with`) against internal collaborators.

### 2.2 Strict Mock Boundary Policy
Test doubles are permitted **strictly at external IO, OS/environment, unavailable external driver, or the single LLM/agent provider boundary**:

- **Allowed doubles:**
  - IO / network boundaries (`socket.getaddrinfo`, outbound HTTP transport failure simulation).
  - OS / environment controls (`monkeypatch.setenv`, Win32 `_ADVAPI32` / `os.chmod` / `os.kill` for ACL and dead-PID lease recovery tests).
  - Unavailable optional external drivers (`pytesseract`, `databricks.sql`, `keyring`).
  - The **single shared LLM/agent provider double** (`AgentHarnessPort` fake / shared fake `agy` script in `tests/helpers/`). Never define bespoke inline `MockHarness` classes in individual test files.
- **Forbidden internal mocks:**
  - Never use `unittest.mock.patch`, `MagicMock`, `AsyncMock`, or `monkeypatch.setattr` on internal `opendv.*` services, stores, parsers, verifiers, or helpers (e.g., patching `OpenDVService.*`, `svc.list_sources`, `svc.verify_project`, `svc.ground_ontology`, `svc.bootstrap_glossary`, `_run_liteparse`, or wrapping services in `MagicMock(wraps=...)`).

### 2.3 Hygiene & Maintainability Limits
- **Keep test files cohesive:** Split or parametrize via shared data tables when any single test file approaches `1,500` LOC (do not duplicate near-identical tests per target dialect or per scenario).
- **Helper budget:** Respect the `< 5,000` `cl100k_base` token ceiling enforced on [`tests/conftest.py`](../../tests/conftest.py) and `tests/helpers/` by [`tests/architecture/test_module_token_budget.py`](../../tests/architecture/test_module_token_budget.py).
- **Zero-skip offline gate:** Tests collected under `-m "not live_provider"` must never dynamically skip at runtime; mark genuinely live-LLM tests `@pytest.mark.live_provider`.

---

## 3. Running Tests (Fast Dev Loop vs. Full Offline Gate)

Always set `NO_PROXY` for loopback traffic before running API, MCP, or E2E suites.

### Windows PowerShell 5.1
```powershell
$env:NO_PROXY = '127.0.0.1,localhost,::1'

# 1. Fast inner loop (single component / file)
uv run pytest tests/<component>/ -o addopts="" -q -rs

# 2. Architecture, contracts & docs conformance gate
uv run pytest tests/architecture/ tests/docs/ tests/parity/test_public_datasets_manifest.py -o addopts="" -q -rs

# 3. Full offline Python CI gate (0 skips expected)
uv run pytest tests/ -m "not live_provider" -o addopts="" -q -rs

# 4. Coverage diff & randomized order check (during refactors/consolidations)
uv run pytest tests/ -m "not live_provider" --cov=src/opendv --cov-branch --cov-report=json:cov.json -o addopts="" -q
uvx --with pytest-randomly pytest tests/<component>/ -o addopts="" -q -rs

# 5. Frontend & live-provider opt-in checks
bun run --cwd web test
bun test apps/opendv-website/tests
uv run pytest tests/ -m live_provider -v
```

### Linux / macOS (POSIX)
```bash
export NO_PROXY=127.0.0.1,localhost,::1

# 1. Fast inner loop (single component / file)
uv run pytest tests/<component>/ -o addopts="" -q -rs

# 2. Architecture, contracts & docs conformance gate
uv run pytest tests/architecture/ tests/docs/ tests/parity/test_public_datasets_manifest.py -o addopts="" -q -rs

# 3. Full offline Python CI gate (0 skips expected)
uv run pytest tests/ -m "not live_provider" -o addopts="" -q -rs

# 4. Coverage diff & randomized order check (during refactors/consolidations)
uv run pytest tests/ -m "not live_provider" --cov=src/opendv --cov-branch --cov-report=json:cov.json -o addopts="" -q
uvx --with pytest-randomly pytest tests/<component>/ -o addopts="" -q -rs

# 5. Frontend & live-provider opt-in checks
bun run --cwd web test && bun test apps/opendv-website/tests
uv run pytest tests/ -m live_provider -v
```

---

## 4. Post-Big-Implementation Test Consolidation Trigger (Mandatory Prompt)

Large features and multi-module refactors naturally accumulate layered regression tests, temporary scaffolding, and duplicate setup. To keep the suite lean and fast over time:

### 4.1 Trigger Criteria
Trigger applies whenever **any** of the following holds:
- Completing a milestone, implementation phase, or new first-class component (`src/opendv/<component>/`).
- Modifying `>= 5` production modules under `src/opendv/` or `web/src/` in a feature/refactor.
- Adding `>= 10` new test functions or `>= 500` new test LOC across a branch or PR.

### 4.2 Mandatory Coding-Agent Prompt
Before wrapping up a qualifying implementation (before final PR merge or release tagging), the coding agent **MUST proactively ask the user**:

> *"This implementation added/changed significant test coverage. Would you like me to run a post-implementation test consolidation pass (auditing for cross-layer duplicates, internal mocks, oversized files, and redundant subprocess/server spawns, verified via coverage diff and fault injection)?"*

*(This trigger is also enforced deterministically by the `test-consolidation-trigger` `Stop` hook in [`.agents/hooks.json`](../hooks.json) running [`hooks/test_consolidation_check.py`](../hooks/test_consolidation_check.py) whenever workspace diffs exceed the §4.1 thresholds.)*

### 4.3 Consolidation & Correctness Verification Checklist
When executing a consolidation pass (or migrating legacy tests):
1. **Capture baseline:** Record per-module line + branch coverage (`pytest-cov` JSON), collected count, and wall-clock runtime before deleting anything.
2. **Audit touched & neighboring suites:** Collapse cross-layer duplicates, move unit/domain checks down out of `tests/e2e*` and `tests/api/`/`tests/cli/`, replace internal `opendv.*` mocks with real services + `tmp_path` SQLite/DuckDB, merge duplicate `MockHarness`/fixture helpers, retire obsolete `*_cutover.py` scripts, parametrize repetitive tables (files `> 1,500` LOC), and eliminate unnecessary subprocess/loopback server spawns.
3. **Add-then-delete shadow migration:** Add or strengthen the consolidated intentional tests first, verify both old and new tests pass, and only then remove redundant tests while keeping [`tests/architecture/test_scenario_matrix_sync.py`](../../tests/architecture/test_scenario_matrix_sync.py) and `0 skipped` green.
4. **Prove migrated tests are right:** Confirm (a) zero unexplained line/branch coverage regressions on touched `src/opendv/` modules, (b) targeted fault-injection mutations fail loudly as expected, and (c) randomized test ordering (`pytest-randomly`) passes cleanly.
