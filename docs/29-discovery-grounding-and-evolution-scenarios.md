# Open-DV Discovery, Grounding & Multi-Wave Evolution Scenario Matrix

> **Module:** `docs/29-discovery-grounding-and-evolution-scenarios.md` · **Revision:** v2.1 (2026-11-28)

> [!NOTE] **Clean-Sheet V2 & Arbitrary-Domain Update (2026-11-28):** Per-file `LOCAL_ONLY` (`do_not_send_to_agent`, `opendv.term_extractors`) is **retired** in clean-sheet Open-DV V2; `SCEN-08` verifies `<MASKED_PII>` sample-value masking in prompts/MCP logs, `pii_core.sanitize_untrusted_text()`, `sat_*_pii` satellite isolation, selective `view_page_image` on scanned pages (`is_scanned_or_low_density=True`), and zero plaintext secrets in exports. Arbitrary-domain cold start (`domain_mode=arbitrary|glossary|fibo`), `--sidecar` / `--include-catalog-comments`, sequential Phase A -> `HOLD_CHECKPOINTED` -> Pin -> Phase B, and Mode-1 `opendv ontology {spec, glossary, ground, project}` are governed by [`arbitrary-domain-grounding-and-glossary-bootstrap.md`](designs/arbitrary-domain-grounding-and-glossary-bootstrap.md).

> **Purpose:** Single canonical reference for how Open-DV detects, infers, types, grounds, governs, and evolves business concepts across **Structured Databases**, **Unstructured Policy Documents / Notes**, **FIBO Reference Standards**, and **Multi-Wave Releases**.  
> **Intended Consumers:** Repository documentation (`docs/`), product website (`apps/opendv-website`), walkthrough video & WebVTT captions ([`walkthrough-data.ts`](../apps/opendv-website/src/data/walkthrough-data.ts)), automated tests (`pytest` + `Playwright`), and final UAT sign-off.

---

## 1. End-to-End Decision & Grounding Architecture

Every source element entering Step 4 passes through five deterministic + agentic decision gates before reaching a Data Vault 2.0 Hub, Link, or Satellite:

```mermaid
flowchart TD
    S["Attached Sources: Tables + Docs + Inline Notes"] --> SHAPE["Step 2 Pre-Masking ColumnShapeStats + DocumentMap"]
    SHAPE --> MASK["On-Demand MCP Tools (ground_columns, read_document_pages, inspect_table_profile <= 5 Masked Rows)"]
    MASK --> MODE{"Discovery Mode"}

    MODE -- "Incremental (New/Updated)" --> DELTA_IN["Locked Baseline Context + New/Updated Sources"]
    MODE -- "Incremental (Re-verify Full)" --> REVER_IN["Existing URIs + Full Dataset Rescan"]
    MODE -- "Redo from Scratch" --> FULL_IN["Clean v0.0.0 Context + Full Dataset Rebuild"]

    DELTA_IN --> DISC["@ontology-first-mate -> @doc-ontology-scout / @page-range-scout -> @domain-clarifier -> @ontology-architect"]
    REVER_IN --> DISC
    FULL_IN --> DISC

    DISC --> POLY{"Polysemy / Ambiguity >= Threshold?"}
    POLY -- "Yes" --> QA["emit_clarification_question -> Binding Steward Answer"]
    QA --> DISC
    POLY -- "No" --> TYPES["search_concepts (4-Layer Registry) + SQL Types (tables.jsonl) + Page Quote Spans"]

    TYPES --> GOV{"GovernanceValidator: Path A / Path B Gate"}
    GOV -- "FIBO exactMatch >= 0.65" --> PA_EX["SCEN-01: Grounded Path A (Green)"]
    GOV -- "FIBO closeMatch >= 0.65" --> PA_CL["SCEN-02: Grounded Path A (Amber Nuance Review)"]
    GOV -- "No FIBO >= 0.65 + Table/Doc Ref" --> PB1["SCEN-03/04/05: Grounded Path B1 Empirical"]
    GOV -- "No FIBO >= 0.65 & No Evidence Ref" --> PB2["SCEN-07: Quarantined staged_candidates / Admin Waiver"]

    PA_EX --> SEM{"SemVer & Deployed Contract Guard"}
    PA_CL --> SEM
    PB1 --> SEM
    PB2 -- "Waived by Admin / Evidence Added" --> SEM

    SEM -- "Add Concept / Optional Attr / Link" --> MIN["Additive MINOR Delta (v1.0.0 -> v1.1.0)"]
    SEM -- "Rename / Remove / Required Attr" --> MAJ{"Deployed in Hub/Link?"}
    MAJ -- "Yes" --> BLOCK["Blocked: ONT_EVO_CONTRACT_VIOLATION"]
    MAJ -- "No + Steward MAJOR Opt-In" --> MJR["MAJOR Delta (v1.0.0 -> v2.0.0)"]
```

