# Result Presentation Templates & Plain-English UX Contract

Use these templates whenever presenting Open-DV results to a user inside Antigravity (`agy`), Claude Code, or another chat-based coding agent. Load this file on demand to keep replies scannable, opinionated, and approachable for first-time users.

---

## 1. Universal Output Rules

1. **Verdict first, details second:** Start every stage or command summary with one plain-English headline and a status badge: `Ready`, `Needs Your Decision`, or `Blocked — Fix Required`. Never open a reply with raw JSON or rule IDs.
2. **Plain English first, DV2 terms in parentheses:** Default to everyday phrasing—for example, **Core Entity (`hub_customer`)** or **Protected PII (`sat_customer_pii`)**. Automatically switch to concise DV2 shorthand once the user writes DV2 terms themselves (e.g., `BKCC`, `sal_*`, `esat_*`, `V6b`).
3. **Cap tables at 5–8 rows:** Show the most important 5–8 items and summarize any remainder (`+14 more — say "show all" to expand`).
4. **Rank risks by business impact first:**
   - **Check First — Hard to Undo:** `IRREVERSIBLE_REKEY` / `NEW_STRUCTURE_REQUIRED` / `BLOCKER` or blocking gate errors (`ERROR`, `V1`–`V5`).
   - **Review Before Sharing:** `HIGH` / `WARN` findings (privacy exposure, drift, missing history coverage).
   - **Safe to Defer:** `LOW` / `INFO` polish items (`ADDITIVE_MITIGABLE`).
5. **ASCII inline, Mermaid on demand:** Render inline chat architecture snapshots as compact ASCII diagrams so Claude Code terminals and `agy` chat both look clean. Emit Mermaid only when saving a `.md` artifact or when the user asks for a visual diagram.
6. **Always end with a Next-Step Menu:** Close every milestone with 1–3 numbered options, marking one **(Recommended)**. From Stage 2 onward, include the optional visual workbench hint when helpful.

---

## 2. Plain-English Jargon Translation Table

| Technical Term | Plain-English Label (Default) | 1-Line Explanation |
| :--- | :--- | :--- |
| `Hub` (`hub_*`) | **Core Entity** | Unique list of business things (customers, orders, products) — identity only. |
| `Link` (`lnk_*`, `t_lnk_*`) | **Relationship / Event** | How core entities connect or transact (who bought what, and when). |
| `Satellite` (`sat_*`) | **History & Details** | Descriptive fields that track every change over time (append-only). |
| `sat_*_pii` | **Protected PII** | Sensitive personal data isolated away from default analytics views. |
| `Z3 PIT / Bridge` (`pit_*`, `brg_*`) | **Fast-Join Helper** | Pre-aligned lookup table so point-in-time queries stay simple and fast. |
| `Z4 Mart` (`vw_*`) | **Ready-to-Query View** | Clean business view for dashboards and ad-hoc SQL (excludes raw PII). |
| `BKCC` | **Key Scope** | Which system owns an ID so two systems with `#101` never collide. |
| `Wave Seal` | **Lock & Save Version** | Freezes a verified snapshot so future data changes stay safe and additive. |
| `HOLD_CHECKPOINTED` | **Paused for Your Input** | Safe pause where Open-DV waits for one quick business decision before continuing. |

---

## 3. Mandatory Progress Breadcrumb & Next-Step Menu

Prefix every major stage update with a 1-line progress tracker:

```text
[Step 2 of 5: Understand Your Data]  ● Setup  ● Profile  ○ Concepts  ○ Build & Check  ○ Export SQL
```

Close every stage update with:

```markdown
### What would you like to do next?
1. **(Recommended)** <Primary next action in plain English>
2. <Alternative action or deeper inspection>
3. <Safe pause / inspect / adjust option>

*Tip: Want to inspect this as an interactive visual diagram? Ask me to run `opendv serve` and open `http://127.0.0.1:8420`.*
```

---

## 4. Stage & Card Templates

### Template 1 — Stage 1: Data Profile Card

Use after `source catalog` (or `model profile`).

```markdown
[Step 2 of 5: Profile Your Data]  ● Setup  ● Profile  ○ Concepts  ○ Build & Check  ○ Export SQL

**Ready — Found 2 data tables (0 documents) and flagged 1 sensitive email column.**

| Source | Type | Size | Sensitive PII | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `customers.csv` | Table | 5 rows × 5 cols | `email` | Looks like auto-number `id` + real key `customer_code` |
| `orders.csv` | Table | 8 rows × 5 cols | None | Links to `customer_code`; 2 optional/empty FKs |

**Key things to know:**
- `customers.csv` has a natural business code (`customer_code`) — we'll prefer that over internal row IDs.
- Sensitive fields (`email`) will be stored separately in Protected PII (`sat_*_pii`).
- Scanned PDF pages needing approval: **None** *(if any, list doc + page numbers and ask before approving OCR)*.
```

### Template 2 — Stage 2: Business Concepts, Coverage Bar & Glossary Approval Card

Use after `ontology concepts list` / `ontology accountability`, OR when `--domain-mode arbitrary` pauses at `glossary_approval`.

```markdown
[Step 3 of 5: Business Concepts]  ● Setup  ● Profile  ● Concepts  ○ Build & Check  ○ Export SQL

