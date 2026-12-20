import type {
	ColumnAccountabilityEntry,
	ColumnExclusionSpec,
	OntologyConceptDetailResp,
	OntologyDelta,
} from "../api/openapi";
import type { OntologyEditorState } from "../store/projectStore";
import {
	autoPrependStagedConcept,
	buildManualBindOps,
	colEntryKey,
	colPairKey,
	undoManualColumnAction,
} from "./ontologyQueueHelpers";

function collectCandidateIds(
	detail: OntologyConceptDetailResp | null | undefined,
): string[] {
	return Array.from(
		new Set([
			...(detail?.candidate_ids ?? []),
			...(detail?.summary.candidate_ids ?? []),
		]),
	).filter(Boolean);
}

/** Apply a steward confirmation of a tentative column binding into editor state. */
export function applyConfirmTentative(
	prev: OntologyEditorState,
	entry: ColumnAccountabilityEntry,
	parentDetail: OntologyConceptDetailResp | null,
): OntologyEditorState {
	const parentCids = collectCandidateIds(parentDetail);
	const committedSet = new Set(prev.committedProposalIds);
	const needsParent =
		parentDetail?.summary.layer === "staged" &&
		parentCids.some((id) => !committedSet.has(id));
	return autoPrependStagedConcept({
		prev,
		stagedOps: parentDetail?.staged_ops ?? [],
		stagedCandidateIds: parentCids,
		appendOps: (entry.tentative_ops ?? []) as unknown as OntologyDelta[],
		extraCommittedIds: entry.tentative_candidate_id
			? [entry.tentative_candidate_id]
			: [],
		autoPrependStaged: needsParent,
		clearExclusionPairs: new Set([colPairKey(entry.table_id, entry.col_name)]),
	});
}

/** Apply a manual steward column-to-concept binding into editor state. */
export function applyManualBind(
	prev: OntologyEditorState,
	entry: ColumnAccountabilityEntry,
	targetDetail: OntologyConceptDetailResp,
): OntologyEditorState {
	const targetCids = collectCandidateIds(targetDetail);
	const committedSet = new Set(prev.committedProposalIds);
	const needsParent =
		targetDetail.summary.layer === "staged" &&
		targetCids.some((id) => !committedSet.has(id));
	const cleaned = undoManualColumnAction(prev, entry);
	const bindOps = buildManualBindOps(entry, targetDetail, cleaned.pendingOps);
	return autoPrependStagedConcept({
		prev: cleaned,
		stagedOps: targetDetail.staged_ops ?? [],
		stagedCandidateIds: targetCids,
		appendOps: bindOps,
		extraDismissedIds: entry.tentative_candidate_id
			? [entry.tentative_candidate_id]
			: [],
		autoPrependStaged: needsParent,
		clearExclusionPairs: new Set([colPairKey(entry.table_id, entry.col_name)]),
	});
}

/** Apply a manual steward column exclusion into editor state. */
export function applyManualExclude(
	prev: OntologyEditorState,
	entry: ColumnAccountabilityEntry,
	rationale: string,
): OntologyEditorState {
	const cleaned = undoManualColumnAction(prev, entry);
	const pk = colPairKey(entry.table_id, entry.col_name);
	const nextExclusions: ColumnExclusionSpec[] = [
		...cleaned.confirmedExclusions.filter(
			(ex) => colPairKey(ex.table_id, ex.col_name) !== pk,
		),
		{
			source_id: entry.source_id,
			table_id: entry.table_id,
			col_name: entry.col_name,
			category: "user_excluded",
			rationale,
			confirmed_by: "human",
		},
	];
	const nextDismissed = entry.tentative_candidate_id
		? Array.from(
				new Set([
					...cleaned.dismissedProposalIds,
					entry.tentative_candidate_id,
				]),
			)
		: cleaned.dismissedProposalIds;
	return {
		...cleaned,
		draftChannel: "operations",
		dirty: true,
		confirmedExclusions: nextExclusions,
		dismissedProposalIds: nextDismissed,
	};
}

/** Apply batch confirmation of checked suggested system exclusions into editor state. */
export function applyConfirmSelectedExclusions(
	prev: OntologyEditorState,
	checkedSuggestions: readonly ColumnAccountabilityEntry[],
): OntologyEditorState {
	const existingByKey = new Map<string, ColumnExclusionSpec>();
	for (const ex of prev.confirmedExclusions) {
		existingByKey.set(colEntryKey(ex), ex);
	}
	for (const e of checkedSuggestions) {
		const fallbackRationale = `Confirmed exclusion of ${e.table_id}.${e.col_name} by steward.`;
		const rationale =
			e.suggested_rationale && e.suggested_rationale.trim().length >= 15
				? e.suggested_rationale.trim()
				: fallbackRationale;
		existingByKey.set(colEntryKey(e), {
			source_id: e.source_id,
			table_id: e.table_id,
			col_name: e.col_name,
			category: e.suggested_category ?? "system_audit_metadata",
			rationale,
			confirmed_by: "human",
		});
	}
	return {
		...prev,
		draftChannel: "operations",
		dirty: true,
		confirmedExclusions: Array.from(existingByKey.values()),
	};
}

/** Compute table.column pair keys that currently have queued unsaved actions. */
export function computeQueuedPairs(
	entries: readonly ColumnAccountabilityEntry[],
	ontologyState: OntologyEditorState,
): Set<string> {
	const pairs = new Set<string>();
	for (const ex of ontologyState.confirmedExclusions) {
		pairs.add(colPairKey(ex.table_id, ex.col_name));
	}
	for (const op of ontologyState.pendingOps) {
		if (
			op.op_type === "AddTableBinding" &&
			op.rationale.includes("Steward manual column binding")
		) {
			pairs.add(colPairKey(op.binding.table_id, op.binding.col_name));
		}
	}
	for (const e of entries) {
		if (
			e.tentative_candidate_id &&
			(ontologyState.committedProposalIds.includes(e.tentative_candidate_id) ||
				ontologyState.dismissedProposalIds.includes(e.tentative_candidate_id))
		) {
			pairs.add(colPairKey(e.table_id, e.col_name));
		}
	}
	return pairs;
}

/** Return true if ontology editor state holds unsaved accountability changes. */
export function hasUnsavedAccountabilityChanges(
	ontologyState: OntologyEditorState,
): boolean {
	return (
		ontologyState.pendingOps.length > 0 ||
		ontologyState.confirmedExclusions.length > 0 ||
		ontologyState.committedProposalIds.length > 0 ||
		ontologyState.dismissedProposalIds.length > 0 ||
		(ontologyState.draftChannel === "yaml_text" &&
			ontologyState.yamlText.trim().length > 0)
	);
}
