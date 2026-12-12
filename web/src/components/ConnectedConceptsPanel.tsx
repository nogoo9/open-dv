import { useMemo } from "react";
import type {
	ConceptAttrSpec,
	OntologyConceptDetailResp,
} from "../api/openapi";
import {
	type BipartiteCanvasEdge,
	type BipartiteCanvasNode,
	BipartiteGraphCanvas,
	extractIriTerminalLabel,
} from "./BipartiteGraphCanvas";
import {
	formatCardinalityLabel,
	formatKeyTierLabel,
	formatLogicalType,
	shortUriLabel,
} from "./ontologyEvidenceHelpers";

export interface AttrFlagBadgesProps {
	attr: ConceptAttrSpec;
	unsaved?: boolean;
}

/** Shared type, origin, BK, PII, and unsaved-edit pill strip for concept attributes. */
export function AttrFlagBadges({ attr, unsaved = false }: AttrFlagBadgesProps) {
	return (
		<span className="row gap-sm">
			<span className="text-xs">{formatLogicalType(attr.logical_type)}</span>
			<span
				className={`pill ${attr.origin === "staged" ? "pill-warn" : "pill-ok"}`}
			>
				{attr.origin === "staged" ? "Staged" : "Committed"}
			</span>
			{attr.is_business_key && <span className="pill pill-sal">BK</span>}
			{attr.is_pii && <span className="pill pill-pii">PII</span>}
			{unsaved && <span className="pill pill-pii">Unsaved Edit</span>}
		</span>
	);
}

export interface ConceptAttributesListProps {
	attributes: readonly ConceptAttrSpec[];
	onSelectAttribute: (attrName: string) => void;
}

/** Clickable list of attributes for an individual selected concept in Extracted Evidence. */
export function ConceptAttributesList({
	attributes,
	onSelectAttribute,
}: ConceptAttributesListProps) {
	return (
		<section className="stack-xs" aria-label="Concept Attributes">
			<strong className="text-xs text-muted">
				Attributes ({attributes.length})
			</strong>
			{attributes.length === 0 ? (
				<span className="text-sm text-muted">
					No attributes extracted on this concept.
				</span>
			) : (
				<div className="stack-xs">
					{attributes.map((attr) => (
						<button
							key={attr.name}
							type="button"
							className="btn btn-sm btn-ghost"
							style={{
								justifyContent: "space-between",
								flexWrap: "wrap",
								gap: 6,
							}}
							onClick={() => onSelectAttribute(attr.name)}
						>
							<span className="row gap-sm">
								<span className="mono">{attr.name}</span>
								{attr.description && (
									<span className="text-xs text-muted">{attr.description}</span>
								)}
							</span>
							<AttrFlagBadges attr={attr} />
						</button>
					))}
				</div>
			)}
		</section>
	);
}

export interface ConnectedConceptsPanelProps {
	detail: OntologyConceptDetailResp;
	conceptNameMap?: Record<string, string>;
	onSelectConcept?: (conceptUri: string) => void;
}

/** Shared panel showing directed relationships and neighbor concepts for a selected concept. */
export function ConnectedConceptsPanel({
	detail,
	conceptNameMap,
	onSelectConcept,
}: ConnectedConceptsPanelProps) {
	const selfUri = detail.summary.concept_uri;
	const rels = detail.relationships ?? [];
	const connectedFromRels = new Set<string>();
	for (const rel of rels) {
		const other =
			rel.direction === "outgoing"
				? rel.target_concept_uri
				: rel.source_concept_uri;
		if (other && other !== selfUri) connectedFromRels.add(other);
	}
	const extraNeighbors = (detail.neighbor_uris ?? []).filter(
		(uri) => uri && uri !== selfUri && !connectedFromRels.has(uri),
	);
	const totalConnected = new Set([...connectedFromRels, ...extraNeighbors])
		.size;

	const renderConceptTarget = (uri: string) => {
		const label = conceptNameMap?.[uri] || shortUriLabel(uri) || uri;
		if (!onSelectConcept) {
			return (
				<span className="pill" title={uri}>
					{label}
				</span>
			);
		}
		return (
			<button
				type="button"
				className="btn btn-sm btn-ghost"
				style={{ padding: "2px 8px" }}
				title={uri}
				onClick={() => onSelectConcept(uri)}
			>
				{label}
			</button>
		);
	};

	return (
		<section className="stack-xs" aria-label="Connected Concepts">
			<strong className="text-xs text-muted">
				Connected Concepts ({totalConnected})
			</strong>
			{rels.length === 0 && extraNeighbors.length === 0 ? (
				<span className="text-sm text-muted">
					No connected concepts recorded.
				</span>
			) : (
				<div className="stack-xs">
					{rels.map((rel) => {
						const isOut = rel.direction === "outgoing";
						const otherUri = isOut
							? rel.target_concept_uri
							: rel.source_concept_uri;
						const card = formatCardinalityLabel(rel.cardinality);
						return (
							<div
								key={`${rel.relationship_uri}-${rel.direction}-${otherUri}`}
								className="row gap-sm"
								style={{ flexWrap: "wrap", alignItems: "center" }}
							>
								<span className="mono text-xs text-muted">
									{isOut ? "→" : "←"}
								</span>
								<span
									className="text-sm"
									title={`Link: ${rel.target_link} · ${rel.relationship_uri}`}
								>
									{rel.relationship_name}
								</span>
								{card && (
									<span
										className="pill mono"
										title={`${rel.cardinality} · Target Link: ${rel.target_link}`}
									>
										{card}
									</span>
								)}
								{renderConceptTarget(otherUri)}
							</div>
						);
					})}
					{extraNeighbors.length > 0 && (
						<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
							{extraNeighbors.map((uri) => (
								<span key={uri}>{renderConceptTarget(uri)}</span>
							))}
						</div>
					)}
				</div>
			)}
		</section>
	);
}

