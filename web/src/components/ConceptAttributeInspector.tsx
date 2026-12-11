import { useEffect, useState } from "react";
import type {
	ConceptAttrSpec,
	OntologyConceptDetailResp,
	OntologyConceptSummary,
	OntologyDelta,
	StagedCandidateSpec,
} from "../api/openapi";
import {
	type OntologyEditorState,
	useProjectStore,
} from "../store/projectStore";
import { ConnectedConceptsPanel } from "./ConnectedConceptsPanel";
import { TermHint } from "./TermHint";
import {
	describeGroundingPath,
	formatGroundingPathLabel,
	formatKeyTierLabel,
	formatLogicalType,
} from "./ontologyEvidenceHelpers";

import {
	autoPrependStagedConcept,
	canonicalJson,
	formatReviewFlagLabel,
} from "./ontologyQueueHelpers";

export {
	canonicalJson,
	describeGroundingPath,
	formatGroundingPathLabel,
	formatKeyTierLabel,
	formatLogicalType,
};

export type ConceptBindingSpec = NonNullable<
	OntologyConceptDetailResp["table_bindings"]
>[number];

export interface ConceptStatusBadge {
	label:
		| "Committed"
		| "Staged"
		| "Committed + Staged"
		| "Queued Accept"
		| "Queued Dismiss"
		| "Unsaved Edit";
	tone: "ok" | "warn" | "sal" | "err" | "pii";
}

export function statusBadgeClass(tone: ConceptStatusBadge["tone"]): string {
	const map: Record<ConceptStatusBadge["tone"], string> = {
		ok: "pill pill-ok",
		warn: "pill pill-warn",
		sal: "pill pill-sal",
		err: "pill pill-err",
		pii: "pill pill-pii",
	};
	return map[tone];
}

/** Filter out PROMOTED and DISMISSED staged candidates. */
export function filterActiveCandidates(
	candidates: readonly StagedCandidateSpec[],
): StagedCandidateSpec[] {
	return candidates.filter((c) => {
		const st = c.status as string;
		return st !== "PROMOTED" && st !== "DISMISSED";
	});
}

function opTargetsConceptUri(op: OntologyDelta, conceptUri: string): boolean {
	if ("concept_uri" in op && op.concept_uri === conceptUri) return true;
	return (
		op.op_type === "AddRelationship" &&
		(op.relationship.source_concept_uri === conceptUri ||
			op.relationship.target_concept_uri === conceptUri)
	);
}

export function opTargetsAttribute(
	op: OntologyDelta,
	conceptUri: string,
	attrName: string,
): boolean {
	if (op.op_type === "UpdateAttributeMetadata") {
		return op.concept_uri === conceptUri && op.attribute_name === attrName;
	}
	if (op.op_type === "AddAttribute") {
		return op.concept_uri === conceptUri && op.attribute.name === attrName;
	}
	return false;
}

/** Derive plain-English D6 status badges synced with Zustand ontologyState. */
export function deriveConceptStatusBadges(
	summary: OntologyConceptSummary,
	ontologyState: OntologyEditorState,
): ConceptStatusBadge[] {
	const badges: ConceptStatusBadge[] = [];
	const layer = summary.layer ?? "committed";
	if (layer === "staged") {
		badges.push({ label: "Staged", tone: "warn" });
	} else if (summary.has_staged_updates) {
		badges.push({ label: "Committed + Staged", tone: "sal" });
	} else {
		badges.push({ label: "Committed", tone: "ok" });
	}

	const cids = summary.candidate_ids ?? [];
	const committedSet = new Set(ontologyState.committedProposalIds);
	const dismissedSet = new Set(ontologyState.dismissedProposalIds);
	if (cids.some((id) => committedSet.has(id))) {
		badges.push({ label: "Queued Accept", tone: "ok" });
	}
	if (cids.some((id) => dismissedSet.has(id))) {
		badges.push({ label: "Queued Dismiss", tone: "err" });
	}
	if (
		ontologyState.pendingOps.some((op) =>
			opTargetsConceptUri(op, summary.concept_uri),
		)
	) {
		badges.push({ label: "Unsaved Edit", tone: "pii" });
	}
	return badges;
}

/** Merge staged_ops (deduped by canonical JSON) before queuing a description op. */
export function buildNextStateWithDescriptionEdit(
	prev: OntologyEditorState,
	params: {
		detail: OntologyConceptDetailResp;
		editOp: OntologyDelta;
		autoPrependStaged: boolean;
	},
): OntologyEditorState {
	const cids = Array.from(
		new Set([
			...(params.detail.candidate_ids ?? []),
			...(params.detail.summary.candidate_ids ?? []),
		]),
	).filter(Boolean);
	return autoPrependStagedConcept({
		prev,
		stagedOps: params.detail.staged_ops ?? [],
		stagedCandidateIds: cids,
		appendOps: [params.editOp],
		autoPrependStaged: params.autoPrependStaged,
	});
}

