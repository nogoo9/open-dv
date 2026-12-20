import type {
	CertifiedVaultIR,
	LineageEdgeSpec,
	VaultEntitySummary,
} from "../api/openapi";
import type {
	BipartiteCanvasEdge,
	BipartiteCanvasNode,
	BipartiteNodeKind,
} from "./BipartiteGraphCanvas";
import type { CanvasGraphResult, VaultFilterChip } from "./graphBuilders";

export const LOD_ENTITY_THRESHOLD = 150;

function compareLexAsc(a: string, b: string): number {
	return a < b ? -1 : a > b ? 1 : 0;
}

function mkLodNode(
	id: string,
	label: string,
	kind: BipartiteNodeKind,
	extra: Partial<BipartiteCanvasNode["data"]> = {},
): BipartiteCanvasNode {
	return {
		id,
		type: "bipartite",
		position: { x: 0, y: 0 },
		data: { label, kind, ...extra },
	};
}

export function computeHubInDegrees(ir: CertifiedVaultIR): Map<string, number> {
	const deg = new Map<string, number>();
	for (const h of ir.hubs ?? []) {
		deg.set(h.hub_name, 0);
	}
	for (const l of ir.links ?? []) {
		for (const p of l.participants ?? []) {
			if (deg.has(p.hub_name)) {
				deg.set(p.hub_name, (deg.get(p.hub_name) ?? 0) + 1);
			}
		}
	}
	for (const s of ir.satellites ?? []) {
		if (deg.has(s.parent_name)) {
			deg.set(s.parent_name, (deg.get(s.parent_name) ?? 0) + 1);
		}
	}
	for (const bv of ir.business_rule_sats ?? []) {
		if (deg.has(bv.parent_name)) {
			deg.set(bv.parent_name, (deg.get(bv.parent_name) ?? 0) + 1);
		}
	}
	for (const p of ir.pit_bridges ?? []) {
		if (deg.has(p.root_hub)) {
			deg.set(p.root_hub, (deg.get(p.root_hub) ?? 0) + 1);
		}
	}
	return deg;
}

export function selectDefaultLodCenter(ir: CertifiedVaultIR): string | null {
	const hubs = ir.hubs ?? [];
	if (hubs.length === 0) {
		return (
			ir.links?.[0]?.link_name ??
			ir.satellites?.[0]?.sat_name ??
			ir.bronze_tables?.[0]?.table_name ??
			null
		);
	}
	const deg = computeHubInDegrees(ir);
	const sorted = [...hubs].sort((a, b) => {
		const diff = (deg.get(b.hub_name) ?? 0) - (deg.get(a.hub_name) ?? 0);
		return diff !== 0 ? diff : compareLexAsc(a.hub_name, b.hub_name);
	});
	return sorted[0]?.hub_name ?? null;
}

export interface LodCanvasGraphResult extends CanvasGraphResult {
	lodApplied: boolean;
	lodCenter: string | null;
}

