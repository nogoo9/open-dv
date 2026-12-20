# `open-dv` EGM Design Sitemap (`docs/designs/SITEMAP.md`)

> Canonical Elephant-Goldfish Model (EGM) design index for `open-dv`.
>
> - **Scratch artifacts (unapproved briefs, WIP drafts, review & drift reports):** Written to `.dev/docs` (`EGM artifact directory: .dev/docs`, gitignored) and never committed prior to human sign-off.
> - **Approved EGM design specifications:** Promoted into `docs/designs/<feature>.md` and indexed in Section 1 below.
> - **Project Elephant context skill:** [`.agents/skills/open-dv-elephant/SKILL.md`](../../.agents/skills/open-dv-elephant/SKILL.md)

## 1A. Living Entry Points

- [`ARCHITECTURE.md`](../ARCHITECTURE.md) - Living DAG, 4-Stage/Steps 1-7, SQLite stores, surfaces.
- [`AGENTS.md`](../../AGENTS.md) · [`CLAUDE.md`](../../CLAUDE.md) · [`DESIGN.md`](../../DESIGN.md) - 15 DV 2.0 invariants, agent entrypoint, AA tokens.
- Components: [`parsing`](../components/parsing/README.md) · [`grounding`](../components/grounding/README.md) · [`modeling`](../components/modeling/README.md) · [`constraints`](../components/constraints/README.md) · [`scoring`](../components/scoring/README.md) · [`project`](../components/project/README.md) · [`conformance`](../components/conformance/README.md)
- [`16-cli-reference.md`](../16-cli-reference.md) (119 subcommands / 17 entries) · [`29`](../29-discovery-grounding-and-evolution-scenarios.md)-[`32`](../32-v2-user-experience-and-scenario-guide.md) (V2 guides)
- Research Notes: [Agentic Ontology Discovery & Verified DV 2.0](../research/agentic-ontology-dv2-research.md)

## 1B. Historical Feature Design Records

- [Platform Vision](platform-workflow-vision.md) (Active) - 4-Stage / Steps 1-7 lifecycle.
- [Clean-Sheet V2](v2-clean-sheet-architecture.md) (v2.0.0) - 5-layer DAG, VaultSchemaIR v2.0, 36 codes.
- [Workbench UI v2](v2-workbench-ui-design.md) (v2.0.0; Superseded) - Initial 7-step UI mock-ups.
- [Grounding & FIBO v2](ontology-grounding-engine-and-fibo-pack.md) (Impl) - KnowledgeSource SPI, FIBO v2.
- [Arbitrary Grounding](arbitrary-domain-grounding-and-glossary-bootstrap.md) (v2.0.0) - Glossary bootstrap, containment.
- [DV 2.0 Modeling](dv2-modeling-engine-and-governance.md) (v2.0.0) - Step-6 synthesis, preferences, opendv model.
- [Harness Readiness](harness-readiness-and-cli-parity-design.md) (v2.0.0) - Readiness, keyring, CLI parity.
- [Parsing Engine](unstructured-parsing-engine.md) (v2.0.0) - liteparse/DOCX/MD parser, opendv parse.
- [Unstructured Step 4](unstructured-ontology-grounding-and-step4-unification.md) (Impl) - Doc grounding, Step-4 MCP.
- [Structured-Anchored Enrichment](structured-anchored-unstructured-enrichment.md) (Status: Implemented) - Cluster-anchored 3-channel block retrieval, unified Gate V4, `--steward-control`, `_compact_ont()`.
- [Generalize Unstructured Enrichment](generalize-unstructured-document-enrichment.md) (Implemented) - Domain-neutral "document_scan", soft pooling, Mode-1 docs CLI, metadata & ONT-AP enforcement.
- [Project State](project-state-component.md) (Impl) - Split SQLite, wave seal, 25 kinds, .opendv.zip.
- [App E2E Redesign](app-e2e-experience-redesign.md) (Impl) - 4-Stage Workbench, Project Hub, /guide.
- [Website & Video](educational-website-and-dual-video-redesign.md) (Impl) - Bun/React SSG, 3-wave diagrams, video.
- [Engineering Blog](website-engineering-blog-and-ia-refactor.md) (Impl) - /blog/ IA refactor, workflow.yml, parity.
- [Stage 1 Queue & OCR](stage1-upload-ocr-queue-and-catalog.md) (v2.1.0) - Upload queue, OCR, Sources/Catalog.
- [Stage 2 Enhancements](stage-2-business-concepts-enhancements.md) (v2.1.0) - Progress SSE, visual glossary, coverage.
- [Stage 2 Binding Fixes](stage2-binding-grounding-accountability-and-ui-fixes.md) (v2.1.0) - Backfill, r8, coverage parity.
- [Stage 3 Visibility](stage-3-modeling-visibility-and-interrupts.md) (v2.1.0) - Telemetry, /preview, interrupts, decisions.
- [v2.1.0 Release Plan](v2.1.0-release-readiness-and-consolidation.md) (Implemented) - ARCHITECTURE.md, tests/live/, workflow.yml.
- [v2.1.0 Final Docs, Glossary & Blog Overhaul](v2.1.0-final-docs-glossary-and-blog-overhaul.md) (Implemented, 2026-12-11, Eterna2) - Final 2.1.0 parity, Ontology Lifecycle Glossary (site + /guide), 4-part ontology series, screenshots & skills.
- [CI/CD Hardening & Resilience](cicd-security-and-resilience.md) (Implemented; 2026-12-11; Eterna2) - CI/CD workflows, GitHub rulesets, scripts, pack loader; Phase 0 alerts, SHA pinning, SARIF gate, sharded CI, PyPI-first CD.
- [Vault Constraints & Scoring Components](vault-constraints-and-scoring-components.md) (Approved; 2026-12-15; Eterna2) - Layer-2 `constraints/` & `scoring/`, `simulate_patch_plan()`, dual-mode CLI/REST, `--profile analysis` MCP, upgraded `V8`, `runtime.sqlite`-cached `dv-preseal-brief`, Stage-3 tabs & PR 1–2 staging.
- [Enterprise 100k-Table Scaling](enterprise-100k-table-scaling.md) (Implemented `v2.4.0`; 2026-12-20; Eterna2) - `models/`, `project/`, `sources/`, `grounding/`, `verifier/`, `storage/`, `modeling/`, `service/`, `api/`, `cli/`, `web/`; in-place Merkle JCS `entity_blobs` & streaming `.opendv.zip`, `O(V + E)` super-node/IDF partitioning, conditional `Stage 3A/3B` + AIMD checkpoints, micro-batched DuckDB V6, Git Enterprise Conformance Pack (`mounted_contracts`, `HUB_FEEDER`, `vw_port_*`), Step-7 Estate Verification SQL packs & `:8420` LOD UI.

