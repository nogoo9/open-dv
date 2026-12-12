import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	DocumentCitationRef,
	OntologyConceptDetailResp,
	OntologyConceptSummary,
	ProblemDetails,
	TentativeConceptItem,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import {
	buildNextStateWithDescriptionEdit,
	deriveConceptStatusBadges,
	findPendingAttributeDescription,
	findPendingConceptDescription,
	opTargetsAttribute,
	statusBadgeClass,
} from "./ConceptAttributeInspector";
import { AttrFlagBadges } from "./ConnectedConceptsPanel";
import { ExtractedEvidenceInspectorPane } from "./ExtractedEvidenceInspectorPane";
import { buildConceptNameMap } from "./ontologyEvidenceHelpers";
import {
	formatConfidenceTierLabel,
	formatReviewFlagLabel,
} from "./ontologyQueueHelpers";

export interface ExtractedEvidenceTreeProps {
	projectId: string;
	items: OntologyConceptSummary[];
	readyCount: number;
	needsConfirmCount: number;
	offset: number;
	hasMore: boolean;
	staging: boolean;
	onPrevPage: () => void;
	onNextPage: () => void;
	onAcceptAllGrounded: () => void;
	onAcceptConcept: (
		item: OntologyConceptSummary,
		detail: OntologyConceptDetailResp | null,
	) => void;
	onDismissConcept: (
		item: OntologyConceptSummary,
		detail: OntologyConceptDetailResp | null,
	) => void;
	onUndoConcept: (
		item: OntologyConceptSummary,
		detail: OntologyConceptDetailResp | null,
	) => void;
	onConfirmTentative: (
		item: TentativeConceptItem,
		detail: OntologyConceptDetailResp,
	) => void;
	onDismissTentative: (item: TentativeConceptItem) => void;
	onUndoTentative: (item: TentativeConceptItem) => void;
}

