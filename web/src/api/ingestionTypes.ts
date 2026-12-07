import type { components } from "./types.generated";

type S = components["schemas"];

export type Stage1JobRecord = S["Stage1JobRecord"];
export type Stage1JobKind = Stage1JobRecord["kind"];
export type Stage1JobStatus = Stage1JobRecord["status"];
export type Stage1ProgressPhase = NonNullable<
	Stage1JobRecord["progress_phase"]
>;
export type Stage1QueueSnapshotResp = S["Stage1QueueSnapshotResp"];
export type Stage1JobEvent = S["Stage1JobEvent"];
export type Stage1OcrEnqueueReq = S["Stage1OcrEnqueueReq"];
export type CatalogEntry = S["CatalogEntry"];
export type CatalogEntryKind = CatalogEntry["entry_kind"];
export type DocumentOcrStatus = NonNullable<CatalogEntry["ocr_status"]>;
export type CatalogCounts = S["CatalogCounts"];
export type CatalogPageResp = S["CatalogPageResp"];
export type ParsingCapabilitiesSnapshot = S["ParsingCapabilitiesSnapshot"];

const P = "/api/v1/projects/{project_id}" as const;

export const INGESTION_ROUTES = {
	stage1Upload: `${P}/stage1/upload`,
	stage1Ocr: `${P}/stage1/ocr`,
	stage1Jobs: `${P}/stage1/jobs`,
	stage1JobEvents: `${P}/stage1/jobs/events`,
	stage1JobRetry: `${P}/stage1/jobs/{job_id}/retry`,
	stage1Job: `${P}/stage1/jobs/{job_id}`,
	evidenceCatalog: `${P}/evidence/catalog`,
} as const;
