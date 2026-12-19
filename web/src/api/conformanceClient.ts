import type { components } from "./types.generated";

type S = components["schemas"];
type Signal = AbortSignal;
type QueryMap = Record<
	string,
	string | number | boolean | string[] | undefined
>;
type ReqFn = <Out>(
	url: string,
	o?: {
		method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
		body?: unknown;
		signal?: Signal;
		query?: QueryMap;
		responseType?: "json" | "text" | "blob" | "void";
		headers?: Record<string, string>;
	},
) => Promise<Out>;

export type MountEmissionMode = S["MountedEntityContractSpec"]["mount_role"];
export type MountedEntityContractSpec = S["MountedEntityContractSpec"];
export type MountedContractSummaryResp = S["MountedContractSummaryResp"];
export type MountedEpochDiff = S["MountedEpochDiff"];
export type ProjectMountAddReq = S["ProjectMountAddReq"];
export type ProjectMountUpgradeReq = S["ProjectMountUpgradeReq"];
export type ExplainScopeReq = S["ExplainScopeReq"];
export type ExplainScopeResp = S["ExplainScopeResp"];
export type EstateTestsReq = S["EstateTestsReq"];
export type EstateTestsResp = S["EstateTestsResp"];
export type ConformanceRegistryStatusResp = S["ConformanceRegistryStatusResp"];
export type ConformanceRegistryVerifyResp = S["ConformanceRegistryVerifyResp"];

const P = "/api/v1/projects/{project_id}" as const;

export const CONFORMANCE_ROUTES = {
	registryInit: "/api/v1/conformance/registry/init",
	registryStatus: "/api/v1/conformance/registry/status",
	registryVerify: "/api/v1/conformance/registry/verify",
	registryList: "/api/v1/conformance/registry/list",
	projectMounts: `${P}/mounts`,
	projectMountsAdd: `${P}/mounts/add`,
	projectMountsUpgrade: `${P}/mounts/upgrade`,
	projectMountsDiff: `${P}/mounts/diff`,
	vaultExplainScope: `${P}/vault/explain-scope`,
	storageEstateTests: `${P}/storage/estate-tests`,
} as const;

const sub = (pid: string, tpl: string) =>
	tpl.replace("{project_id}", encodeURIComponent(pid));

export function createConformanceApi(apiRequest: ReqFn) {
	return {
		listMountedContracts: (
			pid: string,
			query: { wave_id?: string; registry_path?: string } = {},
			s?: Signal,
		) =>
			apiRequest<MountedContractSummaryResp[]>(
				sub(pid, CONFORMANCE_ROUTES.projectMounts),
				{ query, signal: s },
			),
		diffMountedContracts: (
			pid: string,
			query: {
				contract_file?: string;
				from_bundle?: string;
				registry_path?: string;
				entity_name?: string;
				wave_id?: string;
			} = {},
			s?: Signal,
		) =>
			apiRequest<MountedEpochDiff[]>(
				sub(pid, CONFORMANCE_ROUTES.projectMountsDiff),
				{ query, signal: s },
			),
		addMountedContract: (
			pid: string,
			body: Partial<ProjectMountAddReq>,
			s?: Signal,
		) =>
			apiRequest<MountedEntityContractSpec[]>(
				sub(pid, CONFORMANCE_ROUTES.projectMountsAdd),
				{ method: "POST", body, signal: s },
			),
		upgradeMountedContract: (
			pid: string,
			body: Partial<ProjectMountUpgradeReq> = {},
			s?: Signal,
		) =>
			apiRequest<MountedEntityContractSpec[]>(
				sub(pid, CONFORMANCE_ROUTES.projectMountsUpgrade),
				{ method: "POST", body, signal: s },
			),
		explainRunScope: (
			pid: string,
			body: Partial<ExplainScopeReq> = {},
			s?: Signal,
		) =>
			apiRequest<ExplainScopeResp>(
				sub(pid, CONFORMANCE_ROUTES.vaultExplainScope),
				{ method: "POST", body, signal: s },
			),
		runEstateTests: (pid: string, body: Partial<EstateTestsReq>, s?: Signal) =>
			apiRequest<EstateTestsResp>(
				sub(pid, CONFORMANCE_ROUTES.storageEstateTests),
				{ method: "POST", body, signal: s },
			),
	};
}
