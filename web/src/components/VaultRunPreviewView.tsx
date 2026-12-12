import { useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	ProblemDetails,
	VaultRunPreviewResp,
	VaultZoneId,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import {
	type BipartiteCanvasEdge,
	type BipartiteCanvasNode,
	BipartiteGraphCanvas,
	type BipartiteNodeKind,
} from "./BipartiteGraphCanvas";

export interface VaultRunPreviewViewProps {
	projectId: string;
	runId: string;
	attempt?: number;
	maxAttempts?: number;
}

type ZoneFilter = "" | VaultZoneId;

const PREVIEW_DEBOUNCE_MS = 1200;
const PREVIEW_PAGE_SIZE = 50;
const PREVIEW_MAX_GRAPH_NODES = 60;

function toPreviewNodeKind(
	layer: string,
	dvRole?: string | null,
): BipartiteNodeKind {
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
	if (layer === "source" || layer === "Z0") return "bronze";
	if (layer === "concept") return "concept_default";
	if (layer === "Z1") return "staging";
	if (layer === "Z2") return "hub";
	return "concept_default";
}

function isPreviewNotFound(problem: ProblemDetails): boolean {
	return problem.status === 404 || problem.error_code === "RESOURCE_NOT_FOUND";
}

export function VaultRunPreviewView({
	projectId,
	runId,
	attempt = 1,
	maxAttempts = 1,
}: VaultRunPreviewViewProps) {
	const modelingProgress = useProjectStore((s) => s.modelingProgress);
	const refreshPreviewTick =
		modelingProgress?.runId === runId
			? (modelingProgress.refreshPreviewTick ?? 0)
			: 0;

	const [zone, setZone] = useState<ZoneFilter>("");
	const [q, setQ] = useState("");
	const [offset, setOffset] = useState(0);
	const [focusEntity, setFocusEntity] = useState<string | null>(null);

	const [preview, setPreview] = useState<VaultRunPreviewResp | null>(null);
	const [waitingForDraft, setWaitingForDraft] = useState(true);
	const [loading, setLoading] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [debouncedTick, setDebouncedTick] = useState(0);

	const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
	const lastSeenTickRef = useRef<{ runId: string; tick: number }>({
		runId,
		tick: refreshPreviewTick,
	});

	useEffect(() => {
		setOffset(0);
		setFocusEntity(null);
		setPreview(null);
		setWaitingForDraft(true);
		setProblem(null);
		lastSeenTickRef.current = { runId, tick: 0 };
	}, [runId]);

	useEffect(() => {
		const prev = lastSeenTickRef.current;
		if (prev.runId === runId && prev.tick === refreshPreviewTick) return;
		lastSeenTickRef.current = { runId, tick: refreshPreviewTick };
		if (refreshPreviewTick <= 0) return;

		if (debounceTimerRef.current !== null) {
			clearTimeout(debounceTimerRef.current);
			debounceTimerRef.current = null;
		}
		debounceTimerRef.current = setTimeout(() => {
			debounceTimerRef.current = null;
			setDebouncedTick((t) => t + 1);
		}, PREVIEW_DEBOUNCE_MS);

		return () => {
			if (debounceTimerRef.current !== null) {
				clearTimeout(debounceTimerRef.current);
				debounceTimerRef.current = null;
			}
		};
	}, [runId, refreshPreviewTick]);

	useEffect(() => {
		void debouncedTick;
		if (!projectId || !runId) return;
		const ac = new AbortController();
		setLoading(true);

		void api
			.getVaultRunPreview(projectId, runId, {
				zone: zone || undefined,
				q: q.trim() || undefined,
				limit: PREVIEW_PAGE_SIZE,
				offset,
				focusEntity: focusEntity ?? undefined,
				signal: ac.signal,
			})
			.then((res) => {
				if (ac.signal.aborted) return;
				if (!res || !Array.isArray(res.entities) || !res.page) {
					setWaitingForDraft(true);
					setPreview(null);
					setProblem(null);
					return;
				}
				setPreview(res);
				setWaitingForDraft(false);
				setProblem(null);
			})
			.catch((err) => {
				if (ac.signal.aborted) return;
				const pd = parseProblemDetails(err);
				if (isPreviewNotFound(pd)) {
					setWaitingForDraft(true);
					setPreview(null);
					setProblem(null);
				} else {
					setWaitingForDraft(false);
					setProblem(pd);
				}
			})
			.finally(() => {
				if (!ac.signal.aborted) setLoading(false);
			});

		return () => ac.abort();
	}, [projectId, runId, zone, q, offset, focusEntity, debouncedTick]);

	const graphData = useMemo(() => {
		const rawNodes = (preview?.lineage?.nodes ?? []).slice(
			0,
			PREVIEW_MAX_GRAPH_NODES,
		);
		const nodeIdSet = new Set(rawNodes.map((n) => n.node_id));
		const nodes: BipartiteCanvasNode[] = rawNodes.map((n) => ({
			id: n.node_id,
			type: "bipartite",
			position: { x: 0, y: 0 },
			data: {
				label: n.label,
				kind: toPreviewNodeKind(n.layer, n.dv_role),
				zone: n.layer.startsWith("Z") ? (n.layer as VaultZoneId) : undefined,
				badge: n.dv_role ?? n.layer,
			},
		}));
		const edges: BipartiteCanvasEdge[] = (preview?.lineage?.edges ?? [])
			.filter(
				(e) =>
					nodeIdSet.has(e.source_node_id) && nodeIdSet.has(e.target_node_id),
			)
			.map((e) => ({
				id: e.edge_id,
				source: e.source_node_id,
				target: e.target_node_id,
				label: e.match_confidence,
			}));
		const selectedNodeId =
			rawNodes.find((n) => n.is_focus || n.label === focusEntity)?.node_id ??
			null;
		return { nodes, edges, selectedNodeId };
	}, [preview, focusEntity]);

	const effAttempt = preview?.attempt ?? attempt;
	const effMaxAttempts = preview?.max_attempts ?? maxAttempts;
	const entities = preview?.entities ?? [];
	const zoneCounts = preview?.zone_counts ?? {};

	return (
		<section className="stack-md" aria-label="Live Draft Preview">
			<output className="banner banner-warn row-between">
				<span>
					<strong>
						Live Draft Preview · Attempt {effAttempt}/{effMaxAttempts} ·
						Uncertified · Read-Only
					</strong>
				</span>
				{preview && (
					<span className="row gap-sm" style={{ flexWrap: "wrap" }}>
						{preview.energy_e != null && (
							<span className="pill mono">E: {preview.energy_e}</span>
						)}
						<span className="pill">
							{preview.v1_v6_fail_count} structural · {preview.v6b_fail_count}{" "}
							advisory
						</span>
						{preview.v7_score != null && (
							<span className="pill mono">V7: {preview.v7_score}/100</span>
						)}
					</span>
				)}
			</output>

			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			{waitingForDraft && !problem && (
				<section className="panel stack-sm">
					<h2 className="h2-serif">Waiting for Attempt 1 draft...</h2>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						{loading
							? "Checking for the latest uncertified draft snapshot..."
							: "Draft tables and zone lineage will appear here automatically once Attempt 1 completes deterministic lowering."}
					</p>
				</section>
			)}

			{preview && (
				<>
					<div
						className="panel row-between"
						style={{ flexWrap: "wrap", gap: 8 }}
					>
						<div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
							{(["", "Z0", "Z1", "Z2", "Z3", "Z4"] as const).map((z) => {
								const count = z === "" ? undefined : zoneCounts[z];
								return (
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
										{z === "" ? "All Zones" : z === "Z4" ? "Z4 Mart Views" : z}
										{typeof count === "number" ? ` (${count})` : ""}
									</button>
								);
							})}
						</div>

						<div className="row" style={{ gap: 6 }}>
							<input
								type="search"
								className="input"
								style={{ maxWidth: 220 }}
								aria-label="Filter draft preview entities"
								placeholder="Search draft entity..."
								value={q}
								onChange={(e) => {
									setOffset(0);
									setQ(e.target.value);
								}}
							/>
							{focusEntity && (
								<button
									type="button"
									className="btn btn-sm"
									onClick={() => setFocusEntity(null)}
								>
									Reset Focus ({focusEntity})
								</button>
							)}
						</div>
					</div>

					<div className="split-grid">
						<section className="panel stack-sm">
							<div className="row-between">
								<h2 className="h2-serif">Draft Entities</h2>
								<span className="text-xs text-muted mono">
									{preview.page?.total ?? entities.length} total
								</span>
							</div>
							<div className="table-scroll-region">
								<table className="responsive-table">
									<thead>
										<tr>
											<th>Entity</th>
											<th>Zone / Role</th>
											<th>Cols</th>
											<th>Tags</th>
										</tr>
									</thead>
									<tbody>
										{entities.length === 0 ? (
											<tr>
												<td colSpan={4} className="text-sm text-muted">
													No draft entities match the current filter.
												</td>
											</tr>
										) : (
											entities.map((ent) => (
												<tr
													key={ent.entity_name}
													style={{
														background:
															(focusEntity ?? preview.lineage.focus_entity) ===
															ent.entity_name
																? "var(--surface-soft)"
																: undefined,
													}}
												>
													<td>
														<button
															type="button"
															className="btn btn-sm btn-ghost mono"
															onClick={() => setFocusEntity(ent.entity_name)}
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
														{ent.is_planned_concept && (
															<span className="pill pill-warn">Planned</span>
														)}
													</td>
												</tr>
											))
										)}
									</tbody>
								</table>
							</div>
							<div className="row-between">
								<button
									type="button"
									className="btn btn-sm"
									disabled={offset === 0}
									onClick={() =>
										setOffset(Math.max(0, offset - PREVIEW_PAGE_SIZE))
									}
								>
									Prev
								</button>
								<span className="text-xs text-muted">
									{entities.length ? offset + 1 : 0}–{offset + entities.length}{" "}
									/ {preview.page?.total ?? entities.length}
								</span>
								<button
									type="button"
									className="btn btn-sm"
									disabled={!preview.page?.has_more}
									onClick={() => setOffset(offset + PREVIEW_PAGE_SIZE)}
								>
									Next
								</button>
							</div>
						</section>

						<section className="panel stack-sm">
							<div className="row-between" style={{ flexWrap: "wrap", gap: 6 }}>
								<span className="text-sm text-muted">
									Draft 3-Hop Lineage ({graphData.nodes.length}
									{(preview.lineage?.total_nodes ?? 0) > graphData.nodes.length
										? ` of ${preview.lineage?.total_nodes ?? 0}`
										: ""}{" "}
									nodes)
									{preview.lineage?.focus_entity
										? ` · Focus: ${preview.lineage.focus_entity}`
										: ""}
								</span>
								{preview.lineage?.truncated && (
									<span className="pill pill-warn">
										Capped at {PREVIEW_MAX_GRAPH_NODES} nodes
									</span>
								)}
							</div>
							<BipartiteGraphCanvas
								nodes={graphData.nodes}
								edges={graphData.edges}
								selectedNodeId={graphData.selectedNodeId}
								onSelectNode={(_nid, data) => {
									if (data.zone) setFocusEntity(data.label);
								}}
								height={400}
								showMiniMap={false}
								fitViewPadding={0.18}
								ariaLabel="Read-Only Draft Vault Lineage Graph"
							/>
						</section>
					</div>
				</>
			)}
		</section>
	);
}
