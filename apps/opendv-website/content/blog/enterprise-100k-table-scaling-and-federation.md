# Scaling Open-DV to 100,000+ Tables: Merkle Storage, Delta Waves & Federated Conformance

Up through `v2.3.0`, Open-DV proved that an autonomous, neuro-symbolic engine could model, verify, and compile a Data Vault 2.0 warehouse without letting an LLM write a single line of SQL (`OBJ-01`). For a 10- to 200-table project, everything ran effortlessly on a laptop.

Push that same single-project architecture toward an enterprise estate—**5,000 tables in a single domain, or 100,000+ tables spread across dozens of teams**—and five ceilings appear immediately: monolithic JSON blobs bloat SQLite and exhaust RAM on export; repeated audit columns collapse LSH clustering into quadratic blowups; unpaced LLM calls and full-vault rebuilds stall on transient `HTTP 429` errors; a single `:memory:` DuckDB instance cannot materialize 100k tables at once; and isolated single projects cannot share conformed Hubs without stepping on each other's Git branches.

**Open-DV `v2.4.0`** removes all five ceilings across three coordinated phases (`1A`, `1B`, `1C`) while keeping all 15 Data Vault 2.0 invariants intact—and **requiring zero extra setup for small `<= 50`-table projects**. *(See the [v2.4.0 Changelog](/blog/v2-4-0-release/) and [Current System Architecture](/blog/architecture/).)*

![Open-DV Then (v2.3.0) vs Now (v2.4.0) 100k-Table Architecture](/images/blog/enterprise-100k-table-scaling-and-federation/then-vs-now-100k-architecture.svg "Side-by-side comparison of Open-DV v2.3.0 single-project ceilings versus v2.4.0 federated enterprise architecture across five subsystems.")

---

## 1. What Changed: Then (`v2.3.0`) vs. Now (`v2.4.0`)

Rather than stuffing 100,000 tables into one giant SQLite file and one giant prompt, `v2.4.0` combines **bounded single-domain scaling** (up to ~`5,000` tables per project) with **Git-native multi-project federation** across domains and downstream Zone-3 Business Vaults:

| Subsystem | Then (`v2.3.0`) | Now (`v2.4.0`) | User Impact |
| :--- | :--- | :--- | :--- |
| **Storage & Bundles** | Monolithic JSON blobs in `project.sqlite`; `250 MiB` in-memory `.opendv.zip` cap | Content-addressed Merkle JCS `entity_blobs` (`7` project / `9` runtime tables); 2-pass streaming `.jsonl` `.opendv.zip` (`1 GiB` ceiling, `<= 32 MiB` heap) | Multi-wave storage grows `O(Δ)` instead of rewriting the whole vault; millisecond `EXCEPT` wave diffs. |
| **Stage-1 Profiling & Clustering** | Serial `30s` profiler; `O(B²)` LSH collisions & `O(V³)` component splitting | Resumable metadata-first profiler (`ProvingRowStorePort`); indexed `capped_set` containment; `O(V + E)` super-node & IDF graph partitioning | `5,000` tables (`~100k` cols) cluster + check containment in `< 5s` with `< 1 GiB` profiler RSS. |
| **Stage-3 Synthesis & Critics** | Single-phase shards, unpaced LLM calls, `250`-frame SSE cap, full rebuilds | Conditional `Stage 3A -> Stage 3B` Steiner Z3 pass; runner semaphores (`<= 12` SDK / `<= 3` CLI) + `HTTP 429` backoff; `ShardSynthesisCachePort`; Wave-`N+1` dirty-cone overlays | A `50`-table Wave-2 update reuses `> 90%` of clean Wave-1 shards; failed shards resume individually; `--explain-scope` previews token cost first. |
| **Gate V6 Verification** | Single monolithic `:memory:` DuckDB run over concatenated full SQL | God-Hub-split `<= 200`-table (`1 GiB`) `:memory:` DuckDB micro-batches + in-memory `SqlAstVerifier` cache + cost-fenced Step-7 Estate SQL packs | Deterministic proof stays bounded on laptops/CI; cross-domain hash parity runs offline via synthetic Witness Vectors. |
| **Multi-Team & `:8420` UI** | Isolated single projects; flat full-graph canvas (`105` CLI / `111` API ops) | Conflict-free Git Conformance Packs (`opendv registry`), copy-on-pin `mounted_contracts`, `vw_port_*` views, `<= 150`-node LOD canvas (`119` CLI / `125` API / `53` MCP) | Teams ship disjoint PRs with zero duplicate Hub DDL; large canvases stay responsive with lazy 1-hop expansion. |