### 1.1 Arbitrary-Domain Cold Start, Descriptions & Sequential Phase A -> Pin -> Phase B

For non-financial or legacy warehouses without a pre-authored glossary (`--domain-mode arbitrary|glossary|fibo` on `project init` / `settings`):
- **Step 2 Descriptions & Containment (`--sidecar`, `--include-catalog-comments`):** Connectors extract raw DB comments (`databricks_uc`, `duckdb`, `sqlite`, `parquet`) and hardened tabular sidecars (`CSV`, `XLSX <= 10 MiB` via `_zip_xml_guard.py`, strict GFM `Markdown`) through `pii_core.sanitize_untrusted_text()` into per-source `CatalogDescriptionBundle` + `SidecarMatchReport`, while `containment.py` evaluates single and composite (`arity 2..4`) PK/FK overlaps and local post-profile `target_key_digests` (`<= 10,000`/key) without mutating `SourceProfile` or `schema_fingerprint`. Layer 2a strips multi-word DF boilerplate (`_desc_cleaner.py`) and runs opacity-gated secondary BM25 (`_desc_recall.py`, `[0.52, 0.62]`, positive `phi_lex`, vetoed from fast-path and `skos:exactMatch`).
- **Sequential Mode-2 Step 4 (Phase A -> Pin -> Phase B):** Phase A drafts an auto-pruned `GlossaryDraftBundle` (`BootstrapDraftOutput` `< 4,096`-byte schema), runs a zero-LLM symbolic preview (`origin_kind="draft_glossary"`, **`0` `server_verified` receipts**), and pauses at `HOLD_CHECKPOINTED` (`glossary_approval`). Steward approval (`opendv ontology glossary --project <id> --action approve|reject|confirm --expected-sha256 <sha>`) pins `PinnedGlossaryRevision` (`v0001..`) and triggers one post-pin Phase-B `ground_columns_orchestrated()` pass—consumed via `scout_inspect_table_cluster` + paginated cached `ground_columns` (`cursor`) on MCP harnesses, or via auto-staged receipt-backed `grounded_projection` deltas + Post-Pin Projection Digest + PK/FK-first column selection on non-MCP `agy` runs.
- **Wave-2 Additive Patching & `.opendv.zip` Confirmation:** Wave-2 `incremental_new` drafts additive `GlossaryPatchProposal` operations (`add_term`, `add_alias`, `add_allowed_values`), pins `v0002` (`parent_sha256`), and exports full `pinned_glossaries.json` + `catalog_descriptions.json` inside `.opendv.zip`; imported pins stay `imported_unverified` until `--action confirm` appends `v{N+1:04d}`.
- **Mode-1 Stateless External-Agent Parity:** `opendv ontology {spec, glossary, ground --profile, project}` + [`.agents/skills/opendv-grounding/SKILL.md`](../.agents/skills/opendv-grounding/SKILL.md) executes the full glossary bootstrap, packetized rerank, and composite `GraphAOntology` projection pipeline with zero `.opendv/` or `project.sqlite` writes.

---

## 2. Canonical 9-Scenario Matrix (`SCEN-01` .. `SCEN-09`)

