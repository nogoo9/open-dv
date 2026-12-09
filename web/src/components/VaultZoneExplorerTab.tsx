import { useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	DbtSqlDialect,
	ProblemDetails,
	VaultEntitiesPageResp,
	VaultEntityDetailResp,
	VaultLineageResp,
} from "../api/openapi";
import { DIALECTS } from "../pages/step7Helpers";
import { useProjectStore } from "../store/projectStore";
import {
	type BipartiteCanvasEdge,
	type BipartiteCanvasNode,
	BipartiteGraphCanvas,
	type BipartiteNodeKind,
} from "./BipartiteGraphCanvas";
import { TermHint } from "./TermHint";

export interface VaultZoneExplorerTabProps {
	projectId: string;
	selectedEntity: string | null;
	onSelectEntity: (entityName: string | null) => void;
	onRunSampleProofFor?: (entityName: string) => void;
}

type ZoneFilter = "" | "Z0" | "Z1" | "Z2" | "Z3" | "Z4";
type DetailTab = "overview" | "columns" | "sql" | "ir";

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

	const [zone, setZone] = useState<ZoneFilter>("");
	const [waveOnly, setWaveOnly] = useState(false);
	const [role, setRole] = useState("");
	const [q, setQ] = useState("");
	const [offset, setOffset] = useState(0);
	const [viewMode, setViewMode] = useState<"table" | "graph">("table");
	const [dialect, setDialect] = useState<DbtSqlDialect>("duckdb");
	const [detailTab, setDetailTab] = useState<DetailTab>("overview");

	const [pageData, setPageData] = useState<VaultEntitiesPageResp | null>(null);
	const [lineage, setLineage] = useState<VaultLineageResp | null>(null);
	const [detail, setDetail] = useState<VaultEntityDetailResp | null>(null);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const selectedEntityRef = useRef(selectedEntity);
	selectedEntityRef.current = selectedEntity;
	const onSelectEntityRef = useRef(onSelectEntity);
	onSelectEntityRef.current = onSelectEntity;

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
					onSelectEntityRef.current(res.items[0].entity_name);
				}
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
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

	useEffect(() => {
		void refreshTick;
		if (!projectId || viewMode !== "graph") return;
		const ac = new AbortController();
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
			.catch(() => undefined);
		return () => ac.abort();
	}, [projectId, viewMode, selectedEntity, zone, q, refreshTick]);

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
	}, [lineage]);

	const items = pageData?.items ?? [];

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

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
							<div className="row-between">
								<span className="text-sm text-muted">
									3-Hop Zone Lineage ({graphData.nodes.length} nodes)
								</span>
								{(lineage?.omitted_count ?? 0) > 0 && (
									<span className="pill pill-warn">
										+{lineage?.omitted_count} omitted
									</span>
								)}
							</div>
							<BipartiteGraphCanvas
								nodes={graphData.nodes}
								edges={graphData.edges}
								selectedNodeId={selectedEntity}
								onSelectNode={(_nid, data) => onSelectEntity(data.label)}
								ariaLabel="Bounded 3-Hop Data Vault Zone Flow"
							/>
						</div>
					)}
				</section>

				<section className="panel stack-md">
					{detail ? (
						<>
							<div className="row-between">
								<div>
									<h2 className="h2-serif">{detail.summary.entity_name}</h2>
									<div className="mono text-xs text-muted">
										{detail.summary.zone} · {detail.summary.dv_role}
									</div>
								</div>
								{onRunSampleProofFor && (
									<button
										type="button"
										className="btn btn-sm"
										onClick={() =>
											onRunSampleProofFor(detail.summary.entity_name)
										}
									>
										Trace Sample Rows →
									</button>
								)}
							</div>

							<div
								className="tab-strip"
								role="tablist"
								aria-label="Entity Inspector"
							>
								{(
									[
										["overview", "Why & Query Hint"],
										["columns", `Columns (${detail.columns.length})`],
										["sql", "Scoped SQL"],
										["ir", "IR JSON"],
									] as const
								).map(([id, label]) => (
									<button
										key={id}
										type="button"
										role="tab"
										aria-selected={detailTab === id}
										className="tab-btn"
										onClick={() => setDetailTab(id)}
									>
										{label}
									</button>
								))}
							</div>

							{detailTab === "overview" && (
								<div className="stack-sm">
									<p style={{ margin: 0 }}>{detail.why_plain_english}</p>
									<strong className="text-sm">Example Query</strong>
									<pre className="code-block mono">{detail.query_hint_sql}</pre>
									{detail.neighbor_entities.length > 0 && (
										<div className="row">
											{detail.neighbor_entities.map((ne) => (
												<button
													key={ne}
													type="button"
													className="btn btn-sm mono"
													onClick={() => onSelectEntity(ne)}
												>
													{ne}
												</button>
											))}
										</div>
									)}
								</div>
							)}

							{detailTab === "columns" && (
								<div className="table-scroll-region">
									<table className="responsive-table">
										<thead>
											<tr>
												<th>Column</th>
												<th>SQL Type</th>
												<th>Role</th>
												<th>Flags</th>
											</tr>
										</thead>
										<tbody>
											{detail.columns.map((c) => (
												<tr key={c.col_name}>
													<td className="mono">{c.col_name}</td>
													<td className="mono">{c.sql_type}</td>
													<td className="mono">{c.role}</td>
													<td>
														{c.is_pii ? "PII " : ""}
														{c.nullable ? "NULL" : "NOT NULL"}
													</td>
												</tr>
											))}
										</tbody>
									</table>
								</div>
							)}

							{detailTab === "sql" && (
								<div className="stack-sm">
									<div className="row-between">
										<span className="text-sm text-muted">
											Target SQL Dialect
										</span>
										<select
											className="select mono"
											style={{ maxWidth: 160 }}
											aria-label="Entity DDL SQL dialect"
											value={dialect}
											onChange={(e) =>
												setDialect(e.target.value as DbtSqlDialect)
											}
										>
											{DIALECTS.map((d) => (
												<option key={d} value={d}>
													{d}
												</option>
											))}
										</select>
									</div>
									<pre className="code-block mono">{detail.scoped_ddl}</pre>
									{detail.scoped_dml && (
										<pre className="code-block mono">{detail.scoped_dml}</pre>
									)}
								</div>
							)}

							{detailTab === "ir" && (
								<pre className="code-block mono">
									{JSON.stringify(detail.scoped_ir_json, null, 2)}
								</pre>
							)}
						</>
					) : (
						<p className="text-sm text-muted">
							Select any Vault entity to inspect its purpose, SQL query hint,
							columns, 8-dialect DDL, and IR JSON.
						</p>
					)}
				</section>
			</div>
		</div>
	);
}