**Needs Your Decision — Review 3 proposed business concepts (100% column coverage preview).**

Coverage: `[██████████] Mapped: 10/10 cols · Excluded tech cols: 0 · Needs review: 0`

| Business Concept | Identifier (Key Scope) | Sources | Sensitive Data? |
| :--- | :--- | :--- | :--- |
| Customer | `customer_code` (GLOBAL) | `customers.csv` | Yes (`email` isolated) |
| Order | `order_no` (GLOBAL) | `orders.csv` | No |
| Customer ↔ Order | `customer_code`, `order_no` | `orders.csv` | No |

*(When paused at `glossary_approval`, show draft SHA-256 preview and remind the user approval locks the vocabulary before grounding finishes — resolve via `ontology glossary --action approve|reject`, never `ontology answer`.)*
```

### Template 3 — Stage 3: Steward Decision Card (`HOLD_CHECKPOINTED`)

Use whenever Stage 2 or Stage 3 pauses on a clarification or modeling hold. Never dump raw JSON interrupt payloads.

```markdown
**Needs Your Decision — 1 quick choice before Open-DV continues (`q-example-id`)**

- **Question:** When `customers.csv` and `orders.csv` disagree on a customer's city, which one should win?
- **Why it matters:** *Hard to change after launch* — affects downstream reporting views (`vw_customer_current`).
- **Evidence:** `customers.csv` = `"Singapore"` · `orders.csv` = `"SG"`

| Option | Choice | What Happens |
| :---: | :--- | :--- |
| **A** | **(Recommended)** Prefer `customers.csv` | Uses the master customer table as source of truth; keeps raw history from both. |
| **B** | Prefer `orders.csv` | Uses the latest order address for current reporting. |
| **C** | Split key scopes (`BKCC`) | Keeps the two ID spaces separate and joins them later. |

*Reply with `A`, `B`, `C`, or `"use recommended for all"`.*
```

### Template 4 — Stage 3: Vault Blueprint, Quality Scorecard & Lock-In Risks

Use after `vault entities list`, `vault scorecard`, `constraints analyze`, and `score evaluate`.

````markdown
[Step 4 of 5: Build & Check Model]  ● Setup  ● Profile  ● Concepts  ● Build & Check  ○ Export SQL

**Ready — Model verified (`Grade A · 94/100`), 0 blocking issues, 1 item safe to defer.**

**Architecture Snapshot** *(ASCII — Mermaid saved on request)*
```text
[Sources]                [Core Entities & Links]              [Ready-to-Query Views]
customers.csv  ------>   Customer (hub_customer)    ------>   vw_customer_current
                           └─ Protected PII (sat_*_pii)         (email excluded)
orders.csv     ------>   Order (hub_order)          ------>   vw_order_current
                           └─ Placed By (lnk_order_customer)
```

| Entity Count | Value |
| :--- | :--- |
| Core Entities (`hub_*`) | 2 |
| Relationships / Events (`lnk_*` / `t_lnk_*`) | 1 |
| History & Details (`sat_*`, incl. Protected PII) | 3 (1 PII) |
| Fast-Join Helpers (`pit_*` / `brg_*`) | 0 |
| Ready-to-Query Views (`vw_*`) | 2 |

**Quality Scorecard (`score evaluate`):**
| Pillar | Score | Meaning |
| :--- | :--- | :--- |
| Structural Soundness | `██████████` 98 | Clean separation of identity, links, and history |
| Evolution Safety | `█████████░` 92 | Stable business keys; safe to add columns later |
| Auditability | `██████████` 100 | 100% column coverage, append-only history |
| Privacy & Volatility | `██████████` 96 | Email isolated in Protected PII |
| Time-Travel & Querying | `████████░░` 84 | Good baseline; add PIT once 2+ satellites exist |
| Automated Proof | `██████████` 100 | All checks passed in DuckDB |

**Lock-In Risks (`constraints analyze` — ranked by impact):**
- **Check First (Hard to Undo):** None.
- **Review Before Sharing:** None.
- **Safe to Defer:** 1 note (`CON-TYP-001` — widen `amount` decimal precision proactively before Wave 2).
````

### Template 5 — Stage 4: Live Query Peek & Deliverables

**Ordering rule:** Run `storage compile --project <id> --target duckdb_local --verify-runtime`, then **you must run** `storage migrate --project <id> --target duckdb_local` before `storage query` (otherwise `storage query` fails with "Local DuckDB database not found"). Pick `<view>` dynamically from the project's actual compiled/migrated `information_mart.vw_*` views — never hardcode a view name like `vw_holding_current`.

```bash
opendv --json storage compile --project demo_retail --target duckdb_local --verify-runtime
opendv --json storage migrate --project demo_retail --target duckdb_local
opendv --json storage query --project demo_retail --sql "SELECT * FROM information_mart.<view> LIMIT 5" --limit 5
```

```markdown
[Step 5 of 5: Export & Query]  ● Setup  ● Profile  ● Concepts  ● Build & Check  ● Export SQL

