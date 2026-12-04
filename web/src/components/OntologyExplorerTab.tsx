import { useEffect, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	DocumentCitationRef,
	OntologyConceptDetailResp,
	OntologyConceptsPageResp,
	ProblemDetails,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { EvidencePreviewPane } from "./EvidencePreviewPane";

export interface OntologyExplorerTabProps {
	projectId: string;
	selectedUri: string | null;
	onSelectUri: (uri: string | null) => void;
	onDetailLoaded?: (detail: OntologyConceptDetailResp | null) => void;
}

type InspectorTab = "overview" | "bindings" | "yaml" | "edit";

export function OntologyExplorerTab({
	projectId,
	selectedUri,
	onSelectUri,
	onDetailLoaded,
}: OntologyExplorerTabProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const updateOntologyState = useProjectStore((s) => s.updateOntologyState);
	const setLatestFreshness = useProjectStore((s) => s.setLatestFreshness);
	const announce = useProjectStore((s) => s.announce);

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
	const [tab, setTab] = useState<InspectorTab>("overview");
	const [activeCitation, setActiveCitation] =
		useState<DocumentCitationRef | null>(null);
	const [draftDesc, setDraftDesc] = useState("");
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const selectedUriRef = useRef(selectedUri);
	selectedUriRef.current = selectedUri;
	const onSelectUriRef = useRef(onSelectUri);
	onSelectUriRef.current = onSelectUri;

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		void api
			.listOntologyConcepts(
				projectId,
				{
					layer: "committed",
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
				if (!selectedUriRef.current && res.items[0]) {
					onSelectUriRef.current(res.items[0].concept_uri);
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
		if (!projectId || !selectedUri) {
			setDetail(null);
			onDetailLoaded?.(null);
			return;
		}
		const ac = new AbortController();
		void api
			.getOntologyConceptDetail(projectId, selectedUri, ac.signal)
			.then((res) => {
				if (ac.signal.aborted) return;
				setDetail(res);
				onDetailLoaded?.(res);
				setDraftDesc(res.description);
				setActiveCitation(res.document_citations?.[0] ?? null);
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			});
		return () => ac.abort();
	}, [projectId, selectedUri, refreshTick, onDetailLoaded]);

	const queueDescriptionEdit = () => {
		if (!detail || !draftDesc.trim()) return;
		updateOntologyState((prev) => ({
			...prev,
			draftChannel: "operations",
			dirty: true,
			pendingOps: [
				...prev.pendingOps,
				{
					op_type: "SetDescription",
					concept_uri: detail.summary.concept_uri,
					description: draftDesc.trim(),
					rationale: "Updated description in Stage 2 Ontology Explorer",
				},
			],
		}));
		announce(
			"polite",
			`Queued description edit for ${detail.summary.concept_name}.`,
		);
	};

	const clusters = Object.entries(pageData?.page.facets?.cluster ?? {});
	const items = pageData?.items ?? [];

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			<div className="panel row" style={{ gap: 8, flexWrap: "wrap" }}>
				<input
					type="search"
					className="input"
					style={{ maxWidth: 220 }}
					aria-label="Search committed concepts"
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
							All ({pageData?.page.total ?? 0})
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
							const active = c.concept_uri === selectedUri;
							return (
								<button
									key={c.concept_uri}
									type="button"
									className={
										active ? "card-selected stack-xs" : "card-subtle stack-xs"
									}
									style={{ textAlign: "left" }}
									onClick={() => onSelectUri(c.concept_uri)}
								>
									<div className="row-between">
										<strong>{c.concept_name}</strong>
										<span className="pill">{c.source_origin}</span>
									</div>
									<div className="row text-xs text-muted">
										<span className="mono">{c.grounding_source}</span>
										<span>·</span>
										<span>
											{c.attr_count} attr · {c.binding_count} bind
										</span>
										{c.is_locked && (
											<span className="pill pill-sal">Locked</span>
										)}
									</div>
								</button>
							);
						})}
						{items.length === 0 && (
							<p className="text-sm text-muted">No committed concepts found.</p>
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
							{pageData?.page.total ?? 0}
						</span>
						<button
							type="button"
							className="btn btn-sm"
							disabled={!pageData?.page.has_more}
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
								<div className="row">
									<span className="pill">{detail.summary.key_tier}</span>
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
										["yaml", "YAML Slice"],
										["edit", "Edit"],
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
								<div className="stack-sm">
									<p style={{ margin: 0 }}>
										{detail.description || "No description."}
									</p>
									<div className="row text-sm">
										<span className="pill">
											Attributes: {detail.attributes?.length ?? 0}
										</span>
										<span className="pill">
											Relationships: {detail.relationships?.length ?? 0}
										</span>
										<span className="pill">
											Neighbors: {detail.neighbor_uris?.length ?? 0}
										</span>
									</div>
									{(detail.attributes ?? []).length > 0 && (
										<div className="table-scroll-region">
											<table className="responsive-table">
												<thead>
													<tr>
														<th>Attribute</th>
														<th>Type</th>
														<th>Flags</th>
													</tr>
												</thead>
												<tbody>
													{(detail.attributes ?? []).map((a) => (
														<tr key={a.name}>
															<td className="mono">{a.name}</td>
															<td className="mono">{a.logical_type}</td>
															<td>
																{a.is_business_key ? "BK " : ""}
																{a.is_pii ? "PII " : ""}
																{a.nullable ? "NULLABLE" : "NOT NULL"}
															</td>
														</tr>
													))}
												</tbody>
											</table>
										</div>
									)}
								</div>
							)}

							{tab === "bindings" && (
								<div className="stack-md">
									<div className="stack-xs">
										<strong className="text-sm">Structured Bindings</strong>
										{(detail.table_bindings ?? []).length === 0 ? (
											<p className="text-sm text-muted">
												No structured bindings.
											</p>
										) : (
											(detail.table_bindings ?? []).map((b) => (
												<div
													key={`${b.table_id}-${b.col_name}`}
													className="pill mono"
												>
													{b.table_id}.{b.col_name} ({b.match_confidence})
												</div>
											))
										)}
									</div>
									<div className="stack-xs">
										<strong className="text-sm">Document Citations</strong>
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
									</div>
									<EvidencePreviewPane
										projectId={projectId}
										citation={activeCitation}
									/>
								</div>
							)}

							{tab === "yaml" && (
								<pre className="code-block mono">{detail.scoped_yaml}</pre>
							)}

							{tab === "edit" && (
								<div className="stack-sm">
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
											onClick={queueDescriptionEdit}
										>
											Queue Description Edit
										</button>
									</div>
								</div>
							)}
						</>
					) : (
						<p className="text-sm text-muted">
							Select a concept on the left to inspect its bindings, citations,
							and YAML definition.
						</p>
					)}
				</section>
			</div>
		</div>
	);
}