| ID | Scenario Name | Trigger / Input Data | Detection & Typing Mechanism | Governance Path & SemVer | Step 4 Visual UX & Examples | Required Automated Tests & UAT Check |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`SCEN-01`** | **Standard Equivalent Match (`Exact FIBO` / Glossary)** | Table/entity aligns 1:1 with a canonical EDM Council FIBO class or pinned glossary term (`score >= 0.65`) | MCP `ground_columns` / `ColumnGroundingEngine` + `FiboKnowledgeSource` (`Pack v2`, `schemas/v2/baseline-digests.json`) or `GlossaryKnowledgeSource` (`PinnedGlossaryRevision`, `CalibrationParams`), Logit-Normal CI `>= 0.6500` & `GroundingReceipt` verification; attributes typed from profiled SQLite/DuckDB/Parquet/CSV columns (`BIGINT ➔ integer`, `DOUBLE ➔ decimal`) | **Path A1 · `skos:exactMatch`**<br/>New concept = `MINOR` | **Sage Green** banner & badge (`✓ skos:exactMatch · 95%`) + full FIBO/glossary URI + `hub_holding_13f` + typed table columns (`Holding13F`, `Issuer`, `YieldCurve`, `Security`) | Unit: Calibrated FIBO Pack v2 & Glossary thresholds (`0.6500`);<br/>E2E + **`UAT-SCEN-01`** |
| **`SCEN-02`** | **Domain-Specialized Close Match (`Close FIBO` / Secondary BM25)** | Entity is narrower, broader, or differently grained than a FIBO/glossary term (`score >= 0.65`, `skos:closeMatch`), or rescued via opaque-header secondary BM25 (`desc_only_rescue`) | Same Path A `ColumnGroundingEngine` + `FiboKnowledgeSource`/`GlossaryKnowledgeSource` verifier (`GroundingReceipt`); DF-cleaned secondary BM25 (`[0.52, 0.62]`) vetoes fast-path & `skos:exactMatch` so predicate stays `skos:closeMatch` | **Path A2 · `skos:closeMatch`**<br/>Valid for commit, flagged for Steward review | **Warm Amber** border & callout (`≈ skos:closeMatch · Review Nuance`) + side-by-side Concept vs. FIBO definition comparator + 1-click `[Keep Close Match]`, `[Swap FIBO]`, or `[Switch to Path B]` (`TreasuryRate ≈ ReferenceInterestRate`, `ComplianceBreachAlert ≈ Compliance`) | UI Filter + Comparator tests;<br/>E2E + **`UAT-SCEN-02`** |
| **`SCEN-03`** | **Novel / Proprietary Structured Concept (`Beyond-FIBO` / Containment-Backed Table)** | Table/entity represents firm-specific workflows absent from FIBO (or only loose `skos:broadMatch`), including composite PK/FK (`arity 2..4`) and `hal_*` self-hierarchies | MCP `scout_inspect_table_cluster` + `search_concepts` + `sources/containment.py` confirms open-vocab novelty & single/composite containment; promotes `add_concept` (`STRUCTURED_SCHEMA`) with SQL-inferred types and registers in `project.sqlite` concept memory | **Path B1 · Empirical Structured**<br/>Valid with `column_profile` `evidence_refs`; **never** marked `UNGROUNDED` in UI (`OBS-21` fix) | **Slate/Teal** **`Grounded · Path B (Empirical)`** badge + explicit `table.column (SQL TYPE)` provenance chips & composite Link badges (no forced false FIBO match) | Governance: Path B1 accepted cleanly; composite containment & UI store checks;<br/>**`UAT-SCEN-03`** |
| **`SCEN-04`** | **Document-Only / `1x` Semantic Rule Concept (`Zero Physical Table`)** | Concept appears even **once** inside intact PDF pages or Inline Domain Notes before any ETL table exists | `@doc-ontology-scout` / `@page-range-scout` navigate `get_document_map`, `read_document_pages`, `search_documents` (plus selective `view_page_image` on scanned pages); Python resolves `verbatim_quote` + `page_number` into exact `(char_start, char_end)` spans and infers types (`*_date ➔ date`, `*_flag ➔ boolean`, `*_bps ➔ integer`) | **Path B1 · Empirical Document** (`DOCUMENT_OBSERVED` + `document_span` ref); additive `MINOR` | Listed under **Document-Observed** with **`1x · Semantic`** + **`Grounded · Path B (Document)`** pill + clickable page-span citation drawer (`StewardshipEngagementCase`, `MacroRegimeSignal`, `IntradayMarginHaircutSchedule`) | Quote-anchor + selective VLM + citation drawer test;<br/>E2E + **`UAT-SCEN-04`** |
| **`SCEN-05`** | **Cross-Modal Hybrid Concept & Key Authority Upgrade** | Entity spans **both** structured table columns and unstructured governance policy rules | Agent merges `column_profile` refs + page-anchored `document_span` rules onto one unified `CanonicalBusinessConcept` and sets 3-Tier `key_authority_tiers` | **Path A** or **Path B1**; supports `Tier-1 Global` (LEI/ISIN) > `Tier-2 Regulatory` (CIK/CUSIP) > `Tier-3 Local` | Attribute table shows SQL-backed rows (`BIGINT`/`BOOLEAN`/`VARCHAR`) **alongside** `Doc p.#quote` attributes (`Issuer` `cik` + Doc Tier-1 `lei_code`; `ComplianceBreachAlert` + Doc `waiver_expiry_date`) | Cross-modal merge & tier priority test;<br/>E2E + **`UAT-SCEN-05`** |
| **`SCEN-06`** | **Polysemic / Overloaded Term Disambiguation (`Q&A`)** | Term has conflicting meanings across sources (e.g., `Collateral Haircut` column bps vs. policy entity; `Account`; `Fund`) | `@domain-clarifier` checks concept memory (`vX.Y.Z` alias vs. new Hub?) and emits structured Q&A clarification tickets (`src/opendv/service/`) | Binding `ClarificationAnswer` stored in `project.sqlite` and injected into `@ontology-architect` synthesis | Inline interactive Clarification card in Step 3 (`Ontology` Discovery panel: radio choices + custom rationale); re-run respects bound choice deterministically | Clarification MCP emission + prompt binding test;<br/>E2E + **`UAT-SCEN-06`** |
| **`SCEN-07`** | **Ungrounded / Draft Glossary Quarantine & `.opendv.zip` Confirm (`Quarantine + Waiver`)** | Candidate concept lacks both FIBO/glossary ≥ `0.65` **and** concrete `table.column` / verified page-quote citations, OR uses an unpinned `"draft_glossary"` / `imported_unverified` `.opendv.zip` receipt | V2 ontology governance validator (`src/opendv/service/`) rejects ungrounded silent commits (`UNGROUNDED_CONCEPT`), blocks `server_verified` receipts on `"draft_glossary"` (`0` receipts in `HOLD_CHECKPOINTED`), and requires `--action confirm` (`v{N+1:04d}`) for imported `.opendv.zip` pins | **Path B2 · Fail-Closed Quarantine** unless linked to evidence OR signed by Admin `StewardWaiverRecord` / `--action approve\|confirm` | Explicit **`Ungrounded · Evidence or Admin Waiver Required`** warning badge or **`HOLD_CHECKPOINTED` (`glossary_approval`)** gate | Security fail-closed non-admin waiver rejection, `draft_glossary` quarantine, & `.opendv.zip` confirm tests;<br/>**`UAT-SCEN-07`** |
| **`SCEN-08`** | **PII / MNPI Isolation, Sanitized Descriptions & `sat_*_pii` Containment** | Columns, DB comments, sidecar dictionaries, or notes match PII/MNPI patterns (`email`, `ssn`, `tax_id`, `phone`, `dob`, `secret`, HTML/zero-width obfuscation) | `pii_core.sanitize_untrusted_text()` (entity/zero-width strip -> `strip_pii_spans` + `ensure_no_redacted_placeholder` -> *then* truncate), `_zip_xml_guard.py` (UTF-16 XXE / `<dimension>` bomb block), `<MASKED_PII>` sample masking, `ColumnShapeStats.pii_suppressed=True`, `(?<![A-Za-z0-9])` boundaries, and `sat_*_pii` isolation *(per-file `LOCAL_ONLY` retired in V2)* | PII stays masked (`<MASKED_PII>`) and redaction placeholders blocked (`REDACTED_PLACEHOLDER_LEAK`); schema isolates `sat_*_pii` | Terminal `PII Mask: ON` indicator + Governance split metadata (`sat_proxy_ballot_pii` for `stewardship_officer_email`) + selective `view_page_image` on scanned pages only | Prompt/comment/sidecar PII redaction negative test + `sat_*_pii` split verifier test;<br/>**`UAT-SCEN-08`** |
| **`SCEN-09`** | **Multi-Wave Ontology Evolution (`v1.0.0 ➔ v1.1.0` / `v2.0.0` / `GlossaryPatchProposal`)** | Continuing project receives Wave-2 tables/docs/sidecars, Wave-2 `GlossaryPatchProposal`, edited notes (`↻ Updated`), or schema drops/renames | Per-revision source lineage diff + cross-source containment in `project.sqlite`; Discovery Modes (`incremental_new`, `incremental_reverify`, `full_rebuild`); `OverlayKnowledgeSource` over committed Hubs (`v1.0.0`) & pinned glossaries (`v0001 -> v0002`); `src/opendv/verifier/` blocks deployed Hub/Link drops | Additive extensions (`+concept`, `+optional attr`, `+link`, `+mapping`, `GlossaryPatchProposal`) = **`MINOR` (`v1.1.0`)**;<br/>Unchecked breaking ops = Opt-In **`MAJOR` (`v2.0.0`)** or Blocked if deployed | Steps 2–3: **`✦ NEW`**, **`↻ UPDATED`**, **`✓ Modeled in v1.0.0`**;<br/>Step 3 Discovery: Baseline drawer + Mode selector + **`✦ NEW`** / **`⊕ EXTENDS v1.0.0`** / **`⚠ MAJOR Opt-In`** cards | Adapter `⊕ EXTENDS` test + `GlossaryPatchProposal` + `MAJOR` contract block + `full_rebuild` history test;<br/>**`UAT-SCEN-09`** |

