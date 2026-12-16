# Part 4: Layered Precedence, Contradiction Firewalls, Steward Control & Downstream Handoff

Across Parts 1–3, we established [the four Semantic Graph building blocks](/blog/ontology-concepts-attributes-enums/), inferred [calibrated structure and foreign keys locally from tables](/blog/ontology-from-structured-tables/), and retrieved [table-anchored, quote-verified enrichments from policy documents](/blog/ontology-enriching-unstructured-docs/).

Everything now converges at the **governance & commit boundary**. Three hard questions remain: What prevents unverified drafts from masquerading as certified evidence? What happens when policy prose directly contradicts physical database data? And how does the Semantic Graph hand clean contracts downstream to SQL synthesis—and evolve across future data waves without breaking existing tables?

![Layered Vocabulary Precedence, Quarantine Rules, Contradiction Firewalls, and Tiered Steward Control](/images/blog/ontology-governance-steward-handoff/governance-contradictions-handoff.svg "Part 4: Layered vocabulary precedence keeps project truth above external standards; prose-vs.-schema firewalls catch stale documentation before stewards commit.")

## 1. Layered Vocabulary Precedence & Quarantine

Real projects rarely rely on a single static vocabulary. A team may use a broad financial standard (`fibo`), layer on a company-specific YAML glossary, and pin explicit steward overrides on individual concepts. Rather than cloning and mutating standard files in place, Open-DV composes vocabularies through a **strict two-tier overlay** [\[1\]](#note-1-overlay-precedence-and-quarantine):

1. **Top Overlay — Active Project Graph & Steward Pins:** Merges the committed project ontology with in-run edits, steward clarifications, and concept pins—allowing stewards to elevate a domain match (`PINNED`) or silence an irrelevant standard class (`MUTED`).
2. **Base Reference Layer — Standard Pack or Glossary Reasoning:** In standard-pack mode, a project glossary outranks the active JCS reference pack (`fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, `schemaorg-b2b`) on ties (`Composite`); in glossary-only or cold-start modes, **`GlossaryKnowledgeSource`** evaluates multi-parent concept DAGs (`parent` / `parents`), symmetric `disjoint_with` / `inverse_of` graphs, table-context domain/range compatibility, and `DomainPack` `validator_id` alignment deterministically with zero silent fallback.

Just as critical is **quarantine** for unreviewed vocabularies:
- Unapproved cold-start drafts load in a quarantined draft state and mint **zero** certified evidence receipts until a steward confirms them.
- Imported bundle glossaries remain quarantined until their content hash is explicitly acknowledged—preventing supply-chain drift from sneaking into committed lineage.

## 2. Deterministic Contradiction Firewalls & Tiered Steward Control

Policy PDFs age poorly; databases reflect what production actually writes today. Before any document-derived proposal modifies the Semantic Graph, **six deterministic prose-vs.-schema firewalls** cross-check AI claims against empirical SQL profiles and salted foreign-key containment [\[2\]](#note-2-contradiction-checks-1-to-6-and-steward-control):

| Firewall Check | Condition Caught | Worked Asset Management Failure | Governance Outcome |
| :---: | :--- | :--- | :--- |
| **1. Enum Domain Mismatch** | Document defines an Enumeration missing codes observed in live rows. | Note lists `{NONE, HARD_BREACH}` while `esg_proxy.breach_severity` contains `WATCHLIST`. | Held for confirmation / waiver |
| **2. Uniqueness / Lock Violation** | Prose picks a low-cardinality or locked field as a Hub Business Key. | Note proposes `filer_cik` (`0.05` distinct ratio) or `cusip` in `esg_proxy` (`0.50` ratio) as unique BK. | Held for confirmation / waiver |
| **3. Active Column Deprecation** | Policy claims a column is "retired / unused" despite populated rows. | Old guide marks `cusip` deprecated while `holdings_13f` is `100%` populated. | Held for confirmation / waiver |
| **4. Keyless Entity Split** | Splitting a wide table creates a sub-Concept with zero business keys. | Extracting `CarbonScoreSummary` without binding `carbon_disclosure_id` as BK. | Held for confirmation / waiver |
| **5. PII Dismissal** *(Non-Waivable)* | Proposal flips an already-flagged PII attribute back to non-PII. | Agent attempts to un-flag `stewardship_officer_email` (`is_pii: false`). | **Hard-rejected in ALL governance modes** |
| **6. Relationship Containment Mismatch** | Prose proposes a Link/FK unsupported by empirical containment or inverted in direction. | Prose asserts `holdings_13f.filer_cik -> issuers.cik` despite `2%` reverse containment, or reverses child-to-parent direction. | Held for confirmation / waiver |

Notice how cleanly **server-side risk classification** complements these checks: the server ignores any risk label guessed by the agent and treats descriptive additions (synonyms, blank descriptions, citations) separately from **structural mutations** (new Concepts, Relationships, Enumerations, key authority edits, PII tags, or firewall hits). Through three **steward control profiles** (`structural` default, strict `all`, or batch-automated `off`), teams tune how aggressively structural changes pause for human sign-off—while non-waivable rules like PII protection and citation validity always stay locked shut [\[2\]](#note-2-contradiction-checks-1-to-6-and-steward-control).

## 3. 100% Column Accountability, Typed Deltas & Atomic CAS Commits

At revision commit time, an ontology cannot leave inconvenient source columns silently unaccounted for [\[3\]](#note-3-accountability-36-delta-ops-and-cas-commits):

1. **100% Column Accountability:** Every non-ignored source column must either bind cleanly to a Concept attribute, Relationship, or Enumeration—or receive an explicit human-confirmed exclusion record (`technical_surrogate`, `system_audit_metadata`, or `user_excluded` with rationale).
2. **Scoped Operation Vocabulary:** Mutations must belong to typed operation families partitioned by actor privilege: additive operations available to agents, destructive/breaking operations reserved strictly for human stewards (deletions, renames, reparenting, description overrides), and system-only rescoring passes.
3. **Compare-and-Swap (CAS) & Deterministic SemVer:** Each commit passes the parent `base_revision_id`, rejecting stale concurrent writers (`409 Conflict`), seals a canonical JSON SHA-256 digest, and bumps semantic versioning deterministically (`MAJOR` on breaking key/name removals, `MINOR` on additions, `PATCH` on edits/exclusions).

Explore Open-DV's interactive end-to-end grounding flow from source profiling through holds to verified Graph A (also featured on the [homepage](/#how-it-works)):

[diagram:ontology-grounding]

## 4. Compact Downstream Handoff & Day-2 Additive Evolution

Once committed, the Semantic Graph hands off to Stage-3 Data Vault modeling. Flooding SQL synthesis prompts with raw PDF quotes, rejected column lists, and verbose ontology provenance would burn context tokens and invite distraction. Instead, Open-DV produces a **token-budgeted compact view** [\[4\]](#note-4-compact-handoff-and-wave-2-evolution):

![Column Accountability, Atomic CAS Commit, Compact Context Handoff, and Wave-2 Additive Evolution](/images/blog/ontology-governance-steward-handoff/cas-commit-compact-wave2.svg "Part 4: Atomic CAS commits freeze Wave-1 ontology contracts, emit compact modeling context without verbose quote bloat, and evolve additively when Wave-2 feeds arrive.")

- **Retained for Modeling & Forward Contract Enforcement (`Gate V1b` + `CQ2Onto`):** Domain namespace, version, Concepts (scoped locally to each shard's tables + 1-hop neighbors), key tiers, collision codes, relationships, enumeration codes, PII flags, `temporal_role` bindings, human `user_excluded` column records, and `CompetencyQuestionSpec` contracts (`CQ2Onto` `ONT-AP-006`) flow downstream—prioritizing business key descriptions inside a bounded token budget so Stage-3 `Gate V1b` (`DV-STR-018..023`) proves the compiled Data Vault honors every committed Graph A guarantee.
- **Stripped at Boundary:** Raw PDF verbatim quotes, internal tool evidence logs, external taxonomy match internals, SQL type hints, and technical/audit column exclusions (`technical_surrogate` / `system_audit_metadata`, while human-confirmed `user_excluded` exclusions pass through explicitly as `user_excluded_columns`).

```json
{
  "ontology_version": "1.0.0",
  "concepts": [
    {
      "name": "ProxyBallot",
      "key_authority": "local_scoped",
      "governance_tags": ["PII_ISOLATION"],
      "attributes": [
        { "name": "proxy_ballot_id", "logical_type": "string", "is_business_key": true, "is_pii": false },
        { "name": "stewardship_officer_email", "logical_type": "string", "is_business_key": false, "is_pii": true, "pii_category": "email" }
      ]
    }
  ],
  "enumerations": [{ "name": "BreachSeverity", "codes": ["HARD_BREACH", "WATCHLIST", "NONE"] }]
}
```

### Surviving Wave 2 Without Breaking Wave 1

When Wave 1 ships to production, every deployed Hub business key, Link structure, and Satellite hash scope seals into an immutable **Evolution Lock**. Weeks later, Wave 2 arrives with European custody feeds adding `lei_code`, `isin`, `swift_bic`, `settlement_ccy`, and `custodian_fee_bps`:

- **Ontology Governance:** Blocks silent renames, deletions, or key-authority mutations on Wave-1 locked Concepts while allowing additive enrichment.
- **Warehouse Stability:** Existing `Issuer` (`cik`) and `Security` (`cusip`) Hubs stay untouched—no historical re-hashing storms! New attributes route cleanly into companion Wave-2 extension Satellites, `lei_code` and `isin` connect via Same-As crosswalk Links, and ISO codes become `Z0` enumerations.

Watch Open-DV's Stage-2 holds and clarification workflow live in this product walkthrough (click to load YouTube):

[youtube:tut-02-ontology-holds]

With Graph A committed, audited, and compacted cleanly, follow those exact contracts into our second mini-series: [Agentic Data Vault 2.0 Modeling (Part 1): Context, Holds, and Declarative Synthesis](/blog/agentic-modeling-context-and-synthesis/), or explore the full reference guide in the [Open-DV Ontology Lifecycle Glossary](/blog/ontology-lifecycle-glossary/).

---

## Implementation Notes & Source References

> [!NOTE]
> Exact Open-DV classes, `6` contradiction rule codes, `36` delta operations, compaction helpers, forward `Gate V1b` contracts, and Wave-2 evolution checks on `main` are mapped below.

#### Note 1: Overlay Precedence and Quarantine
`OverlayKnowledgeSource` ([`src/opendv/grounding/kernel/overlay.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/kernel/overlay.py)) layers `ProjectGraphASource` (with `ConceptMemorySpec` floors: `PINNED = 0.9200`, `MUTED` suppressed) over `build_reference_knowledge_source()` ([`_ontology_knowledge_ctx.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_ontology_knowledge_ctx.py): `CompositeKnowledgeSource`, `GlossaryKnowledgeSource` with multi-parent DAG, domain/range `TableReasoningContext`, `disjoint_with`/`inverse_of`, and `validator_id` reasoning in [`providers/glossary/_reasoning.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/grounding/providers/glossary/_reasoning.py), and `ReferencePackKnowledgeSource` serving `fibo-core`, `fhir-omop-core`, `isa95-gs1-core`, `tmf-sid-core`, and `schemaorg-b2b`). Quarantine blocks `GroundingReceipt` minting (`0` `server_verified` receipts) when `origin_kind="draft_glossary"` or `provenance="imported_unverified"` until confirmed via `opendv ontology glossary --project <id> --action confirm --expected-sha256 <sha>`.

