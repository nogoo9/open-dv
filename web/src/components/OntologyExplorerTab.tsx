import { useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	DocumentCitationRef,
	OntologyConceptDetailResp,
	OntologyConceptSummary,
	OntologyConceptsPageResp,
	ProblemDetails,
} from "../api/openapi";
import type { ConceptListQuery } from "../api/visibilityClient";
import { useProjectStore } from "../store/projectStore";
import {
	ConceptAttributeInspector,
	deriveConceptStatusBadges,
	formatKeyTierLabel,
	statusBadgeClass,
} from "./ConceptAttributeInspector";
import { FocusedConceptGraphPanel } from "./ConnectedConceptsPanel";
import { ContradictionCards } from "./ContradictionCards";
import { EvidencePreviewPane } from "./EvidencePreviewPane";
import { TermHint } from "./TermHint";
import { YamlCodeEditor } from "./YamlCodeEditor";
import { buildConceptNameMap } from "./ontologyEvidenceHelpers";
import { formatReviewFlagLabel } from "./ontologyQueueHelpers";

export type InspectorTab = "overview" | "bindings" | "graph" | "yaml" | "edit";

export interface OntologyExplorerTabProps {
	projectId: string;
	selectedUri: string | null;
	onSelectUri: (uri: string | null) => void;
	onDetailLoaded?: (detail: OntologyConceptDetailResp | null) => void;
	initialInspectorTab?: InspectorTab;
}

