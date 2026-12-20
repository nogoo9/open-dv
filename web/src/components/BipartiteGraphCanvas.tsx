import {
	Background,
	Controls,
	type Edge,
	Handle,
	MiniMap,
	type Node,
	type NodeProps,
	Position,
	ReactFlow,
	useReactFlow,
} from "@xyflow/react";
import ELK, { type ElkNode } from "elkjs/lib/elk-api.js";
import { type RefObject, useEffect, useMemo, useRef, useState } from "react";

export type BipartiteNodeKind =
	| "hub"
	| "link"
	| "sal"
	| "sat"
	| "sat_pii"
	| "sat_ai"
	| "pit"
	| "mart"
	| "ref"
	| "bronze"
	| "staging"
	| "planned"
	| "concept_locked"
	| "concept_a2"
	| "concept_b1"
	| "concept_b2"
	| "concept_default";

export interface BipartiteNodeData extends Record<string, unknown> {
	label: string;
	iri?: string;
	kind: BipartiteNodeKind;
	subtitle?: string;
	badge?: string;
	zone?: "Z0" | "Z1" | "Z2" | "Z3" | "Z4";
	parentHubId?: string;
	collapsedCount?: number;
}

export type BipartiteCanvasNode = Node<BipartiteNodeData, "bipartite">;
export type BipartiteCanvasEdge = Edge;
export type ElkLayoutRunner = (graph: ElkNode) => Promise<ElkNode>;

