import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	DocumentCitationRef,
	OntologyConceptDetailResp,
	OntologyConceptSummary,
	ProblemDetails,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import {
	buildNextStateWithDescriptionEdit,
	deriveConceptStatusBadges,
	findPendingAttributeDescription,
	findPendingConceptDescription,
	formatGroundingPathLabel,
	formatLogicalType,
	opTargetsAttribute,
	statusBadgeClass,
} from "./ConceptAttributeInspector";
import { EvidencePreviewPane } from "./EvidencePreviewPane";

export interface ExtractedEvidenceTreeProps {
	projectId: string;
	items: OntologyConceptSummary[];
	totalCount: number;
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
}

function formatOpSummary(op: Record<string, unknown>): string {
	const opType = String(op.op_type ?? "Op");
	if (opType === "AddConcept" && typeof op.concept_name === "string") {
		return `${opType}: ${op.concept_name}`;
	}
	if (
		opType === "AddAttribute" &&
		typeof op.attribute === "object" &&
		op.attribute
	) {
		return `${opType}: ${(op.attribute as { name?: string }).name ?? ""}`;
	}
	if (
		opType === "AddTableBinding" &&
		typeof op.binding === "object" &&
		op.binding
	) {
		const b = op.binding as { table_id?: string; col_name?: string };
		return `${opType}: ${b.table_id ?? ""}.${b.col_name ?? ""}`;
	}
	return typeof op.attribute_name === "string"
		? `${opType}: ${op.attribute_name}`
		: opType;
}

