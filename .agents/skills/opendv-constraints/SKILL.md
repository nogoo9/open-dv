---
name: opendv-constraints
description: >-
  Pre-seal Data Vault 2.0 Lock-In & Constraints analysis for external coding
  agents and CI/CD pipelines: inspect constraints specs via opendv constraints
  spec, analyze fragility surfaces and rules across 13 rules (CON-HUB-001..003,
  CON-LNK-001..004, CON-SAT-001..004, CON-TYP-001..002) and evolutions
  (EVO-01..08) in stateless --ir or managed --project CLI/MCP modes, and query
  MCP analysis tools (constraints_analyze, vault_constraints) with advisory
  non-blocking guarantees.
---

# Open-DV Constraints & Lock-In Skill (`opendv constraints`)

Use this skill to analyze Data Vault 2.0 model fragility, pre-seal structural constraints, and evolution rules across `src/opendv/constraints/` without mutating deployed keys or violating architectural invariants.

> **CLI Flag Contract:** Use only flags declared in `schemas/v2/cli-spec.json`. Note that `--json` is a global flag placed before subcommands (`uv run opendv --json constraints ...`). Mode 1 (`--ir`) evaluates stateless JSON intermediate representations, while Mode 2 (`--project`) analyzes managed SQLite vaults.

---

## Step 1: Inspect Constraints Schema & Specs (`constraints spec`)

Always retrieve live Layer-1 JSON Schemas (`ConstraintsSpecResp`: `schema_version`, `domains`, `rules`, `evo_catalog`) and minimal payload examples before authoring or querying constraint analysis payloads:

```bash
uv run opendv --json constraints spec
```

---

## Step 2: Analyze Fragility Surface & Rules (`constraints analyze`)

Run static analysis against an IR or managed project to detect high-risk structural defects, surrogate key traps, unmanaged links, or precision gaps:

```bash
uv run opendv --json constraints analyze --ir path/to/vault_ir.json --severity HIGH --limit 50
```

### Supported Flags
- `--ir <path>`: Stateless Vault IR JSON path.
- `--project <id>`: Managed Open-DV project identifier.
- `--profile <path>`: Source profile data file.
- `--ontology <path>`: Domain ontology specification.
- `--locks <path>`: Evolution locks specification.
- `--wave <id>`: Target evolution wave identifier (`str`).
- `--kind <str>`: Filter by constraint kind (`RISK` | `COMMITMENT`).
- `--domain <str>`: Filter by domain group (`HUB_IDENTITY_KEYS`, `LINK_GRAIN_RELATIONSHIPS`, `SATELLITE_GRANULARITY_HISTORY`, `HASHING_SENTINELS_TYPES`).
- `--severity <str>`: Filter by exact severity (`BLOCKER`, `HIGH`, `MEDIUM`, `LOW`, `INFO`).
- `--entity <str>`: Filter by target entity name.
- `--q <str>`: Full-text search query over finding messages.
- `--include-commitments` / `--no-commitments`: Toggle neutral commitment rules (default `True`).
- `--limit <int>`: Max results to return (`default 50`, `max 200`).
- `--offset <int>`: Pagination offset.

---

## Step 3: Core 13-Rule Catalog & Evolutions (`EVO-01..08`)

The constraint engine (`src/opendv/constraints/`) evaluates 13 strict rules in `O(N log N)` time over `VaultSignalIndex`:

| Rule ID | Domain | Defect Family | Blast Radius | Severity |
| :--- | :--- | :--- | :--- | :--- |
| `CON-HUB-001` | `HUB_IDENTITY_KEYS` | `HUB_KEY_TIER` | `IRREVERSIBLE_REKEY` | `HIGH` |
| `CON-HUB-002` | `HUB_IDENTITY_KEYS` | `DEMOTED_NATURAL_KEY` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` |
| `CON-HUB-003` | `HUB_IDENTITY_KEYS` | `WEAK_DEPENDENT_HUB` | `IRREVERSIBLE_REKEY` | `HIGH` |
| `CON-LNK-001` | `LINK_GRAIN_RELATIONSHIPS` | `LINK_ARITY` | `NEW_STRUCTURE_REQUIRED` | `HIGH` |
| `CON-LNK-002` | `LINK_GRAIN_RELATIONSHIPS` | `TRANSACTIONAL_LINK_MUTABILITY` | `NEW_STRUCTURE_REQUIRED` | `HIGH` |
| `CON-LNK-003` | `LINK_GRAIN_RELATIONSHIPS` | `OPTIONAL_LINK_ZERO_KEY_RISK` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` |
| `CON-LNK-004` | `LINK_GRAIN_RELATIONSHIPS` | `SAL_TEMPORAL_GAP` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` |
| `CON-SAT-001` | `SATELLITE_GRANULARITY_HISTORY` | `SINGLE_ACTIVE_SAT` | `NEW_STRUCTURE_REQUIRED` | `HIGH` |
| `CON-SAT-002` | `SATELLITE_GRANULARITY_HISTORY` | `FAT_OR_MIXED_VELOCITY_SAT` | `ADDITIVE_MITIGABLE` | `MEDIUM` |
| `CON-SAT-003` | `SATELLITE_GRANULARITY_HISTORY` | `BITEMPORAL_GAP` | `ADDITIVE_MITIGABLE` | `MEDIUM` |
| `CON-SAT-004` | `SATELLITE_GRANULARITY_HISTORY` | `QUERY_FANOUT_NO_PIT` | `DOWNSTREAM_QUERY_DEBT` | `MEDIUM` |
| `CON-TYP-001` | `HASHING_SENTINELS_TYPES` | `NUMERIC_PRECISION` | `ADDITIVE_MITIGABLE` | `LOW` |
| `CON-TYP-002` | `HASHING_SENTINELS_TYPES` | `CLOSED_ENUM` | `ADDITIVE_MITIGABLE` | `INFO` |

### Evolution Guarantees (`EVO-01..08`)
Managed via `evo_guarantees.py`, ensuring additive Wave-2+ schema evolution without breaking primary keys, surrogate hashes, or historical lineage, while `horizon_v8.py` manages V8 JCS digest matching.

---

## Step 4: MCP Tool Integration

- **Stateless MCP (`--profile analysis --allow-root <dir>`):** Exposes `constraints_analyze` (strictly standalone IR analysis; rejects `--project`).
- **Managed MCP (`--profile project --project <id>` / `--profile all --project <id>`):** Exposes `vault_constraints` (managed project inspection).
- MCP defaults: `limit=25`, `max 100`, `include_commitments=False`, `65,536`-byte payload cap.

---

## How to Present Results to the User

- **Verdict first, plain English default:** Open with `Ready`, `Needs Your Decision`, or `Blocked — Fix Required` and count of *Hard to Undo* vs. *Safe to Defer* findings; translate rule IDs into plain-English impact (keeping codes in parentheses unless the user speaks DV2 shorthand).
- **Cap tables & rank by blast radius:** Show top 5–8 findings (`+N more`), ordering `IRREVERSIBLE_REKEY` / `NEW_STRUCTURE_REQUIRED` ahead of `ADDITIVE_MITIGABLE`.
- **Close with Next Steps:** End with 1–3 numbered options (marking one **(Recommended)**). Hand off guided end-to-end project flows to `opendv-copilot`.

---

## Related Documentation
- [Architecture Spec](../../../docs/designs/vault-constraints-and-scoring-components.md)
- [Constraints Component README](../../../docs/components/constraints/README.md)
- [Constraints User Guide](../../../docs/components/constraints/user-guide.md)
- [Constraints Contributor Guide](../../../docs/components/constraints/contributor-guide.md)
