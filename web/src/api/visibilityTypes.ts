import type { components } from "./types.generated";

type S = components["schemas"];
type CegarPolicy = NonNullable<S["RunStateResp"]["policy"]>;

export type DiscoveryProgressPhase =
	| "phase_a_glossary"
	| "steward_glossary_gate"
	| "document_scan"
	| "phase_b_grounding"
	| "phase_b_reranking"
	| "phase_b_discovery"
	| "phase_b_doc_enrichment"
	| "review_commit";

export type DiscoveryItemKind =
	| "shard"
	| "table"
	| "document"
	| "batch"
	| "concept";

export interface DiscoveryProgressPayload {
	phase: DiscoveryProgressPhase;
	stage: string;
	item_kind: DiscoveryItemKind;
	item_label: string;
	completed: number;
	total: number;
	extracted_terms_count: number;
	staged_concepts_count: number;
	recent_items: string[];
	turns_used: number;
	tokens_used: number;
	refresh_explorer: boolean;
	enrichment_retrieval_metrics?: Record<string, number | string[]> | null;
}

export type DocumentScanPoolSummary = S["DocumentScanPoolSummary"];
export type DocumentScanTableDecode = S["DocumentScanTableDecode"];
export type ContradictionProvenance = S["ContradictionProvenance"];

export type ModelingPreferences = S["ModelingPreferences"];
export type ProjectSettingsPatchReq = S["ProjectSettingsPatchReq"];
export type VaultStatusResp = S["VaultStatusResp"];
export type FreshnessEnvelope = S["FreshnessEnvelope"];
export type PageMeta = S["PageMeta"];
export type TableIndexPageResp = S["TableIndexPageResp"];
export type GlossaryPatchOp = S["GlossaryPatchOp"];
export type GlossaryPatchProposal = S["GlossaryPatchProposal"];
export type PinnedGlossaryRevision = S["PinnedGlossaryRevision"];
export type OntologyGlossaryResp = S["OntologyGlossaryResp"];
export type ColumnAccountabilityEntry = S["ColumnAccountabilityEntry"];
export type ColumnAccountabilityState = ColumnAccountabilityEntry["state"];
export type ColumnAccountabilityResp = S["ColumnAccountabilityResp"];
export type OntologyAccountabilityPreviewReq =
	S["OntologyAccountabilityPreviewReq"];
export type TentativeMatchSpec = S["TentativeMatchSpec"];
export type TentativeConceptItem = S["TentativeConceptItem"];
export type GlossaryBootstrapReq = S["GlossaryBootstrapReq"];
export type GlossaryDraftBundle = S["GlossaryDraftBundle"];
export type GlossaryApproveReq = S["GlossaryApproveReq"];
export type GlossaryApproveResp = S["GlossaryApproveResp"];
export type GlossaryRejectReq = S["GlossaryRejectReq"];
export type GlossaryConfirmReq = S["GlossaryConfirmReq"];
export type OntologyConceptSummary = S["OntologyConceptSummary"];
export type ReviewFlagKind = NonNullable<
	OntologyConceptSummary["review_flags"]