export function ExtractedEvidenceTree({
	projectId,
	items,
	totalCount,
	offset,
	hasMore,
	staging,
	onPrevPage,
	onNextPage,
	onAcceptAllGrounded,
	onAcceptConcept,
	onDismissConcept,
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
				.then((res) =>
					setDetailCache((prev) => ({ ...prev, [conceptUri]: res })),
				)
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
	const allBindings = selectedDetail?.table_bindings ?? [];
	const relevantBindings = selectedAttr
		? allBindings.filter((b) => b.attribute_name === selectedAttr.name)
		: allBindings;
	const shownBindings =
		relevantBindings.length > 0 ? relevantBindings : allBindings;
	const citations = selectedDetail?.document_citations ?? [];

	return (
		<div className="split-grid">
			<section className="panel stack-sm">
				<div className="row-between">
					<h2 className="h2-serif">Staged Extraction Inbox ({totalCount})</h2>
					<button
						type="button"
						className="btn btn-primary btn-sm"
						disabled={staging || items.length === 0}
						onClick={onAcceptAllGrounded}
					>
						{staging ? "Queuing..." : "Accept All Grounded"}
					</button>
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
							const cids = item.candidate_ids?.length
								? item.candidate_ids
								: (cached?.candidate_ids ?? []);
							const accepted = cids.some((id) => committedSet.has(id));
							const dismissed = cids.some((id) => dismissedSet.has(id));
							const badges = deriveConceptStatusBadges(item, ontologyState);
							const attrs = cached?.attributes ?? [];

							return (
								<div
									key={item.concept_uri}
									role="treeitem"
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
											<span className="pill">{item.source_origin}</span>
											<span className="pill pill-warn">
												{item.confidence_tier ?? "NEEDS_REVIEW"}
											</span>
										</div>
									</div>

									<div className="row gap-sm">
										{badges.map((b) => (
											<span key={b.label} className={statusBadgeClass(b.tone)}>
												{b.label}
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
															<span className="row gap-sm">
																<span className="text-xs">
																	{formatLogicalType(attr.logical_type)}
																</span>
																<span
																	className={`pill ${attr.origin === "staged" ? "pill-warn" : "pill-ok"}`}
																>
																	{attr.origin === "staged"
																		? "Staged"
																		: "Committed"}
																</span>
																{attr.is_business_key && (
																	<span className="pill pill-sal">BK</span>
																)}
																{attr.is_pii && (
																	<span className="pill pill-pii">PII</span>
																)}
																{unsaved && (
																	<span className="pill pill-pii">
																		Unsaved Edit
																	</span>
																)}
															</span>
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
						{totalCount}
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

			<section className="panel stack-md">
				<div className="row-between">
					<div>
						<h2 className="h2-serif">
							{selectedDetail
								? selectedAttr
									? `${selectedDetail.summary.concept_name} · ${selectedAttr.name}`
									: selectedDetail.summary.concept_name
								: "Evidence Inspector"}
						</h2>
						{selectedDetail && (
							<div className="mono text-xs text-muted">
								{selectedDetail.summary.concept_uri}
							</div>
						)}
					</div>
					{selectedDetail && (
						<div className="row gap-sm">
							{deriveConceptStatusBadges(
								selectedDetail.summary,
								ontologyState,
							).map((b) => (
								<span key={b.label} className={statusBadgeClass(b.tone)}>
									{b.label}
								</span>
							))}
						</div>
					)}
				</div>

				{detailProblem && (
					<div className="banner banner-danger" role="alert">
						{detailProblem.detail}
					</div>
				)}

				{selectedDetail ? (
					<div className="stack-md">
						<div
							className="card-subtle stack-sm"
							aria-label="Original Source Evidence"
						>
							<h3 className="text-sm font-semibold" style={{ margin: 0 }}>
								Original Source Evidence
							</h3>
							<p className="text-sm" style={{ margin: 0 }}>
								{(selectedAttr
									? selectedAttr.description
									: selectedDetail.description) ||
									"No source description extracted."}
							</p>

							<div className="stack-xs">
								<strong className="text-xs text-muted">
									Matched Source Table / Column Bindings
								</strong>
								{shownBindings.length === 0 ? (
									<span className="text-sm text-muted">
										No table/column bindings recorded.
									</span>
								) : (
									<div className="row gap-sm">
										{shownBindings.map((b) => (
											<span
												key={`${b.source_id}-${b.table_id}-${b.col_name}-${b.attribute_name ?? ""}`}
												className="pill mono"
											>
												{b.table_id}.{b.col_name}
												{b.attribute_name ? ` → ${b.attribute_name}` : ""}
											</span>
										))}
									</div>
								)}
							</div>

							<div className="stack-xs">
								<strong className="text-xs text-muted">
									Proposed Extraction Operations
								</strong>
								{(selectedDetail.staged_ops ?? []).length === 0 ? (
									<span className="text-sm text-muted">
										No staged operations on this candidate.
									</span>
								) : (
									<div className="row gap-sm">
										{(selectedDetail.staged_ops ?? []).map((op, idx) => (
											<span
												key={`${idx}-${String(op.op_type ?? "op")}`}
												className="pill mono"
											>
												{formatOpSummary(op)}
											</span>
										))}
									</div>
								)}
							</div>

							<div className="stack-xs">
								<strong className="text-xs text-muted">
									Grounding Metadata
								</strong>
								<div className="row gap-sm">
									<span className="pill">
										{formatGroundingPathLabel(selectedDetail.grounding_path)}
									</span>
									{selectedDetail.bm25_score != null && (
										<span className="pill mono">
											BM25: {selectedDetail.bm25_score.toFixed(3)}
										</span>
									)}
									{(selectedDetail.external_mappings ?? []).map((m) => (
										<span key={m.standard_uri} className="pill pill-sal mono">
											{m.standard_uri} ({m.confidence})
										</span>
									))}
								</div>
								{(selectedDetail.mcp_evidence ?? []).map((ev) => (
									<div key={ev.receipt_id} className="banner text-sm">
										<strong className="mono">
											{ev.server_id}/{ev.tool_name}:
										</strong>{" "}
										{ev.masked_excerpt}
									</div>
								))}
							</div>

							{citations.length > 0 && (
								<div className="stack-xs">
									<strong className="text-xs text-muted">
										Verbatim Quoted Passages
									</strong>
									<div className="row">
										{citations.map((cit) => (
											<button
												key={`${cit.doc_id}-${cit.page_number}-${cit.verbatim_quote.slice(0, 12)}`}
												type="button"
												className="btn btn-cite"
												onClick={() => setActiveCitation(cit)}
											>
												{cit.doc_id} p.{cit.page_number}
											</button>
										))}
									</div>
									<EvidencePreviewPane
										projectId={projectId}
										citation={activeCitation}
									/>
								</div>
							)}
						</div>

						<div
							className="card-cream stack-sm"
							style={{ borderLeft: "3px solid var(--primary)" }}
							aria-label="Steward-Edited Description"
						>
							<div className="row-between">
								<h3 className="text-sm font-semibold" style={{ margin: 0 }}>
									Steward-Edited Description
								</h3>
								{pendingDesc && (
									<span className="pill pill-pii">Unsaved Edit</span>
								)}
							</div>
							<label className="field-col">
								<span className="field-label">
									{selectedAttr
										? `Attribute Description (${selectedAttr.name})`
										: "Concept Description"}
								</span>
								<textarea
									rows={3}
									className="textarea"
									placeholder="Provide a Steward-approved definition..."
									value={draftDesc}
									onChange={(e) => setDraftDesc(e.target.value)}
								/>
							</label>
							<div className="row-end">
								<button
									type="button"
									className="btn btn-primary btn-sm"
									disabled={!draftDesc.trim()}
									onClick={queueStewardDescription}
								>
									{selectedAttr
										? "Queue Attribute Description Edit"
										: "Queue Description Edit"}
								</button>
							</div>
						</div>
					</div>
				) : (
					<p className="text-sm text-muted">
						Select a staged concept or attribute to verify its source bindings,
						grounding metadata, and quoted document evidence.
					</p>
				)}
			</section>
		</div>
	);
}
