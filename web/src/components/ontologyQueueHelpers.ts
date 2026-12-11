import type {
	ColumnAccountabilityEntry,
	OntologyConceptDetailResp,
	OntologyDelta,
	ReviewFlagKind,
} from "../api/openapi";
import type { OntologyEditorState } from "../store/projectStore";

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

const OP_ORDER_BUCKET: Record<string, number> = {
	AddConcept: 0,
	AddEnumeration: 1,
	AddEnumerationCode: 2,
	AddAttribute: 3,
	AddTableBinding: 4,
	SetConceptKeyAuthority: 5,
	AddKeyAuthorityPattern: 5,
	SetConceptGovernanceTags: 5,
	SetParentConcept: 5,
	ReparentConcept: 5,
	ClearParentConcept: 5,
	RenameConcept: 5,
	UpdateAttributeMetadata: 5,
	SetDescription: 5,
	ReviseDescription: 5,
	AddSynonym: 5,
	AddExternalMapping: 5,
	RepinExternalMapping: 5,
	RescoreExternalMapping: 5,
	AddSourceCitation: 5,
	AddMcpEvidence: 5,
	UpdateEnumerationMetadata: 5,
	UpdateRelationshipMetadata: 5,
	AddRelationship: 6,
};

/** Stable topological ordering matching server sort_additive_deltas dependency tiers. */
export function sortOntologyDeltasTopologically(
	ops: readonly OntologyDelta[],
): OntologyDelta[] {
	return ops
		.map((op, index) => ({
			op,
			index,
			rank: OP_ORDER_BUCKET[op.op_type] ?? 7,
		}))
		.sort((a, b) => a.rank - b.rank || a.index - b.index)
		.map((item) => item.op);
}

export const colEntryKey = (e: {
	source_id: string;
	table_id: string;
	col_name: string;
}) => `${e.source_id}::${e.table_id}::${e.col_name}`;

export const colPairKey = (tableId: string, colName: string) =>
	`${tableId}::${colName}`;

/** Canonical semantic identity key so stale multi-run staged ops coalesce (latest wins). */
export function semanticOpKey(op: OntologyDelta): string {
	switch (op.op_type) {
		case "AddAttribute":
			return `AddAttribute:${op.concept_uri}:${op.attribute.name}`;
		case "AddTableBinding":
			return `AddTableBinding:${op.concept_uri}:${op.binding.table_id}:${op.binding.col_name}:${op.binding.attribute_name ?? ""}`;
		case "AddEnumeration":
			return `AddEnumeration:${op.enumeration.enum_uri}`;
		case "AddEnumerationCode":
			return `AddEnumerationCode:${op.enum_uri}:${op.code}`;
		case "AddRelationship":
			return `AddRelationship:${op.relationship.relationship_uri}`;
		case "AddConcept":
		case "SetConceptKeyAuthority":
		case "SetConceptGovernanceTags":
		case "SetDescription":
		case "SetParentConcept":
			return `${op.op_type}:${op.concept_uri}`;
		default:
			return canonicalJson(op);
	}
}

/** Merge additive ops with latest-wins replacement per semanticOpKey and topological sort. */
export function mergeOntologyOpsDeduped(
	existing: readonly OntologyDelta[],
	incoming: readonly OntologyDelta[],
): OntologyDelta[] {
	const out = [...existing];
	const idxByKey = new Map<string, number>();
	for (let i = 0; i < out.length; i += 1) {
		const item = out[i];
		if (item) idxByKey.set(semanticOpKey(item), i);
	}
	for (const op of incoming) {
		const key = semanticOpKey(op);
		const prevIdx = idxByKey.get(key);
		if (prevIdx !== undefined) {
			out[prevIdx] = op;
		} else {
			idxByKey.set(key, out.length);
			out.push(op);
		}
	}
	return sortOntologyDeltasTopologically(out);
}

