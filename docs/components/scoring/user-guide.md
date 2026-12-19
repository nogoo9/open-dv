# Open-DV Scoring Component User Guide (`src/opendv/scoring/`)

> **Component README:** [`README.md`](README.md) · **Contributor Guide:** [`contributor-guide.md`](contributor-guide.md) · **Architecture Spec:** [`../../designs/vault-constraints-and-scoring-components.md`](../../designs/vault-constraints-and-scoring-components.md) · **External Agent Skill:** [`../../../.agents/skills/opendv-scoring/SKILL.md`](../../../.agents/skills/opendv-scoring/SKILL.md)

The **Scoring Component** (`src/opendv/scoring/`) measures Data Vault 2.0 model quality across 6 architectural pillars, enforces CI gating thresholds (`--min-score`), and simulates corrective patch plans (`simulate_patch_plan()`).

---

## 1. Evaluating Scores via CLI & MCP

Inspect the static 6-pillar specification, weights, and grading scale:

```bash
uv run opendv --json score spec
```

Execute stateless score evaluation against an intermediate representation JSON:

```bash
uv run opendv --json score evaluate --ir vault_ir.json --min-score 80.0
```

Evaluate raw scores without governed waivers:

```bash
uv run opendv --json score evaluate --ir vault_ir.json --ignore-waivers
```

### Supported Flags (`score evaluate`)
- `--ir <path>`: Standalone `CertifiedVaultIR` JSON file (stateless mode; cannot mix with `--project` or `--api-url`).
- `--project <id>`: Managed Open-DV project identifier.
- `--profile <path>`: Optional `SourceProfile` JSON file (`--ir` mode).
- `--ontology <path>`: Optional `GraphAOntology` JSON file (`--ir` mode).
- `--locks <path>`: Optional `EvolutionLockSpec` JSON file (`--ir` mode).
- `--wave <id>`: Target evolution wave identifier (`--project` mode).
- `--pillar <str>`: Filter `entity_items` by scoring pillar.
- `--entity <str>`: Filter `entity_items` by entity name.
- `--min-score <float>`: Fail with exit code `2` (`VERIFICATION_GATE_FAILED`) if score falls below threshold.
- `--ignore-waivers`: Evaluate unwaived raw score ignoring governed waivers and acceptances.
- `--limit <int>`: Pagination page size (`default 50`, `max 200`).
- `--offset <int>`: Pagination offset (`default 0`).

### CLI Exit Codes & Gating
When `--min-score` is breached, the CLI exits with exit code `2` (`CliExitCode.VALIDATION_ERROR` / `ErrorCode.VERIFICATION_GATE_FAILED`), attaching the scoring report in `CliEnvelope.data`.

### Managed & Stateless MCP Modes
- **Stateless MCP (`--profile analysis --capability read_only --allow-root <dir>`):** Exposes 3 read-only tools (`constraints_analyze`, `score_evaluate`, `simulate_patch_plan`); forbids `--project`, `--allow-unredacted`, `--max-inline-bytes`, and `--spill-dir`.
- **Managed MCP (`--profile project --project <id>` / `--profile all --project <id>`):** Exposes `vault_score` and `vault_simulate` (`read_only`+) plus `vault_brief` (`agent_stage` / `steward_full`).

---

## 2. Six Pillars, Input Coverage & Grading

| Pillar | Weight | Metric Focus & Scope |
| :--- | :--- | :--- |
| **`structural_purity`** | `0.25` | All `Z2–Z4` roles: structural invariants, Link/Sat attachment, hash recipes. |
| **`evolution`** | `0.25` | Key tiers, BKCC, demoted natural keys, single-source Raw Satellites. |
| **`auditability`** | `0.15` | Column triage coverage, insert-only Satellites, `SeedRecords`, `SourceBindings`. |
| **`volatility_privacy`** | `0.15` | PII isolation, fat/mixed-velocity Satellites, `hash_diff`, numeric precision. |
| **`temporal_query`** | `0.10` | Bitemporality/`applied_dts`, timeline Link `esat_*`, `PIT`/`Bridge` fanout readiness. |
| **`verification`** | `0.10` | Vault/run-level verification checks (`V1–V5`, `V6b`, runtime DuckDB `V6`, `V8` alignment). |

### Input Coverage & Grades
- **Input Coverage Weights:** `profiles (0.30) + ontology (0.30) + symbolic_verifier (0.25) + v6_prover (0.10) + v8_horizon (0.05) = 1.00`.
- **Grading Scale:** `A >= 90`, `B >= 80`, `C >= 70`, `D >= 60`, `F < 60`. Scores return `PROVISIONAL_*` when coverage ratio is `0.50..0.79` (`>= 90` caps to `PROVISIONAL_B`) and `INCOMPLETE` when `< 0.50`.
- **Blocker Cap:** Unwaived `BLOCKER` diagnostics in gates `V1–V6` cap `overall_score <= 74.0` (`grade <= "C"`).
- **Governance:** `WAIVED` and `ACCEPTED` entries charge `0.0` points while preserving `raw_score_before_waivers`.

---

## 3. Simulating Patch Plans

Simulate candidate Bucket-A patch plans against a draft IR:

```bash
uv run opendv --json score simulate --draft-ir draft_ir.json --patches patch_plan.json
```

### Supported Flags (`score simulate`)
- `--patches <path>`: Required JSON array of `PatchCandidateInput` objects.
- `--draft-ir <path>`: Standalone `DraftVaultIR` JSON file (stateless mode).
- `--ir <path>`: Optional baseline `CertifiedVaultIR` JSON file for stale-draft validation (stateless mode).
- `--profile <path>`: Optional `SourceProfile` JSON file (stateless mode).
- `--ontology <path>`: Optional `GraphAOntology` JSON file (stateless mode).
- `--locks <path>`: Optional `EvolutionLockSpec` JSON file (stateless mode).
- `--project <id>`: Managed Open-DV project identifier (simulates against active `DraftVaultIR` in runtime store).
- `--wave <id>`: Target evolution wave identifier (`--project` mode).

---

## 4. Generating Pre-Seal Executive Briefs (`score brief`)

Generate a plain-English pre-seal summary via `dv-preseal-brief` (cached in `runtime.sqlite` in managed mode):

```bash
uv run opendv --json score brief --project am_demo
uv run opendv --json score brief --ir vault_ir.json --profile profile_bundle.json --ontology graph_a.json
```

### Supported Flags (`score brief`)
- `--ir <path>` / `--project <id>`: Standalone `CertifiedVaultIR` JSON or managed project identifier.
- `--profile <path>`, `--ontology <path>`, `--locks <path>`: Optional context files (`--ir` mode).
- `--wave <id>`: Target wave identifier (`--project` mode).
- `--force-refresh`: Bypass `runtime.sqlite` brief cache (`--project` mode).
- `--workspace <dir>`: Optional workspace directory override.
