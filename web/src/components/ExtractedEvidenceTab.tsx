import { useEffect, useMemo, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	OntologyConceptDetailResp,
	OntologyConceptSummary,
	OntologyConceptsPageResp,
	OntologyDelta,
	ProblemDetails,
	TentativeConceptItem,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { filterActiveCandidates } from "./ConceptAttributeInspector";
import { ExtractedEvidenceTree } from "./ExtractedEvidenceTree";
import {
	autoPrependStagedConcept,
	mergeOntologyOpsDeduped,
	sortOntologyDeltasTopologically,
	undoQueuedCandidate,
} from "./ontologyQueueHelpers";

export interface ExtractedEvidenceTabProps {
	projectId: string;
}

export function ExtractedEvidenceTab({ projectId }: ExtractedEvidenceTabProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const ontologyBundle = useProjectStore((s) => s.ontologyBundle);
	const updateOntologyState = useProjectStore((s) => s.updateOntologyState);
	const announce = useProjectStore((s) => s.announce);

	const [sourceOrigin, setSourceOrigin] = useState<
		"" | "structured" | "unstructured" | "mixed"
	>("");
	const [tier, setTier] = useState("");
	const [offset, setOffset] = useState(0);
	const [pageData, setPageData] = useState<OntologyConceptsPageResp | null>(
		null,
	);
	const [staging, setStaging] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		void api
			.listOntologyConcepts(
				projectId,
				{
					layer: "staged",
					source_origin: sourceOrigin || undefined,
					tier: tier || undefined,
					limit: 50,
					offset,
				},
				ac.signal,
			)
			.then((res) => {
				if (!ac.signal.aborted) setPageData(res);
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			});
		return () => ac.abort();
	}, [projectId, sourceOrigin, tier, offset, refreshTick]);

	const visibleItems = useMemo(() => {
		const cands = ontologyBundle?.staged_candidates;
		const activeIds = cands?.length
			? new Set(filterActiveCandidates(cands).map((c) => c.candidate_id))
			: null;
		const knownIds = cands?.length
			? new Set(cands.map((c) => c.candidate_id))
			: null;
		const seen = new Set<string>();
		const out: OntologyConceptSummary[] = [];
		for (const item of pageData?.items ?? []) {
			if (seen.has(item.concept_uri)) continue;
			const cids = item.candidate_ids ?? [];
			if (
				activeIds &&
				knownIds &&
				cids.length > 0 &&
				cids.every((id) => knownIds.has(id) && !activeIds.has(id))
			) {
				continue;
			}
			seen.add(item.concept_uri);
			out.push(item);
		}
		return out;
	}, [pageData, ontologyBundle]);

	const filterRetiredIds = (ids: readonly string[]): string[] => {
		const cands = ontologyBundle?.staged_candidates;
		if (!cands?.length) return Array.from(new Set(ids));
		const activeIds = new Set(
			filterActiveCandidates(cands).map((c) => c.candidate_id),
		);
		const knownIds = new Set(cands.map((c) => c.candidate_id));
		return Array.from(
			new Set(ids.filter((id) => !knownIds.has(id) || activeIds.has(id))),
		);
	};

	const queueAcceptedOpsAndIds = (
		nextOps: OntologyDelta[],
		candidateIds: string[],
	) => {
		if (nextOps.length === 0 && candidateIds.length === 0) return;
		updateOntologyState((prev) => {
			const sortedOps = mergeOntologyOpsDeduped(prev.pendingOps, nextOps);
			const nextCommitted = new Set(prev.committedProposalIds);
			const nextDismissed = new Set(prev.dismissedProposalIds);
			for (const cid of candidateIds) {
				nextCommitted.add(cid);
				nextDismissed.delete(cid);
			}
			return {
				...prev,
				draftChannel: nextOps.length > 0 ? "operations" : prev.draftChannel,
				dirty: true,
				pendingOps: sortedOps,
				committedProposalIds: [...nextCommitted],
				dismissedProposalIds: [...nextDismissed],
			};
		});
	};

	const { readyCount, needsConfirmCount } = useMemo(() => {
		const cands = ontologyBundle?.staged_candidates;
		if (cands?.length) {
			const active = filterActiveCandidates(cands);
			const ready = active.filter(
				(c) => c.grounding_path !== "PATH_B2" && !c.requires_confirmation,
			);
			const needs = active.filter(
				(c) =>
					c.grounding_path === "PATH_B2" || Boolean(c.requires_confirmation),
			);
			return { readyCount: ready.length, needsConfirmCount: needs.length };
		}
		const needsFromItems = visibleItems.reduce(
			(acc, it) =>
				acc +
				(it.pending_confirmation_count ?? 0) +
				(it.confidence_tier === "QUARANTINED" ? 1 : 0),
			0,
		);
		const readyFromItems = visibleItems.filter(
			(it) =>
				it.confidence_tier !== "QUARANTINED" &&
				((it.pending_confirmation_count ?? 0) === 0 ||
					(it.item_kind ?? "concept") === "enumeration" ||
					(it.candidate_ids?.length ?? 0) > 0),
		).length;
		return {
			readyCount: readyFromItems,
			needsConfirmCount: needsFromItems,
		};
	}, [ontologyBundle, visibleItems]);

	const acceptAllGrounded = async () => {
		if (!projectId || staging) return;
		setStaging(true);
		setProblem(null);
		try {
			const bundle = await api.getOntologyBundle(projectId);
			const cands = filterActiveCandidates(
				bundle.staged_candidates ?? [],
			).filter(
				(c) => c.grounding_path !== "PATH_B2" && !c.requires_confirmation,
			);
			const nextOps = sortOntologyDeltasTopologically(
				cands.flatMap(
					(c) => (c.staged_ops ?? []) as unknown as OntologyDelta[],
				),
			);
			const candidateIds = cands.map((c) => c.candidate_id);
			queueAcceptedOpsAndIds(nextOps, candidateIds);
			announce(
				"polite",
				`Queued ${nextOps.length} op(s) from ${candidateIds.length} ready candidate(s).`,
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setStaging(false);
		}
	};

	const acceptConcept = async (
		item: OntologyConceptSummary,
		knownDetail: OntologyConceptDetailResp | null,
	) => {
		if (!projectId || staging) return;
		setStaging(true);
		setProblem(null);
		try {
			const detail =
				knownDetail ??
				(await api
					.getOntologyConceptDetail(projectId, item.concept_uri)
					.catch(() => null));
			let nextOps = (detail?.staged_ops ?? []) as unknown as OntologyDelta[];
			let candidateIds = filterRetiredIds([
				...(detail?.candidate_ids ?? []),
				...(item.candidate_ids ?? []),
			]);
			if (nextOps.length === 0 && candidateIds.length === 0) {
				const bundle = await api.getOntologyBundle(projectId);
				const matching = filterActiveCandidates(
					bundle.staged_candidates ?? [],
				).filter((c) => c.concept_uri === item.concept_uri);
				candidateIds = matching.map((c) => c.candidate_id);
				nextOps = matching.flatMap(
					(c) => (c.staged_ops ?? []) as unknown as OntologyDelta[],
				);
			}
			queueAcceptedOpsAndIds(nextOps, candidateIds);
			announce(
				"polite",
				`Queued ${nextOps.length} op(s) for staged concept ${item.concept_name}.`,
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setStaging(false);
		}
	};

	const dismissConcept = async (
		item: OntologyConceptSummary,
		knownDetail: OntologyConceptDetailResp | null,
	) => {
		if (!projectId || staging) return;
		setStaging(true);
		setProblem(null);
		try {
			let candidateIds = filterRetiredIds([
				...(knownDetail?.candidate_ids ?? []),
				...(item.candidate_ids ?? []),
			]);
			if (candidateIds.length === 0) {
				const detail = await api
					.getOntologyConceptDetail(projectId, item.concept_uri)
					.catch(() => null);
				candidateIds = filterRetiredIds(detail?.candidate_ids ?? []);
			}
			if (candidateIds.length === 0) {
				const bundle = await api.getOntologyBundle(projectId);
				candidateIds = filterActiveCandidates(bundle.staged_candidates ?? [])
					.filter((c) => c.concept_uri === item.concept_uri)
					.map((c) => c.candidate_id);
			}
			if (candidateIds.length > 0) {
				updateOntologyState((prev) => {
					const nextDismissed = new Set(prev.dismissedProposalIds);
					const nextCommitted = new Set(prev.committedProposalIds);
					for (const cid of candidateIds) {
						nextDismissed.add(cid);
						nextCommitted.delete(cid);
					}
					return {
						...prev,
						dirty: true,
						committedProposalIds: [...nextCommitted],
						dismissedProposalIds: [...nextDismissed],
					};
				});
			}
			announce(
				"polite",
				`Queued dismiss for staged candidate ${item.concept_name}.`,
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setStaging(false);
		}
	};

	const undoConcept = async (
		item: OntologyConceptSummary,
		knownDetail: OntologyConceptDetailResp | null,
	) => {
		if (!projectId || staging) return;
		const detail =
			knownDetail ??
			(await api
				.getOntologyConceptDetail(projectId, item.concept_uri)
				.catch(() => null));
		const candidateIds = Array.from(
			new Set([
				...(detail?.candidate_ids ?? []),
				...(item.candidate_ids ?? []),
			]),
		).filter(Boolean);
		const ops = detail?.staged_ops ?? [];
		updateOntologyState((prev) => undoQueuedCandidate(prev, candidateIds, ops));
		announce("polite", `Removed queued action for ${item.concept_name}.`);
	};

	const confirmTentativeItem = (
		item: TentativeConceptItem,
		detail: OntologyConceptDetailResp,
	) => {
		const parentCids = Array.from(
			new Set([
				...(detail.candidate_ids ?? []),
				...(detail.summary.candidate_ids ?? []),
			]),
		).filter(Boolean);
		updateOntologyState((prev) => {
			const committedSet = new Set(prev.committedProposalIds);
			const needsParent =
				detail.summary.layer === "staged" &&
				parentCids.some((id) => !committedSet.has(id));
			return autoPrependStagedConcept({
				prev,
				stagedOps: detail.staged_ops ?? [],
				stagedCandidateIds: parentCids,
				appendOps: (item.ops ?? []) as unknown as OntologyDelta[],
				extraCommittedIds: [item.candidate_id],
				autoPrependStaged: needsParent,
			});
		});
		announce(
			"polite",
			`Confirmed tentative mapping ${item.match.table_id}.${item.match.col_name}.`,
		);
	};

	const dismissTentativeItem = (item: TentativeConceptItem) => {
		updateOntologyState((prev) => {
			const cleaned = undoQueuedCandidate(
				prev,
				[item.candidate_id],
				item.ops ?? [],
			);
			return {
				...cleaned,
				dirty: true,
				dismissedProposalIds: Array.from(
					new Set([...cleaned.dismissedProposalIds, item.candidate_id]),
				),
			};
		});
		announce(
			"polite",
			`Dismissed tentative match ${item.match.table_id}.${item.match.col_name}.`,
		);
	};

	const undoTentativeItem = (item: TentativeConceptItem) => {
		updateOntologyState((prev) =>
			undoQueuedCandidate(prev, [item.candidate_id], item.ops ?? []),
		);
		announce(
			"polite",
			`Undid tentative decision for ${item.match.table_id}.${item.match.col_name}.`,
		);
	};

	const contradictionCount = useMemo(
		() =>
			visibleItems.filter((it) =>
				(it.review_flags ?? []).includes("PROSE_SCHEMA_CONTRADICTION"),
			).length,
		[visibleItems],
	);

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			<div className="panel row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<div className="row">
					<select
						className="select"
						style={{ maxWidth: 180 }}
						aria-label="Filter staged origin"
						value={sourceOrigin}
						onChange={(e) => {
							setOffset(0);
							setSourceOrigin(e.target.value as typeof sourceOrigin);
						}}
					>
						<option value="">All origins</option>
						<option value="structured">Structured</option>
						<option value="unstructured">Unstructured</option>
						<option value="mixed">Mixed</option>
					</select>
					<select
						className="select"
						style={{ maxWidth: 200 }}
						aria-label="Filter confidence tier"
						value={tier}
						onChange={(e) => {
							setOffset(0);
							setTier(e.target.value);
						}}
					>
						<option value="">All confidence tiers</option>
						<option value="HIGH_CONFIDENCE">High Confidence</option>
						<option value="NEEDS_REVIEW">Needs Review</option>
						<option value="CUSTOM_CONCEPT">Custom Concept</option>
						<option value="QUARANTINED">Needs Review (Quarantined)</option>
					</select>
				</div>
				{contradictionCount > 0 && (
					<span className="pill pill-warn">
						{contradictionCount} concept(s) with Prose / Schema Contradiction
					</span>
				)}
			</div>

			<ExtractedEvidenceTree
				projectId={projectId}
				items={visibleItems}
				readyCount={readyCount}
				needsConfirmCount={needsConfirmCount}
				offset={offset}
				hasMore={Boolean(pageData?.page.has_more)}
				staging={staging}
				onPrevPage={() => setOffset(Math.max(0, offset - 50))}
				onNextPage={() => setOffset(offset + 50)}
				onAcceptAllGrounded={() => void acceptAllGrounded()}
				onAcceptConcept={(item, detail) => void acceptConcept(item, detail)}
				onDismissConcept={(item, detail) => void dismissConcept(item, detail)}
				onUndoConcept={(item, detail) => void undoConcept(item, detail)}
				onConfirmTentative={confirmTentativeItem}
				onDismissTentative={dismissTentativeItem}
				onUndoTentative={undoTentativeItem}
			/>
		</div>
	);
}