/** Prepend staged parent ops/ids when modifying a staged concept, deduplicate, and sort. */
export function autoPrependStagedConcept(params: {
	prev: OntologyEditorState;
	stagedOps?: readonly Record<string, unknown>[];
	stagedCandidateIds?: readonly string[];
	appendOps: readonly OntologyDelta[];
	extraCommittedIds?: readonly string[];
	extraDismissedIds?: readonly string[];
	autoPrependStaged: boolean;
	clearExclusionPairs?: ReadonlySet<string>;
}): OntologyEditorState {
	const {
		prev,
		stagedOps = [],
		stagedCandidateIds = [],
		appendOps,
		extraCommittedIds = [],
		extraDismissedIds = [],
		autoPrependStaged,
		clearExclusionPairs,
	} = params;

	const incoming: OntologyDelta[] = [
		...(autoPrependStaged
			? stagedOps.map((rawOp) => rawOp as unknown as OntologyDelta)
			: []),
		...appendOps,
	];
	const sortedOps = mergeOntologyOpsDeduped(prev.pendingOps, incoming);
	const nextCommitted = new Set(prev.committedProposalIds);
	const nextDismissed = new Set(prev.dismissedProposalIds);

	if (autoPrependStaged) {
		for (const cid of stagedCandidateIds) {
			if (!cid) continue;
			nextCommitted.add(cid);
			nextDismissed.delete(cid);
		}
	}
	for (const cid of extraCommittedIds) {
		if (!cid) continue;
		nextCommitted.add(cid);
		nextDismissed.delete(cid);
	}
	for (const cid of extraDismissedIds) {
		if (!cid) continue;
		nextDismissed.add(cid);
		nextCommitted.delete(cid);
	}

	const nextExclusions = clearExclusionPairs?.size
		? prev.confirmedExclusions.filter(
				(ex) => !clearExclusionPairs.has(colPairKey(ex.table_id, ex.col_name)),
			)
		: prev.confirmedExclusions;

	return {
		...prev,
		draftChannel: "operations",
		dirty: true,
		pendingOps: sortedOps,
		committedProposalIds: [...nextCommitted],
		dismissedProposalIds: [...nextDismissed],
		confirmedExclusions: nextExclusions,
	};
}

/** Emit non-BK AddAttribute (when missing) + AddTableBinding for manual column mapping. */
export function buildManualBindOps(
	entry: ColumnAccountabilityEntry,
	targetDetail: OntologyConceptDetailResp,
	currentOps: readonly OntologyDelta[],
): OntologyDelta[] {
	const conceptUri = targetDetail.summary.concept_uri;
	const existingAttr = (targetDetail.attributes ?? []).some(
		(a) => a.name === entry.col_name,
	);
	const pendingAttr = currentOps.some(
		(op) =>
			(op.op_type === "AddAttribute" &&
				op.concept_uri === conceptUri &&
				op.attribute.name === entry.col_name) ||
			(op.op_type === "AddConcept" &&
				op.concept_uri === conceptUri &&
				(op.attributes ?? []).some((a) => a.name === entry.col_name)),
	);

	const out: OntologyDelta[] = [];
	if (!existingAttr && !pendingAttr) {
		out.push({
			op_type: "AddAttribute",
			concept_uri: conceptUri,
			attribute: {
				name: entry.col_name,
				logical_type: entry.logical_type ?? "UTF8_STRING",
				sql_type_hint: entry.sql_type ?? "VARCHAR",
				nullable: entry.nullable ?? true,
				is_business_key: false,
				is_pii: entry.is_pii ?? false,
				description: `Manually mapped from ${entry.table_id}.${entry.col_name}`,
			},
			rationale: `Steward manual column binding for ${entry.table_id}.${entry.col_name}`,
		} as OntologyDelta);
	}
	out.push({
		op_type: "AddTableBinding",
		concept_uri: conceptUri,
		binding: {
			source_id: entry.source_id,
			table_id: entry.table_id,
			col_name: entry.col_name,
			attribute_name: entry.col_name,
		},
		rationale: `Steward manual column binding for ${entry.table_id}.${entry.col_name}`,
	});
	return out;
}

/** Remove candidate IDs and their matching queued ops from OntologyEditorState. */
export function undoQueuedCandidate(
	prev: OntologyEditorState,
	candidateIds: readonly string[],
	opsToRemove: readonly Record<string, unknown>[] = [],
): OntologyEditorState {
	const dropIds = new Set(candidateIds.filter(Boolean));
	const dropOpKeys = new Set(opsToRemove.map((o) => canonicalJson(o)));
	const nextOps =
		dropOpKeys.size > 0
			? prev.pendingOps.filter((op) => !dropOpKeys.has(canonicalJson(op)))
			: prev.pendingOps;
	const nextCommitted = prev.committedProposalIds.filter(
		(id) => !dropIds.has(id),
	);
	const nextDismissed = prev.dismissedProposalIds.filter(
		(id) => !dropIds.has(id),
	);
	const stillDirty =
		nextOps.length > 0 ||
		nextCommitted.length > 0 ||
		nextDismissed.length > 0 ||
		prev.confirmedExclusions.length > 0;
	return {
		...prev,
		pendingOps: nextOps,
		committedProposalIds: nextCommitted,
		dismissedProposalIds: nextDismissed,
		dirty: stillDirty,
	};
}