---

## 2. Walkthrough A: Scaling One Domain Vault to 5,000 Tables & `O(Δ)` Waves

Think of a single enterprise domain—say, a `5,000`-table operational ERP with `~100,000` columns. Here is how `v2.4.0` moves it from Wave 1 onboarding through a `50`-table Wave-2 change without choking memory, rate limits, or budget:

![Single-Domain 5,000-Table Scaling: Wave-1 Pipeline and Wave-2 Merkle Delta Overlay](/images/blog/enterprise-100k-table-scaling-and-federation/stage3-merkle-delta-and-micro-v6.svg "Two-lane walkthrough tracing Wave-1 greenfield 5,000-table scaling and Wave-2 50-table Merkle delta overlay reusing over 90 percent of clean shards.")

### Wave 1 Greenfield (Bounded Memory & Concurrency)
1. **Metadata-First Resumable Profiling:** Instead of loading every table row into RAM under one global timeout, the profiler pulls bulk catalog headers first (supporting `--select-pattern`, `--exclude-pattern`, and `--tables-manifest` globs), samples with bounded workers, and streams proving rows to ACL-hardened disk via Layer-1 `ProvingRowStorePort` (`< 1 GiB` RSS, checkpointed per table).
2. **`O(V + E)` Super-Node & IDF Clustering:** DV2/audit technical columns (`hk_*`, `load_dts`, `rec_src`, `created_at`, `updated_at`, `tenant_id`) and dense columns (`DF > max(10, 0.15 * N)`, relaxed to `0.60` on `< 50`-group estates) are stripped before MinHash so repeated metadata never causes quadratic LSH collisions. High-in-degree articulation tables and Registry-matched Hubs are extracted as **Anchor Hubs**, letting leaf clusters stay cleanly bounded (`10..25` tables/cluster).
3. **2-Phase `Stage 3A -> 3B` Synthesis & Pacing:** Anchor Hubs are frozen first so leaf `Stage 3A` (Zone 1/2) shards synthesize in parallel behind bounded runner semaphores (`<= 12` concurrent SDK turns, `<= 3` CLI subprocesses) and `HTTP 429` exponential backoff. Completed shards persist in `shard_synthesis_cache`: if shard `#412` hits a transient rate limit, only shard `#412` retries. Static Markdown guidance precedes per-cluster JSON to boost SDK KV prefix caching, and milestone SSE transitions emit uncapped alongside `1s / 10-shard` coalesced shard updates.
   - **Conditional `Stage 3B`:** Raw columns and `100,000` `column_triage` entries are stripped into a compact Certified Z2 Entity Skeleton (`~20x` smaller prompts), running Steiner-sharded (`<= 40` Z2 entities/turn) Zone-3 synthesis *only* when `mounted_contracts`, `CompetencyQuestionSpec`s, or Zone-3 rules/PITs/Bridges exist. Single-turn unsharded runs (`<= 40` tables and `<= 150` columns) skip `Stage 3B` automatically.
4. **Partitioned Critics & God-Hub-Split Micro-Batched V6:** Gates `V7` (inside the CEGAR loop) and `V8` (during `_finalize()`) run sequentially across gates and in parallel across entity partitions within each gate, reducing `V8` verdicts via `_CLASSIFICATION_RANK` and `min(score)`. Gate `V6` then slices `CertifiedVaultIR` into ephemeral `<= 200`-table (`1 GiB`) `:memory:` DuckDB micro-batches *before* compiling SQL—automatically splitting `> 200`-table God-Hub stars into `Z1 -> Z2` hash-parity batches (`INV-05`) plus rule/CQ-pruned `Z2 -> Z3 -> Z4 + CQ` batches while caching unchanged SQL AST verdicts in memory.