export function OntologyExplorerTab({
	projectId,
	selectedUri,
	onSelectUri,
	onDetailLoaded,
	initialInspectorTab,
}: OntologyExplorerTabProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const ontologyState = useProjectStore((s) => s.ontologyState);
	const setLatestFreshness = useProjectStore((s) => s.setLatestFreshness);
	const setSelectedConceptAndAttr = useProjectStore(
		(s) => s.setSelectedConceptAndAttr,
	);

	const storeSelectedUri = ontologyState.selectedConceptUri;

	const [q, setQ] = useState("");
	const [cluster, setCluster] = useState("");
	const [sourceOrigin, setSourceOrigin] = useState<
		"" | "structured" | "unstructured" | "mixed"
	>("");
	const [grounding, setGrounding] = useState<
		"" | "fibo" | "glossary" | "inferred" | "mixed"
	>("");
	const [lockedOnly, setLockedOnly] = useState(false);
	const [offset, setOffset] = useState(0);

	const [pageData, setPageData] = useState<OntologyConceptsPageResp | null>(
		null,
	);
	const [detail, setDetail] = useState<OntologyConceptDetailResp | null>(null);
	const [tab, setTab] = useState<InspectorTab>(
		initialInspectorTab ?? "overview",
	);
	useEffect(() => {
		if (initialInspectorTab) setTab(initialInspectorTab);
	}, [initialInspectorTab]);
	const [activeCitation, setActiveCitation] =
		useState<DocumentCitationRef | null>(null);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	const effectiveUri = selectedUri ?? storeSelectedUri;
	const effectiveUriRef = useRef(effectiveUri);
	effectiveUriRef.current = effectiveUri;
	const onSelectUriRef = useRef(onSelectUri);
	onSelectUriRef.current = onSelectUri;
	const setSelectedStoreRef = useRef(setSelectedConceptAndAttr);
	setSelectedStoreRef.current = setSelectedConceptAndAttr;
	const lastPropUriRef = useRef<string | null>(selectedUri);
	const lastStoreUriRef = useRef<string | null>(storeSelectedUri);

	useEffect(() => {
		if (selectedUri !== lastPropUriRef.current) {
			lastPropUriRef.current = selectedUri;
			if (selectedUri && selectedUri !== storeSelectedUri) {
				lastStoreUriRef.current = selectedUri;
				setSelectedStoreRef.current(selectedUri, null);
			}
		} else if (storeSelectedUri !== lastStoreUriRef.current) {
			lastStoreUriRef.current = storeSelectedUri;
			if (storeSelectedUri && storeSelectedUri !== selectedUri) {
				lastPropUriRef.current = storeSelectedUri;
				onSelectUriRef.current(storeSelectedUri);
			}
		}
	}, [selectedUri, storeSelectedUri]);

	const selectConcept = (uri: string) => {
		lastPropUriRef.current = uri;
		lastStoreUriRef.current = uri;
		onSelectUri(uri);
		setSelectedConceptAndAttr(uri, null);
	};

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		void api
			.listOntologyConcepts(
				projectId,
				{
					layer: "all" as ConceptListQuery["layer"],
					q: q.trim() || undefined,
					cluster: cluster || undefined,
					source_origin: sourceOrigin || undefined,
					grounding: grounding || undefined,
					locked: lockedOnly ? true : undefined,
					limit: 50,
					offset,
				},
				ac.signal,
			)
			.then((res) => {
				if (ac.signal.aborted) return;
				setPageData(res);
				setLatestFreshness(res.freshness);
				if (!effectiveUriRef.current && res.items[0]) {
					const firstUri = res.items[0].concept_uri;
					lastPropUriRef.current = firstUri;
					lastStoreUriRef.current = firstUri;
					onSelectUriRef.current(firstUri);
					setSelectedStoreRef.current(firstUri, null);
				}
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			});
		return () => ac.abort();
	}, [
		projectId,
		q,
		cluster,
		sourceOrigin,
		grounding,
		lockedOnly,
		offset,
		refreshTick,
		setLatestFreshness,
	]);

	useEffect(() => {
		void refreshTick;
		if (!projectId || !effectiveUri) {
			setDetail(null);
			onDetailLoaded?.(null);
			return;
		}
		const ac = new AbortController();
		void api
			.getOntologyConceptDetail(projectId, effectiveUri, ac.signal)
			.then((res) => {
				if (ac.signal.aborted) return;
				setDetail(res);
				onDetailLoaded?.(res);
				setActiveCitation(res.document_citations?.[0] ?? null);
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			});
		return () => ac.abort();
	}, [projectId, effectiveUri, refreshTick, onDetailLoaded]);

	const items = useMemo(() => {
		const seen = new Set<string>();
		const unique: OntologyConceptSummary[] = [];
		for (const item of pageData?.items ?? []) {
			if (seen.has(item.concept_uri)) continue;
			seen.add(item.concept_uri);
			unique.push(item);
		}
		return unique;
	}, [pageData]);

	const conceptNameMap = useMemo(() => buildConceptNameMap(items), [items]);
	const clusters = Object.entries(pageData?.page?.facets?.cluster ?? {});
	const isEnumeration =
		(detail?.summary?.item_kind ?? "concept") === "enumeration";
	useEffect(() => {
		if (isEnumeration && tab === "edit") setTab("overview");
	}, [isEnumeration, tab]);
	const detailBadges = detail
		? deriveConceptStatusBadges(detail.summary, ontologyState)
		: [];

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			<div className="panel row gap-sm">
				<input
					type="search"
					className="input"
					style={{ maxWidth: 220 }}
					aria-label="Search concepts"
					placeholder="Filter concepts..."
					value={q}
					onChange={(e) => {
						setOffset(0);
						setQ(e.target.value);
					}}
				/>
				<select
					className="select"
					style={{ maxWidth: 160 }}
					aria-label="Filter by source origin"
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
					style={{ maxWidth: 150 }}
					aria-label="Filter by grounding"
					value={grounding}
					onChange={(e) => {
						setOffset(0);
						setGrounding(e.target.value as typeof grounding);
					}}
				>
					<option value="">All grounding</option>
					<option value="fibo">FIBO</option>
					<option value="glossary">Glossary</option>
					<option value="inferred">Inferred</option>
					<option value="mixed">Mixed</option>
				</select>
				<label className="radio-row text-sm">
					<input
						type="checkbox"
						checked={lockedOnly}
						onChange={(e) => {
							setOffset(0);
							setLockedOnly(e.target.checked);
						}}
					/>
					<span>Locked only</span>
				</label>
			</div>

			<div className="explorer-grid">
				<section className="panel stack-sm">
					<div className="row" style={{ gap: 4 }}>
						<button
							type="button"
							className="zone-chip"
							aria-pressed={cluster === ""}
							onClick={() => {
								setOffset(0);
								setCluster("");
							}}
						>
							All ({pageData?.page?.total ?? 0})
						</button>
						{clusters.map(([cname, cnt]) => (
							<button
								key={cname}
								type="button"
								className="zone-chip"
								aria-pressed={cluster === cname}
								onClick={() => {
									setOffset(0);
									setCluster(cname);
								}}
							>
								{cname} ({cnt})
							</button>
						))}
					</div>

					<div className="stack-xs">
						{items.map((c) => {
							const active = c.concept_uri === effectiveUri;
							const badges = deriveConceptStatusBadges(c, ontologyState);
							return (
								<button
									key={c.concept_uri}
									type="button"
									className={
										active ? "card-selected stack-xs" : "card-subtle stack-xs"
									}
									style={{ textAlign: "left" }}
									onClick={() => selectConcept(c.concept_uri)}
								>
									<div className="row-between">
										<strong>{c.concept_name}</strong>
										<span className="pill">{c.source_origin}</span>
									</div>
									<div className="row gap-sm">
										{badges.map((b) => (
											<span key={b.label} className={statusBadgeClass(b.tone)}>
												{b.label}
											</span>
										))}
										{(c.item_kind ?? "concept") === "enumeration" && (
											<span className="pill pill-sal">
												Code List / Reference Table
											</span>
										)}
										{(c.review_flags ?? []).map((flag) => (
											<span key={flag} className="pill pill-warn">
												{formatReviewFlagLabel(flag)}
											</span>
										))}
										{c.is_locked && (
											<span className="pill pill-sal">Locked</span>
										)}
									</div>
									<div className="row text-xs text-muted">
										<span className="mono">{c.grounding_source}</span>
										<span>·</span>
										<span>
											{(c.item_kind ?? "concept") === "enumeration"
												? `${c.code_count ?? 0} codes · ${c.binding_count} bind`
												: `${c.attr_count} attr · ${c.binding_count} bind`}
										</span>
									</div>
								</button>
							);
						})}
						{items.length === 0 && (
							<p className="text-sm text-muted">No concepts found.</p>
						)}
					</div>

					<div className="row-between">
						<button
							type="button"
							className="btn btn-sm"
							disabled={offset === 0}
							onClick={() => setOffset(Math.max(0, offset - 50))}
						>
							Prev
						</button>
						<span className="text-xs text-muted">
							{items.length ? offset + 1 : 0}–{offset + items.length} /{" "}
							{pageData?.page?.total ?? 0}
						</span>
						<button
							type="button"
							className="btn btn-sm"
							disabled={!pageData?.page?.has_more}
							onClick={() => setOffset(offset + 50)}
						>
							Next
						</button>
					</div>
				</section>

				<section className="panel stack-md">
					{detail ? (
						<>
							<div className="row-between">
								<div>
									<h2 className="h2-serif">{detail.summary.concept_name}</h2>
									<div className="mono text-xs text-muted">
										{detail.summary.concept_uri}
									</div>
								</div>
								<div className="row gap-sm">
									{isEnumeration && (
										<span className="pill pill-sal">
											Code List / Reference Table
										</span>
									)}
									{detailBadges.map((b) => (
										<span key={b.label} className={statusBadgeClass(b.tone)}>
											{b.label}
										</span>
									))}
									{(detail.contradictions?.length ?? 0) > 0 && (
										<span className="pill pill-warn">
											Prose / Schema Contradiction (
											{detail.contradictions?.length})
										</span>
									)}
									<span className="pill" title={detail.summary.key_tier}>
										{formatKeyTierLabel(detail.summary.key_tier)}
									</span>
									<span className="pill">
										{detail.summary.grounding_source}
									</span>
								</div>
							</div>

							<div
								className="tab-strip"
								role="tablist"
								aria-label="Concept Inspector"
							>
								{(
									[
										["overview", "Overview"],
										["bindings", "Bindings & Citations"],
										["graph", "Focused Concept Graph"],
										["yaml", "YAML Slice"],
										...(isEnumeration ? [] : ([["edit", "Edit"]] as const)),
									] as const
								).map(([id, label]) => (
									<button
										key={id}
										type="button"
										role="tab"
										aria-selected={tab === id}
										className="tab-btn"
										onClick={() => setTab(id)}
									>
										{label}
									</button>
								))}
							</div>

							{tab === "overview" && (
								<div className="stack-md">
									<ContradictionCards
										contradictions={detail.contradictions ?? []}
										onSelectCitation={(cit) => {
											setActiveCitation(cit);
											setTab("bindings");
										}}
									/>
									<ConceptAttributeInspector
										detail={detail}
										mode="overview"
										conceptNameMap={conceptNameMap}
										onSelectConcept={selectConcept}
									/>
								</div>
							)}

							{tab === "bindings" && (
								<div className="stack-md">
									<ContradictionCards
										contradictions={detail.contradictions ?? []}
										onSelectCitation={setActiveCitation}
									/>
									<div className="stack-xs">
										<strong className="text-sm term-label">
											Structured Bindings
											<TermHint term="table_binding" />
										</strong>
										<span className="text-xs text-muted">
											Maps columns from your attached source tables to this
											business concept.
										</span>
										{(detail.table_bindings ?? []).length === 0 ? (
											<p className="text-sm text-muted">
												No structured bindings.
											</p>
										) : (
											<div className="row gap-sm">
												{(detail.table_bindings ?? []).map((b) => (
													<div
														key={`${b.source_id}-${b.table_id}-${b.col_name}-${b.attribute_name ?? ""}`}
														className="pill mono"
													>
														{b.table_id}.{b.col_name}
														{b.attribute_name ? ` → ${b.attribute_name}` : ""} (
														{b.match_confidence})
													</div>
												))}
											</div>
										)}
									</div>
									<div className="stack-xs">
										<strong className="text-sm">Document Citations</strong>
										{(detail.document_citations ?? []).length === 0 ? (
											<p className="text-sm text-muted">
												No document citations (structured-only source).
											</p>
										) : (
											<>
												<div className="row">
													{(detail.document_citations ?? []).map((cit) => (
														<button
															key={`${cit.doc_id}-${cit.page_number}-${cit.verbatim_quote.slice(0, 16)}`}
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
											</>
										)}
									</div>
								</div>
							)}

							{tab === "graph" && (
								<FocusedConceptGraphPanel
									detail={detail}
									conceptNameMap={conceptNameMap}
									onSelectConcept={selectConcept}
								/>
							)}

							{tab === "yaml" && (
								<YamlCodeEditor
									value={detail.scoped_yaml}
									readOnly
									ariaLabel="Concept YAML slice"
									minHeight="320px"
								/>
							)}

							{tab === "edit" && (
								<ConceptAttributeInspector detail={detail} mode="edit" />
							)}
						</>
					) : (
						<p className="text-sm text-muted">
							Select a concept on the left to inspect its attributes, bindings,
							citations, focused concept graph, and YAML definition.
						</p>
					)}
				</section>
			</div>
		</div>
	);
}