/** Remove manual column bind ops, confirmed exclusions, and tentative proposal flags for a column. */
export function undoManualColumnAction(
	prev: OntologyEditorState,
	entry: {
		source_id: string;
		table_id: string;
		col_name: string;
		tentative_candidate_id?: string | null;
		tentative_ops?: readonly Record<string, unknown>[];
	},
): OntologyEditorState {
	const targetPair = colPairKey(entry.table_id, entry.col_name);
	const tentativeKeys = new Set(
		(entry.tentative_ops ?? []).map((o) => canonicalJson(o)),
	);
	const nextOps = prev.pendingOps.filter((op) => {
		if (tentativeKeys.has(canonicalJson(op))) return false;
		if (
			op.op_type === "AddTableBinding" &&
			colPairKey(op.binding.table_id, op.binding.col_name) === targetPair &&
			op.rationale.includes("Steward manual column binding")
		) {
			return false;
		}
		if (
			op.op_type === "AddAttribute" &&
			op.attribute.name === entry.col_name &&
			op.rationale.includes(
				`Steward manual column binding for ${entry.table_id}.${entry.col_name}`,
			)
		) {
			return false;
		}
		return true;
	});
	const nextExclusions = prev.confirmedExclusions.filter(
		(ex) => colPairKey(ex.table_id, ex.col_name) !== targetPair,
	);
	const tid = entry.tentative_candidate_id;
	const nextCommitted = tid
		? prev.committedProposalIds.filter((id) => id !== tid)
		: prev.committedProposalIds;
	const nextDismissed = tid
		? prev.dismissedProposalIds.filter((id) => id !== tid)
		: prev.dismissedProposalIds;
	const stillDirty =
		nextOps.length > 0 ||
		nextCommitted.length > 0 ||
		nextDismissed.length > 0 ||
		nextExclusions.length > 0;
	return {
		...prev,
		pendingOps: nextOps,
		confirmedExclusions: nextExclusions,
		committedProposalIds: nextCommitted,
		dismissedProposalIds: nextDismissed,
		dirty: stillDirty,
	};
}

export function formatReviewFlagLabel(flag: ReviewFlagKind): string {
	if (flag === "UNMATCHED_INLINE_ATTRIBUTE") return "No Source Column Bound";
	if (flag === "AMBIGUOUS_TABLE_MATCH") return "Uncertain Column Match";
	if (flag === "PROSE_SCHEMA_CONTRADICTION") {
		return "Prose / Schema Contradiction";
	}
	return flag;
}

export function formatGroundingActionLabel(
	path: string | null | undefined,
): string {
	if (path === "PATH_A1" || path === "PATH_A2" || path === "PATH_B1") {
		return "Ready to Accept";
	}
	if (path === "PATH_B2") return "Needs Manual Review";
	return "Needs Manual Review";
}

export function formatConfidenceTierLabel(
	tier: string | null | undefined,
): string {
	const map: Record<string, string> = {
		HIGH_CONFIDENCE: "High Confidence",
		MEDIUM_CONFIDENCE: "Medium Confidence",
		LOW_CONFIDENCE: "Needs Review",
		QUARANTINED: "Needs Review",
		NEEDS_REVIEW: "Needs Review",
		CUSTOM_CONCEPT: "Custom Concept",
		AMBIGUOUS: "Needs Confirmation",
		r8: "Needs Confirmation",
	};
	return (tier && map[tier]) || "Needs Review";
}

export function formatExclusionCategoryLabel(
	category: string | null | undefined,
): string {
	const map: Record<string, string> = {
		surrogate_key: "Surrogate Key",
		technical_surrogate: "Surrogate Key",
		audit_metadata: "Audit Metadata",
		system_audit_metadata: "Audit Metadata",
		technical_metadata: "Technical Metadata",
		user_excluded: "Steward Excluded",
	};
	return (category && map[category]) || category || "Steward Excluded";
}