/** Build a bounded (<= 60 nodes) 1-hop neighborhood slice for a selected concept. */
export function buildFocusedConceptGraphSlice(
	detail: OntologyConceptDetailResp,
	conceptNameMap?: Record<string, string>,
): {
	nodes: BipartiteCanvasNode[];
	edges: BipartiteCanvasEdge[];
	truncated: boolean;
} {
	const selfUri = detail.summary.concept_uri;
	const nodes: BipartiteCanvasNode[] = [
		{
			id: selfUri,
			type: "bipartite",
			position: { x: 0, y: 0 },
			data: {
				label: detail.summary.concept_name,
				iri: selfUri,
				kind: detail.summary.is_locked ? "concept_locked" : "concept_default",
				badge: detail.summary.key_tier
					? formatKeyTierLabel(detail.summary.key_tier)
					: undefined,
			},
		},
	];
	const edges: BipartiteCanvasEdge[] = [];
	const addedNeighborUris = new Set<string>();
	let truncated = false;

	for (const rel of detail.relationships ?? []) {
		const isOut = rel.direction === "outgoing";
		const otherUri = isOut ? rel.target_concept_uri : rel.source_concept_uri;
		if (!otherUri || otherUri === selfUri) continue;
		if (!addedNeighborUris.has(otherUri)) {
			if (addedNeighborUris.size >= 30) {
				truncated = true;
				continue;
			}
			addedNeighborUris.add(otherUri);
			nodes.push({
				id: otherUri,
				type: "bipartite",
				position: { x: 0, y: 0 },
				data: {
					label:
						conceptNameMap?.[otherUri] || extractIriTerminalLabel(otherUri),
					iri: otherUri,
					kind: "concept_a2",
				},
			});
		}
		edges.push({
			id: `er-${rel.relationship_uri}-${rel.direction}-${otherUri}`,
			source: isOut ? selfUri : otherUri,
			target: isOut ? otherUri : selfUri,
			label: rel.relationship_name,
		});
	}

	for (const uri of detail.neighbor_uris ?? []) {
		if (!uri || uri === selfUri || addedNeighborUris.has(uri)) continue;
		if (addedNeighborUris.size >= 30) {
			truncated = true;
			break;
		}
		addedNeighborUris.add(uri);
		nodes.push({
			id: uri,
			type: "bipartite",
			position: { x: 0, y: 0 },
			data: {
				label: conceptNameMap?.[uri] || extractIriTerminalLabel(uri),
				iri: uri,
				kind: "concept_a2",
			},
		});
		edges.push({
			id: `e-${selfUri}-${uri}`,
			source: selfUri,
			target: uri,
		});
	}

	const byTable = new Map<string, string[]>();
	for (const b of detail.table_bindings ?? []) {
		const cols = byTable.get(b.table_id) ?? [];
		if (!cols.includes(b.col_name)) cols.push(b.col_name);
		byTable.set(b.table_id, cols);
	}
	if (byTable.size > 28) truncated = true;
	for (const [tableId, cols] of Array.from(byTable.entries()).slice(0, 28)) {
		const tid = `tbl:${tableId}`;
		const firstCol = cols[0] ?? "";
		const extraCount = cols.length - 1;
		const edgeLabel =
			extraCount > 0
				? `${firstCol} (+${extraCount} col${extraCount === 1 ? "" : "s"})`
				: firstCol;
		nodes.push({
			id: tid,
			type: "bipartite",
			position: { x: 0, y: 0 },
			data: { label: tableId, kind: "bronze", badge: edgeLabel },
		});
		edges.push({
			id: `eb-${tid}-${selfUri}`,
			source: tid,
			target: selfUri,
			label: edgeLabel,
		});
	}

	if (nodes.length > 60) truncated = true;
	const keptNodes = nodes.slice(0, 60);
	const keptIds = new Set(keptNodes.map((n) => n.id));
	return {
		nodes: keptNodes,
		edges: edges.filter((e) => keptIds.has(e.source) && keptIds.has(e.target)),
		truncated,
	};
}

export interface FocusedConceptGraphPanelProps {
	detail: OntologyConceptDetailResp;
	conceptNameMap?: Record<string, string>;
	onSelectConcept: (uri: string) => void;
}

/** 1-hop focused concept graph viewer embedded inside the Concept Detail panel. */
export function FocusedConceptGraphPanel({
	detail,
	conceptNameMap,
	onSelectConcept,
}: FocusedConceptGraphPanelProps) {
	const graphSlice = useMemo(
		() => buildFocusedConceptGraphSlice(detail, conceptNameMap),
		[detail, conceptNameMap],
	);
	return (
		<div className="stack-sm">
			<div className="row-between">
				<strong className="text-sm">
					Connected Concepts &amp; Source Tables
				</strong>
				<div className="row gap-sm">
					{graphSlice.truncated && (
						<span className="pill pill-warn">Showing first 60 nodes</span>
					)}
					<span className="pill">
						{graphSlice.nodes.length} nodes · {graphSlice.edges.length} edges
					</span>
				</div>
			</div>
			<BipartiteGraphCanvas
				nodes={graphSlice.nodes}
				edges={graphSlice.edges}
				selectedNodeId={detail.summary.concept_uri}
				onSelectNode={(nid) => {
					if (!nid.startsWith("tbl:")) onSelectConcept(nid);
				}}
				ariaLabel="Focused Concept 1-Hop Neighborhood"
				height={420}
				showMiniMap={false}
				fitViewPadding={0.22}
			/>
		</div>
	);
}