export function buildLodVaultCanvasGraph(
	ir: CertifiedVaultIR,
	opts: {
		chip?: VaultFilterChip;
		lodCenter?: string | null;
		lodHops?: number;
		totalEntities: number;
	},
): LodCanvasGraphResult {
	const hubs = ir.hubs ?? [];
	const links = ir.links ?? [];
	const sats = ir.satellites ?? [];
	const pits = ir.pit_bridges ?? [];
	const bvs = ir.business_rule_sats ?? [];
	const marts = ir.information_marts ?? [];
	const stg = ir.staging_views ?? [];
	const bronze = ir.bronze_tables ?? [];

	const degMap = computeHubInDegrees(ir);
	const hubByName = new Map(hubs.map((h) => [h.hub_name, h]));
	const linkByName = new Map(links.map((l) => [l.link_name, l]));
	const satByName = new Map(sats.map((s) => [s.sat_name, s]));
	const pitByName = new Map(pits.map((p) => [p.object_name, p]));

	const requestedCenter = opts.lodCenter?.trim() || null;
	const center =
		requestedCenter &&
		(hubByName.has(requestedCenter) ||
			linkByName.has(requestedCenter) ||
			satByName.has(requestedCenter))
			? requestedCenter
			: selectDefaultLodCenter(ir);

	const nodes: BipartiteCanvasNode[] = [];
	const addedIds = new Set<string>();
	const edges: BipartiteCanvasEdge[] = [];
	const seenEdges = new Set<string>();

	const pushNode = (node: BipartiteCanvasNode): boolean => {
		if (addedIds.has(node.id)) return true;
		if (nodes.length >= LOD_ENTITY_THRESHOLD) return false;
		addedIds.add(node.id);
		nodes.push(node);
		return true;
	};
	const pushEdge = (src: string, tgt: string, label?: string) => {
		if (!addedIds.has(src) || !addedIds.has(tgt) || src === tgt) return;
		const id = `${src}->${tgt}`;
		if (seenEdges.has(id)) return;
		seenEdges.add(id);
		edges.push({ id, source: src, target: tgt, label });
	};

	const chip = opts.chip ?? "all";
	const centerHub = center ? hubByName.get(center) : undefined;
	if (centerHub) {
		pushNode(
			mkLodNode(
				`h:${centerHub.hub_name}`,
				centerHub.hub_name,
				centerHub.is_planned_concept ? "planned" : "hub",
				{
					zone: "Z2",
					parentHubId: centerHub.hub_name,
					badge: `Center Hub · ${degMap.get(centerHub.hub_name) ?? 0} linked`,
				},
			),
		);
	} else if (center) {
		const cLink = linkByName.get(center);
		if (cLink) {
			pushNode(
				mkLodNode(`l:${cLink.link_name}`, cLink.link_name, "link", {
					zone: "Z2",
					badge: "Center Link",
				}),
			);
		}
	}

	const focusLinks = center
		? links.filter(
				(l) =>
					l.link_name === center ||
					l.participants.some((p) => p.hub_name === center),
			)
		: [];
	const connectedHubNames = new Set<string>(
		centerHub ? [centerHub.hub_name] : [],
	);
	for (const l of focusLinks) {
		if (
			!pushNode(
				mkLodNode(
					`l:${l.link_name}`,
					l.link_name,
					l.link_kind === "SAME_AS" ? "sal" : "link",
					{
						zone: l.link_kind === "SAME_AS" ? "Z3" : "Z2",
						badge: l.link_kind === "SAME_AS" ? "Z3 SAL" : l.link_kind,
					},
				),
			)
		) {
			break;
		}
		for (const p of l.participants) {
			connectedHubNames.add(p.hub_name);
			const ph = hubByName.get(p.hub_name);
			if (ph) {
				pushNode(
					mkLodNode(
						`h:${ph.hub_name}`,
						ph.hub_name,
						ph.is_planned_concept ? "planned" : "hub",
						{
							zone: "Z2",
							parentHubId: ph.hub_name,
							badge: `${degMap.get(ph.hub_name) ?? 0} linked`,
						},
					),
				);
			}
			pushEdge(`h:${p.hub_name}`, `l:${l.link_name}`, p.role_name);
		}
	}

	if (center && (chip === "all" || chip === "z2_sats" || chip === "pii")) {
		const centerSats = sats.filter(
			(s) =>
				s.parent_name === center && (chip !== "pii" || s.sat_kind === "PII"),
		);
		const centerNodeId = hubByName.has(center) ? `h:${center}` : `l:${center}`;
		const satBudget = Math.max(
			0,
			Math.min(centerSats.length, LOD_ENTITY_THRESHOLD - nodes.length - 10),
		);
		const shownSats = centerSats.slice(0, satBudget);
		for (const s of shownSats) {
			const sKind: BipartiteNodeKind =
				s.sat_kind === "PII"
					? "sat_pii"
					: s.sat_kind === "AI_PROVENANCE_SATELLITE"
						? "sat_ai"
						: "sat";
			if (
				pushNode(
					mkLodNode(`s:${s.sat_name}`, s.sat_name, sKind, {
						zone: "Z2",
						badge: s.sat_kind,
					}),
				)
			) {
				pushEdge(centerNodeId, `s:${s.sat_name}`);
			}
		}
		if (centerSats.length > shownSats.length) {
			const rem = centerSats.length - shownSats.length;
			if (
				pushNode(
					mkLodNode(`sats:${center}`, `+${rem} Sats`, "sat", {
						zone: "Z2",
						parentHubId: center,
						collapsedCount: rem,
						subtitle: `${center} satellite overflow`,
					}),
				)
			) {
				pushEdge(centerNodeId, `sats:${center}`);
			}
		}
	}

	if (center && (chip === "all" || chip === "z3")) {
		const centerPits = pits.filter(
			(p) =>
				p.root_hub === center ||
				focusLinks.some((l) => l.link_name === p.root_hub),
		);
		for (const p of centerPits) {
			if (
				!pushNode(
					mkLodNode(`p:${p.object_name}`, p.object_name, "pit", {
						zone: "Z3",
						badge: `Z3 ${p.object_kind}`,
					}),
				)
			) {
				break;
			}
			const rootId = hubByName.has(p.root_hub)
				? `h:${p.root_hub}`
				: `l:${p.root_hub}`;
			pushEdge(rootId, `p:${p.object_name}`);
		}
		for (const bv of bvs) {
			if (bv.parent_name !== center) continue;
			if (
				!pushNode(
					mkLodNode(`bv:${bv.sat_name}`, bv.sat_name, "sal", {
						zone: "Z3",
						badge: "Z3 BV Sat",
					}),
				)
			) {
				break;
			}
			const pId = hubByName.has(bv.parent_name)
				? `h:${bv.parent_name}`
				: `l:${bv.parent_name}`;
			pushEdge(pId, `bv:${bv.sat_name}`);
		}
	}

	if (center && (chip === "all" || chip === "z4")) {
		for (const m of marts) {
			const relToCenter =
				m.root_entity === center ||
				m.joined_entities.includes(center) ||
				pitByName.get(m.root_entity)?.root_hub === center;
			if (!relToCenter) continue;
			if (
				!pushNode(
					mkLodNode(`m:${m.view_name}`, m.view_name, "mart", {
						zone: "Z4",
						badge: "Z4 Mart",
					}),
				)
			) {
				break;
			}
			const rId = pitByName.has(m.root_entity)
				? `p:${m.root_entity}`
				: hubByName.has(m.root_entity)
					? `h:${m.root_entity}`
					: linkByName.has(m.root_entity)
						? `l:${m.root_entity}`
						: "";
			if (rId) pushEdge(rId, `m:${m.view_name}`);
		}
	}

	if (centerHub && (chip === "all" || chip === "z1" || chip === "z0")) {
		const bindingKeys = new Set(
			(centerHub.source_bindings ?? []).map(
				(sb) => `${sb.source_id}::${sb.table_id}`,
			),
		);
		for (const s of stg) {
			if (!bindingKeys.has(`${s.source_id}::${s.source_table_id}`)) continue;
			if (
				!pushNode(
					mkLodNode(`stg:${s.view_name}`, s.view_name, "staging", {
						zone: "Z1",
						badge: "Z1 Stg",
					}),
				)
			) {
				break;
			}
			pushEdge(`stg:${s.view_name}`, `h:${centerHub.hub_name}`);
			if (chip === "all" || chip === "z0") {
				const b = bronze.find(
					(bt) =>
						bt.source_id === s.source_id &&
						bt.source_table_id === s.source_table_id,
				);
				if (
					b &&
					pushNode(
						mkLodNode(`b:${b.table_name}`, b.table_name, "bronze", {
							zone: "Z0",
							badge: "Z0 Bronze",
						}),
					)
				) {
					pushEdge(`b:${b.table_name}`, `stg:${s.view_name}`);
				}
			}
		}
	}

	// Fill remaining budget (<= 150 total nodes) with Hub-Cluster super-nodes
	const remainingHubs = [...hubs]
		.filter((h) => !connectedHubNames.has(h.hub_name))
		.sort((a, b) => {
			const diff =
				(degMap.get(b.hub_name) ?? 0) - (degMap.get(a.hub_name) ?? 0);
			return diff !== 0 ? diff : compareLexAsc(a.hub_name, b.hub_name);
		});
	const reserveForOverflow =
		remainingHubs.length > LOD_ENTITY_THRESHOLD - nodes.length ? 1 : 0;
	const maxClusters = Math.max(
		0,
		LOD_ENTITY_THRESHOLD - nodes.length - reserveForOverflow,
	);
	const shownClusters = remainingHubs.slice(0, maxClusters);
	for (const h of shownClusters) {
		const d = degMap.get(h.hub_name) ?? 0;
		pushNode(
			mkLodNode(`cluster:${h.hub_name}`, h.hub_name, "hub", {
				zone: "Z2",
				parentHubId: h.hub_name,
				collapsedCount: d,
				badge: `Cluster · ${d} linked`,
				subtitle: "Click to expand Hub-Star",
			}),
		);
	}
	const hiddenClusters = remainingHubs.length - shownClusters.length;
	if (hiddenClusters > 0) {
		pushNode(
			mkLodNode(
				`cluster:__overflow__`,
				`+${hiddenClusters} Hub Clusters`,
				"planned",
				{
					zone: "Z2",
					collapsedCount: hiddenClusters,
					badge: "LOD Cap (<=150)",
				},
			),
		);
	}

	return {
		nodes,
		edges,
		isFiltered: true,
		totalEntities: opts.totalEntities,
		lodApplied: true,
		lodCenter: center,
	};
}

