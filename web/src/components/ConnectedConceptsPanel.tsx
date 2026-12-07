import type {
	ConceptAttrSpec,
	OntologyConceptDetailResp,
} from "../api/openapi";
import {
	formatCardinalityLabel,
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
		<div className="stack-xs" aria-label="Concept Attributes">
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
		</div>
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
		<div className="stack-xs" aria-label="Connected Concepts">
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
		</div>
	);
}
