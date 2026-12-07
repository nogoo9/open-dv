import { INGESTION_ROUTES } from "./ingestionTypes";
import type { components } from "./types.generated";
import { VISIBILITY_ROUTES } from "./visibilityTypes";

export * from "./ingestionTypes";
export * from "./visibilityTypes";

type S = components["schemas"];

export type HealthResp = S["HealthResp"];
export type DoctorResponse = S["DoctorResponse"];
export type StoreDiagnostics = S["StoreDiagnostics"];
export type DegradedProjectEntry = S["DegradedProjectEntry"];
export type WorkspaceSettings = S["WorkspaceSettings"];
export type ProjectSettingsSnapshot = S["ProjectSettingsSnapshot"];
export type TrustedWorkspaceSpec = S["TrustedWorkspaceSpec"];
export type SecretWriteReq = S["SecretWriteReq"];
export type SecretSummary = S["SecretSummary"];
export type ExternalMcpServerSpec = S["ExternalMcpServerSpec"];
export type AgentPackSummary = S["AgentPackSummary"];
export type AgentPackDetail = S["AgentPackDetail"];

export type ProjectSummary = S["ProjectSummary"];
export type ProjectState = S["ProjectState"];
export type ProjectInitReq = S["ProjectInitReq"];
export type ProjectImportPathReq = S["ProjectImportPathReq"];
export type ImportReadinessReport = S["ImportReadinessReport"];
export type WaveRecord = S["WaveRecord"];
export type WavePinOp = S["WavePinOp"];
export type WaveDetailResp = S["WaveDetailResp"];
export type WaveSealResp = S["WaveSealResp"];
export type LeaseRecord = S["LeaseRecord"];
export type LeaseReleaseResp = S["LeaseReleaseResp"];
export type ProjectVerifyReport = S["ProjectVerifyReport"];
export type WorkspaceSeedSummary = S["WorkspaceSeedSummary"];
export type StarterPackSummary = S["StarterPackSummary"];
export type StarterPackPreview = S["StarterPackPreview"];

export type ConnectorFieldSpec = S["ConnectorFieldSpec"];
export type ConnectorAdapterSpec = S["ConnectorAdapterSpec"];
export type ConnectorConfigPayload = S["ConnectorConfigPayload"];
export type SourceSummary = S["SourceSummary"];
export type SourceInspectReq = S["SourceInspectReq"];
export type SourceAttachReq = S["SourceAttachReq"];
export type SourceReattachReq = S["SourceReattachReq"];
export type SourceProfile = S["SourceProfile"];
export type TableProfile = S["TableProfile"];
export type ColumnProfile = S["ColumnProfile"];
export type TableIndexEntry = S["TableIndexEntry"];
export type TablePreviewPage = S["TablePreviewPage"];
export type OutlineNode = S["OutlineNode"];
export type PageMapSpec = S["PageMapSpec"];
export type DocumentMap = S["DocumentMap"];
export type PageTextView = S["PageTextView"];
export type ScanApprovalReq = S["ScanApprovalReq"];
export type ConceptMemorySpec = S["ConceptMemorySpec"];
export type ConceptMemoryUpdate = S["ConceptMemoryUpdate"];

export type GraphAOntology = S["GraphAOntology"];
export type CanonicalBusinessConcept = S["CanonicalBusinessConcept"];
export type ConceptAttribute = S["ConceptAttribute-Output"];
export type ConceptAttributeInput = S["ConceptAttribute-Input"];
export type OntologyRelationship = S["OntologyRelationship-Output"];
export type OntologyRelationshipInput = S["OntologyRelationship-Input"];
export type OntologyEnumeration = S["OntologyEnumeration"];
export type ConceptTableBinding = S["ConceptTableBinding"];
export type KeyAuthorityPattern = S["KeyAuthorityPattern"];
export type ExternalMapping = S["ExternalMapping-Output"];
export type ExternalMappingInput = S["ExternalMapping-Input"];
export type DocumentCitationRef = S["DocumentCitationRef"];
export type ExternalMcpEvidenceRef = S["ExternalMcpEvidenceRef"];
export type KeyTierEnum = CanonicalBusinessConcept["key_authority_tier"];
export type PortableLogicalType = ConceptAttribute["logical_type"];

