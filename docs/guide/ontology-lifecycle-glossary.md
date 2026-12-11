# Open-DV Ontology Lifecycle Glossary

This reference defines the plain-English vocabulary, Graph A schema objects, grounding receipts, unstructured enrichment structures, and 36 mutation operations used across Open-DV Stage 2 ontology modeling and Stage-3 Data Vault handoff.

## 1. Lifecycle Vocabulary: Stages, Steps, Phases, and Waves

Open-DV separates user-facing workflow stages from internal pipeline steps, Stage-2 discovery phases, and wave lifecycle states.

| Term | Scope | Meaning in Open-DV v2.1.0 |
| :--- | :--- | :--- |
| Stage 1 to Stage 4 | Web Workbench UI | User-facing workflow: Stage 1 Setup, Stage 2 Concepts, Stage 3 Vault, Stage 4 Export. |
| Step 1 to Step 7 | Internal Engine / Docs | Internal service pipeline phases (for example Step 4 Discovery, Step 5 Explorer, Step 6 Modeling, Step 7 Storage Emitters). |
| Mode-1 vs. Mode-2 | Execution Mode | Mode-1 runs stateless CLI commands (`opendv ontology ...`, `opendv model ...`) with zero `.opendv/` writes; Mode-2 runs stateful managed projects via FastAPI (`OpenDVService`) and Workbench. |
| Document Scan (`document_scan`) | Stage-2 Pre-Phase | `#269` knowledge-first discovery phase that indexes attached documents into `DocumentBlockIndex` before Phase A or Phase B (zero LLM calls when no docs are attached). |
| Phase A, Hold, Phase B | Cold-Start `arbitrary` Mode | Phase A drafts `BootstrapDraftOutput` (`0` server receipts); Hold (`HOLD_CHECKPOINTED`) awaits human glossary approval; Phase B grounds tables and docs against the pinned overlay. |
| Wave-1 (`OPEN`) | Initial Baseline | First baseline modeling wave where sources attach, Graph A commits, and `VaultSchemaIR v2.0` builds. |
| `CERTIFIED` and `SEALED` | Wave Verification States | `CERTIFIED` means symbolic `V1..V6b` and DuckDB `V6` proofs passed; `SEALED` freezes committed ontology/IR pins behind `EvolutionLockSpec`. |
| Wave-2 (`Wave N+1`) | Additive Schema Evolution | Subsequent wave auto-opened after a wave is sealed; requires non-destructive changes (`sat_*_ext_*`, `CAST(NULL AS ...)` projections, `sal_*`). |

- **Graph A** (`GraphAOntology`): Business-semantic model committed in Stage 2 before physical SQL DDL or Data Vault tables exist in Stage 3 (`Graph B` / `CertifiedVaultIR`).
- **Two-Layer Storage**: Durable revisions, waves, and `23` `ArtifactKind` items live in `project.sqlite`; transient job leases, logs, and `RUNTIME_USER_VERSION = 4` coordination tables (`22` `RuntimeCoordinationStore` methods) live in `.runtime/runtime.sqlite`.
- **Anti-Pattern Codes**: Synchronous Stage-2 and Mode-1 checks enforce `ONT-AP-001..003` (keyless concepts, single-source silo concepts, low-cardinality concept vs. enumeration splits); Stage-3 Gate `V6b` enforces `ONT-AP-001..005` plus `DV-AP-001..012` (`balanced` blocks `DV-AP-001, 003, 009, 010, 011`).

## 2. Core Graph A Objects and Fields

The root Stage-2 model in `src/opendv/models/ontology.py` is `GraphAOntology`, serialized as YAML or JSON (`extra="forbid"`).

### GraphAOntology Root Fields

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `ontology_version` | `str` | Semantic or monotonic version string for this ontology revision. |
| `domain_namespace` | `str` | Domain namespace prefix used for canonical concept, link, and enum URIs. |
| `concepts` | list of `CanonicalBusinessConcept` | Business entities (Hub candidates) in the domain. |
| `relationships` | list of `OntologyRelationship` | Unit-of-Work relationships (Link candidates and role-playing links). |
| `enumerations` | list of `OntologyEnumeration` | Bounded reference code vocabularies (`ref_*` candidates). |
| `column_exclusions` | list of `ColumnExclusionSpec` | Human-confirmed column exclusions satisfying 100% column accountability. |

