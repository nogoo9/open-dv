---
name: opendv-scoring
description: >-
  Data Vault 2.0 Model Quality Scoring for external coding agents and CI/CD
  pipelines: inspect scoring specs via opendv score spec, evaluate model quality
  scores across 6 pillars (structural_purity, evolution, auditability,
  volatility_privacy, temporal_query, verification) with input coverage, min-score
  gating, Blocker score caps, and Bucket-A patch simulation via simulate_patch_plan
  in stateless --ir or managed --project CLI/MCP modes.
---

# Open-DV Model Quality Scoring Skill (`opendv score`)

Use this skill to evaluate, audit, and simulate Data Vault 2.0 model quality scores across the 6 core architectural pillars in `src/opendv/scoring/` and `src/opendv/modeling/patch_simulator.py`.

> **CLI Flag Contract:** Use only flags declared in `schemas/v2/cli-spec.json`. Note that `--json` is a global flag placed before subcommands (`uv run opendv --json score ...`). Mode 1 (`--ir`) evaluates stateless JSON intermediate representations, while Mode 2 (`--project`) analyzes managed SQLite vaults.

---

## Step 1: Inspect Scoring Schema & Specs (`score spec`)

Always retrieve live Layer-1 JSON Schemas (`ScoreSpecResp`: `schema_version`, `pillars`, `severity_weights`, `coverage_weights`, `blocker_cap`, `grade_thresholds`) and minimal payload examples before authoring or querying score evaluation payloads:

```bash
uv run opendv --json score spec
```

---

## Step 2: Evaluate Model Quality (`score evaluate`)

Evaluate model quality scores with optional minimum score gating and waiver handling:

```bash
uv run opendv --json score evaluate --ir path/to/vault_ir.json --min-score 80.0
```

### Supported Flags
- `--ir <path>`: Stateless Vault IR JSON path.
- `--project <id>`: Managed Open-DV project identifier.
- `--profile <path>`: Source profile data file.
- `--ontology <path>`: Domain ontology specification.
- `--locks <path>`: Evolution locks specification.
- `--wave <id>`: Target evolution wave identifier (`str`).
- `--pillar <str>`: Filter by scoring pillar.
- `--entity <str>`: Filter by entity name.
- `--min-score <float>`: Fail CLI with exit code `2` (`CliExitCode.VALIDATION_ERROR` / `ErrorCode.VERIFICATION_GATE_FAILED`) if score drops below threshold (report attached in `CliEnvelope.data`).
- `--ignore-waivers`: Evaluate raw scores without factoring governed waivers.
- `--limit <int>`: Max results (`default 50`, `max 200`).
- `--offset <int>`: Pagination offset.

---

## Step 3: Simulate Patch Plans (`score simulate`)

Simulate candidate Bucket-A patch plans against a draft IR to measure score deltas prior to sealing:

```bash
uv run opendv --json score simulate --draft-ir path/to/draft_ir.json --patches patch_plan.json
```

### Supported Flags & Outcomes
- `--patches <json_path>`, `--draft-ir <path>`, `--project <id>`, `--wave <id>`, `--ir`, `--profile`, `--ontology`, `--locks`.
- **Patch Simulation Outcomes (`PatchSimulationReportStatus` / `PatchCandidateStatus`):** `READY`, `UNSIMULATABLE_NO_DRAFT_IR`, `UNSIMULATABLE_STALE_DRAFT`, `APPLIED_VERIFIED`, `REJECTED_NOOP`, `REJECTED_INVALID_PARAMS`, `ESCALATED_BUCKET_B`, `REJECTED_SYMBOLIC_REGRESSION`, `SKIPPED_TIMEOUT`, `TIMED_OUT`.

---

## Step 3b: Generate Opt-In Pre-Seal Brief (`score brief`)