export type OntologyBundleResp = S["OntologyBundleResp"];
export type EvolutionLockSpec = S["EvolutionLockSpec"];
export type StagedCandidateSpec = S["StagedCandidateSpec"];
export type OntologyProposalSpec = S["OntologyProposalSpec"];
export type OntologyWaiverSpec = S["OntologyWaiverSpec"];
export type EvidenceGroundingApproval = S["EvidenceGroundingApproval"];
export type ColumnExclusionSpec = S["ColumnExclusionSpec"];
export type OntologyConstructReq = S["OntologyConstructReq"];
export type OntologyValidateReq = S["OntologyValidateReq"];
export type OntologyValidationResp = S["OntologyValidationResp"];
export type ValidationBumpSpec = S["ValidationBumpSpec"];
export type OntologyCommitReq = S["OntologyCommitReq"];
export type OntologyRevisionResp = S["OntologyRevisionResp"];
export type OntologyDelta = NonNullable<
	S["OntologyValidateReq"]["operations"]
>[number];
export type OntologyProposalDelta = OntologyProposalSpec["delta_ops"][number];

export type FiboQueryReq = S["FiboQueryReq"];
export type FiboMatchSpec = S["FiboMatchSpec"];
export type FiboQueryResp = S["FiboQueryResp"];
export type CitationResolveReq = S["CitationResolveReq"];
export type CitationSpanResp = S["CitationSpanResp"];

export type RunStateResp = S["RunStateResp"];
export type RunStatus = RunStateResp["status"];
export type RunControlReq = S["RunControlReq"];
export type RunControlAction = RunControlReq["action"];
export type HoldAnswersReq = S["HoldAnswersReq"];
export type RunStreamEvent = S["RunStreamEvent"];
export type RunEventLogPage = S["RunEventLogPage"];
export type AttemptSnapshotSpec = S["AttemptSnapshotSpec"];
export type ClarificationQuestion = S["ClarificationQuestion"];
export type HorizonQuestion = S["HorizonQuestion"];
export type HorizonOptionSpec = S["HorizonOptionSpec"];
export type HorizonActionReq = S["HorizonActionReq"];
export type HorizonCriticVerdict = S["HorizonCriticVerdict"];
export type BucketAOperatorCall = S["BucketAOperatorCall"];
export type ExternalMcpReceipt = S["ExternalMcpReceipt"];

export type VaultBuildReq = S["VaultBuildReq"];
export type VaultVerifyResp = S["VaultVerifyResp"];
export type WaiverSubmitReq = S["WaiverSubmitReq"];
export type AntiPatternJustification = S["AntiPatternJustification"];
export type VerifierDiagnostic = S["VerifierDiagnostic"];
export type EmitterDefectReport = S["EmitterDefectReport"];
export type GuidedRunView = S["GuidedRunView"];
export type GuidedDecisionCard = S["GuidedDecisionCard"];
export type GuidedReadinessBrief = S["GuidedReadinessBrief"];
export type GuidedEntityCardSpec = S["GuidedEntityCardSpec"];
export type GuidedTableExplainerSpec = S["GuidedTableExplainerSpec"];
export type GuidedWaiverTargetSpec = S["GuidedWaiverTargetSpec"];

export type DraftVaultIR = S["DraftVaultIR"];
export type CertifiedVaultIR = S["CertifiedVaultIR"];
export type SchemaWaveDelta = S["SchemaWaveDelta"];
export type BronzeTableSpec = S["BronzeTableSpec"];
export type StagingViewSpec = S["StagingViewSpec"];
export type CertifiedHubSpec = S["CertifiedHubSpec"];
export type CertifiedLinkSpec = S["CertifiedLinkSpec"];
export type CertifiedSatelliteSpec = S["CertifiedSatelliteSpec"];
export type RefTableSpec = S["RefTableSpec"];
export type PitBridgeSpec = S["PitBridgeSpec"];
export type MartViewSpec = S["MartViewSpec"];
export type IRField = S["IRField"];