## 2. Active Domain Mathematics, Hardening Guardrails & Active ADRs

| Document | Scope Preserved vs. Retired V1 References |
| :--- | :--- |
| [`docs/00-mission-vision-and-functional-requirements.md`](../00-mission-vision-and-functional-requirements.md) | Keep Mission & `FR-DOM-*` / `FR-VER-*` / `FR-INT-*`; V1 `final_canonical_ir.json` / `final_four_zone.sql` references superseded by `VaultSchemaIR v2.0` + Step 7. |
| [`docs/01-core-modelling-spec.md`](../01-core-modelling-spec.md) | Active Data Vault 2.0 entity definitions (`hub_*`, `lnk_*`, `t_lnk_*`, `sat_*`, `mas_*`, `esat_*`, `sal_*`, `ref_*`, `pit_*`, `brg_*`, Zero/Ghost records). |
| [`docs/02-schema-stability-and-evolution.md`](../02-schema-stability-and-evolution.md) | Active schema stability invariants (`INV-01..06`), additive evolution (`EVO-01..08`), and anti-patterns (`AP-01..15`). |
| [`docs/04-unstructured-and-multimodal-dv2.md`](../04-unstructured-and-multimodal-dv2.md) | Keep `Rules U1–U4` and `Tier-U1..U3` gating; `chunk_id` spans and V1 `AI_PROVENANCE_SATELLITE` columns superseded by Flow B `(doc_id, page_number, char_start, char_end)` and V2 provenance schema. |
| [`docs/05-elm-calculus-and-reference-algorithms.md`](../05-elm-calculus-and-reference-algorithms.md) | Active `Algorithms A.1–A.9b` and `Algorithm A.5` length-prefixed UTF-8 SHA-256 spec. |
| [`docs/14-end-to-end-consistency-and-scenarios-audit.md`](../14-end-to-end-consistency-and-scenarios-audit.md) | Keep `BUG-01..08` hash/FK/span/temporal invariants; closed V1 issue numbers `#30–#44` historical. |
| [`docs/DV2_AGENT_REFERENCE_GUIDE.md`](../DV2_AGENT_REFERENCE_GUIDE.md) | Active DV 2.0 math & anti-pattern reference consumed by agent skills. |
| [`docs/24-ontology-studio-engineering-learnings.md`](../24-ontology-studio-engineering-learnings.md) & [`.agents/rules/ontology-studio-learnings.md`](../../.agents/rules/ontology-studio-learnings.md) | Keep concurrency, lock ordering, Win32 ACL, JCS, gapless SSE, `< 5,000`-token caps, and PII taint guardrails; V1 `.odvstudio.zip`, `studio_auth`, and frozen V1 SHA-256 pins superseded. |
| Active ADRs (`docs/archive/design/ontology-studio/`) | [`ADR-003`](../archive/design/ontology-studio/ADR-003.md) (FIBO pack), [`ADR-004`](../archive/design/ontology-studio/ADR-004.md) *(Superseded by static JSON FIBO pack)*, [`ADR-006`](../archive/design/ontology-studio/ADR-006.md) (`OntologyDelta`), [`ADR-007`](../archive/design/ontology-studio/ADR-007.md) (`ONT-EVO`), [`ADR-008`](../archive/design/ontology-studio/ADR-008.md) (BM25 SPI), [`ADR-011`](../archive/design/ontology-studio/ADR-011.md) (React Flow + ELK), [`ADR-012`](../archive/design/ontology-studio/ADR-012.md) (Dual-CLI parity), [`ADR-013`](../archive/design/ontology-studio/ADR-013.md) (`Last-Event-ID` SSE), [`ADR-016`](../archive/design/ontology-studio/ADR-016.md) (Redaction & archive security). |