---

## 3. Website, Walkthrough Video & Docs Integration Map

> *(Tracked under `REQ-32` across open-dv V2 documentation and website surfaces.)*

| Target Surface | File(s) in `open-dv` | Planned Explanation & Visual Update |
| :--- | :--- | :--- |
| **Interactive Architecture Diagram** | [`OntologyDiagramSvg.tsx`](../apps/opendv-website/src/illustrations/OntologyDiagramSvg.tsx) & [`ontology-diagram-data.ts`](../apps/opendv-website/src/data/ontology-diagram-data.ts) | Expose `DOMAIN_MODES` (`fibo`, `glossary`, `arbitrary`), 3-view interactive lanes, and sample derivation traces so visitors can toggle through exact vs. close matches, empirical discovery, document grounding, clarification holds, PII isolation, and multi-wave evolution. |
| **How It Works & Verifier Deep Dive** | [`OntologyDiagramSection.tsx`](../apps/opendv-website/src/sections/OntologyDiagramSection.tsx) & [`VaultDiagramSection.tsx`](../apps/opendv-website/src/sections/VaultDiagramSection.tsx) | Provide plain-English cards plus opt-in `Formal Spec` disclosures showing canonical business concepts vs. Domain matching, DuckDB sample-row proofs, and PII Satellite isolation. |
| **Walkthrough Tour & Chapters** | [`walkthrough-data.ts`](../apps/opendv-website/src/data/walkthrough-data.ts), [`HeroSection.tsx`](../apps/opendv-website/src/sections/HeroSection.tsx), [`WalkthroughPage.tsx`](../apps/opendv-website/src/pages/WalkthroughPage.tsx) | Align intro and Workbench walkthrough chapters with `public_am` Stages 1–4 (`src/opendv/`, `web/`) and `SCEN-01..09`. |
| **Engineering & Governance Docs** | `open-dv/docs/` (Studio & Governance specs) | Cross-link `SCEN-01..09` directly to [`src/opendv/sources/`](../src/opendv/sources/), [`src/opendv/verifier/`](../src/opendv/verifier/), and [`src/opendv/service/`](../src/opendv/service/). |

