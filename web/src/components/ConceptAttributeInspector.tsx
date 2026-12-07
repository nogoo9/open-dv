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

/** Deterministic sorted-keys JSON serialization for canonical op deduplication. */
export function canonicalJson(value: unknown): string {
	if (Array.isArray(value)) {
		return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
	}
	if (value !== null && typeof value === "object") {
		const entries = Object.entries(value as Record<string, unknown>)
			.filter(([, v]) => v !== undefined)
			.sort(([a], [b]) => a.localeCompare(b));
		return `{${entries
			.map(([k, v]) => `${JSON.stringify(k)}:${canonicalJson(v)}`)
			.join(",")}}`;
	}
	return JSON.stringify(value);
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

export function formatKeyTierLabel(keyTier: string): string {
	const labels: Record<string, string> = {
		TIER_1_GLOBAL_STD: "Global Standard Key",
		TIER_2_ENTERPRISE_SOR: "Enterprise System-of-Record Key",
		TIER_3_LOCAL_SURROGATE: "Local Surrogate Key",
	};
	return labels[keyTier] ?? keyTier;
}

export function formatLogicalType(value: unknown): string {
	if (typeof value === "string") return value || "UTF8_STRING";
	if (value && typeof value === "object") {
		const obj = value as Record<string, unknown>;
		if (obj.kind === "DECIMAL") {
			return `DECIMAL(${String(obj.precision ?? 38)},${String(obj.scale ?? 0)})`;
		}
		if (obj.kind === "ARRAY") {
			return `ARRAY<${formatLogicalType(obj.element_type)}>`;
		}
		if (obj.kind === "MAP") {
			return `MAP<${formatLogicalType(obj.key_type)}, ${formatLogicalType(obj.value_type)}>`;
		}
		return JSON.stringify(obj);
	}
	return value == null ? "UTF8_STRING" : String(value);
}

export function formatGroundingPathLabel(
	path: string | null | undefined,
): string {
	const labels: Record<string, string> = {
		PATH_A1: "PATH_A1 · Direct Standard Match",
		PATH_A2: "PATH_A2 · Glossary / Catalog Match",
		PATH_B1: "PATH_B1 · Glossary-Guided Candidate",
		PATH_B2: "PATH_B2 · Inferred Candidate (Needs Review)",
	};
	return (path && labels[path]) || "Standard / Inferred";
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
	const { detail, editOp, autoPrependStaged } = params;
	const seen = new Set(prev.pendingOps.map((o) => canonicalJson(o)));
	const nextOps = [...prev.pendingOps];

	if (autoPrependStaged) {
		for (const rawOp of detail.staged_ops ?? []) {
			const stagedOp = rawOp as unknown as OntologyDelta;
			const key = canonicalJson(stagedOp);
			if (!seen.has(key)) {
				seen.add(key);
				nextOps.push(stagedOp);
			}
		}
	}

	const editKey = canonicalJson(editOp);
	if (!seen.has(editKey)) {
		seen.add(editKey);
		nextOps.push(editOp);
	}

	const cids = Array.from(
		new Set([
			...(detail.candidate_ids ?? []),
			...(detail.summary.candidate_ids ?? []),
		]),
	).filter(Boolean);

	const nextCommitted = new Set(prev.committedProposalIds);
	const nextDismissed = new Set(prev.dismissedProposalIds);
	if (autoPrependStaged && cids.length > 0) {
		for (const cid of cids) {
			nextCommitted.add(cid);
			nextDismissed.delete(cid);
		}
	}

	return {
		...prev,
		draftChannel: "operations",
		dirty: true,
		pendingOps: nextOps,
		committedProposalIds: [...nextCommitted],
		dismissedProposalIds: [...nextDismissed],
	};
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
}

export function ConceptAttributeInspector({
	detail,
	mode,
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

	const bindingsByAttr = new Map<string, ConceptBindingSpec[]>();
	for (const b of bindings) {
		if (!b.attribute_name) continue;
		const list = bindingsByAttr.get(b.attribute_name) ?? [];
		list.push(b);
		bindingsByAttr.set(b.attribute_name, list);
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
					<span
						className="pill"
						title="Business Key Collision Code (BKCC): namespaces identical business keys across independent source systems."
					>
						Collision Scope (BKCC): {detail.summary.bkcc}
					</span>
				)}
				<span className="pill" title={detail.summary.key_tier}>
					{formatKeyTierLabel(detail.summary.key_tier)}
				</span>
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
								<th>Source Bindings</th>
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
												<span className="text-xs text-muted">—</span>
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
		</div>
	);
}
