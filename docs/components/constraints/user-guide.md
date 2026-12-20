# Open-DV Constraints Component User Guide (`src/opendv/constraints/`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Spec:** [`../../designs/vault-constraints-and-scoring-components.md`](../../designs/vault-constraints-and-scoring-components.md) · **External Agent Skill:** [`../../../.agents/skills/opendv-constraints/SKILL.md`](../../../.agents/skills/opendv-constraints/SKILL.md)

The **Constraints Component** (`src/opendv/constraints/`) audits Data Vault 2.0 models for structural vulnerabilities, key tier misconfigurations, link arity expansion risks, bitemporality gaps, and precision truncations before sealing.

---

## 1. Running Constraint Audits via CLI & MCP

Inspect the static rule catalog, domains, and blast-radius tiers:

```bash
uv run opendv --json constraints spec
```

Execute stateless lock-in surface analysis on an intermediate representation JSON (optional `--profile`, `--ontology`, `--locks`):

```bash
uv run opendv --json constraints analyze --ir vault_ir.json --severity HIGH --limit 50 --offset 0
```

Or scan a managed project workspace (supports `--wave`, `--kind`, `--entity`, `--q`, `--include-commitments`/`--no-commitments`, `--limit`, `--offset`):

```bash
uv run opendv --json constraints analyze --project am_demo --domain HUB_IDENTITY_KEYS
```

### Managed & Stateless MCP Modes
- **Stateless MCP (`--profile analysis --capability read_only --allow-root <dir>`):** Exposes 3 read-only tools (`constraints_analyze`, `score_evaluate`, `simulate_patch_plan`); forbids `--project`, `--allow-unredacted`, `--max-inline-bytes`, and `--spill-dir`.
- **Managed MCP (`--profile project --project <id>` / `--profile all --project <id>`):** Exposes `vault_constraints` (managed project inspection).

---

## 2. The 13 Core Constraint Rules (`CON-*`) & Blast Radius Tiers

The 4 Blast Radius tiers comprise `IRREVERSIBLE_REKEY`, `NEW_STRUCTURE_REQUIRED`, `DOWNSTREAM_QUERY_DEBT`, and `ADDITIVE_MITIGABLE`.

| Rule ID | Domain | Defect Family | Blast Radius | Severity | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `CON-HUB-001` | `HUB_IDENTITY_KEYS` | `HUB_KEY_TIER` | `IRREVERSIBLE_REKEY` | `HIGH` | Surrogate or non-global standard business keys in Hub. |
| `CON-HUB-002` | `HUB_IDENTITY_KEYS` | `DEMOTED_NATURAL_KEY` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` | External standard keys in Satellite without Hub promotion. |
| `CON-HUB-003` | `HUB_IDENTITY_KEYS` | `WEAK_DEPENDENT_HUB` | `IRREVERSIBLE_REKEY` | `HIGH` | Dependent sequence Hub modeled without composite parent. |
| `CON-LNK-001` | `LINK_GRAIN_RELATIONSHIPS` | `LINK_ARITY` | `NEW_STRUCTURE_REQUIRED` | `HIGH` | Link with `>= 5` participants. |
| `CON-LNK-002` | `LINK_GRAIN_RELATIONSHIPS` | `TRANSACTIONAL_LINK_MUTABILITY` | `NEW_STRUCTURE_REQUIRED` | `HIGH` | Mutable `t_lnk_*` (or mutable-state `TRANSACTIONAL` Link) and immutable-event `STANDARD` Links missing `t_lnk_*`. |
| `CON-LNK-003` | `LINK_GRAIN_RELATIONSHIPS` | `OPTIONAL_LINK_ZERO_KEY_RISK` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` | Nullable link participant risking zero-key splits. |
| `CON-LNK-004` | `LINK_GRAIN_RELATIONSHIPS` | `SAL_TEMPORAL_GAP` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` | Same-As Link (`sal_*`) with zero attached Satellites. |
| `CON-SAT-001` | `SATELLITE_GRANULARITY_HISTORY` | `SINGLE_ACTIVE_SAT` | `NEW_STRUCTURE_REQUIRED` | `HIGH` | Standard Sat without child keys showing multi-active patterns. |
| `CON-SAT-002` | `SATELLITE_GRANULARITY_HISTORY` | `FAT_OR_MIXED_VELOCITY_SAT` | `ADDITIVE_MITIGABLE` | `MEDIUM` | Multi-source, wide Sat (`>= 25` attributes on `STANDARD`/`PII`/`MAS`/`EXT`), or mixed-velocity `STANDARD` Sats. |
| `CON-SAT-003` | `SATELLITE_GRANULARITY_HISTORY` | `BITEMPORAL_GAP` | `ADDITIVE_MITIGABLE` | `MEDIUM` | `RISK` when a `STANDARD` Sat carries validity signals without `is_bitemporal`/`applied_dts_col` (`COMMITMENT` otherwise), plus timeline `STANDARD` Links lacking `esat_*`. |
| `CON-SAT-004` | `SATELLITE_GRANULARITY_HISTORY` | `QUERY_FANOUT_NO_PIT` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` | Hub with `>= 3` non-`MAS` Satellites (without `child_dependent_keys`) and no `PIT`, or `information_marts` joining `>= 4` entities / `>= 2` non-`MAS` Satellites without a `PIT`. |
| `CON-TYP-001` | `HASHING_SENTINELS_TYPES` | `NUMERIC_PRECISION` | `ADDITIVE_MITIGABLE` | `LOW` | Numeric attribute typed `INT32` or `DecimalType(precision < 18)`. |
| `CON-TYP-002` | `HASHING_SENTINELS_TYPES` | `CLOSED_ENUM` | `ADDITIVE_MITIGABLE` | `INFO` | Reference table fixed codes inventory. |

---

## 3. Evolution Guarantees (`EVO-01..08`)

Managed via `evo_guarantees.py`, ensuring additive Wave-2+ schema evolution without breaking primary keys, surrogate hashes, or historical lineage:
1. **`EVO-01` (Add New Source Columns to New Satellite):** Routes additive attributes to companion/new Satellite without altering existing Hubs.
2. **`EVO-02` (Attach New Source Feeds via Multi-Source Links):** Links new source Systems to locked Hubs while keeping prior feeds untouched.
3. **`EVO-03` (Version Descriptive History Without Overwrites):** Tracks attribute changes via insert-only Satellites and load_dts.
4. **`EVO-04` (Add New Business Entities & Relationships):** Appends new Hubs and Links alongside locked entities with zero schema break.
5. **`EVO-05` (Isolate PII Separately for Erasure & Masking):** Segregates regulated columns into sat_*_pii for selective purge or masking.
6. **`EVO-06` (Split Widening Satellites Across Companion Epochs):** Allocates new sat_ext companion tables while freezing prior hash diffs.
7. **`EVO-07` (Rebuild PIT & Bridge Query Accelerator Views):** Recomputes Zone Z3 PIT/Bridge indexes from immutable Zone Z2 base tables.
8. **`EVO-08` (Refresh Zone Z4 Information Mart Views):** Projects updated Current & Bitemporal views without migrating historical tables.