---

## 4. Test & UAT Sign-Off Traceability Contract

> *(Tracked under `REQ-07` & `REQ-33`: Every scenario in the matrix above must pass across all three automated test layers AND manual UAT sign-off.)*

1. **Layer 1 — Unit & Governance Tests (`pytest`):**
   - `SCEN-01` & `SCEN-02`: Exact vs. `closeMatch` threshold boundaries (`0.649` fail vs. `0.650` pass) + `skos:broadMatch` rejection without Path B evidence.
   - `SCEN-03` & `SCEN-04`: `STRUCTURED_SCHEMA` & `DOCUMENT_OBSERVED` Path B1 validation with non-empty `evidence_refs`; type mapping (`BIGINT->integer`, `DOUBLE->decimal`, `BOOLEAN->boolean`, `DATE->date`, `*_date->date`).
   - `SCEN-05`: Cross-modal concept merge + 3-Tier `key_authority_tiers` ordering (`ISO 17442 LEI` > `SEC CIK`).
   - `SCEN-07`: Ungrounded commit failure (`UngroundedConceptError`), non-admin waiver rejection (`InvalidGroundingWaiverError`), and signed Admin waiver acceptance.
   - `SCEN-04` (`verbatim_quote` + fuzzy OCR span matching) & `SCEN-09` (4-layer `DynamicConceptRegistry` continuity + cross-wave corroboration): verified deterministic page spans + sticky merges/rejections.
   - `SCEN-08`: Prompt builder & `opendv-mcp` tool negative assertions (`ground_columns`, `get_document_map`, `read_document_pages`, `view_page_image`, `search_document`, `inspect_table_profile`) proving zero raw PII (`SSN`, email, ABA, tax ID) or `<MASKED_PII>`/`[REDACTED_*]` leaks to agent prompts or MCP responses and `ColumnShapeStats.pii_suppressed=True` enforcement.
   - `SCEN-09`: Deployed Hub/Link `RemoveConceptOp` / `RemoveAttributeOp` fail-closed block (`ONT_EVO_CONTRACT_VIOLATION`).