Translate the `VaultScoreReport`, top-3 `RISK` constraints, `V8HorizonSummary`, and sanitized concept descriptions into an executive steward brief (`422 AGENT_NOT_CONFIGURED` / `DRIVER_MISSING` when no LLM harness is configured):

```bash
uv run opendv --json score brief --project <id>
uv run opendv --json score brief --ir path/to/vault_ir.json --profile profiles.json --ontology ont.json
```

- Supported flags: `--ir <path> | --project <id>`, `--profile <path>`, `--ontology <path>`, `--locks <path>`, `--wave <id>`, `--force-refresh`, `--workspace <path>`.

---

## Step 4: Six Pillars & Role Ownership

| Pillar | Weight | Metric Focus & Scope |
| :--- | :--- | :--- |
| **`structural_purity`** | `0.25` | All `Z2–Z4` roles: structural invariants, Link/Sat attachment, hash recipes. |
| **`evolution`** | `0.25` | Key tiers, BKCC, demoted natural keys, single-source Raw Satellites. |
| **`auditability`** | `0.15` | Column triage coverage, insert-only Satellites, `SeedRecords`, `SourceBindings`. |
| **`volatility_privacy`** | `0.15` | PII isolation, fat/mixed-velocity Satellites, `hash_diff`, numeric precision. |
| **`temporal_query`** | `0.10` | Bitemporality/`applied_dts`, timeline Link `esat_*`, `PIT`/`Bridge` fanout readiness. |
| **`verification`** | `0.10` | Vault/run-level verification checks (`V1–V5`, `V6b`, runtime DuckDB `V6`, `V8` alignment). |

---

## Step 5: Input Coverage, Blocker Caps & Waivers
- **Input Coverage:** Weights sum to `1.00`: profiles (`0.30`) + ontology (`0.30`) + `symbolic_verifier` (`0.25`) + v6_prover (`0.10`) + v8_horizon (`0.05`).
- **Grades & Prohibited Caps:** `A >= 90`, `B >= 80`, `C >= 70`, `D >= 60`, `F < 60`. Scores return `PROVISIONAL_*` when coverage ratio is `0.50..0.79` (`>= 90` caps to `PROVISIONAL_B`) and `INCOMPLETE` when `< 0.50`. Unwaived `BLOCKER` diagnostics cap `overall_score <= 74.0` (`grade <= "C"`).
- **Governance:** `WAIVED` and `ACCEPTED` entries charge `0.0` points while preserving `raw_score_before_waivers`.

---

## Step 6: MCP Tool Integration

- **Stateless MCP (`--profile analysis --allow-root <dir>`):** Exposes `score_evaluate` and `simulate_patch_plan` (strictly standalone IR/plan evaluation; rejects `--project`).
- **Managed MCP (`--profile project --project <id>` / `--profile all --project <id>`):** Exposes `vault_score` and `vault_simulate` (`read_only`), plus `vault_brief` (`agent_stage` / `steward_full`).
- MCP defaults: `limit=25`, `max 100`, `65,536`-byte payload cap.

---

## How to Present Results to the User

- **Verdict first, plain English default:** Lead with the overall grade and score (e.g., `Ready — Grade A (94/100)`), flagging `PROVISIONAL_*` or `INCOMPLETE` coverage in plain English.
- **Cap tables & highlight biggest lifts:** Show the 6 pillars with short bar/score labels and the top 5–8 simulated patch wins (`+N more`) instead of raw JSON.
- **Close with Next Steps:** End with 1–3 numbered options (marking one **(Recommended)**), such as applying the top patch or running `opendv-copilot` for a guided walkthrough.

---

## Related Documentation
- [Architecture Spec](../../../docs/designs/vault-constraints-and-scoring-components.md)
- [Scoring Component README](../../../docs/components/scoring/README.md)
- [Scoring User Guide](../../../docs/components/scoring/user-guide.md)
- [Scoring Contributor Guide](../../../docs/components/scoring/contributor-guide.md)