#### Note 2: Contradiction Checks 1 to 6 and Steward Control
`detect_prose_schema_contradictions()` ([`src/opendv/service/workflows/_doc_contradictions.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_doc_contradictions.py) and [`_doc_contradictions_rel.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_doc_contradictions_rel.py)) evaluates `ContradictionCheckKind` ([`models/enrichment.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/enrichment.py)):
1. `ENUM_DOMAIN_MISMATCH` (`ColumnShapeStats.observed_enum_values` missed)
2. `BK_UNIQUENESS_OR_LOCK` (`>= 20`-row table with `distinct_ratio < 0.99` or `null_ratio > 0.01`, or `EvolutionLockSpec` collision)
3. `POPULATED_COL_DEPRECATION` (deprecation terms on populated SQL column)
4. `KEYLESS_VALUE_OBJECT_SPLIT` (`>= 2` attrs, `0` BKs, `0` patterns, `0` PKs)
5. `PII_DISMISSAL` (non-waivable; hard-blocked via `ONT_EVO_CONTRACT_VIOLATION`)
6. `RELATIONSHIP_CONTAINMENT_MISMATCH` (prose `AddRelationship` checked against empirical `PkContainmentOverlap`, zero-padded type bridges, and parent/child directionality)

Checks 1–4 and Check 6 emit `PROSE_SCHEMA_CONTRADICTION` and require an `OntologyWaiverSpec` (`rationale >= 20` non-whitespace chars). Server risk classification (`classify_delta_risk()` -> `LOW_DESCRIPTIVE` vs. `HIGH_STRUCTURAL`) and `--steward-control` (`structural` default / `all` / `off` across `verify_and_classify_enrichment_deltas` and `coord_propose_ontology_delta`) live in [`_doc_enrichment_verify.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/service/workflows/_doc_enrichment_verify.py). See [Steward Control Tiers](/blog/ontology-lifecycle-glossary/#steward-control-tiers-steward-control-and-risk-classification).

#### Note 3: Accountability 36 Delta Ops and CAS Commits
`enforce_ontology_commit_gates()` checks `ColumnExclusionSpec` (`category` in `{"technical_surrogate", "system_audit_metadata", "user_excluded"}`, `rationale >= 15` chars, `confirmed_by="human"`), `check_base_revision_match()` (`409 REVISION_CONFLICT`), RFC 8785 JCS `content_sha256`, and all **`36` `OntologyDelta` operations** (`16` `AGENT_ADDITIVE_OPS` + `19` `HUMAN_ONLY_OPS` incl. conditional `UpdateRelationshipMetadata` + `1` `SERVER_ONLY_OPS` `RescoreExternalMapping`) in [`src/opendv/models/ontology_deltas.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/models/ontology_deltas.py). Full breakdown: [Operation Families](/blog/ontology-lifecycle-glossary/#operation-families-agentadditiveops-humanonlyops-serveronlyops).

#### Note 4: Compact Handoff and Wave 2 Evolution
- **Compact Modeling Context & Forward `Gate V1b` / `CQ2Onto` Handoff:** `_compact_ont()` in [`src/opendv/modeling/_prompt_helpers.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/modeling/_prompt_helpers.py) keeps shard-scoped `concepts` (+1-hop), `relationships`, `enumerations` (first `12` codes), and `<= 4,000`-token `attr_descriptions`, while stripping `source_citations`, `mcp_evidence`, `external_mappings`, `parent_concept_uri`, `sql_type_hint`, `nullable`, and non-user `column_exclusions` (retaining human-confirmed `user_excluded` entries under `user_excluded_columns`). Downstream, full `GraphAOntology` contracts feed Stage-3 `Gate V1b` ([`verifier/_v1b_ontology_alignment.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v1b_ontology_alignment.py), `_v1b_tier_temporal.py`: `DV-STR-018..023`) and `CompetencyQuestionSpec` (`ONT-AP-006` -> `CQ2SQL`). See [Stage-3 Modeling Handoff](/blog/ontology-lifecycle-glossary/#stage-3-modeling-handoff-compactont).
- **Wave-2 Locks (`wave2_eu_custody_lei_and_drift.parquet`, `240` rows):** Enforced in Stage 2 via `check_evolution_locks_diff()` (`ONT_EVO_CONTRACT_VIOLATION` / `lock_advisories`) and in Stage 3 Gate `V5` (`DV-EVO-001..004, 006..008`) via [`src/opendv/verifier/_v5_evolution.py`](https://github.com/nogoo9/open-dv/blob/main/src/opendv/verifier/_v5_evolution.py).