## 3. Retired V1 Decisions Summary (Superseded by Clean-Sheet V2)

| Decision Set | Retired / Superseded Items | Clean-Sheet V2 Replacement |
| :--- | :--- | :--- |
| **Ontology Studio ADRs** | `ADR-001` (Wave 1–3 lifecycle), `ADR-002` (`--mode deterministic` heuristic synthesis), `ADR-005` (V1 `pe_graph_a` hash freeze), `ADR-009` (`.opendv/ontology_studio/<session_id>/`), `ADR-010` (chunked `/parse`), `ADR-014` (`.odvstudio.zip`), `ADR-015` (V1 Opus PR gate) | EGM + V2 phased delivery; one AI discovery/synthesis pipeline; `.opendv/projects/<id>/`; Flow B `document_map` (`project.sqlite`, exported on-demand as `document_map.json`) + MCP; `.opendv.zip` (`core_project_state` default); V2 JCS hashes. |
| **Unified Wizard `D1..D28` (`docs/27`)** | `D1` (single-pass stdin draft), `D10..D14` (6-step wizard, `00..06` console projection, `D12` raw baseline upload, `D13` frozen 45-subcommand V1 CLI, `D14` raw Hold modal), `D16` (V1 leave-old-engines-untouched clause), `D19..D20`, `D23`, `D24` (`.odvstudio.zip`), `D25` (`legacy_session_count`) | 7-step Project workflow, Flow B MCP scout fan-out, native V2 stages (`00..07` + `06b`), `GuidedDecisionCard`, V2 `schemas/v2/cli-spec.json`, `< 5,000`-token ceiling across all new V2 modules, and `.opendv.zip`. *(Plus `D28` expanded to retire CLI `--mode deterministic`.)* |
| **V2 Triage & Shims (`docs/31`, `docs/33`)** | `Q-07, Q-08, Q-10`; `REQ-17, REQ-18, REQ-24`; stale `docs/31` Phase 0 `launch-nonce`/`verify_csrf`/`K_waiver`; **all 5 V1 shims**: `--session`/`/sessions` aliases, `CanonicalIR` v1/`final_four_zone.sql`, 8-enum `PipelineStageId` + `00..06` log aliases, `graph_a.lock` promote, and V1 frozen SHA-256 digests; **per-file `LOCAL_ONLY` / `do_not_send_to_agent`** (`opendv.term_extractors`, `ExcludedSourceTombstone`, `CONFIDENTIAL_SOURCE_EXPORT_UNACKNOWLEDGED`) | Pure `--project <id>` & `/api/v1/projects/{project_id}/...`, single zero-SQL `VaultSchemaIR v2.0` (`CertifiedVaultIR` in `project.sqlite`), native V2 stage IDs, direct Step 5 -> Step 6 handoff, fresh V2 JCS digests, and `<MASKED_PII>` + `sat_*_pii` + user-global `KeyringSecretStore` (out-of-repo `<OS_USER_STATE>`). |

## 4. Superseded / Historical V1 & MVP Documents (Moved to [`docs/archive/`](../archive/README.md) — Do Not Implement Against)