2. **Layer 2 — Studio API Integration Tests (`pytest` + FastAPI TestClient):**
   - `SCEN-01..09`: Full `/construct` + SSE event stream verification (live persona stages, `pages_inspected` / `tables_inspected` ledger, `DiscoveryMode` payload filtering for `incremental_new` vs. `full_rebuild`, processed source watermark persistence in `versions/vX.Y.Z/meta.json`, and CLI `opendv mcp serve` vs. SDK `bridge.py` tool parity + zero Windows `L5` lock deadlock).
3. **Layer 3 — Playwright End-to-End & UI Matrix Tests (`bunx playwright test`):**
   - `SCEN-01..09`: Live Step 4 UI verification covering exact vs. amber `closeMatch` highlight + filter, Path B empirical badge (`OBS-21` fix — never mislabeled `UNGROUNDED`), full `table.column (SQL) -> Type` rows (`OBS-20` fix), Clarification Q&A submission, `⊕ EXTENDS v1.0.0` cards (`OBS-18` fix), and Step 4 live stream terminal.
4. **Layer 4 — Manual & Real-Data `agy` UAT Sign-Off Checklists:**
   - Mapped 1:1 to **`UAT-SCEN-01` .. `UAT-SCEN-09`**, **`UAT-WEB-01`..`02`**, and **`UAT-FIX-01`** in [uat-v2-feedback-and-triage-log.md](archive/design/ontology-studio/uat-v2-feedback-and-triage-log.md).
   - Arbitrary-domain & Mode-1 stateless CLI (`opendv ontology {spec, glossary, ground, project}`) parity is tracked under **`UAT-ARB-01`..`UAT-ARB-06`** in [`docs/designs/arbitrary-domain-grounding-and-glossary-bootstrap.md`](designs/arbitrary-domain-grounding-and-glossary-bootstrap.md) (`D1`–`D6` real datasets across Mode-2 managed `agy` and Mode-1 external `agy` driving `.agents/skills/opendv-grounding/SKILL.md` through `CERTIFIED_FAST` and Step-7 DuckDB SQL).

### Canonical Golden Fixture Mapping (`data/public_am/`, `REQ-42`)
| Fixture File in `open-dv/data/public_am/` | Role & Schema Highlights | Scenarios Exercised |
| :--- | :--- | :--- |
| `am_sec_treasury_ibor.sqlite` + CSVs (`fred_treasury_rates.csv`, `sec_13f_holdings.csv`, `sec_security_master.csv`) | Wave-1 baseline (`issuers`, `securities`, `institutional_filers`, `holdings_13f`, `yield_curves`) | `SCEN-01`, `SCEN-02` (`TreasuryRate`), `SCEN-09` (Wave-1 `v1.0.0`) |
| `am_esg_stewardship_proxy.parquet` *(built by `generate_esg_parquet.py`)* | `30 × 31` ZSTD Parquet joining SQLite (`ticker`, `cusip`, `filer_cik="0001067983"`), adding 4 novel concepts (`EsgRating`, `CarbonEmissionsDisclosure`, `ProxyBallot`/`ShareholderResolution`, `InvestmentMandateRule`/`ComplianceBreachAlert`) across Wave 0 (`MSCI_ESG` / `SFDR_ARTICLE_8` 2024) & Wave 1 (`SUSTAINALYTICS` / `PARIS_ALIGNED_BENCHMARK` 2025) | `SCEN-02` (`ComplianceBreachAlert`), `SCEN-03` (novel structured Path B1 + SQL typing), `SCEN-09` (Wave-2 incremental) |
| `am_stewardship_domain_notes.md` | Domain rules introducing 3 `1x` doc-only concepts (`StewardshipEngagementCase`, `MacroRegimeSignal`, `IntradayMarginHaircutSchedule`), cross-modal attributes (`waiver_expiry_date`, `vote_rationale_summary`, `public_disclosure_cutoff_days`), PII split (`stewardship_officer_email` ➔ `sat_proxy_ballot_pii`), and ISO 17442 `lei_code` / ISO 6166 `isin` Tier-1 BK rules | `SCEN-04` (`1x` doc-only), `SCEN-05` (hybrid + BK tiers), `SCEN-08` (PII sat split) |