### Wave 2 Incremental Evolution (`50` Changed Tables on `5,000`)
When `50` new or altered tables arrive in Wave 2, Open-DV avoids rebuilding the entire vault:
- **Dry-Run Scope Check (`--explain-scope`):** Run `opendv vault build --project <id> --explain-scope` (or `POST /api/v1/projects/{project_id}/vault/explain-scope`) to preview dirty tables, carried-forward entities, invalidated Zone-3 dependents, estimated shards, and estimated tokens *before* spending LLM budget.
- **Merkle `EXCEPT` Diff & Dirty-Cone Overlay:** SQL `EXCEPT` over `entity_lookup` flags changed leaves in milliseconds. Only the `50` dirty tables and their transitive `Z2 -> Z3 -> Z4` cone are synthesized and passed through `run_l1_codemods()`. `overlay_delta_onto_prior_ir()` splices clean Wave-1 entities (`> 90%` reuse), `column_triage`, and Iceberg `field_id` high-water marks back in, runs `DELTA_SUBGRAPH` V6 proving, writes only changed `entity_blobs` (`O(Δ)`), and emits additive `V002` migrations. *(Pass `--full-rebuild` whenever you explicitly want a clean-slate run.)*

---

## 3. Walkthrough B: Federating 100,000+ Tables Across Autonomous Teams

To reach **100,000+ tables**, enterprises rarely model everything inside one project—they mirror domain ownership (for example, `Equities`, `FixedIncome`, and a downstream Zone-3 consumer `AssetRisk_BV`). `v2.4.0` makes that multi-team topology first-class without a central SaaS server or cross-project database locks:

![Enterprise Conformance Federation, Copy-on-Pin Mounts and Logical Port Views](/images/blog/enterprise-100k-table-scaling-and-federation/federated-conformance-and-logical-ports.svg "Multi-team federation walkthrough using a conflict-free Git Conformance Pack, HUB_FEEDER vs TIER_3_LOCAL_SCOPED reconciliation, copy-on-pin mounted_contracts, vw_port_* Logical Port views, offline Witness Vector proofs, and Step-7 Estate SQL packs.")

1. **Conflict-Free One-File-Per-Contract Git Registry (`opendv registry`):** Shared contracts live in a local Git directory (`--registry-path`, confined to `OPENDV_WORKSPACE_ROOTS`) as individual canonical JCS files: `registry/hubs/hub_<name>.json`, `registry/crosswalks/sal_<name>.json`, and `registry/domains/<project_id>.json`. There is **no developer-edited shared `manifest.json`**—each contract carries its own monotonic `contract_epoch`, so disjoint domain PRs never collide on merge.
2. **Independent Domain Modes (`HUB_FEEDER` vs. `TIER_3_LOCAL_SCOPED`):**
   - **Equities (`HUB_FEEDER`):** Maps `(isin, mic)` directly onto the conformed `hub_instrument` grain (checked by Gate `V5` / `DV-CONF-001`) and emits only idempotent feeder loads (`hub_instrument__feeder_equities.sql`)—never a duplicate `CREATE TABLE hub_instrument`.
   - **FixedIncome (Offline `TIER_3` -> `sal_*`):** Teams working offline can still seal immediately under `TIER_3_LOCAL_SCOPED` (`hub_fixedincome_bond`), then reconcile additively later via a `sal_instrument` crosswalk (`EnterpriseCrosswalkContractSpec`) with zero Raw Vault re-hashing (`INV-04`).
