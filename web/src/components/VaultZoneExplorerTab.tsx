import { useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	DbtSqlDialect,
	MountedContractSummaryResp,
	ProblemDetails,
	VaultEntitiesPageResp,
	VaultEntityDetailResp,
	VaultLineageResp,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import {
	type BipartiteCanvasEdge,
	type BipartiteCanvasNode,
	BipartiteGraphCanvas,
	type BipartiteNodeKind,
} from "./BipartiteGraphCanvas";
import {
	buildLodNeighborhoodFromEntities,
	LOD_ENTITY_THRESHOLD,
	pickDefaultLodHub,
} from "./lodGraphBuilders";
import {
	MountedContractBadge,
	UpstreamWaveBanner,
} from "./MountedContractBadge";
import { TermHint } from "./TermHint";
import { VaultEntityDetailPanel } from "./VaultEntityDetailPanel";

export interface VaultZoneExplorerTabProps {
	projectId: string;
	selectedEntity: string | null;
	onSelectEntity: (entityName: string | null) => void;
	onRunSampleProofFor?: (entityName: string) => void;
}

type ZoneFilter = "" | "Z0" | "Z1" | "Z2" | "Z3" | "Z4";

function toNodeKind(layer: string, dvRole?: string | null): BipartiteNodeKind {
	if (
		dvRole === "hub" ||
		dvRole === "link" ||
		dvRole === "sal" ||
		dvRole === "sat" ||
		dvRole === "sat_pii" ||
		dvRole === "sat_ai" ||
		dvRole === "pit" ||
		dvRole === "ref" ||
		dvRole === "bronze" ||
		dvRole === "staging"
	) {
		return dvRole;
	}
	if (dvRole === "mart_view" || layer === "Z4") return "mart";
	if (dvRole === "bridge" || layer === "Z3") return "pit";
	if (layer === "Z0") return "bronze";
	if (layer === "Z1") return "staging";
	if (layer === "Z2") return "hub";
	return "concept_default";
}

export function VaultZoneExplorerTab({
	projectId,
	selectedEntity,
	onSelectEntity,
	onRunSampleProofFor,
}: VaultZoneExplorerTabProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const setLatestFreshness = useProjectStore((s) => s.setLatestFreshness);
	const mountedContracts = useProjectStore((s) => s.mountedContracts);
	const refreshMountedContracts = useProjectStore(
		(s) => s.refreshMountedContracts,
	);
	const upgradeMountedContractAction = useProjectStore(
		(s) => s.upgradeMountedContractAction,
	);
	const bumpVisibilityRefresh = useProjectStore((s) => s.bumpVisibilityRefresh);
	const [mountBusy, setMountBusy] = useState(false);

	const [zone, setZone] = useState<ZoneFilter>("");
	const [waveOnly, setWaveOnly] = useState(false);
	const [role, setRole] = useState("");
	const [q, setQ] = useState("");
	const [offset, setOffset] = useState(0);
	const [viewMode, setViewMode] = useState<"table" | "graph">("table");
	const [dialect, setDialect] = useState<DbtSqlDialect>("duckdb");

	const [pageData, setPageData] = useState<VaultEntitiesPageResp | null>(null);
	const [lodData, setLodData] = useState<VaultEntitiesPageResp | null>(null);
	const [lodCenter, setLodCenter] = useState<string | null>(null);
	const [lodHops, setLodHops] = useState<1 | 2>(1);
	const [lineage, setLineage] = useState<VaultLineageResp | null>(null);
	const [detail, setDetail] = useState<VaultEntityDetailResp | null>(null);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const selectedEntityRef = useRef(selectedEntity);
	selectedEntityRef.current = selectedEntity;
	const initialPropEntityRef = useRef<string | null>(selectedEntity);
	const autoSelectedEntityRef = useRef<string | null>(null);
	const onSelectEntityRef = useRef(onSelectEntity);
	onSelectEntityRef.current = onSelectEntity;
	const pidRef = useRef(projectId);
	pidRef.current = projectId;
	const prevPidRef = useRef(projectId);

	useEffect(() => {
		if (prevPidRef.current !== projectId) {
			prevPidRef.current = projectId;
			setPageData(null);
			setLodData(null);
			setLodCenter(null);
			setLineage(null);
			setDetail(null);
			setProblem(null);
			setMountBusy(false);
			setOffset(0);
			initialPropEntityRef.current = selectedEntityRef.current;
			autoSelectedEntityRef.current = null;
		}
	}, [projectId]);

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		void api
			.listVaultEntities(
				projectId,
				{
					zone: zone || undefined,
					role: role || undefined,
					q: q.trim() || undefined,
					wave_only: waveOnly || undefined,
					limit: 50,
					offset,
				},
				ac.signal,
			)
			.then((res) => {
				if (ac.signal.aborted || !res || !Array.isArray(res.items)) return;
				setProblem(null);
				setPageData(res);
				setLatestFreshness(res.freshness ?? null);
				if (!selectedEntityRef.current && res.items[0]) {
					autoSelectedEntityRef.current = res.items[0].entity_name;
					onSelectEntityRef.current(res.items[0].entity_name);
				}
			})
			.catch((err) => {
				if (!ac.signal.aborted) {
					setPageData(null);
					setProblem(parseProblemDetails(err));
				}
			});
		return () => ac.abort();
	}, [
		projectId,
		zone,
		waveOnly,
		role,
		q,
		offset,
		refreshTick,
		setLatestFreshness,
	]);

	const totalEntities = pageData?.page?.total ?? 0;
	const isLodMode = totalEntities > LOD_ENTITY_THRESHOLD;
	const explicitPropCenter =
		initialPropEntityRef.current &&
		selectedEntity === initialPropEntityRef.current &&
		selectedEntity !== autoSelectedEntityRef.current
			? initialPropEntityRef.current
			: null;
	const pageDefaultLodCenter =
		explicitPropCenter ?? pageData?.default_lod_center ?? null;
	const effectiveLodCenter = lodCenter ?? pageDefaultLodCenter;

	useEffect(() => {
		void refreshTick;
		if (!projectId || viewMode !== "graph") return;
		const ac = new AbortController();
		if (isLodMode) {
			if (effectiveLodCenter) {
				void api
					.listVaultEntities(
						projectId,
						{
							lod_center: effectiveLodCenter,
							lod_hops: lodHops,
							zone: zone || undefined,
							q: q.trim() || undefined,
							limit: LOD_ENTITY_THRESHOLD,
							offset: 0,
						},
						ac.signal,
					)
					.then((res) => {
						if (!ac.signal.aborted && res) setLodData(res);
					})
					.catch((err) => {
						if (!ac.signal.aborted) {
							setLodData(null);
							setProblem(parseProblemDetails(err));
						}
					});
			} else {
				void api
					.listVaultEntities(
						projectId,
						{ zone: "Z2", role: "hub", limit: LOD_ENTITY_THRESHOLD, offset: 0 },
						ac.signal,
					)
					.then((hubRes) => {
						if (ac.signal.aborted) return;
						const defaultHub =
							hubRes?.default_lod_center ??
							pickDefaultLodHub(hubRes?.items ?? []);
						if (defaultHub) {
							setLodCenter(defaultHub);
						} else if (hubRes) {
							setLodData(hubRes);
						}
					})
					.catch((err) => {
						if (!ac.signal.aborted) {
							setLodData(null);
							setProblem(parseProblemDetails(err));
						}
					});
			}
			return () => ac.abort();
		}
		void api
			.getVaultLineage(
				projectId,
				{
					focus_entity: selectedEntity ?? undefined,
					zone: zone || undefined,
					q: q.trim() || undefined,
					limit: 50,
					offset: 0,
				},
				ac.signal,
			)
			.then((res) => {
				if (!ac.signal.aborted) setLineage(res);
			})
			.catch((err) => {
				if (!ac.signal.aborted) {
					setLineage(null);
					setProblem(parseProblemDetails(err));
				}
			});
		return () => ac.abort();
	}, [
		projectId,
		viewMode,
		isLodMode,
		effectiveLodCenter,
		lodHops,
		selectedEntity,
		zone,
		q,
		refreshTick,
	]);

	useEffect(() => {
		void refreshTick;
		if (!projectId || !selectedEntity) {
			setDetail(null);
			return;
		}
		const ac = new AbortController();
		void api
			.getVaultEntityDetail(projectId, selectedEntity, { dialect }, ac.signal)
			.then((res) => {
				if (!ac.signal.aborted) setDetail(res);
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			});
		return () => ac.abort();
	}, [projectId, selectedEntity, dialect, refreshTick]);

	const graphData = useMemo(() => {
		if (isLodMode && lodData) {
			return buildLodNeighborhoodFromEntities(lodData.items ?? [], {
				totalEntities,
				lodCenter: effectiveLodCenter,
				lodEdges: lodData.lod_edges,
			});
		}
		const nodes: BipartiteCanvasNode[] = (lineage?.nodes ?? []).map((n) => ({
			id: n.node_id,
			type: "bipartite",
			position: { x: 0, y: 0 },
			data: {
				label: n.label,
				kind: toNodeKind(n.layer, n.dv_role),
				zone: n.layer.startsWith("Z")
					? (n.layer as ZoneFilter & ("Z0" | "Z1" | "Z2" | "Z3" | "Z4"))
					: undefined,
				badge: n.dv_role ?? n.layer,
			},
		}));
		const edges: BipartiteCanvasEdge[] = (lineage?.edges ?? []).map((e) => ({
			id: e.edge_id,
			source: e.source_node_id,
			target: e.target_node_id,
			label: e.match_confidence,
		}));
		return { nodes, edges };
	}, [isLodMode, lodData, totalEntities, effectiveLodCenter, lineage]);

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		void refreshMountedContracts(projectId, ac.signal);
		return () => ac.abort();
	}, [projectId, refreshTick, refreshMountedContracts]);

	const mountedByEntity = useMemo(() => {
		const map = new Map<string, MountedContractSummaryResp>();
		for (const mc of mountedContracts) {
			map.set(mc.entity_name, mc);
			for (const lp of mc.logical_ports ?? []) {
				map.set(lp.port_view_name, mc);
			}
		}
		return map;
	}, [mountedContracts]);

	const items = pageData?.items ?? [];
	const selectedMount = selectedEntity
		? (mountedByEntity.get(selectedEntity) ?? null)
		: null;

	const handleUpgradeMount = async (entityName?: string) => {
		if (!projectId || mountBusy) return;
		const reqPid = projectId;
		setMountBusy(true);
		setProblem(null);
		try {
			await upgradeMountedContractAction(
				reqPid,
				entityName ? { entity_name: entityName } : {},
			);
			if (pidRef.current === reqPid) bumpVisibilityRefresh();
		} catch (err) {
			if (pidRef.current === reqPid) setProblem(parseProblemDetails(err));
		} finally {
			if (pidRef.current === reqPid) setMountBusy(false);
		}
	};

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			<UpstreamWaveBanner
				mounts={mountedContracts}
				busy={mountBusy}
				onUpgrade={(ent) => void handleUpgradeMount(ent)}
			/>

			<div className="panel row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
					{(["", "Z0", "Z1", "Z2", "Z3", "Z4"] as const).map((z) => (
						<button
							key={z || "ALL"}
							type="button"
							className="zone-chip"
							aria-pressed={zone === z}
							onClick={() => {
								setOffset(0);
								setZone(z);
							}}
						>
							{z === "" ? "All Zones" : z === "Z4" ? "Z4 Mart Views (vw_*)" : z}
						</button>
					))}
					<button
						type="button"
						className="zone-chip"
						aria-pressed={waveOnly}
						onClick={() => {
							setOffset(0);
							setWaveOnly((v) => !v);
						}}
					>
						Current Wave Changes Only
					</button>
					<TermHint term="zones" />
				</div>

				<div className="row" style={{ gap: 6 }}>
					<input
						type="search"
						className="input"
						style={{ maxWidth: 180 }}
						aria-label="Filter vault entities"
						placeholder="Search entity..."
						value={q}
						onChange={(e) => {
							setOffset(0);
							setQ(e.target.value);
						}}
					/>
					<input
						className="input mono"
						style={{ maxWidth: 110 }}
						aria-label="Filter by role"
						placeholder="Role (hub/sat)..."
						value={role}
						onChange={(e) => {
							setOffset(0);
							setRole(e.target.value.trim());
						}}
					/>
					<button
						type="button"
						className={`btn btn-sm ${viewMode === "table" ? "btn-primary" : ""}`}
						onClick={() => setViewMode("table")}
					>
						Catalog
					</button>
					<button
						type="button"
						className={`btn btn-sm ${viewMode === "graph" ? "btn-primary" : ""}`}
						onClick={() => setViewMode("graph")}
					>
						Zone Flow Graph
					</button>
				</div>
			</div>

			<div className="split-grid">
				<section className="panel stack-sm">
					{viewMode === "table" ? (
						<>
							<div className="table-scroll-region">
								<table className="responsive-table">
									<thead>
										<tr>
											<th>Entity</th>
											<th>
												<span className="term-label">
													Zone / Role
													<TermHint term="dv_roles" />
												</span>
											</th>
											<th>Cols</th>
											<th>Tags</th>
										</tr>
									</thead>
									<tbody>
										{items.map((ent) => (
											<tr
												key={ent.entity_name}
												style={{
													background:
														selectedEntity === ent.entity_name
															? "var(--surface-soft)"
															: undefined,
												}}
											>
												<td>
													<button
														type="button"
														className="btn btn-sm btn-ghost mono"
														onClick={() => onSelectEntity(ent.entity_name)}
													>
														{ent.entity_name}
													</button>
												</td>
												<td className="mono text-sm">
													{ent.zone} · {ent.dv_role}
												</td>
												<td className="mono text-sm">{ent.col_count}</td>
												<td>
													{(() => {
														const mc = mountedByEntity.get(ent.entity_name);
														const upId =
															ent.upstream_project_id ??
															mc?.upstream_project_id;
														const upWave =
															ent.upstream_wave_number ??
															mc?.upstream_wave_number;
														const mRole = ent.mount_role ?? mc?.mount_role;
														return upId && upWave != null ? (
															<MountedContractBadge
																upstreamProjectId={upId}
																upstreamWaveNumber={upWave}
																mountRole={mRole}
															/>
														) : null;
													})()}
													{ent.is_pii && (
														<span className="pill pill-pii">PII</span>
													)}
													{ent.wave_tag && (
														<span className="pill pill-sal mono">
															{ent.wave_tag}
														</span>
													)}
													{ent.is_planned_concept && (
														<span className="pill pill-warn">Planned</span>
													)}
												</td>
											</tr>
										))}
									</tbody>
								</table>
							</div>
							<div className="row-between">
								<button
									type="button"
									className="btn btn-sm"
									disabled={offset === 0}
									onClick={() => setOffset(Math.max(0, offset - 50))}
								>
									Prev
								</button>
								<span className="text-xs text-muted">
									{items.length ? offset + 1 : 0}–{offset + items.length} /{" "}
									{pageData?.page?.total ?? 0}
								</span>
								<button
									type="button"
									className="btn btn-sm"
									disabled={!pageData?.page?.has_more}
									onClick={() => setOffset(offset + 50)}
								>
									Next
								</button>
							</div>
						</>
					) : (
						<div className="stack-xs">
							<div className="row-between" style={{ flexWrap: "wrap", gap: 6 }}>
								<span className="text-sm text-muted">
									{isLodMode
										? `LOD Hub-Star (${graphData.nodes.length}/${totalEntities} · ${graphData.edges.length} edges · ${lodHops}-hop)`
										: `3-Hop Zone Lineage (${graphData.nodes.length} nodes)`}
								</span>
								<div className="row" style={{ gap: 6 }}>
									{isLodMode && (
										<>
											<button
												type="button"
												className="btn btn-sm"
												onClick={() => setLodHops((h) => (h === 1 ? 2 : 1))}
											>
												{lodHops === 1 ? "Expand 2-Hop" : "1-Hop Focus"}
											</button>
											{effectiveLodCenter && (
												<span className="pill mono">
													Center: {effectiveLodCenter}
												</span>
											)}
										</>
									)}
									{!isLodMode && (lineage?.omitted_count ?? 0) > 0 && (
										<span className="pill pill-warn">
											+{lineage?.omitted_count} omitted
										</span>
									)}
								</div>
							</div>
							<BipartiteGraphCanvas
								nodes={graphData.nodes}
								edges={graphData.edges}
								selectedNodeId={selectedEntity}
								onSelectNode={(_nid, data) => {
									const nextTarget = data.parentHubId ?? data.label;
									if (isLodMode && nextTarget) setLodCenter(nextTarget);
									onSelectEntity(data.label);
								}}
								ariaLabel={
									isLodMode
										? "LOD Hub-Star Data Vault Graph"
										: "Bounded 3-Hop Data Vault Zone Flow"
								}
							/>
						</div>
					)}
				</section>

				<VaultEntityDetailPanel
					detail={detail}
					mountedContract={selectedMount}
					dialect={dialect}
					onDialectChange={setDialect}
					onSelectEntity={onSelectEntity}
					onFocusInGraph={(ent) => {
						setLodCenter(ent);
						setViewMode("graph");
					}}
					onRunSampleProofFor={onRunSampleProofFor}
				/>
			</div>
		</div>
	);
}