---

## 5. VCS Check-In & Project Agent Configuration Blueprint (`REQ-34`)

> **Goal:** Check this scenario matrix into Git and wire it directly into `open-dv`'s native workspace agent configuration so **every future agent task** (testing, UAT, docs, website copy, diagrams, or walkthrough video generation) automatically discovers and enforces `SCEN-01..09+` without relying on tribal memory.

| Checked-In Path in `open-dv` | Discovery Mechanism (Antigravity / Claude Code / Swarm) | Purpose & Mandatory Behavior |
| :--- | :--- | :--- |
| `docs/29-discovery-grounding-and-evolution-scenarios.md` | Referenced `P0` spec (continuing archived [`docs/27`](archive/legacy-v1/27-unified-ontology-pipeline-requirements-and-uat.md) & [`docs/28`](archive/legacy-v1/28-unified-ontology-pipeline-design-and-plan.md)) | Authoritative, version-controlled single source of truth for `SCEN-01..09+`, semantic tiers (`exactMatch`, amber `closeMatch`, `Path B1`, `Path B2`), SQL type inference, privacy isolation, and multi-wave modes. **Living rule:** adding a new edge case (`SCEN-10+`) updates `docs/29` first. |
| `.agents/rules/discovery-and-grounding-scenarios.md` | Auto-loaded workspace rule under `.agents/rules/` (`< 24 KB`, matching `ontology-studio-learnings.md` pattern) | Requires any agent task writing/updating **tests/UAT**, **docs**, **`apps/opendv-website`**, or **tour scripts (`tour-data.ts`)** to read `docs/29` first, cover all active scenarios (`SCEN-01..09+`), keep `Concept/Hub` vs. `FIBO` vs. `Path B1` terminology exact, and update matching tests + docs together. |
| [`AGENTS.md`](../AGENTS.md) & [`CLAUDE.md`](../CLAUDE.md) | Root directory-based constitution auto-loaded by Antigravity, Claude Code, and CLI subagents | Register `docs/29-discovery-grounding-and-evolution-scenarios.md` (`P0`) in `AGENTS.md` §4 Navigation Table and add `.agents/rules/discovery-and-grounding-scenarios.md` + `docs/29` to `CLAUDE.md`'s mandatory reading order. |
| `apps/opendv-website/` | Active static V2 website & walkthrough showcase | Keeps [`OntologyDiagramSvg.tsx`](../apps/opendv-website/src/illustrations/OntologyDiagramSvg.tsx), [`OntologyDiagramSection.tsx`](../apps/opendv-website/src/sections/OntologyDiagramSection.tsx), and [`walkthrough-data.ts`](../apps/opendv-website/src/data/walkthrough-data.ts) aligned 1:1 with `docs/29`. |
| `.agents/skills/open-dv-workflow/SKILL.md` | Project skill loaded when running E2E verification, demos, or Q&A | Reference `docs/29` in `Workflow` & `opendv_qa_knowledge_index.md` so E2E workflow runs verify `SCEN-01..09` and Q&A answers stay grounded. |
| `tests/parity/test_v2_scenarios_registry.py` & `tests/docs/` | Enforced in `uv run pytest tests/parity/ tests/docs/ tests/architecture/ -v` | Fails CI if `docs/29`, `.agents/rules/discovery-and-grounding-scenarios.md`, `CLAUDE.md`/`AGENTS.md`, or `SCEN-01..09` scenario coverage drifts. |