export function findPendingConceptDescription(
	pendingOps: readonly OntologyDelta[],
	conceptUri: string,
): string | null {
	let latest: string | null = null;
	for (const op of pendingOps) {
		if (op.op_type === "SetDescription" && op.concept_uri === conceptUri) {
			latest = op.description;
		}
	}
	return latest;
}

export function findPendingAttributeDescription(
	pendingOps: readonly OntologyDelta[],
	conceptUri: string,
	attrName: string,
): string | null {
	let latest: string | null = null;
	for (const op of pendingOps) {
		if (
			op.op_type === "UpdateAttributeMetadata" &&
			op.concept_uri === conceptUri &&
			op.attribute_name === attrName &&
			typeof op.description === "string"
		) {
			latest = op.description;
		}
	}
	return latest;
}

export interface ConceptAttributeInspectorProps {
	detail: OntologyConceptDetailResp;
	mode: "overview" | "edit";
	conceptNameMap?: Record<string, string>;
	onSelectConcept?: (conceptUri: string) => void;
}

export function ConceptAttributeInspector({
	detail,
	mode,
	conceptNameMap,
	onSelectConcept,
}: ConceptAttributeInspectorProps) {
	const ontologyState = useProjectStore((s) => s.ontologyState);
	const updateOntologyState = useProjectStore((s) => s.updateOntologyState);
	const setSelectedConceptAndAttr = useProjectStore(
		(s) => s.setSelectedConceptAndAttr,
	);
	const announce = useProjectStore((s) => s.announce);

	const conceptUri = detail.summary.concept_uri;
	const attributes = detail.attributes ?? [];
	const bindings = detail.table_bindings ?? [];
	const bkAttrs = attributes.filter((a) => a.is_business_key);
	const bkOrderMap = new Map(bkAttrs.map((a, idx) => [a.name, idx + 1]));

	const activeAttrName =
		attributes.find((a) => a.name === ontologyState.selectedAttributeName)
			?.name ??
		attributes[0]?.name ??
		"";
	const activeAttr: ConceptAttrSpec | undefined = attributes.find(
		(a) => a.name === activeAttrName,
	);

	const pendingConceptDesc = findPendingConceptDescription(
		ontologyState.pendingOps,
		conceptUri,
	);
	const pendingAttrDesc = activeAttr
		? findPendingAttributeDescription(
				ontologyState.pendingOps,
				conceptUri,
				activeAttr.name,
			)
		: null;

	const [draftDesc, setDraftDesc] = useState(
		pendingConceptDesc ?? detail.description ?? "",
	);
	const [draftAttrDesc, setDraftAttrDesc] = useState(
		pendingAttrDesc ?? activeAttr?.description ?? "",
	);

	useEffect(() => {
		if (conceptUri)
			setDraftDesc(pendingConceptDesc ?? detail.description ?? "");
	}, [conceptUri, detail.description, pendingConceptDesc]);

	useEffect(() => {
		if (activeAttrName || activeAttrName === "") {
			setDraftAttrDesc(pendingAttrDesc ?? activeAttr?.description ?? "");
		}
	}, [activeAttrName, activeAttr?.description, pendingAttrDesc]);

	const attrNamesLower = new Map(
		attributes.map((a) => [a.name.toLowerCase(), a.name]),
	);
	const bindingsByAttr = new Map<string, ConceptBindingSpec[]>();
	for (const b of bindings) {
		const targetAttr =
			b.attribute_name ||
			(b.col_name ? attrNamesLower.get(b.col_name.toLowerCase()) : undefined);
		if (!targetAttr) continue;
		const list = bindingsByAttr.get(targetAttr) ?? [];
		list.push(b);
		bindingsByAttr.set(targetAttr, list);
	}

	const queueConceptDescription = () => {
		const trimmed = draftDesc.trim();
		if (!trimmed) return;
		updateOntologyState((prev) =>
			buildNextStateWithDescriptionEdit(prev, {
				detail,
				autoPrependStaged: detail.summary.layer === "staged",
				editOp: {
					op_type: "SetDescription",
					concept_uri: conceptUri,
					description: trimmed,
					rationale: "Updated concept description in Stage 2 Ontology Explorer",
				},
			}),
		);
		announce(
			"polite",
			`Queued description edit for ${detail.summary.concept_name}.`,
		);
	};

	const queueAttributeDescription = () => {
		const trimmed = draftAttrDesc.trim();
		if (!activeAttr || !trimmed) return;
		updateOntologyState((prev) =>
			buildNextStateWithDescriptionEdit(prev, {
				detail,
				autoPrependStaged:
					detail.summary.layer === "staged" || activeAttr.origin === "staged",
				editOp: {
					op_type: "UpdateAttributeMetadata",
					concept_uri: conceptUri,
					attribute_name: activeAttr.name,
					description: trimmed,
					rationale: `Updated description for attribute ${activeAttr.name}`,
				},
			}),
		);
		announce(
			"polite",
			`Queued attribute description edit for ${detail.summary.concept_name}.${activeAttr.name}.`,
		);
	};

	if (mode === "edit") {
		return (
			<div className="stack-md">
				<div className="card-subtle stack-sm">
					<label className="field-col">
						<span className="field-label">Concept Description</span>
						<textarea
							rows={3}
							className="textarea"
							value={draftDesc}
							onChange={(e) => setDraftDesc(e.target.value)}
						/>
					</label>
					<div className="row-end">
						<button
							type="button"
							className="btn btn-primary btn-sm"
							disabled={!draftDesc.trim()}
							onClick={queueConceptDescription}
						>
							Queue Description Edit
						</button>
					</div>
				</div>

				<div className="card-cream stack-sm">
					<div className="row-between">
						<strong className="text-sm">Attribute Description Editor</strong>
						{activeAttr && (
							<span className="pill">
								{activeAttr.origin === "staged" ? "Staged" : "Committed"}
							</span>
						)}
					</div>
					{attributes.length === 0 ? (
						<p className="text-sm text-muted">
							No attributes defined on this concept yet.
						</p>
					) : (
						<>
							<label className="field-col">
								<span className="field-label">Target Attribute</span>
								<select
									className="select"
									aria-label="Target Attribute"
									value={activeAttrName}
									onChange={(e) =>
										setSelectedConceptAndAttr(conceptUri, e.target.value)
									}
								>
									{attributes.map((a) => (
										<option key={a.name} value={a.name}>
											{a.name} ({formatLogicalType(a.logical_type)})
										</option>
									))}
								</select>
							</label>
							{activeAttr && (
								<div className="row gap-sm">
									{activeAttr.is_business_key && (
										<span className="pill pill-sal">
											BK
											{bkAttrs.length > 1
												? ` #${bkOrderMap.get(activeAttr.name) ?? 1}`
												: ""}
										</span>
									)}
									{activeAttr.is_pii && (
										<span className="pill pill-pii">PII</span>
									)}
									{(bindingsByAttr.get(activeAttr.name) ?? []).map((b) => (
										<span
											key={`${b.source_id}-${b.table_id}-${b.col_name}`}
											className="pill mono"
										>
											{b.table_id}.{b.col_name}
										</span>
									))}
								</div>
							)}
							<label className="field-col">
								<span className="field-label">Attribute Description</span>
								<textarea
									rows={2}
									className="textarea"
									placeholder="Describe business meaning, units, or stewardship rules..."
									value={draftAttrDesc}
									onChange={(e) => setDraftAttrDesc(e.target.value)}
								/>
							</label>
							<div className="row-end">
								<button
									type="button"
									className="btn btn-primary btn-sm"
									disabled={!activeAttr || !draftAttrDesc.trim()}
									onClick={queueAttributeDescription}
								>
									Queue Attribute Description Edit
								</button>
							</div>
						</>
					)}
				</div>
			</div>
		);
	}

	return (
		<div className="stack-sm">
			<div className="row gap-sm">
				{bkAttrs.length > 1 ? (
					<span
						className="pill pill-sal"
						title="Composite Business Key (ordered): key columns are hashed in deterministic sequence to form the Hub business key."
					>
						Ordered Composite PK ({bkAttrs.length} cols)
					</span>
				) : bkAttrs.length === 1 ? (
					<span className="pill pill-sal">Single Business Key</span>
				) : null}
				{detail.summary.bkcc && (
					<span className="term-label">
						<span
							className="pill"
							title="Business Key Collision Code (BKCC): namespaces identical business keys across independent source systems."
						>
							Collision Scope (BKCC): {detail.summary.bkcc}
						</span>
						<TermHint term="bkcc" />
					</span>
				)}
				<span className="term-label">
					<span className="pill" title={detail.summary.key_tier}>
						{formatKeyTierLabel(detail.summary.key_tier)}
					</span>
					<TermHint term="key_tier" />
				</span>
				{(detail.summary.review_flags ?? []).map((flag) => (
					<span key={flag} className="pill pill-warn">
						{formatReviewFlagLabel(flag)}
					</span>
				))}
			</div>

			<div className="card-subtle stack-xs">
				<div className="row-between">
					<strong className="text-sm">
						{pendingConceptDesc
							? "Steward-Edited Description (Unsaved)"
							: "Concept Description"}
					</strong>
					{pendingConceptDesc && (
						<span className="pill pill-pii">Unsaved Edit</span>
					)}
				</div>
				<p style={{ margin: 0 }}>
					{pendingConceptDesc ?? detail.description ?? "No description."}
				</p>
			</div>

			<div className="row text-sm">
				<span className="pill">Attributes: {attributes.length}</span>
				<span className="pill">
					Relationships: {detail.relationships?.length ?? 0}
				</span>
				<span className="pill">
					Neighbors: {detail.neighbor_uris?.length ?? 0}
				</span>
			</div>

			{attributes.length > 0 && (
				<div className="table-scroll-region">
					<table className="responsive-table">
						<thead>
							<tr>
								<th>Attribute</th>
								<th>Type</th>
								<th>
									<span className="term-label">
										Source Bindings
										<TermHint term="table_binding" />
									</span>
								</th>
								<th>Description &amp; Flags</th>
							</tr>
						</thead>
						<tbody>
							{attributes.map((a) => {
								const isSelected =
									ontologyState.selectedConceptUri === conceptUri &&
									ontologyState.selectedAttributeName === a.name;
								const linked = bindingsByAttr.get(a.name) ?? [];
								const shownDesc =
									findPendingAttributeDescription(
										ontologyState.pendingOps,
										conceptUri,
										a.name,
									) ?? a.description;
								const hasUnsavedAttr = ontologyState.pendingOps.some((op) =>
									opTargetsAttribute(op, conceptUri, a.name),
								);
								return (
									<tr
										key={a.name}
										style={
											isSelected
												? { background: "var(--surface-cream-strong)" }
												: undefined
										}
									>
										<td data-label="Attribute">
											<button
												type="button"
												className="btn btn-sm btn-ghost mono"
												style={{ padding: "2px 6px", fontWeight: 600 }}
												aria-pressed={isSelected}
												onClick={() =>
													setSelectedConceptAndAttr(conceptUri, a.name)
												}
											>
												{a.name}
											</button>
										</td>
										<td data-label="Type" className="mono">
											{formatLogicalType(a.logical_type)}
										</td>
										<td data-label="Source Bindings">
											{linked.length === 0 ? (
												<span className="text-xs text-muted">
													{(detail.summary.review_flags ?? []).includes(
														"UNMATCHED_INLINE_ATTRIBUTE",
													)
														? "No Source Column Bound"
														: "—"}
												</span>
											) : (
												<div className="row gap-sm">
													{linked.map((b) => (
														<span
															key={`${b.source_id}-${b.table_id}-${b.col_name}-${b.attribute_name ?? ""}`}
															className="pill mono"
														>
															{b.table_id}.{b.col_name}
														</span>
													))}
												</div>
											)}
										</td>
										<td data-label="Description & Flags">
											<div className="stack-xs">
												<div className="row gap-sm">
													<span
														className={`pill ${a.origin === "staged" ? "pill-warn" : "pill-ok"}`}
													>
														{a.origin === "staged" ? "Staged" : "Committed"}
													</span>
													{a.is_business_key && (
														<span
															className="pill pill-sal"
															title={
																bkAttrs.length > 1
																	? "Part of an ordered composite business key"
																	: "Business key"
															}
														>
															BK
															{bkAttrs.length > 1
																? ` #${bkOrderMap.get(a.name) ?? 1}`
																: ""}
														</span>
													)}
													{a.is_pii && (
														<span className="pill pill-pii">PII</span>
													)}
													<span className="text-xs text-muted">
														{a.nullable ? "NULLABLE" : "NOT NULL"}
													</span>
													{hasUnsavedAttr && (
														<span className="pill pill-pii">Unsaved Edit</span>
													)}
												</div>
												{shownDesc && (
													<span className="text-sm">{shownDesc}</span>
												)}
											</div>
										</td>
									</tr>
								);
							})}
						</tbody>
					</table>
				</div>
			)}

			<ConnectedConceptsPanel
				detail={detail}
				conceptNameMap={conceptNameMap}
				onSelectConcept={onSelectConcept}
			/>
		</div>
	);
}