export function extractIriTerminalLabel(raw: unknown): string {
	const text = typeof raw === "string" ? raw.trim() : "";
	if (!text) return "";
	return text.split(/[:/#]/).filter(Boolean).pop() || text;
}

const NODE_STYLE_MAP: Record<
	BipartiteNodeKind,
	{ bg: string; ink: string; border: string; radius: number }
> = {
	hub: {
		bg: "var(--hub-fill, #181715)",
		ink: "var(--hub-ink, #faf9f5)",
		border: "var(--hub-stroke, #181715)",
		radius: 8,
	},
	concept_locked: {
		bg: "var(--hub-fill, #181715)",
		ink: "var(--hub-ink, #faf9f5)",
		border: "#cc785c",
		radius: 8,
	},
	concept_default: {
		bg: "#efe9de",
		ink: "#141413",
		border: "#d5cdc2",
		radius: 8,
	},
	concept_a2: { bg: "#faf9f5", ink: "#8a5112", border: "#e8a55a", radius: 8 },
	concept_b1: { bg: "#eef8f5", ink: "#145349", border: "#5db8a6", radius: 8 },
	concept_b2: { bg: "#fdf2f2", ink: "#8c2323", border: "#c64545", radius: 8 },
	planned: { bg: "#f5f0e8", ink: "#57554f", border: "#d5cdc2", radius: 8 },
	link: { bg: "#e8e0d2", ink: "#141413", border: "#cc785c", radius: 20 },
	sal: {
		bg: "var(--sal-fill, #eef8f5)",
		ink: "var(--sal-ink, #145349)",
		border: "var(--sal-stroke, #5db8a6)",
		radius: 20,
	},
	sat: {
		bg: "var(--sat-fill, #faf9f5)",
		ink: "var(--sat-ink, #8a5112)",
		border: "var(--sat-stroke, #e8a55a)",
		radius: 8,
	},
	sat_pii: {
		bg: "var(--pii-fill, #fdf4f0)",
		ink: "var(--pii-ink, #a9583e)",
		border: "var(--pii-stroke, #cc785c)",
		radius: 8,
	},
	sat_ai: {
		bg: "var(--sal-fill, #eef8f5)",
		ink: "var(--sal-ink, #145349)",
		border: "var(--sal-stroke, #5db8a6)",
		radius: 8,
	},
	pit: {
		bg: "var(--sal-fill, #eef8f5)",
		ink: "var(--sal-ink, #145349)",
		border: "var(--sal-stroke, #5db8a6)",
		radius: 10,
	},
	mart: { bg: "#1f1e1b", ink: "#faf9f5", border: "#5db8a6", radius: 8 },
	bronze: { bg: "#f5f0e8", ink: "#3d3d3a", border: "#d5cdc2", radius: 6 },
	ref: { bg: "#efe9de", ink: "#3d3d3a", border: "#d5cdc2", radius: 6 },
	staging: { bg: "#faf9f5", ink: "#252523", border: "#d5cdc2", radius: 6 },
};

function BipartiteNodeView({ data, selected }: NodeProps<BipartiteCanvasNode>) {
	const st = NODE_STYLE_MAP[data.kind];
	const tooltip = data.iri ? `${data.label} (${data.iri})` : data.label;
	const terminal = data.iri ? extractIriTerminalLabel(data.iri) : "";
	return (
		<div
			title={tooltip}
			style={{
				background: st.bg,
				color: st.ink,
				border: `${selected ? 2 : 1.5}px solid ${selected ? "#a9583e" : st.border}`,
				borderRadius: st.radius,
				padding: "7px 11px",
				minWidth: 148,
				maxWidth: 210,
				fontSize: 12,
				cursor: data.kind === "bronze" ? "default" : undefined,
				overflow: "hidden",
				boxShadow: selected ? "0 0 0 2px rgba(204, 120, 92, 0.25)" : undefined,
			}}
		>
			<Handle
				type="target"
				position={Position.Left}
				style={{ background: st.border, width: 7, height: 7 }}
			/>
			<div
				style={{
					fontWeight: 600,
					overflow: "hidden",
					textOverflow: "ellipsis",
					whiteSpace: "nowrap",
				}}
			>
				{data.label}
			</div>
			{(data.badge || terminal || data.subtitle) && (
				<div
					style={{
						fontSize: 10.5,
						opacity: 0.9,
						overflow: "hidden",
						textOverflow: "ellipsis",
						whiteSpace: "nowrap",
						marginTop: 2,
					}}
				>
					{data.badge ?? data.subtitle ?? terminal}
				</div>
			)}
			<Handle
				type="source"
				position={Position.Right}
				style={{ background: st.border, width: 7, height: 7 }}
			/>
		</div>
	);
}

const NODE_TYPES = { bipartite: BipartiteNodeView };

function fallbackGridLayout(
	nodes: BipartiteCanvasNode[],
): BipartiteCanvasNode[] {
	const zoneOrder = { Z0: 0, Z1: 1, Z2: 2, Z3: 3, Z4: 4 } as const;
	const colCounts = [0, 0, 0, 0, 0];
	return nodes.map((n, idx) => {
		const z = n.data.zone
			? zoneOrder[n.data.zone]
			: n.data.kind === "link"
				? 1
				: 0;
		const row = colCounts[z] ?? idx;
		colCounts[z] = row + 1;
		return {
			...n,
			position: { x: 24 + z * 235, y: 24 + row * 78 },
		};
	});
}

function FitViewOnLayout({
	layoutVersion,
	padding,
	containerRef,
}: {
	layoutVersion: number;
	padding: number;
	containerRef: RefObject<HTMLElement | null>;
}) {
	const { fitView } = useReactFlow();
	useEffect(() => {
		if (layoutVersion <= 0) return;
		let cancelled = false;
		const runFit = () => {
			if (cancelled) return;
			const el = containerRef.current;
			if (!el || el.clientWidth <= 0 || el.clientHeight <= 0) return;
			void fitView({ padding, duration: 150 });
		};
		if (typeof requestAnimationFrame === "function") {
			const id = requestAnimationFrame(runFit);
			return () => {
				cancelled = true;
				cancelAnimationFrame(id);
			};
		}
		runFit();
		return () => {
			cancelled = true;
		};
	}, [containerRef, fitView, layoutVersion, padding]);
	return null;
}

export interface BipartiteGraphCanvasProps {
	nodes: BipartiteCanvasNode[];
	edges: BipartiteCanvasEdge[];
	selectedNodeId?: string | null;
	onSelectNode?: (nodeId: string, data: BipartiteNodeData) => void;
	layoutRunner?: ElkLayoutRunner;
	height?: number;
	ariaLabel?: string;
	showMiniMap?: boolean;
	fitViewPadding?: number;
}

export function BipartiteGraphCanvas({
	nodes,
	edges,
	selectedNodeId,
	onSelectNode,
	layoutRunner,
	height = 460,
	ariaLabel = "Bipartite Schema Graph",
	showMiniMap = true,
	fitViewPadding = 0.2,
}: BipartiteGraphCanvasProps) {
	const containerRef = useRef<HTMLElement | null>(null);
	const elkRef = useRef<InstanceType<typeof ELK> | null>(null);
	const [laidOutNodes, setLaidOutNodes] = useState<BipartiteCanvasNode[]>(() =>
		fallbackGridLayout(nodes),
	);
	const [layoutVersion, setLayoutVersion] = useState(0);
	const [layoutError, setLayoutError] = useState<string | null>(null);

	useEffect(() => {
		let cancelled = false;
		setLayoutError(null);
		if (nodes.length === 0) {
			setLaidOutNodes([]);
			return;
		}
		const run = async () => {
			const runner: ElkLayoutRunner | null =
				layoutRunner ??
				(typeof Worker !== "undefined"
					? (graph) => {
							elkRef.current ??= new ELK({
								workerUrl: "/assets/elk-worker.js",
							});
							return elkRef.current.layout(graph);
						}
					: null);
			if (!runner) {
				if (!cancelled) {
					setLaidOutNodes(fallbackGridLayout(nodes));
					setLayoutVersion((v) => v + 1);
				}
				return;
			}
			const elkGraph: ElkNode = {
				id: "root",
				layoutOptions: {
					"elk.algorithm": "layered",
					"elk.direction": "RIGHT",
					"elk.spacing.nodeNode": "32",
					"elk.layered.spacing.nodeNodeBetweenLayers": "68",
				},
				children: nodes.map((n) => ({
					id: n.id,
					width: 184,
					height: 58,
				})),
				edges: edges.map((e) => ({
					id: e.id,
					sources: [e.source],
					targets: [e.target],
				})),
			};
			try {
				const out = await runner(elkGraph);
				if (cancelled) return;
				const posMap = new Map<string, { x: number; y: number }>();
				for (const c of out.children ?? []) {
					posMap.set(c.id, { x: c.x ?? 0, y: c.y ?? 0 });
				}
				setLaidOutNodes(
					nodes.map((n, idx) => ({
						...n,
						position: posMap.get(n.id) ?? {
							x: (idx % 4) * 210,
							y: Math.floor(idx / 4) * 80,
						},
					})),
				);
				setLayoutVersion((v) => v + 1);
			} catch (err) {
				if (cancelled) return;
				setLayoutError(
					err instanceof Error ? err.message : "ELK layout failed.",
				);
				setLaidOutNodes(fallbackGridLayout(nodes));
				setLayoutVersion((v) => v + 1);
			}
		};
		void run();
		return () => {
			cancelled = true;
		};
	}, [nodes, edges, layoutRunner]);

	useEffect(
		() => () => {
			elkRef.current?.terminateWorker();
			elkRef.current = null;
		},
		[],
	);

	const renderedNodes = useMemo(
		() =>
			laidOutNodes.map((n) => ({
				...n,
				selected: selectedNodeId === n.id,
			})),
		[laidOutNodes, selectedNodeId],
	);

	return (
		<section
			ref={containerRef}
			className="dag-canvas"
			aria-label={ariaLabel}
			style={{ height, width: "100%", position: "relative" }}
		>
			{layoutError && (
				<output className="banner banner-warn">
					Graph layout fallback active: {layoutError}
				</output>
			)}
			<ReactFlow
				nodes={renderedNodes}
				edges={edges}
				nodeTypes={NODE_TYPES}
				fitView
				fitViewOptions={{ padding: fitViewPadding }}
				nodesDraggable={false}
				nodesConnectable={false}
				onNodeClick={(_, node) => onSelectNode?.(node.id, node.data)}
			>
				<FitViewOnLayout
					layoutVersion={layoutVersion}
					padding={fitViewPadding}
					containerRef={containerRef}
				/>
				<Background color="#d5cdc2" gap={18} size={1} />
				<Controls
					style={{
						backgroundColor: "#181715",
						color: "#faf9f5",
						borderColor: "#33312d",
					}}
				/>
				{showMiniMap && (
					<MiniMap
						bgColor="#181715"
						maskColor="rgba(24, 23, 21, 0.72)"
						nodeColor="#faf9f5"
					/>
				)}
			</ReactFlow>
		</section>
	);
}