>[number];
export type OntologyConceptsPageResp = S["OntologyConceptsPageResp"];
export type ConceptAttrSpec = S["ConceptAttrSpec"];
export type ConceptRelSpec = S["ConceptRelSpec"];
export type TableBindingSpec = S["TableBindingSpec"];
export type OntologyConceptDetailResp = S["OntologyConceptDetailResp"];
export type VaultEntitySummary = S["VaultEntitySummary"];
export type VaultZoneId = VaultEntitySummary["zone"];
export type ModelingProgressPayload = S["ModelingProgressPayload"];
export type DeltaSynthesisPlan = S["DeltaSynthesisPlan"];
export type ModelingProgressPhase = ModelingProgressPayload["phase"];
export type ModelingItemKind = ModelingProgressPayload["item_kind"];
export type VaultPreviewLineage = S["VaultPreviewLineage"];
export type VaultRunPreviewResp = S["VaultRunPreviewResp"];
export type VaultEntitiesPageResp = S["VaultEntitiesPageResp"];
export type EntityColumnSpec = S["EntityColumnSpec"];
export type VaultEntityDetailResp = S["VaultEntityDetailResp"];
export type LineageNodeSpec = S["LineageNodeSpec"];
export type LineageEdgeSpec = S["LineageEdgeSpec"];
export type VaultLineageNode = LineageNodeSpec;
export type VaultLineageEdge = LineageEdgeSpec;
export type VaultLineageResp = S["VaultLineageResp"];
export type ScorecardCheckRow = S["ScorecardCheckRow"];
export type VaultScorecardResp = S["VaultScorecardResp"];
export type ProofScopeEnum = VaultScorecardResp["proof_scope"];
export type GuidedDecisionCard = S["GuidedDecisionCard"];
export type WaiverSubmitReq = S["WaiverSubmitReq"];
export type ProjectModelingDecision = S["ProjectModelingDecision"];
export type ModelingDecisionCreateReq = S["ModelingDecisionCreateReq"];
export type ModelingDecisionPatchReq = S["ModelingDecisionPatchReq"];
export type ModelingDecisionsListResp = S["ModelingDecisionsListResp"];
export type ModelingDecisionStatus = ProjectModelingDecision["status"];
export type ConstraintFinding = S["ConstraintFinding"];
export type ConstraintsReport = S["ConstraintsReport"];
export type VaultConstraintsResp = S["VaultConstraintsResp"];
export type ConstraintKind = ConstraintFinding["kind"];
export type ConstraintDomain = ConstraintFinding["domain"];
export type ConstraintSeverity = ConstraintFinding["severity"];
export type BlastRadiusTier = ConstraintFinding["blast_radius"];
export type GovernanceStatus = ConstraintFinding["governance_status"];
export type InputCoverage = S["InputCoverage"];
export type PillarScore = S["PillarScore"];
export type PillarId = PillarScore["pillar"];
export type PillarStatus = PillarScore["status"];
export type DeductionItem = S["DeductionItem"];
export type EntityScore = S["EntityScore"];
export type RemediationCluster = S["RemediationCluster"];
export type VaultScoreReport = S["VaultScoreReport"];
export type ScoreGrade = VaultScoreReport["grade"];
export type VaultScoreResp = S["VaultScoreResp"];
export type EvoGuaranteeItem = S["EvoGuaranteeItem"];
export type PromotedConstraintFinding = S["PromotedConstraintFinding"];
export type HorizonActionReq = S["HorizonActionReq"];
export type HorizonAssumptionSpec = S["HorizonAssumptionSpec"];
export type V8HorizonSummary = S["V8HorizonSummary"];
export type HorizonGateState = V8HorizonSummary["status"];
export type LlmTelemetryMeta = S["LlmTelemetryMeta"];
export type PreSealBriefReq = S["PreSealBriefReq"];
export type PreSealBriefResp = S["PreSealBriefResp"];
export type SampleProofReq = S["SampleProofReq"];
export type SampleProofResp = S["SampleProofResp"];
export type SampleProofTableTrace = S["SampleProofTableTrace"];
export type SampleRowLineageLink = S["SampleRowLineageLink"];

const P = "/api/v1/projects/{project_id}" as const;

export const VISIBILITY_ROUTES = {
	ontologyGlossary: `${P}/ontology/glossary`,
	ontologyGlossaryBootstrap: `${P}/ontology/glossary/bootstrap`,
	ontologyGlossaryApprove: `${P}/ontology/glossary/approve`,
	ontologyGlossaryReject: `${P}/ontology/glossary/reject`,
	ontologyGlossaryConfirm: `${P}/ontology/glossary/confirm`,
	ontologyConcepts: `${P}/ontology/concepts`,
	ontologyConceptDetail: `${P}/ontology/concepts/{concept_uri}`,
	ontologyAccountability: `${P}/ontology/accountability`,
	vaultStatus: `${P}/vault/status`,
	vaultEntities: `${P}/vault/entities`,
	vaultEntityDetail: `${P}/vault/entities/{entity_name}`,
	vaultLineage: `${P}/vault/lineage`,
	vaultScorecard: `${P}/vault/scorecard`,
	vaultConstraints: `${P}/vault/constraints`,
	vaultScore: `${P}/vault/score`,
	vaultScoreBrief: `${P}/vault/score/brief`,
	vaultHorizonRatify: `${P}/vault/horizon/ratify`,
	vaultSampleProof: `${P}/vault/sample-proof`,
	runPreview: `${P}/runs/{rid}/preview`,
	modelingDecisions: `${P}/decisions`,
	modelingDecisionDetail: `${P}/decisions/{decision_id}`,
} as const;

export interface StaticTargetMeta {
	readonly target_id:
		| "duckdb_local"
		| "databricks_uc"
		| "snowflake"
		| "postgres"
		| "bigquery"
		| "sqlserver_fabric"
		| "redshift"
		| "clickhouse"
		| "iceberg"
		| "parquet"
		| "dbt";
	readonly display_name: string;
	readonly verification_tier:
		| "RUNTIME_VERIFIED"
		| "SYNTAX_AND_CONTRACT_CHECKED";
	readonly max_ident_bytes: number;
	readonly supports_migrate: boolean;
	readonly supports_regen: boolean;
	readonly summary: string;
}