function entityToNodeKind(ent: VaultEntitySummary): BipartiteNodeKind {
	if (
		ent.dv_role === "hub" ||
		ent.dv_role === "link" ||
		ent.dv_role === "sal" ||
		ent.dv_role === "sat" ||
		ent.dv_role === "sat_pii" ||
		ent.dv_role === "sat_ai" ||
		ent.dv_role === "pit" ||
		ent.dv_role === "ref" ||
		ent.dv_role === "bronze" ||
		ent.dv_role === "staging"
	) {
		return ent.is_planned_concept ? "planned" : ent.dv_role;
	}
	if (ent.dv_role === "mart_view" || ent.zone === "Z4") return "mart";
	if (ent.dv_role === "bridge" || ent.zone === "Z3") return "pit";
	if (ent.zone === "Z0") return "bronze";
	if (ent.zone === "Z1") return "staging";
	return "hub";
}

/** Pick highest-deg_in Hub (lexicographic tie-break), falling back to first entity. */
export function pickDefaultLodHub(
	items: readonly VaultEntitySummary[],
): string | null {
	const hubs = items.filter((i) => i.dv_role === "hub");
	if (hubs.length > 0) {
		const sorted = [...hubs].sort((a, b) => {
			const degDiff = (b.deg_in ?? 0) - (a.deg_in ?? 0);
			return degDiff !== 0
				? degDiff
				: compareLexAsc(a.entity_name, b.entity_name);
		});
		return sorted[0]?.entity_name ?? null;
	}
	return items[0]?.entity_name ?? null;
}