export function ExtractedEvidenceTree({
	projectId,
	items,
	readyCount,
	needsConfirmCount,
	offset,
	hasMore,
	staging,
	onPrevPage,
	onNextPage,
	onAcceptAllGrounded,
	onAcceptConcept,
	onDismissConcept,
	onUndoConcept,
	onConfirmTentative,
	onDismissTentative,
	onUndoTentative,
}: ExtractedEvidenceTreeProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const ontologyState = useProjectStore((s) => s.ontologyState);
	const updateOntologyState = useProjectStore((s) => s.updateOntologyState);
	const setSelectedConceptAndAttr = useProjectStore(
		(s) => s.setSelectedConceptAndAttr,
	);
	const announce = useProjectStore((s) => s.announce);

	const selectedUri = ontologyState.selectedConceptUri;
	const selectedAttrName = ontologyState.selectedAttributeName;

	const [expandedUris, setExpandedUris] = useState<Set<string>>(
		() => new Set(),
	);
	const [detailCache, setDetailCache] = useState<
		Record<string, OntologyConceptDetailResp>
	>({});
	const [loadingUris, setLoadingUris] = useState<Record<string, boolean>>({});
	const [detailProblem, setDetailProblem] = useState<ProblemDetails | null>(
		null,
	);
	const [activeCitation, setActiveCitation] =
		useState<DocumentCitationRef | null>(null);
	const [draftDesc, setDraftDesc] = useState("");
	const inflightRef = useRef<Set<string>>(new Set());
	const detailCacheRef = useRef(detailCache);
	detailCacheRef.current = detailCache;

	useEffect(() => {
		if (!projectId && refreshTick < 0) return;
		setDetailCache({});
		inflightRef.current.clear();
	}, [projectId, refreshTick]);

	const ensureDetail = useCallback(
		(conceptUri: string) => {
			if (
				!projectId ||
				!conceptUri ||
				detailCacheRef.current[conceptUri] ||
				inflightRef.current.has(conceptUri)
			) {
				return;
			}
			inflightRef.current.add(conceptUri);
			setLoadingUris((prev) => ({ ...prev, [conceptUri]: true }));
			void api
				.getOntologyConceptDetail(projectId, conceptUri)
				.then((res) => {
					detailCacheRef.current = {
						...detailCacheRef.current,
						[conceptUri]: res,
					};
					setDetailCache((prev) => ({ ...prev, [conceptUri]: res }));
				})
				.catch((err) => setDetailProblem(parseProblemDetails(err)))
				.finally(() => {
					inflightRef.current.delete(conceptUri);
					setLoadingUris((prev) => ({ ...prev, [conceptUri]: false }));
				});
		},
		[projectId],
	);

	useEffect(() => {
		if (!selectedUri && items[0]) {
			setSelectedConceptAndAttr(items[0].concept_uri, null);
		}
	}, [selectedUri, items, setSelectedConceptAndAttr]);

	useEffect(() => {
		void refreshTick;
		if (selectedUri) ensureDetail(selectedUri);
		for (const uri of expandedUris) ensureDetail(uri);
	}, [selectedUri, expandedUris, refreshTick, ensureDetail]);

	const selectedDetail = selectedUri
		? (detailCache[selectedUri] ?? null)
		: null;
	const selectedAttr = useMemo(
		() =>
			selectedDetail && selectedAttrName
				? ((selectedDetail.attributes ?? []).find(
						(a) => a.name === selectedAttrName,
					) ?? null)
				: null,
		[selectedDetail, selectedAttrName],
	);

	useEffect(() => {
		setActiveCitation(selectedDetail?.document_citations?.[0] ?? null);
	}, [selectedDetail]);

	const pendingDesc = selectedDetail
		? selectedAttr
			? findPendingAttributeDescription(
					ontologyState.pendingOps,
					selectedDetail.summary.concept_uri,
					selectedAttr.name,
				)
			: findPendingConceptDescription(
					ontologyState.pendingOps,
					selectedDetail.summary.concept_uri,
				)
		: null;

	useEffect(() => {
		if (!selectedDetail) {
			setDraftDesc("");
			return;
		}
		setDraftDesc(
			pendingDesc ??
				(selectedAttr
					? (selectedAttr.description ?? "")
					: (selectedDetail.description ?? "")),
		);
	}, [selectedDetail, selectedAttr, pendingDesc]);

	const toggleExpand = (uri: string) => {
		setExpandedUris((prev) => {
			const next = new Set(prev);
			if (next.has(uri)) next.delete(uri);
			else {
				next.add(uri);
				ensureDetail(uri);
			}
			return next;
		});
	};

	const queueStewardDescription = () => {
		const trimmed = draftDesc.trim();
		if (!selectedDetail || !trimmed) return;
		const conceptUri = selectedDetail.summary.concept_uri;
		const isAttr = Boolean(selectedAttr);
		updateOntologyState((prev) =>
			buildNextStateWithDescriptionEdit(prev, {
				detail: selectedDetail,
				autoPrependStaged:
					selectedDetail.summary.layer === "staged" ||
					selectedAttr?.origin === "staged",
				editOp: selectedAttr
					? {
							op_type: "UpdateAttributeMetadata",
							concept_uri: conceptUri,
							attribute_name: selectedAttr.name,
							description: trimmed,
							rationale: `Steward-edited attribute description for ${selectedAttr.name}`,
						}
					: {
							op_type: "SetDescription",
							concept_uri: conceptUri,
							description: trimmed,
							rationale:
								"Steward-edited concept description in Extracted Evidence",
						},
			}),
		);
		announce(
			"polite",
			isAttr && selectedAttr
				? `Queued attribute description edit for ${selectedDetail.summary.concept_name}.${selectedAttr.name}.`
				: `Queued description edit for ${selectedDetail.summary.concept_name}.`,
		);
	};

	const committedSet = new Set(ontologyState.committedProposalIds);
	const dismissedSet = new Set(ontologyState.dismissedProposalIds);
	const conceptNameMap = useMemo(
		() => buildConceptNameMap(items, detailCache),
		[items, detailCache],
	);

	return (
		<div className="split-grid">
			<section className="panel stack-sm">
				<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
					<h2 className="h2-serif">Staged Extraction Inbox ({items.length})</h2>
					<div className="row gap-sm">
						{needsConfirmCount > 0 && (
							<span className="text-xs text-muted">
								{needsConfirmCount} item(s) need individual confirmation
							</span>
						)}
						<button
							type="button"
							className="btn btn-primary btn-sm"
							disabled={staging || readyCount === 0}
							onClick={onAcceptAllGrounded}
						>
							{staging ? "Queuing..." : `Accept All Ready (${readyCount})`}
						</button>
					</div>
				</div>

				{items.length === 0 ? (
					<p className="text-sm text-muted">
						No pre-commit staged candidates awaiting review.
					</p>
				) : (
					<div className="stack-xs" role="tree" aria-label="Staged Concepts">
						{items.map((item) => {
							const expanded = expandedUris.has(item.concept_uri);
							const cached = detailCache[item.concept_uri] ?? null;
							const groundedCids = item.candidate_ids?.length
								? item.candidate_ids
								: (cached?.candidate_ids ?? []);
							const accepted =
								groundedCids.length > 0 &&
								groundedCids.every((id) => committedSet.has(id));
							const dismissed =
								groundedCids.length > 0 &&
								groundedCids.every((id) => dismissedSet.has(id));
							const isEnum = (item.item_kind ?? "concept") === "enumeration";
							const badges = deriveConceptStatusBadges(item, ontologyState);
							const attrs = cached?.attributes ?? [];

							return (
								<div
									key={item.concept_uri}
									role="treeitem"
									tabIndex={selectedUri === item.concept_uri ? 0 : -1}
									aria-expanded={expanded}
									aria-selected={selectedUri === item.concept_uri}
									className={
										selectedUri === item.concept_uri
											? "card-selected stack-xs"
											: "card-subtle stack-xs"
									}
								>
									<div className="row-between">
										<div className="row gap-sm">
											<button
												type="button"
												className="btn btn-sm btn-ghost"
												aria-expanded={expanded}
												aria-label={`${expanded ? "Collapse" : "Expand"} ${item.concept_name}`}
												onClick={() => toggleExpand(item.concept_uri)}
											>
												{expanded ? "▾" : "▸"}
											</button>
											<button
												type="button"
												className="btn btn-sm btn-ghost"
												aria-pressed={
													selectedUri === item.concept_uri && !selectedAttrName
												}
												onClick={() => {
													ensureDetail(item.concept_uri);
													setSelectedConceptAndAttr(item.concept_uri, null);
												}}
											>
												<strong>{item.concept_name}</strong>
											</button>
										</div>
										<div className="row gap-sm">
											{isEnum && (
												<span className="pill pill-sal">
													Code List / Reference Table
												</span>
											)}
											{isEnum && (
												<span className="pill">
													{item.code_count ?? 0} code(s)
												</span>
											)}
											<span className="pill">{item.source_origin}</span>
											<span className="pill pill-warn">
												{formatConfidenceTierLabel(item.confidence_tier)}
											</span>
										</div>
									</div>

									<div className="row gap-sm">
										{badges.map((b) => (
											<span key={b.label} className={statusBadgeClass(b.tone)}>
												{b.label}
											</span>
										))}
										{(item.review_flags ?? []).map((flag) => (
											<span key={flag} className="pill pill-warn">
												{formatReviewFlagLabel(flag)}
											</span>
										))}
									</div>

									<div className="row-between">
										<span className="mono text-xs text-muted">
											{item.concept_uri}
										</span>
										<div className="row gap-sm">
											<button
												type="button"
												className="btn btn-primary btn-sm"
												disabled={staging || accepted}
												onClick={() => onAcceptConcept(item, cached)}
											>
												{accepted ? "Queued Accept" : "Accept"}
											</button>
											<button
												type="button"
												className="btn btn-sm"
												disabled={staging || dismissed}
												onClick={() => onDismissConcept(item, cached)}
											>
												{dismissed ? "Queued Dismiss" : "Dismiss"}
											</button>
											{(accepted || dismissed) && (
												<button
													type="button"
													className="btn btn-sm btn-ghost"
													disabled={staging}
													onClick={() => onUndoConcept(item, cached)}
												>
													Undo
												</button>
											)}
										</div>
									</div>

									{expanded && (
										<fieldset
											aria-label={`${item.concept_name} attributes`}
											className="stack-xs"
											style={{
												border: 0,
												margin: "6px 0 0",
												padding: "0 0 0 16px",
												borderLeft: "2px solid var(--hairline-strong)",
											}}
										>
											{loadingUris[item.concept_uri] && !cached ? (
												<span className="text-xs text-muted">
													Loading attributes...
												</span>
											) : attrs.length === 0 ? (
												<span className="text-xs text-muted">
													No attributes staged on this concept.
												</span>
											) : (
												attrs.map((attr) => {
													const active =
														selectedUri === item.concept_uri &&
														selectedAttrName === attr.name;
													const unsaved = ontologyState.pendingOps.some((op) =>
														opTargetsAttribute(op, item.concept_uri, attr.name),
													);
													return (
														<button
															key={attr.name}
															type="button"
															className={
																active
																	? "btn btn-sm btn-coral-fill"
																	: "btn btn-sm btn-ghost"
															}
															style={{ justifyContent: "space-between" }}
															aria-pressed={active}
															onClick={() =>
																setSelectedConceptAndAttr(
																	item.concept_uri,
																	attr.name,
																)
															}
														>
															<span className="mono">{attr.name}</span>
															<AttrFlagBadges attr={attr} unsaved={unsaved} />
														</button>
													);
												})
											)}
										</fieldset>
									)}
								</div>
							);
						})}
					</div>
				)}

				<div className="row-between">
					<button
						type="button"
						className="btn btn-sm"
						disabled={offset === 0}
						onClick={onPrevPage}
					>
						Prev
					</button>
					<span className="text-xs text-muted">
						{items.length ? offset + 1 : 0}–{offset + items.length} /{" "}
						{items.length}
					</span>
					<button
						type="button"
						className="btn btn-sm"
						disabled={!hasMore}
						onClick={onNextPage}
					>
						Next
					</button>
				</div>
			</section>

			<ExtractedEvidenceInspectorPane
				projectId={projectId}
				selectedDetail={selectedDetail}
				selectedAttr={selectedAttr}
				ontologyState={ontologyState}
				detailProblem={detailProblem}
				conceptNameMap={conceptNameMap}
				activeCitation={activeCitation}
				onSelectCitation={setActiveCitation}
				pendingDesc={pendingDesc}
				draftDesc={draftDesc}
				onChangeDraftDesc={setDraftDesc}
				onQueueStewardDescription={queueStewardDescription}
				staging={staging}
				onSelectConceptAndAttr={(uri, attrName) => {
					ensureDetail(uri);
					setSelectedConceptAndAttr(uri, attrName);
				}}
				onConfirmTentative={onConfirmTentative}
				onDismissTentative={onDismissTentative}
				onUndoTentative={onUndoTentative}
			/>
		</div>
	);
}