### CanonicalBusinessConcept Fields

A `CanonicalBusinessConcept` (CBC) represents an enduring business entity identified by a natural business key (never a source table dump).

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `concept_uri` | `str` | Unique canonical URI identifying the concept across waves. |
| `concept_name` | `str` | Human-readable singular business entity name (for example Customer, Position, Patient Encounter). |
| `description` | `str` | Business definition grounded in catalog comments, sidecars, or verified document citations. |
| `parent_concept_uri` | `str` or `null` | Optional super-concept URI for specialization hierarchies. |
| `key_authority_tier` | `KeyTierEnum` | Key scope governing collision resistance; see [Key Authority Tiers and BKCC](#5-key-authority-tiers-and-bkcc). |
| `key_authority_patterns` | list of `KeyAuthorityPattern` | Column naming patterns and BKCC rules across source feeds. |
| `bkcc_default` | `str` or `null` | Default Business Key Collision Code prefix when the tier permits static assignment. |
| `governance_tags` | list of `str` | Compliance and classification tags (for example PII, regulated, restricted). |
| `governance_constraints` | mapping of `str` to `str` or list of `str` | Key-value governance rules attached to the concept. |
| `attributes` | list of `ConceptAttribute` | Descriptive and key attributes owned by this concept. |
| `synonyms` | list of `str` | Alternate business or source-system names matched during grounding. |
| `external_mappings` | list of `ExternalMapping` | Verified FIBO or domain-pack alignments backed by receipts. |
| `table_bindings` | list of `ConceptTableBinding` | Source tables and columns bound to this concept. |
| `source_citations` | list of `DocumentCitationRef` | Exact Gate `V4` character-span document citations supporting this concept. |
| `mcp_evidence` | list of `ExternalMcpEvidenceRef` | External Model Context Protocol query receipts when external lookup tools contributed evidence. |

## 3. Attributes, Table Bindings, and Column Exclusions

Stage 2 accounts for 100% of profiled non-ignored columns through either `ConceptAttribute` / `ConceptTableBinding`, relationship/enumeration bindings, or `ColumnExclusionSpec`.

### ConceptAttribute Fields

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `name` | `str` | Canonical attribute name in Graph A. |
| `logical_type` | `PortableLogicalType` | Physical-neutral type descriptor independent of target warehouse SQL. |
| `sql_type_hint` | `str` | Informational SQL type observed during local source profiling. |
| `nullable` | `bool` | Whether NULL values are permitted in upstream sources. |
| `is_business_key` | `bool` | True if this attribute forms part of the concept business key. |
| `is_pii` | `bool` | True when deterministic PII scanners or stewards classify the field as sensitive (`PII_DISMISSAL` blocks agents from flipping `true` to `false`). |
| `pii_category` | `str` or `null` | Optional PII category label (for example `email`, `ssn`, `iban`, `phone`). |
| `enum_uri` | `str` or `null` | Optional URI linking to an `OntologyEnumeration` when values come from a bounded code set. |
| `standard_property_uri` | `str` or `null` | Optional external standard property URI (such as a FIBO data property). |
| `description` | `str` or `null` | Optional business description (up to `512` characters) enriched from comments or docs. |
| `synonyms` | list of `str` | Domain synonyms observed across sources. |
| `source_citations` | list of `DocumentCitationRef` | Gate `V4` document citations justifying descriptions or PII rules. |

### ConceptTableBinding Fields

- `source_id`: Canonical source system identifier (for example `sec_edgar` or `ehr_core`).
- `table_id`: Source table identifier inside that source feed.
- `col_name`: Physical column name in the profiled table.
- `attribute_name`: Optional target `ConceptAttribute.name` bound by this column (`null` when acting as an entity anchor without a dedicated attribute).

### ColumnExclusionSpec Fields

Every excluded source column must be recorded cleanly in `GraphAOntology.column_exclusions` with human sign-off (`ONT_EVO_CONTRACT_VIOLATION` rejects unconfirmed exclusions).

| Field | Value / Constraint | Meaning |
| :--- | :--- | :--- |
| `source_id` | `str` | Source system identifier owning the excluded column. |
| `table_id` | `str` | Source table identifier owning the excluded column. |
| `col_name` | `str` | Excluded column name. |
| `category` | `technical_surrogate`, `system_audit_metadata`, `user_excluded` | Why the column does not enter a Hub, Link, or Satellite. |
| `rationale` | `str`, `min_length >= 15` | Non-trivial human explanation recorded for audit traceability. |
| `confirmed_by` | `"human"` literal | Always `"human"`; autonomous agents cannot self-confirm column omissions. |

## 4. Relationships, Role-Playing Links, and Enumerations

Associations between concepts become `OntologyRelationship` records (future Links), while bounded reference vocabularies become `OntologyEnumeration` records (future Zone `Z0` reference tables). Note that `target_link` and `target_reference_table` carry logical naming hints without specifying SQL `CREATE TABLE` DDL or physical column hashing.

### OntologyRelationship Fields

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `relationship_uri` | `str` | Unique canonical relationship URI. |
| `relationship_name` | `str` | Human-readable relationship name describing the Unit of Work. |
| `source_concept_uri` | `str` | Origin concept URI. |
| `target_concept_uri` | `str` | Destination concept URI. |
| `cardinality` | `ONE_TO_ONE`, `ONE_TO_MANY`, `MANY_TO_ONE`, `MANY_TO_MANY` | Structural multiplicity driving Stage-3 Link design. |
| `target_link` | `str` (required) | Logical Zone `Z2` Link naming hint (`lnk_*`). |
| `grain_semantics` | `str` | Unit-of-Work grain rule explaining what makes one link instance unique. |
| `description` | `str` | Business definition of the interaction. |
| `standard_property_uri` | `str` or `null` | Optional standard predicate URI (for example FIBO object property). |
| `role_uri` | `str` or `null` | Optional semantic role URI for Role-Playing Links (for example Attending Physician vs. Primary Care Physician). |
| `played_by_uri` | `str` or `null` | Underlying base Concept URI when `role_uri` designates a role played by another entity (such as Person or Organization). |
| `source_table_id` | `str` or `null` | Origin source table identifier. |
| `source_col_name` / `target_col_name` | `str` or `null` | Single-column origin FK and target key column hints. |
| `source_col_names` / `target_col_names` | list of `str` | Ordered origin/target column lists supporting composite `arity 2..4` FKs. |
| `source_anchor_col_name` / `source_anchor_col_names` | `str` or list of `str` | Optional origin anchor columns when the driving Hub key differs from the FK. |
| `link_attributes` | list of `ConceptAttribute` | Optional payload attributes owned directly by transactional (`t_lnk_*`) links. |
| `source_citations` | list of `DocumentCitationRef` | Gate `V4` document citations supporting the relationship grain. |

### OntologyEnumeration Fields

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `enum_uri` | `str` | Unique canonical enumeration URI. |
| `enumeration_name` | `str` | Human-readable lookup domain name (for example Encounter Status or Investment Discretion). |
| `target_reference_table` | `str` (required) | Logical Zone `Z0` reference table naming hint (`ref_*`). |
| `codes` | mapping of `str` to `str` | Normalized mapping from valid code tokens (`1`, `OP`, `SOLE`) to plain-English labels. |
| `description` | `str` | Business scope of the reference list. |
| `standard_uri` | `str` or `null` | Optional external standard taxonomy URI. |
| `source_table_bindings` | list of `ConceptTableBinding` | Source columns governed by this enumeration. |
| `source_citations` | list of `DocumentCitationRef` | Gate `V4` citations explaining undocumented codes (such as clinical status or policy definitions). |

## 5. Key Authority Tiers and BKCC

Raw source keys frequently collide across independent upstream systems (such as two feeds using auto-increment integers `1, 2, 3`). `KeyTierEnum`, `KeyAuthorityPattern`, and Business Key Collision Codes (`BKCC`) prevent accidental Hub merges.

| Tier (`KeyTierEnum`) | Collision Guarantee | Typical BKCC Policy (`bkcc_policy`) |
| :--- | :--- | :--- |
| `TIER_1_GLOBAL_STANDARD` | Globally unique standard identifiers (ISIN, LEI, CUSIP, ISO country codes). | Static standard authority prefix (`iso`, `gleif`, `figi`); sources share one Hub cleanly without per-system disambiguation. |
| `TIER_2_ENTERPRISE_SOR` | Managed uniquely inside an authoritative enterprise System of Record (`SOR`), such as ERP `company_code` or Master MRN. | Enterprise SOR authority prefix (`sap_prod`, `epic_ehr`); secondary feeds require explicit Same-As Link (`sal_*`) or key mapping. |
| `TIER_3_LOCAL_SCOPED` | Local to one source application or site (auto-increment `id`, legacy sequence numbers). | Per-source collision scope (`source_system` / site BKCC injected into length-prefixed hash key inputs). |

- **KeyAuthorityPattern Fields**: `tier` (`KeyTierEnum`), `authority_name` (`str`), `column_patterns` (list of matching column patterns), and `bkcc_policy` (string rule specifying collision code derivation).
- **Dual Zero Keys** (`-1` and `-2`): Deterministic Data Vault 2.0 hashing reserves `-1` (all-zeros hash `'0'*64`) for missing or unknown foreign keys and `-2` (all-`f` hash `'f'*64`) for upstream invalid or error keys, paired with null token `'-1:^^'` inside length-prefixed `<octet_len>:<val>` serialization.

## 6. Grounding Paths, Receipts, and Domain Modes

Grounding aligns source table metadata and document passages to business concepts across three Domain Modes without trusting unverified LLM guesses.

### Domain Modes (`domain_mode`)

| Domain Mode | Knowledge Provider Stack | Hold Behavior |
| :--- | :--- | :--- |
| `fibo` | Bundled EDM Council FIBO Pack v2 (`2,240` classes, `767` properties, `942` individuals) under `OverlayKnowledgeSource`. | Proceeds directly through matching with high-confidence FIBO `Path A` pins or empirical `Path B1`. |
| `glossary` | User-supplied YAML glossary (`<= 8 MiB` local / `<= 2 MiB` HTTP) layered over FIBO in `OverlayKnowledgeSource`. | Proceeds directly once custom glossary terms validate (`validate_glossary_references`). |
| `arbitrary` | Cold-start domains (Healthcare EHR, Retail, Logistics) with zero pre-existing taxonomy. | Runs `Phase A` (`BootstrapDraftOutput`, `origin_kind="draft_glossary"`, `0` receipts) -> pauses at steward Hold -> runs `Phase B` once pinned. |

### Grounding Paths (`Path A`, `Path B1`, `Path B2`) and Provenance

- **Path A (Standard Alignment)**: Matches a column or table anchor directly to a pinned FIBO or YAML class using `ExternalMapping` (`mapping_type` = `skos:exactMatch` or `skos:closeMatch`, quantized confidence `>= 0.65`) and mints a `GroundingReceipt`.
- **Path B1 (Empirical / Document-Supported)**: Grounds concepts when domain packs have no exact standard class, combining `ColumnShapeStats`, composite `PkContainmentOverlap`, sidecar/catalog descriptions, and Gate `V4`-verified `DocumentCitationRef` evidence.
- **Path B2 (Quarantined Hold / Clarification)**: Suspends ambiguous candidates (`ReviewReason`: `competing_candidates`, `wide_confidence_interval`, `elevated_null_probability`, `unverified_masked_values`, `close_match_nuance`) for human resolution before commit.
- `OverlayKnowledgeSource`: 3-layer precedence resolver merging pinned Wave overlays above active custom YAML glossaries and the base FIBO Pack v2.
- **GroundingReceipt Quarantine Rules**: Unapproved Phase-A drafts carry `origin_kind="draft_glossary"` and produce zero `server_verified` receipts; bundles imported via `.opendv.zip` mark pins `"imported_unverified"` until confirmed (`opendv ontology glossary --action confirm`). Rejects `skos:relatedMatch` predicates in `ExternalMapping`.

## 7. Unstructured Enrichment, Steward Control, and Contradictions

Introduced in `#269` (`src/opendv/models/enrichment.py`), structured-anchored enrichment replaces blind prose mining with deterministic block indexing and contradiction staging.

### Structured Anchors and Block Retrieval

| DTO / Mechanism | Role in Pipeline |
| :--- | :--- |
| `ParsedDocumentIR` | Immutable output of `opendv.parsing` (`liteparse` PDF parser, `python-docx`, Markdown/text) plus fail-closed approved local Tesseract OCR (`OcrPageReceipt`) preserving canonical `PageSlice` character offsets. |
| `DocumentBlockIndex` | Searchable structural index built during `"document_scan"` (`strips repeating headers/footers`, synthesizes topical windows for heading-less docs, shrinks blocks cleanly around PII and email/chat speaker attributions). |
| `ClusterAnchorInventory` | Per-cluster retrieval query containing cleaned `descriptions_by_table`, `preliminary_concepts`, `BlindSpotSignal` items (`wide_table`, `fk_less_table`, `competing_bks`, `coded_column`, `cryptic_unmapped`), `cross_cluster_stubs`, and safe non-PII `safe_enum_literals`. |
| Soft Pooling & `cross_cutting_blocks` | Scores intact blocks for each cluster (`pool_source` = `direct_pool`, `cross_cutting_policy`, `lexical_fallback`) and hoists shared multi-cluster policy blocks into `cross_cutting_blocks` rather than hard-siloing every paragraph. |
| `StructuredEnrichmentPacket` | Bounded (`<= 48 KiB`), PII-sanitized packet (`RetrievedDocumentBlock` list + `EnrichmentRetrievalMetrics`) returned by Mode-1 `--profile --doc` and Mode-2 `browse_documents` (`<= 4` calls) / `opendv ontology docs {sections,search,read}`. |

### Steward Control Tiers (`--steward-control`) and Risk Classification

`EnrichmentDeltaBatch` wraps `EnrichmentProposedOp` proposals and `EnrichmentCitationProposal` spans verified synchronously through Gate `V4` (`src/opendv/verifier/_citation_verify.py`). Server verification classifies accepted deltas into two risk tiers:

- `LOW_DESCRIPTIVE`: Synonyms, concept/attribute/enumeration descriptions, enumeration code labels, and verified `source_citations` that enrich documentation without changing physical keys or vault structure.
- `HIGH_STRUCTURAL`: New concepts from wide-table splits, new relationships, key-authority changes, new enumerations, or setting `is_pii=True`.

| `--steward-control` Value | Mode-1 & Mode-2 Behavior |
| :--- | :--- |
| `structural` (default) | Completes Stage 2 in one pass; stages `HIGH_STRUCTURAL` proposals and Checks 1–4 contradictions for steward sign-off. |
| `all` | Pauses (`HOLD_CHECKPOINTED`) whenever any `HIGH_STRUCTURAL` enrichment delta is proposed before committing Graph A. |
| `off` | Auto-applies verified non-conflicting deltas without staging structural holds; `PII_DISMISSAL` and unresolved Gate `V4` citations remain hard-blocked in every mode. |

### Deterministic Contradictions (Checks 1 to 5)

Before Graph A accepts document-derived proposals, server verification runs five deterministic prose-vs.-schema checks:

| Check Kind (`ContradictionCheckKind`) | Trigger Condition | Outcome |
| :--- | :--- | :--- |
| Check 1 (`ENUM_DOMAIN_MISMATCH`) | Observed data values or document codes conflict with proposed/existing enumeration codes. | Quarantined as `PROSE_SCHEMA_CONTRADICTION` (waivable with human rationale). |
| Check 2 (`BK_UNIQUENESS_OR_LOCK`) | Document claim proposes a business key contradicted by uniqueness/containment stats or `EvolutionLockSpec`. | Quarantined as `PROSE_SCHEMA_CONTRADICTION` (or downgraded on Wave N+1 lock). |
| Check 3 (`POPULATED_COL_DEPRECATION`) | Prose calls a column "unused/deprecated" while profiling shows populated non-null data. | Quarantined as `PROSE_SCHEMA_CONTRADICTION`. |
| Check 4 (`KEYLESS_VALUE_OBJECT_SPLIT`) | Proposal introduces a standalone Concept without business-key evidence (`ONT-AP-001` parity). | Quarantined as `PROSE_SCHEMA_CONTRADICTION`. |
| Check 5 (`PII_DISMISSAL`) | Proposal sets `UpdateAttributeMetadata(is_pii=False)` on a column flagged PII (`is_pii=True`). | Hard-blocked unconditionally across all `--steward-control` settings. |

## 8. The 36 OntologyDelta Operations and Stage-3 Handoff

Graph A mutates strictly through `36` typed `OntologyDelta` operations defined in `src/opendv/models/ontology_deltas.py`, committed under RFC 8785 JCS Compare-And-Swap (`CAS`, `If-Match` / `--expected-sha256`). Note that `UpdateRelationshipMetadata` appears in both conditional-agent and human sets depending on whether key/cardinality grain changes.

### Operation Families (`AGENT_ADDITIVE_OPS`, `HUMAN_ONLY_OPS`, `SERVER_ONLY_OPS`)

| Op Family | Count | Permitted Operations | Governance Boundary |
| :--- | :---: | :--- | :--- |
| `AGENT_ADDITIVE_OPS` | `16` | `AddConcept`, `AddAttribute`, `AddRelationship`, `AddEnumeration`, `AddEnumerationCode`, `AddSynonym`, `AddExternalMapping`, `SetParentConcept`, `SetDescription`, `SetConceptKeyAuthority`, `SetConceptGovernanceTags`, `UpdateAttributeMetadata`, `AddTableBinding`, `AddSourceCitation`, `AddMcpEvidence`, `AddKeyAuthorityPattern` | Safe additive ops agents may propose; structural splits risk-tier under `--steward-control`; `UpdateAttributeMetadata(is_pii=False)` is hard-blocked. |
| `AGENT_CONDITIONAL_ADDITIVE_OPS` | `1` (shared) | `UpdateRelationshipMetadata` | Allowed for agents only when adding non-breaking descriptions/citations or non-structural metadata without mutating grain. |
| `HUMAN_ONLY_OPS` | `19` | `ReparentConcept`, `ClearParentConcept`, `DeleteConcept`, `RenameConcept`, `RemoveAttribute`, `RemoveExternalMapping`, `RemoveSynonym`, `DeleteRelationship`, `DeleteEnumeration`, `RemoveEnumerationCode`, `ChangeDomainNamespace`, `ReviseDescription`, `RepinExternalMapping`, `RemoveTableBinding`, `RemoveSourceCitation`, `RemoveMcpEvidence`, `RemoveKeyAuthorityPattern`, `UpdateRelationshipMetadata`, `UpdateEnumerationMetadata` | Restricted to human stewards in Workbench or CLI/REST because destructive renames, removals, or namespace changes break Wave downstream lineage. |
| `SERVER_ONLY_OPS` | `1` | `RescoreExternalMapping` | Emitted exclusively by deterministic grounding/fibo-sync server passes when rescoring pinned packs (`rescore`, `repin`). |

### Stage-3 Modeling Handoff (`_compact_ont()`)

Once Graph A clears Gate-3 checks and 100% column accountability, Stage 3 modeling (`@ship-vault` / `VaultService`) receives a compact ontology projection built by `_compact_ont()` in `src/opendv/modeling/_prompt_helpers.py`. Raw `source_citations` and verbose `external_mappings` are stripped to stay within modeling token budgets while preserving concept descriptions, `key_authority_patterns`, `governance_tags`, `governance_constraints`, enumerations, relationships, and cluster-scoped attributes.
