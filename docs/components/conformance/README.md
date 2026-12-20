# Open-DV Enterprise Conformance Component (`conformance` / Multi-Project Federation)

The **Enterprise Conformance Component** enables `20–200` independent domain teams to coordinate around shared Data Vault 2.0 business-identifier contracts (`100,000+` estate tables) without a central SaaS locking server or LLM-authored SQL (`OBJ-01`). It spans Layer 1 (`models/conformance.py`, `models/wire_dtos_conformance.py`), Layer 2 (`grounding/`, `verifier/_v25_conf_*.py`, `storage/`), Layer 4 (`service/workflows/_conformance_*.py`, `_vault_conformance.py`), and Layer 5 (`api/_routes_conformance.py`, `cli/_commands_registry.py`, `cli/_mcp_surface_conformance.py`, `web/`).

## System & Component Architecture

```mermaid
flowchart TB
    GIT["Git Enterprise Conformance Pack<br/>hubs/*.json · crosswalks/*.json · domains/*.json"] -->|"Read / Verify (OPENDV_WORKSPACE_ROOTS)"| L4["Layer 4: _conformance_registry_svc.py<br/>_conformance_mount_svc.py · _grounding_conformance.py"]
    UP["Sealed Upstream Bundle / Contract JSON<br/>(PublishedDomainContract)"] -->|"Copy-on-Pin (mount add/upgrade)"| L4
    L4 --> L2G["Layer 2a: grounding/_stage1_recall.py<br/>Top-5 Hub Ranking + Pattern-Family Bulk Holds"]
    L4 --> L2V["Layer 2a: verifier/_v25_conf_{rules,mounts}.py<br/>DV-CONF-001..004 (Gates V1 &amp; V5)"]
    L4 --> L2S["Layer 2a: storage/<br/>_witness_prover.py · _federation_compiler.py · _estate_verify_sql.py"]
    L2G &amp; L2V &amp; L2S --> L1["Layer 1: models/conformance.py<br/>EnterpriseHubContractSpec · MountedEntityContractSpec · LogicalPortContractSpec"]
```

- **Conflict-Free One-File-Per-Contract Git Layout:** Stores individual canonical RFC 8785 JCS files under `hubs/hub_<name>.json`, `crosswalks/sal_<name>.json`, and `domains/<project_id>.json` with per-contract `contract_epoch` integers and zero developer-edited shared `manifest.json` files. Directory Merkle digests and `git_commit_sha` are computed dynamically in Layer 4.
- **Copy-on-Pin `mounted_contracts` & `vw_port_*` Isolation:** Downstream consumers snapshot upstream `PublishedDomainContract`s into `project.sqlite` (`ArtifactKind.MOUNTED_CONTRACT = "core.mounted_contract"`), binding cross-project Zone-3 models strictly through typed `vw_port_<domain>_<entity>` adapter views (`DV-CONF-003`) that coalesce across `sat_*` and `sat_*_ext_vN`.
- **11-Target Authority Split & Step-7 Estate Verification SQL:** Core owners emit `CREATE TABLE hub_*` + Dual Zero-Keys; `EXTERNAL_READ_ONLY` consumers emit zero Hub DDL; `HUB_FEEDER` domains emit idempotent `<core_schema>.hub_*` feeder loads (`models/mounted_upstream/schema.yml` `{{ source(...) }}` in `dbt`; `00_mounted_stubs_local_only.sql` for `duckdb_local` proving only). Step 7 emits cost-fenced `SELECT`-only `verification/estate_verification_pack.sql` and `dbt` data tests across all `8` SQL dialects.

## Key Design Tradeoffs

| Decision | Choice Made | Tradeoff / Alternative Rejected |
| :--- | :--- | :--- |
| **Per-Contract JCS Files vs. Shared Manifest** | Store `hubs/*.json`, `crosswalks/*.json`, and `domains/*.json` independently with per-file `contract_epoch`. | Eliminates cross-team Git merge conflicts on a global manifest at the cost of dynamic directory hashing in Layer 4. |
| **Copy-on-Pin vs. Cross-Project SQLite Reads** | Vendor immutable `MountedEntityContractSpec` snapshots inside consumer `project.sqlite` (`core.mounted_contract`). | Preserves single-project lock isolation (`_registry.lock -> <id>.lock`) and offline `.opendv.zip` portability; upstream updates surface via `mount diff` / `mount upgrade`. |
| **`TIER_3_LOCAL_SCOPED -> sal_*` Quarantine** | Allow offline domains with unmerged candidate Hubs to seal locally as `TIER_3_LOCAL_SCOPED` and reconcile additively via `sal_*`. | Prevents central conformance bottlenecks while upholding `INV-04` (zero Raw Vault re-hashing). |
| **Local `duckdb_local` Audit Execution vs. Emit-Only Warehouses** | Execute `--execute-estate-tests` locally on `duckdb_local` only (`_storage_compile.py`); emit verifiable SQL/`dbt` packs for all remote dialects. | Keeps Layer-2 `storage/` free of cloud warehouse drivers (`snowflake`, `bigquery`, `databricks_uc`, etc.) while producing cost-fenced `SELECT`-only packs for CI/warehouse runners. |

## Component Documentation Suite (`REQ-DOC-01`)

| Document | Audience | Contents |
| :--- | :--- | :--- |
| **Component README** ([`README.md`](README.md)) | All | Federation architecture diagram, key tradeoffs, and navigation index (this file). |
| **User Guide** ([`user-guide.md`](user-guide.md)) | Operators & Domain Teams | Git registry initialization, `propose`/`publish`, `project mount {add,list,upgrade,diff}`, `vw_port_*` evolution, Step-7 Estate SQL packs, and error troubleshooting. |
| **Architecture Design** ([`enterprise-100k-table-scaling.md`](../../designs/enterprise-100k-table-scaling.md)) | Architects & Reviewers | Full `100,000+`-table hybrid scaling spec (`Phases 1A–1C`), conformance gates, 11-target lowering, security invariants, and `M1A–M1C` acceptance criteria. |
| **Contributor Guide** ([`contributor-guide.md`](contributor-guide.md)) | Maintainers & Agents | Cross-layer module map, `DV-CONF-001..004` verifier rules, `WitnessVectorSpec` PII/AST guards, `D16` split structure, and PR verification checklist. |
| **External Agent Skill** ([`../../../.agents/skills/opendv-conformance/SKILL.md`](../../../.agents/skills/opendv-conformance/SKILL.md)) | External Coding Agents | Step-by-step protocol for `registry`, `project mount`, `--explain-scope`, Estate SQL packs, and conformance MCP tools. |
