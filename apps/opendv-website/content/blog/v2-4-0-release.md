# Open-DV v2.4.0 Changelog

**Released:** `2026-12-20` · Enterprise 100k-Table Scaling & Conformance Federation: Content-Addressed Merkle JCS Persistence & `1 GiB` Streaming `.opendv.zip` Archives (`Phase 1A`), `5,000`-Table Single-Domain Scaling with Conditional `Stage 3A -> 3B` & Dirty-Cone Wave Overlays (`Phase 1B`), Conflict-Free Git Conformance Packs with Copy-on-Pin `mounted_contracts`, `vw_port_*` Logical Port Views & Cost-Fenced Estate SQL Packs (`Phase 1C`), plus `:8420` Level-of-Detail (`<= 150`-node) Canvas Virtualization.

```bash
pip install -U open-dv-py && opendv serve
# Or with uv:
uv tool upgrade open-dv-py
```

## Added

- **Phase 1A — In-Place Merkle JCS Persistence & Streaming `.opendv.zip` (`df7a2548`):** Replaces monolithic JSON blobs in `project.sqlite` with content-addressed `entity_blobs` and `entity_lookup` (`7` project tables, `USER_VERSION = 1`), enabling `O(Δ)` multi-wave storage and millisecond SQL `EXCEPT` wave diffs. Adds `ir_sha256` lightweight snapshots inside `.runtime/runtime.sqlite` (`RUNTIME_USER_VERSION = 6`, `9` tables adding `shard_synthesis_cache`, `27` `RuntimeCoordinationStore` SPI methods), `25` `ArtifactKind`s (`core.conformance_snapshot`, `core.mounted_contract`), `O(1)` `max_run_event_seq()` event tails, and 2-pass `O(1)`-RAM streaming `.jsonl` `.opendv.zip` archives (`<= 32 MiB` Python heap, `<= 64` shards, `1024 MiB` streamed ceiling, keeping `250 MiB` Office XML zip-bomb guards intact).
- **Phase 1B — 5,000-Table Single-Domain Scaling & Incremental Delta Waves (`cfcbeccb`):** Adds resumable metadata-first profiling (`--select-pattern`, `--exclude-pattern`, `--tables-manifest`, `ProvingRowStorePort`), indexed `capped_set` FK containment, and `O(V + E)` super-node / IDF clustering (`src/opendv/sources/_clustering_supernode.py`). Splits Stage 3 into `Stage 3A` (Z1/Z2) and conditional Steiner-sharded `Stage 3B` (Z3, `<= 40` Z2 entity skeleton), adds runner semaphores (`<= 12` SDK / `<= 3` CLI) + `HTTP 429` adaptive backoff + `ShardSynthesisCachePort`, adds Wave-`N+1` dirty-cone overlays (`DeltaSynthesisPlan`, `--explain-scope`, `--full-rebuild`), partitions V7/V8 critics within each gate, slices Gate V6 into God-Hub-split `<= 200`-table (`1 GiB`) `:memory:` DuckDB micro-batches with in-memory `SqlAstVerifier` caching, streams sharded `dbt` files, and adds `:8420` `<= 150`-node Hub-Star LOD virtualization + paginated `ColumnAccountabilityResp`.
- **Phase 1C — Enterprise Conformance Federation & 11-Target Lowering (`7c0ea772`):** Introduces conflict-free one-file-per-contract Git Conformance Packs (`opendv registry {init, status, verify, list, publish, propose, snapshot, diff}`) with per-contract `contract_epoch` and PII-free synthetic `WitnessVectorSpec` offline `Algorithm A.5` proving (`_witness_prover.py`). Adds copy-on-pin `mounted_contracts` (`opendv project mount {add, list, upgrade, diff}`), `DV-CONF-001..004` symbolic gates, `EXTERNAL_READ_ONLY` vs. `HUB_FEEDER` Hub DDL splitting, `TIER_3_LOCAL_SCOPED -> sal_*` crosswalks, backward-compatible `vw_port_*` adapter views, cost-fenced Step-7 `verification/estate_verification_pack.sql` + `dbt` `verification/estate_schema_tests.yml` (`--include-estate-tests`, `--execute-estate-tests` locally on `duckdb_local`), bundled `opendv-conformance` public skill (`8` skills total, plus updated `opendv-copilot`, `opendv-modeling`, and `open-dv-workflow`), and full surface parity (`119` CLI subcommands across `17` entries including `opendv project runs`, `125` OpenAPI operations, `53` unique stdio MCP tools, `36` closed `ErrorCode`s).

## Changed (Pre-GA Breaking)

- **In-Place Merkle `project.sqlite` Schema (`USER_VERSION = 1`):** Because Open-DV is pre-GA with zero dual-format migration shims, opening a legacy pre-`2.4.0` local development `project.sqlite` database missing `entity_blobs` fails closed with `INTERNAL_SERVER_ERROR` (`reason="legacy_sqlite_schema_reset_required"`). Reset or re-import into a fresh workspace.

## Fixed

- **MCP `artifact_put` on `core.modeling_decision` (`25e9a8f8`):** Mapped `ArtifactKind.MODELING_DECISION` to `ProjectModelingDecision` in `src/opendv/cli/_mcp_surface_project.py` so `--capability steward_full` writes validate cleanly instead of raising `KeyError`.
- **Workbench Diagram & Active Doc Parity (`25e9a8f8`):** Updated `web/src/components/GuideDiagrams.tsx` (`100 -> 118 cmds`, now `119 cmds`) and aligned active design and component docs across all 7 component suites following a 46-doc drift audit.
- **Post-Audit CLI, Harness, Verifier & Tutorial Polish:** Added `opendv project runs`, `opendv vault decisions revise --title`, `ontology glossary --action show`, and `--json` stdout log suppression; hardened billing-error detection, secondary critic circuit breakers/fallbacks, revert waiver & `V8` verdict guards, enum/PII heuristics, ESAT strict-subset micro-batching, orphaned Step-6 checkpoint reconciliation, and Workbench UI labels; refreshed `tut-09-copilot-real-screen` with Antigravity CLI (`agy v1.6.1`, Gemini Helium High) on Olist CC0 (`https://youtu.be/XxZgInVZDkQ`) and overhauled all `8` bundled skills.

## Related References

- [Scaling Open-DV to 100,000+ Tables: Merkle Storage, Delta Waves & Federated Conformance](/blog/enterprise-100k-table-scaling-and-federation/)
- [Open-DV v2.3.0 Changelog](/blog/v2-3-0-release/)
- [Open-DV Current System Architecture](/blog/architecture/)