**Ready — Compiled and verified against local DuckDB. Showing 3 of 5 sample rows from `information_mart.<view>`.**

| customer_code | city | segment | load_dts |
| :--- | :--- | :--- | :--- |
| `CUST-001` | `Singapore` | `Enterprise` | `2026-12-19T10:00:00Z` |
| `CUST-002` | `Tokyo` | `Growth` | `2026-12-19T10:00:00Z` |
| `CUST-003` | `London` | `Starter` | `2026-12-19T10:00:00Z` |

*(Protected PII column `email` stays isolated in `sat_customer_pii` and is excluded from this default view.)*

**Your Outputs:**
- **dbt project:** `./out_dbt/` *(run `dbt run` against your warehouse)*
- **Local DuckDB proof:** verified with zero errors
- **Portable project archive:** `./demo_retail.opendv.zip` *(after you choose to seal & export)*
```

### Template 6 — Enterprise Delta Scope (`--explain-scope`) & Multi-Team Federation Card

Use before rebuilding a large Wave 2+ project or when checking cross-team shared contracts (`opendv-conformance`).

```markdown
**Ready — Delta build will reuse 184 unchanged tables and rebuild only 6 changed tables.**

| Scope Metric | Count / Estimate | Meaning |
| :--- | :--- | :--- |
| Reused (unchanged) | 184 | Skipped — zero LLM cost |
| Dirty (needs rebuild) | 6 | Only changed sources and 1-hop neighbors |
| Estimated shards | 1 | Small incremental run |

**Shared Cross-Team Contracts:**
| Shared Entity | Authority | Participating Projects | Status |
| :--- | :--- | :--- | :--- |
| `hub_customer` | `core_crm` | `orders_domain`, `billing_domain` | Verified (`strict`) |
```

### Template 7 — Friendly Error & Recovery Cards

Translate exact codes from `schemas/v2/error-codes.json` into plain English (*What happened → Why → 2 recovery options*):

- **`AGENT_NOT_CONFIGURED` / `DRIVER_MISSING`** (no working LLM provider):
  - *What happened:* Open-DV couldn't reach a configured AI provider.
  - *Why:* Neither a local CLI harness (`agy` / `claude-cli`) nor an API key is configured yet.
  - *Fix A (Recommended):* Run `opendv secrets set GEMINI_API_KEY --prompt` (or `ANTHROPIC_API_KEY`) directly in your terminal, then set `opendv --json settings set --harness-provider gemini` (or `claude`). *(Key name is positional — never pass `--key`.)*
  - *Fix B:* Reuse your signed-in CLI (`opendv --json settings set --harness-provider agy` or `claude-cli`), or stay in deterministic inspection mode (profile, constraints, and score) with zero API key.
- **`UNCERTIFIED_DRAFT`** (`exit 5`, budget/turn exhaustion or remaining issues):
  - *What happened:* The build paused before reaching a certified model.
  - *Why:* Either the turn/token budget ran out or a deterministic check still needs fixing.
  - *Stage 3 post-stop recovery (two steps — `vault control` alone only queues the signal and does not resume a stopped run):*
    ```bash
    # Step 1: raise the ceiling above current usage (adjust deltas as needed)
    opendv --json vault control --project <id> --run <run_id> --action raise-budget --extra-turns 5 --extra-tokens 100000
    # Step 2: resume the paused checkpoint using an empty JSON object file ({} in empty.json)
    opendv --json vault hold --project <id> --run <run_id> --answers-json empty.json --wait
    ```
    *Note:* `--action accept-best` is **only** an in-flight mid-run signal (before the run stops, on non-`strict` runs with zero deterministic gate failures) — do not rely on it after `UNCERTIFIED_DRAFT` has stopped.
  - *Stage 2 recovery:* `ontology control` applies only to **in-flight (`RUNNING`)** Stage 2 runs. For a stopped Stage 2 `UNCERTIFIED_DRAFT`, raise budget settings if needed and re-run `opendv --json ontology construct --project <id> --wait`.
- **`VERIFICATION_GATE_FAILED`** (`V6b` or structural check failed):
  - *What happened:* One or more Data Vault safety checks did not pass.
  - *Why:* Usually an unmapped column, mixed-source history table, or PII column leaked into a non-PII table.
  - *Fix A:* Fix the listed item and re-run (`--explain-scope` shows what will rebuild).
  - *Fix B:* For waivable `V6b` advisories only, record an audited waiver via `opendv --json vault waive --project <id> --rule <rule_id> --entity <entity> --rationale "..."`.
- **`INTERNAL_SERVER_ERROR` (`reason: legacy_sqlite_schema_reset_required`)**:
  - *What happened:* This project database was created with an older pre-`2.4.0` dev layout.
  - *Why:* It is missing the newer Merkle storage table (`entity_blobs`).
  - *Fix:* Reset the dev project folder or re-import a clean `.opendv.zip` bundle into a fresh workspace.