export const STATIC_11_TARGETS: readonly StaticTargetMeta[] = (
	[
		[
			"duckdb_local",
			"DuckDB Local",
			1,
			255,
			1,
			1,
			"Local embedded SQL + oracle parity",
		],
		[
			"databricks_uc",
			"Databricks Unity Catalog",
			0,
			255,
			0,
			0,
			"Delta Lake MERGE",
		],
		["snowflake", "Snowflake", 0, 255, 0, 0, "MERGE WHEN NOT MATCHED"],
		["postgres", "PostgreSQL", 0, 63, 0, 0, "max ident 63 B · ON CONFLICT"],
		["bigquery", "BigQuery", 0, 300, 0, 0, "max ident 300 B"],
		[
			"sqlserver_fabric",
			"SQL Server / Fabric",
			0,
			128,
			0,
			0,
			"max ident 128 B · Latin1_General_100_BIN2_UTF8",
		],
		[
			"redshift",
			"Amazon Redshift",
			0,
			127,
			0,
			0,
			"max ident 127 B · LEFT ANTI JOIN",
		],
		["clickhouse", "ClickHouse", 0, 255, 0, 0, "MergeTree · join_use_nulls=1"],
		["iceberg", "Apache Iceberg", 0, 255, 0, 0, "v2 table metadata"],
		["parquet", "Apache Parquet", 1, 255, 1, 0, "RUNTIME_VERIFIED ZSTD"],
		["dbt", "dbt (automate_dv)", 0, 255, 0, 0, "automate_dv 0.11.x"],
	] as const
).map(([target_id, display_name, rt, max_ident_bytes, mig, reg, summary]) => ({
	target_id,
	display_name,
	verification_tier: rt ? "RUNTIME_VERIFIED" : "SYNTAX_AND_CONTRACT_CHECKED",
	max_ident_bytes,
	supports_migrate: Boolean(mig),
	supports_regen: Boolean(reg),
	summary,
}));

export const FORBIDDEN_GUIDED_JARGON =
	/(?<![A-Za-z0-9])(DV-(?:STR|DYN|COL|AST|EVO|AP|G|CONF)-\d*|ONT-(?:AP|EVO)-\d+|ALG\.?\s*A\.[1-9][ab]?|EVAL-(?:AST|RUN|FMT)-\d+|CON-(?:HUB|LNK|SAT|TYP)-\d+|(?:TRAP|BRK|KEY|TMP|INV|EVO)-\d+|BKCC|CDK|CEGAR|SQLGlot|Hash[\s_]*Diff|TIER_U3)(?![A-Za-z0-9])/i;

export interface BudgetCaps {
	readonly max_turns: number;
	readonly max_tokens: number;
	readonly timeout_seconds: number;
}
export const STEP4_DEFAULT_BUDGET: BudgetCaps = {
	max_turns: 24,
	max_tokens: 300_000,
	timeout_seconds: 600,
};
export const CEGAR_POLICY_DEFAULTS: Record<
	CegarPolicy,
	BudgetCaps & {
		readonly label: string;
		readonly k_max: number;
		readonly v7_floor: number | null;
		readonly v7_tier_locked: boolean;
		readonly v8_mode: "off" | "on_demand" | "auto";
	}
> = {
	symbolic_only: {
		label: "Checks Only",
		k_max: 0,
		v7_floor: null,
		v7_tier_locked: false,
		v8_mode: "off",
		max_turns: 1,
		max_tokens: 60_000,
		timeout_seconds: 120,
	},
	fast: {
		label: "Quick",
		k_max: 2,
		v7_floor: null,
		v7_tier_locked: false,
		v8_mode: "on_demand",
		max_turns: 24,
		max_tokens: 250_000,
		timeout_seconds: 600,
	},
	balanced: {
		label: "Balanced",
		k_max: 4,
		v7_floor: 90,
		v7_tier_locked: false,
		v8_mode: "auto",
		max_turns: 40,
		max_tokens: 500_000,
		timeout_seconds: 1_200,
	},
	strict: {
		label: "Strict",
		k_max: 6,
		v7_floor: 95,
		v7_tier_locked: true,
		v8_mode: "auto",
		max_turns: 60,
		max_tokens: 800_000,
		timeout_seconds: 1_800,
	},
};