export type TargetManifest = S["TargetManifest"];
export type ArtifactFileSpec = S["ArtifactFileSpec"];
export type TargetBundleResp = S["TargetBundleResp"];
export type StorageCompileReq = S["StorageCompileReq"];
export type StorageTargetReq = S["StorageTargetReq"];
export type MigrationApplyResp = S["MigrationApplyResp"];
export type SqlQueryReq = S["SqlQueryReq"];
export type SqlQueryResult = S["SqlQueryResult"];
export type ProblemDetails = S["ProblemDetails"];
export type ErrorCode = S["ErrorCode"];
export type RemediationAction = S["RemediationAction"];
export type ErrorRemediation = S["ErrorRemediation"];
export type ModelOption = S["ModelOption"];
export type ProviderReadinessRecord = S["ProviderReadinessRecord"];
export type ReadinessResponse = S["ReadinessResponse"];
export type ReadinessTestReq = S["ReadinessTestReq"];
export type RevokeTrustedWorkspaceReq = S["RevokeTrustedWorkspaceReq"];

export type CegarPolicy = NonNullable<RunStateResp["policy"]>;
export type DiscoveryMode = ProjectSettingsSnapshot["discovery_mode"];
export type HarnessProvider = WorkspaceSettings["harness_provider"];
export type DbtSqlDialect = WorkspaceSettings["dbt_sql_dialect"];

const P = "/api/v1/projects/{project_id}" as const;

export const API_ROUTES = {
	health: "/api/v1/health",
	systemDoctor: "/api/v1/system/doctor",
	settings: "/api/v1/settings",
	settingsRevokeTrustedWorkspace: "/api/v1/settings/trusted-workspaces/revoke",
	secrets: "/api/v1/secrets",
	secret: "/api/v1/secrets/{key}",
	mcpServers: "/api/v1/mcp/servers",
	mcpServer: "/api/v1/mcp/servers/{server_id}",
	agents: "/api/v1/agents",
	agentsReadiness: "/api/v1/agents/readiness",
	agentsReadinessTest: "/api/v1/agents/readiness/test",
	agent: "/api/v1/agents/{agent_id}",
	fiboQaGlobal: "/api/v1/ontology/fibo-qa",
	projects: "/api/v1/projects",
	projectImport: "/api/v1/projects/import",
	project: P,
	projectSettings: `${P}/settings`,
	projectWaves: `${P}/waves`,
	projectWave: `${P}/waves/{wave_id}`,
	projectWaveSeal: `${P}/waves/{wave_id}/seal`,
	projectLeases: `${P}/leases`,
	projectLease: `${P}/leases/{lease_key}`,
	projectVerify: `${P}/verify`,
	projectBundle: `${P}/bundle`,
	workspaceSeeds: "/api/v1/workspace-seeds",
	starterPacks: "/api/v1/starter-packs",
	starterPackPreview: "/api/v1/starter-packs/{pack_id}/preview",
	sourceAdapters: "/api/v1/sources/adapters",
	sourceInspect: "/api/v1/sources/inspect",
	projectSources: `${P}/sources`,
	projectSourceUpload: `${P}/sources/upload`,
	projectSource: `${P}/sources/{sid}`,
	tablesIndex: `${P}/evidence/tables/index`,
	tablePreview: `${P}/evidence/tables/{tid}`,
	documentsMap: `${P}/evidence/documents/map`,
	documentPages: `${P}/evidence/documents/{did}/pages`,
	approveScan: `${P}/evidence/documents/{did}/approve-scan`,
	conceptMemory: `${P}/evidence/concept-memory`,
	...INGESTION_ROUTES,
	...VISIBILITY_ROUTES,
	ontology: `${P}/ontology`,
	ontologyConstruct: `${P}/ontology/construct`,
	ontologyRun: `${P}/ontology/runs/{rid}`,
	ontologyRunEvents: `${P}/ontology/runs/{rid}/events`,
	ontologyRunControls: `${P}/ontology/runs/{rid}/controls`,
	ontologyRunAnswers: `${P}/ontology/runs/{rid}/answers`,
	ontologyFiboQa: `${P}/ontology/fibo-qa`,
	ontologyCitationsResolve: `${P}/ontology/citations/resolve`,
	ontologyValidate: `${P}/ontology/validate`,
	ontologyCommit: `${P}/ontology/commit`,
	ontologyExport: `${P}/ontology/export`,
	runs: `${P}/runs`,
	run: `${P}/runs/{rid}`,
	runLogs: `${P}/runs/{rid}/logs`,
	runAttempts: `${P}/runs/{rid}/attempts`,
	runEvents: `${P}/runs/{rid}/events`,
	runControls: `${P}/runs/{rid}/controls`,
	runDecisions: `${P}/runs/{rid}/decisions`,
	runHorizon: `${P}/runs/{rid}/horizon`,
	runGuidedView: `${P}/runs/{rid}/guided-view`,
	vaultWaivers: `${P}/vault/waivers`,
	vaultIr: `${P}/vault/ir`,
	vaultVerify: `${P}/vault/verify`,
	receipts: `${P}/receipts`,
	storageTargets: `${P}/storage/targets`,
	storageTargetFiles: `${P}/storage/targets/{target_id}/files`,
	storageTargetFile: `${P}/storage/targets/{target_id}/file`,
	storageTargetBundle: `${P}/storage/targets/{target_id}/bundle`,
	storageCompile: `${P}/storage/compile`,
	storageMigrate: `${P}/storage/migrate`,
	storageRegenerate: `${P}/storage/regenerate`,
	storageQuery: `${P}/storage/query`,
} as const;