3. **Copy-on-Pin Mounting & Backward-Compatible `vw_port_*` Views (`opendv project mount`):** Downstream consumers like `AssetRisk_BV` copy immutable `PublishedDomainContract` snapshots (`core.mounted_contract`) directly into their own `project.sqlite`—they **never** open a sibling project's database. Cross-project `bv_sat_*` and mart rules are forbidden from binding raw `sat_*` tables directly (`DV-CONF-003`); they read typed `vw_port_<domain>_<entity>` adapter views coalescing across `sat_*` and `sat_*_ext_vN`. Additive upstream column splits (`EVO-01`/`EVO-04`/`EVO-06`) stay transparent to consumers, while breaking port removals or incompatible `EVO-05` type shifts fail closed (`409 REVISION_CONFLICT`, `reason="mounted_epoch_superseded"`).
4. **Offline Witness Vectors & Cost-Fenced Estate Verification Packs:** Every shared Hub contract embeds `3–5` synthetic, **PII-free** `WitnessVectorSpec` tuples (validated by `detect_pii_in_value()` and `REDACTED_LEAK_RE`). Inside `:memory:` DuckDB, `_witness_prover.py` compiles the upstream `Z1` `HashRecipeSpec` over those tuples to prove bit-exact `Algorithm A.5` hash-join compatibility with zero production rows in Git. At Step 7, `--include-estate-tests` emits cost-fenced, `SELECT`-only `verification/estate_verification_pack.sql` across all targets (plus `verification/estate_schema_tests.yml` for `--target dbt`) validated by `validate_readonly_query_pack()`.

> **Current Execution Scope:** `--execute-estate-tests` executes read-only estate SQL locally against `duckdb_local` and records `proof_scope = "ESTATE_WAREHOUSE_PUSHDOWN"` alongside `estate_sql_pack_sha256`. Remote cloud targets (`databricks_uc`, `snowflake`, `bigquery`, etc.) are **emit-only** so your warehouse CI runner executes the verified SQL pack directly under your existing credentials.

---

## 4. Five Key Design Considerations & Tradeoffs

Every architectural choice in `v2.4.0` optimized for **simplicity, zero lock-in, and pre-GA cleanliness** over speculative infrastructure:

1. **Federated `<= 5,000`-table domain vaults beat one 100k-table monolith.** Real enterprises align schemas with team boundaries (Conway's Law). Keeping each project bounded lets teams run autonomous waves, avoid single-writer SQLite contention, and keep local laptops capable of proving every domain change.
2. **In-place Merkle JCS (`USER_VERSION = 1`) beats dual-format migration shims.** Because Open-DV is pre-GA with zero external customer databases in production, maintaining legacy monolithic-JSON + Merkle dual paths would add permanent complexity for zero users. Pre-`2.4.0` dev databases fail closed with an explicit reset message.
3. **Copy-on-pin contracts + `vw_port_*` views beat live cross-project joins.** Copying upstream contract snapshots preserves deterministic `.opendv.zip` portability and prevents silent schema drift. Routing consumers through `vw_port_*` absorbs everyday `sat_*_ext_vN` widening without waking up downstream teams.
4. **Synthetic PII-free Witness Vectors + Step-7 SQL packs beat cloud drivers in Layer 2.** Keeping `snowflake-connector-python`, `bigquery`, and `psycopg` out of `src/opendv/storage/` preserves Open-DV's zero-driver Layer-2 isolation, `OBJ-01` (zero LLM SQL), and `FR-INT-02` (zero raw PII egress to Git or LLMs).
5. **Zero-config Day-1 preservation stays mandatory.** Enterprise machinery activates only when table/entity counts or mounts justify it. Below `<= 40`–`50` tables (`<= 150` entities), Open-DV skips sharding, skips `Stage 3B`, skips Hub-Star LOD collapse, and needs no Git conformance registry—so getting started feels just as simple as `v2.0.0`.

---

## 5. Upgrade Note & What's Next

- **Pre-GA Workspace Reset:** If you have a local development `.opendv/projects/<id>/project.sqlite` created before `v2.4.0`, opening it will return `INTERNAL_SERVER_ERROR` (`reason="legacy_sqlite_schema_reset_required"`). Start from a fresh workspace or re-initialize your demo project.
- **Try It & Explore Further:**
  - Read the [v2.4.0 Release Changelog](/blog/v2-4-0-release/) for the complete phase-by-phase breakdown and fixed issues.
  - Review [Lock-In Constraints, 6-Pillar Model Scoring & Horizon V8](/blog/vault-lock-in-constraints-and-scoring/) and [Multi-Stage Reasoning End-to-End](/blog/end-to-end-reasoning-across-stages/) to see how pre-seal governance complements the new scaling engine.
  - Horizon phases tracked for post-GA (`2A–2C`): multi-team `:8420` Federation UI, 100k-table estate cartography FTS5 studio, static CI federated atlas, and remote warehouse pushdown execution adapters.