> Superseded V1 specs, plans, handoffs, and mockups now live under `docs/archive/` (`docs/archive/legacy-v1/`, `docs/archive/design/`, `docs/archive/assets/`, `docs/archive/references/`). `docs/16-cli-reference.md` has been regenerated cleanly from V2 `schemas/v2/cli-spec.json` and is indexed under Section 1 above.

*   **V1 Pipeline, MVP & Historical Setup Docs (`docs/archive/legacy-v1/`):** [`docs/03`](../archive/legacy-v1/03-verification-and-agentic-architecture.md) · [`docs/06`](../archive/legacy-v1/06-explainability-and-observability-spec.md) · [`docs/07`](../archive/legacy-v1/07-end-to-end-private-equity-demo.md) · [`docs/08`](../archive/legacy-v1/08-platform-mvp-monorepo-and-api-spec.md) · [`docs/09`](../archive/legacy-v1/09-agnostic-agent-harness-and-sdk-spec.md) · [`docs/11`](../archive/legacy-v1/11-agent-worker-implementation-plan.md) · [`docs/12-agentic-pipeline-inputs-and-harness-guide.md`](../archive/legacy-v1/12-agentic-pipeline-inputs-and-harness-guide.md) · [`docs/12-unified-platform-web-and-cli-setup.md`](../archive/legacy-v1/12-unified-platform-web-and-cli-setup.md) · [`docs/13`](../archive/legacy-v1/13-real-agentic-pipeline-remediation-spec.md) · [`docs/15`](../archive/legacy-v1/15-end-to-end-pipeline-execution-and-interactive-spec.md) · [`docs/16-human-and-agent-usage-guide.md`](../archive/legacy-v1/16-human-and-agent-usage-guide.md) · [`docs/17`](../archive/legacy-v1/17-testing-scenarios-and-datasets.md) · [`docs/18`](../archive/legacy-v1/18-implementation-plan-platform-parity-and-architecture.md) · [`docs/references/dv2-architectural-consistency-evaluation.md`](../archive/references/dv2-architectural-consistency-evaluation.md)
*   **V1 Ontology Studio & PR `#245` 6-Step Wizard (`docs/archive/legacy-v1/`):** [`docs/19`](../archive/legacy-v1/19-ontology-studio-architecture.md) · [`docs/20`](../archive/legacy-v1/20-ontology-studio-spec.md) · [`docs/21`](../archive/legacy-v1/21-ontology-studio-implementation-plan.md) · [`docs/22`](../archive/legacy-v1/22-ontology-studio-user-guide.md) · [`docs/23`](../archive/legacy-v1/23-ontology-studio-extension-guide.md) · [`docs/25`](../archive/legacy-v1/25-data-driven-single-run-pipeline-design.md) · [`docs/26`](../archive/legacy-v1/26-data-driven-pipeline-team-implementation-plan.md) · [`docs/27`](../archive/legacy-v1/27-unified-ontology-pipeline-requirements-and-uat.md) · [`docs/28`](../archive/legacy-v1/28-unified-ontology-pipeline-design-and-plan.md) · [`docs/33`](../archive/legacy-v1/33-v2-phased-implementation-and-real-data-uat-plan.md) *(compatibility shims retired; clean-sheet EGM V2 design replaces)*
*   **Historical Design Handoffs, Triage Log & Superseded ADRs (`docs/archive/design/`):** [`open-dv-workbench/HANDOFF.md`](../archive/design/open-dv-workbench/HANDOFF.md) · [`ontology-studio/HANDOFF.md`](../archive/design/ontology-studio/HANDOFF.md) · [`ontology-studio/master-plan.md`](../archive/design/ontology-studio/master-plan.md) · [`ontology-studio/RELEASE_PR_BODY.md`](../archive/design/ontology-studio/RELEASE_PR_BODY.md) · [`ontology-studio/research.md`](../archive/design/ontology-studio/research.md) · [`uat-v2-feedback-and-triage-log.md`](../archive/design/ontology-studio/uat-v2-feedback-and-triage-log.md) · [`ADR-001`](../archive/design/ontology-studio/ADR-001.md) · [`ADR-002`](../archive/design/ontology-studio/ADR-002.md) · [`ADR-005`](../archive/design/ontology-studio/ADR-005.md) · [`ADR-009`](../archive/design/ontology-studio/ADR-009.md) · [`ADR-010`](../archive/design/ontology-studio/ADR-010.md) · [`ADR-014`](../archive/design/ontology-studio/ADR-014.md) · [`ADR-015`](../archive/design/ontology-studio/ADR-015.md)
