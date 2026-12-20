# Open-DV Enterprise Conformance Contributor Guide

> **Component README:** [`README.md`](README.md) · **User Guide:** [`user-guide.md`](user-guide.md) · **Architecture Design:** [`enterprise-100k-table-scaling.md`](../../designs/enterprise-100k-table-scaling.md) · **Repo Constitution:** [`AGENTS.md`](../../../AGENTS.md) · **External Agent Skill:** [`../../../.agents/skills/opendv-conformance/SKILL.md`](../../../.agents/skills/opendv-conformance/SKILL.md)

This guide covers contributors working on the cross-layer **Enterprise Conformance** subsystem across Layer 1 (`models/conformance.py`, `models/wire_dtos_conformance.py`), Layer 2 (`grounding/`, `verifier/`, `storage/`), Layer 4 (`service/`), and Layer 5 (`api/`, `cli/`, `web/`).

---

## Table of Contents

1. [Layer DAG Boundaries & Security Invariants](#1-layer-dag-boundaries--security-invariants)
2. [Cross-Layer Module Map](#2-cross-layer-module-map)
3. [Conformance Rules (`DV-CONF-001..004`), Witness Prover & SQL Guard](#3-conformance-rules-dv-conf-001004-witness-prover--sql-guard)
4. [Local Verification & PR Checklist](#4-local-verification--pr-checklist)

---

## 1. Layer DAG Boundaries & Security Invariants

1. **5-Layer DAG (`REQ-CORE-01`):**
   - `models/conformance.py` is Layer 1 (excluded from `models/__init__.py` for `D16` token budget; imports only sibling `models/*`).
   - `verifier/_v25_conf_{rules,mounts}.py` are Layer 2a (`opendv.sources`, `opendv.storage`, `duckdb`, and `sqlglot` banned).
   - `storage/prover/_witness_prover.py`, `storage/sql_compiler/_federation_*.py`, `storage/emitters/_estate_verify_*.py`, and `storage/emitters/_dbt_federation.py` are Layer 2a (zero cloud warehouse drivers or `KeyringSecretStore`).
   - Layer 4 (`service/workflows/_conformance_*.py`, `_vault_conformance.py`) handles all Git directory filesystem IO, `OPENDV_WORKSPACE_ROOTS` confinement, `sha256_jcs` verification, and `.opendv.zip` contract extraction.
2. **Closed `ErrorCode` Catalog (`36` Codes):** Never add new `ErrorCode` enum values. Translate conformance violations via `ErrorCode.VERIFICATION_GATE_FAILED` (`reason="conformance_contract_violation"`), `ErrorCode.REVISION_CONFLICT` (`reason="mounted_epoch_superseded"`), and `ErrorCode.LOOPBACK_ORIGIN_FORBIDDEN`.
3. **Fail-Closed Security Checks:**
   - Re-validate `WitnessVectorSpec` via `validate_witness_vector_pii()` (`_witness_prover.py`) in addition to Pydantic model validation so mutated/unvalidated dicts cannot smuggle PII or `<REDACTED>` strings.
   - Enforce `reject_symlinks_on_path_and_ancestors`, `OPENDV_WORKSPACE_ROOTS` confinement (`resolve_confined_path`), and `LOOPBACK_ORIGIN_FORBIDDEN` on every local registry/bundle route.
   - Keep `D16` module size strictly `< 5,000` `cl100k_base` tokens across every `.py` / `.ts` / `.tsx` file.

---

## 2. Cross-Layer Module Map

| Layer | Module(s) | Primary Responsibility |
| :--- | :--- | :--- |
| **L1 (`models/`)** | [`conformance.py`](../../../src/opendv/models/conformance.py), [`wire_dtos_conformance.py`](../../../src/opendv/models/wire_dtos_conformance.py), [`project_spi.py`](../../../src/opendv/models/project_spi.py) | `EnterpriseHubContractSpec`, `EnterpriseCrosswalkContractSpec`, `DomainOwnershipContractSpec`, `PublishedDomainContract`, `EnterpriseConformancePack`, `MountedEntityContractSpec`, `LogicalPortContractSpec`, `WitnessVectorSpec`, `ProofScopeEnum`, `ArtifactKind.CONFORMANCE_SNAPSHOT`, `ArtifactKind.MOUNTED_CONTRACT`. |
| **L2a (`grounding/`)** | [`_stage1_recall.py`](../../../src/opendv/grounding/structured/_stage1_recall.py), [`_conformance_recall.py`](../../../src/opendv/grounding/structured/_conformance_recall.py) | `build_conformance_knowledge_items()`, `rank_conformance_hub_candidates()` (`0.45 * bm25 + 0.35 * fibo + 0.20 * shape`), `recall_conformance_hits()`. |
| **L2a (`verifier/`)** | [`_v25_conf_rules.py`](../../../src/opendv/verifier/_v25_conf_rules.py), [`_v25_conf_mounts.py`](../../../src/opendv/verifier/_v25_conf_mounts.py), [`ports.py`](../../../src/opendv/verifier/ports.py), [`v2_5_gates.py`](../../../src/opendv/verifier/v2_5_gates.py) | `VerifierContext` federation fields, `verify_v1_conformance()` (`DV-CONF-002/003`), `verify_v5_conformance()` (`DV-CONF-001/004`), `mounted_hub_stubs_for_v1b()`, `validate_pit_bridges_with_mounts()`. |
| **L2a (`storage/`)** | [`_witness_prover.py`](../../../src/opendv/storage/prover/_witness_prover.py), [`_federation_compiler.py`](../../../src/opendv/storage/sql_compiler/_federation_compiler.py), [`_federation_dml.py`](../../../src/opendv/storage/sql_compiler/_federation_dml.py), [`_dbt_federation.py`](../../../src/opendv/storage/emitters/_dbt_federation.py), [`_estate_verify_sql.py`](../../../src/opendv/storage/emitters/_estate_verify_sql.py), [`_estate_verify_dbt.py`](../../../src/opendv/storage/emitters/_estate_verify_dbt.py), [`_readonly_sql_guard.py`](../../../src/opendv/storage/_readonly_sql_guard.py) | Offline `:memory:` DuckDB `WitnessVectorSpec` proofs (`scrub_prover_exception()`), `vw_port_*` view coalescing (`sat_*` + `sat_*_ext_vN`), `HUB_FEEDER` / `EXTERNAL_READ_ONLY` Hub splitting, `sal_*` crosswalk DML, `dbt` `source()` & feeder SQL, Step-7 Estate SQL/dbt test packs, and `validate_readonly_query_pack()`. |
| **L4 (`service/`)** | [`_app_service_conformance.py`](../../../src/opendv/service/_app_service_conformance.py), [`_guided_conformance.py`](../../../src/opendv/service/_guided_conformance.py), [`_conformance_registry_svc.py`](../../../src/opendv/service/workflows/_conformance_registry_svc.py), [`_conformance_registry_io.py`](../../../src/opendv/service/workflows/_conformance_registry_io.py), [`_conformance_registry_ops.py`](../../../src/opendv/service/workflows/_conformance_registry_ops.py), [`_conformance_mount_svc.py`](../../../src/opendv/service/workflows/_conformance_mount_svc.py), [`_conformance_explain.py`](../../../src/opendv/service/workflows/_conformance_explain.py), [`_grounding_conformance.py`](../../../src/opendv/service/workflows/_grounding_conformance.py), [`_vault_conformance.py`](../../../src/opendv/service/workflows/_vault_conformance.py), [`_storage_compile.py`](../../../src/opendv/service/workflows/_storage_compile.py) | Registry JCS IO/Merkle digest computation, copy-on-pin mount add/list/upgrade/diff, `ExplainScopeResp` dry-run estimator, Pattern-Family bulk Steward holds & jargon-checked `CONFORMANCE_FALLBACK_TEMPLATES`, and `duckdb_local` estate-test execution (`# shortcut:` note for emit-only remote adapters). |
| **L5 (`api/`, `cli/`, `web/`)** | [`_routes_conformance.py`](../../../src/opendv/api/_routes_conformance.py), [`_routes_vault_storage.py`](../../../src/opendv/api/_routes_vault_storage.py), [`_commands_registry.py`](../../../src/opendv/cli/_commands_registry.py), [`_mcp_surface_conformance.py`](../../../src/opendv/cli/_mcp_surface_conformance.py), `web/src/components/VaultZoneExplorerTab.tsx` | REST endpoints with loopback guards, `opendv registry` (`8` subcommands) + `opendv project mount` (`4` subcommands) + `opendv storage estate-tests`, `9` capability-gated MCP tools (`_mcp_surface_conformance.py`), and `:8420` `Mounted` / `UPSTREAM_WAVE_AVAILABLE` UI controls. |

---

## 3. Conformance Rules (`DV-CONF-001..004`), Witness Prover & SQL Guard

- **Gate `V1` (`verify_v1_conformance`):**
  - `DV-CONF-002`: Fails closed if an unmerged Hub shares a `concept_uri` with an active Enterprise Hub contract while claiming `TIER_1_GLOBAL_STANDARD` or `TIER_2_ENTERPRISE_SOR` (must use `TIER_3_LOCAL_SCOPED`).
  - `DV-CONF-003`: Fails closed if `mounted_contracts` or cross-project `BusinessRuleSatSpec` / `MartViewSpec` references bind raw `sat_*`/`mas_*`/`esat_*` tables directly instead of `vw_port_*` Logical Ports.
- **Gate `V5` (`verify_v5_conformance`):**
  - `DV-CONF-001`: Fails closed on Hub `LockedHubGrainSpec` / `BKCC` / canonical BK type mismatch against a matched `EnterpriseHubContractSpec`.
  - `DV-CONF-004`: Fails closed (translated to HTTP `409 REVISION_CONFLICT`, `reason="mounted_epoch_superseded"`) on breaking `vw_port_*` column removals, non-lossless `EVO-05` type shifts, or `contract_epoch` regressions.
- **Multi-Statement Read-Only SQL Pack Guard (`validate_readonly_query_pack`):**
  - Leaves single-statement `validate_readonly_query_sql()` unchanged for ad-hoc `storage query`.
  - Permits parameterized per-dialect session timeout/bytes-billed preamble statements matching `_is_allowed_pack_preamble()` (`1..300` s / `1..1_073_741_824` bytes / `1..300_000` ms) plus ClickHouse per-query `SETTINGS max_execution_time = <1..300>`, followed solely by read-only `SELECT` / `UNION` ASTs over allowlisted functions.

---

## 4. Local Verification & PR Checklist

```bash
# 1. Conformance verifier, witness prover, 11-target lowering, estate SQL, grounding, E2E & API/CLI suites
uv run pytest tests/verifier/test_conformance_rules.py \
  tests/verifier/test_conformance_mounts_and_logical_ports.py \
  tests/storage/test_witness_prover.py \
  tests/storage/test_11_target_mounted_feeder_and_estate_sql.py \
  tests/storage/test_readonly_query_pack_guard.py \
  tests/service/test_conformance_grounding_and_guided_cards.py \
  tests/service/test_conformance_registry_service.py \
  tests/service/test_federated_two_domain_z3_e2e.py \
  tests/api/test_conformance_api_and_cli.py \
  tests/docs/ -o addopts="" -q -rs

# 2. Architecture DAG, D16 (<5k tokens), doc-sync & contract parity
uv run pytest tests/architecture/ tests/docs/ -o addopts="" -q -rs
uv run python -m opendv.cli.export_contracts --check
uv run python scripts/check_error_codes.py --catalog schemas/v2/error-codes.json --baselines schemas/v2/baseline-digests.json --check-ast
uv run python scripts/generate_cli_reference.py --check

# 3. Lint & typecheck
uv run ruff check src tests scripts
uv run mypy src tests/helpers
```