export function buildLodNeighborhoodFromEntities(
	items: readonly VaultEntitySummary[],
	opts: {
		totalEntities: number;
		lodCenter: string | null;
		lodEdges?: readonly LineageEdgeSpec[];
	},
): {
	nodes: BipartiteCanvasNode[];
	edges: BipartiteCanvasEdge[];
	lodApplied: boolean;
	lodCenter: string | null;
} {
	const capped = items.slice(0, LOD_ENTITY_THRESHOLD);
	const byName = new Map(capped.map((i) => [i.entity_name, i]));
	const nodes: BipartiteCanvasNode[] = capped.map((ent) =>
		mkLodNode(ent.entity_name, ent.entity_name, entityToNodeKind(ent), {
			zone: ent.zone,
			parentHubId:
				ent.dv_role === "hub"
					? ent.entity_name
					: (ent.parent_or_hub ?? undefined),
			badge:
				ent.entity_name === opts.lodCenter
					? `LOD Center · ${ent.zone}`
					: `${ent.zone} · ${ent.dv_role}`,
		}),
	);
	const edges: BipartiteCanvasEdge[] = [];
	const seen = new Set<string>();
	if (opts.lodEdges && opts.lodEdges.length > 0) {
		for (const e of opts.lodEdges) {
			if (
				!byName.has(e.source_node_id) ||
				!byName.has(e.target_node_id) ||
				e.source_node_id === e.target_node_id
			) {
				continue;
			}
			const id = e.edge_id || `${e.source_node_id}->${e.target_node_id}`;
			if (seen.has(id)) continue;
			seen.add(id);
			edges.push({
				id,
				source: e.source_node_id,
				target: e.target_node_id,
				label: e.match_confidence,
			});
		}
	} else {
		for (const ent of capped) {
			if (!ent.parent_or_hub || !byName.has(ent.parent_or_hub)) continue;
			const src = ent.parent_or_hub;
			const tgt = ent.entity_name;
			if (src === tgt) continue;
			const id = `${src}->${tgt}`;
			if (seen.has(id)) continue;
			seen.add(id);
			edges.push({ id, source: src, target: tgt });
		}
	}
	return {
		nodes,
		edges,
		lodApplied: opts.totalEntities > LOD_ENTITY_THRESHOLD,
		lodCenter: opts.lodCenter,
	};
}