export function buildApiRoute(
	tpl: string,
	params: Record<string, string> = {},
): string {
	return tpl.replace(/\{([a-z_]+)\}/g, (_, k: string) =>
		encodeURIComponent(params[k] ?? ""),
	);
}

export const PROJECT_ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
export const DOMAIN_NAMESPACE_RE = /^[a-z][a-z0-9_]{0,63}$/;
export const SERVER_ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
export const WINDOWS_RESERVED_NAMES = new Set([
	"con",
	"prn",
	"aux",
	"nul",
	"com1",
	"com2",
	"com3",
	"com4",
	"com5",
	"com6",
	"com7",
	"com8",
	"com9",
	"lpt1",
	"lpt2",
	"lpt3",
	"lpt4",
	"lpt5",
	"lpt6",
	"lpt7",
	"lpt8",
	"lpt9",
]);

export function validateProjectId(v: string): string | null {
	if (!PROJECT_ID_RE.test(v))
		return "Project ID must match ^[a-z0-9][a-z0-9_-]{0,63}$.";
	const lower = v.toLowerCase();
	return lower === "import" || WINDOWS_RESERVED_NAMES.has(lower)
		? `Project ID '${v}' is reserved and cannot be used.`
		: null;
}

export function validateDomainNamespace(v: string): string | null {
	return DOMAIN_NAMESPACE_RE.test(v)
		? null
		: "Domain namespace must match ^[a-z][a-z0-9_]{0,63}$.";
}

export function validateServerId(v: string): string | null {
	return SERVER_ID_RE.test(v)
		? null
		: "Server ID must match ^[a-z0-9][a-z0-9_-]{0,63}$.";
}

export const MAX_UPLOAD_BYTES = 262_144_000;
export const UPLOAD_EXT_TO_KIND = {
	".sqlite": "sqlite",
	".db": "sqlite",
	".sqlite3": "sqlite",
	".duckdb": "duckdb",
	".ddb": "duckdb",
	".parquet": "parquet",
	".csv": "csv",
	".xlsx": "xlsx",
	".pdf": "pdf",
	".md": "markdown",
	".markdown": "markdown",
	".txt": "domain_note",
	".docx": "docx",
} as const;

export type UploadSourceKind =
	(typeof UPLOAD_EXT_TO_KIND)[keyof typeof UPLOAD_EXT_TO_KIND];

export function inferUploadKind(filename: string): UploadSourceKind | null {
	const dot = filename.lastIndexOf(".");
	return dot < 0
		? null
		: ((UPLOAD_EXT_TO_KIND as Record<string, UploadSourceKind>)[
				filename.slice(dot).toLowerCase()
			] ?? null);
}

export function isRunLiveStatus(s: RunStatus | undefined | null): boolean {
	return s === "QUEUED" || s === "RUNNING" || s === "HOLD_REQUESTED";
}
export function isRunHaltStatus(s: RunStatus | undefined | null): boolean {
	return (
		s === "COMPLETED" ||
		s === "FAILED" ||
		s === "HOLD_CHECKPOINTED" ||
		s === "UNCERTIFIED_DRAFT"
	);
}
