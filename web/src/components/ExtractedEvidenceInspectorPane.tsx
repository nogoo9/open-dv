import type {
	ConceptAttrSpec,
	DocumentCitationRef,
	OntologyConceptDetailResp,
	ProblemDetails,
	TentativeConceptItem,
} from "../api/openapi";
import type { OntologyEditorState } from "../store/projectStore";
import {
	deriveConceptStatusBadges,
	statusBadgeClass,
} from "./ConceptAttributeInspector";
import {
	ConceptAttributesList,
	ConnectedConceptsPanel,
} from "./ConnectedConceptsPanel";
import { ContradictionCards } from "./ContradictionCards";
import { EvidencePreviewPane } from "./EvidencePreviewPane";
import { ExtractedEvidenceTentativeSection } from "./ExtractedEvidenceTentativeSection";
import {
	describeGroundingPath,
	formatOpSummary,
	formatOpTooltip,
} from "./ontologyEvidenceHelpers";
import { TermHint } from "./TermHint";

export interface ExtractedEvidenceInspectorPaneProps {
	projectId: string;
	selectedDetail: OntologyConceptDetailResp | null;
	selectedAttr: ConceptAttrSpec | null;
	ontologyState: OntologyEditorState;
	detailProblem: ProblemDetails | null;
	conceptNameMap: Record<string, string>;
	activeCitation: DocumentCitationRef | null;
	onSelectCitation: (cit: DocumentCitationRef) => void;
	pendingDesc: string | null;
	draftDesc: string;
	onChangeDraftDesc: (value: string) => void;
	onQueueStewardDescription: () => void;
	staging: boolean;
	onSelectConceptAndAttr: (uri: string, attrName: string | null) => void;
	onConfirmTentative: (
		item: TentativeConceptItem,
		detail: OntologyConceptDetailResp,
	) => void;
	onDismissTentative: (item: TentativeConceptItem) => void;
	onUndoTentative: (item: TentativeConceptItem) => void;
}

export function ExtractedEvidenceInspectorPane({
	projectId,
	selectedDetail,
	selectedAttr,
	ontologyState,
	detailProblem,
	conceptNameMap,
	activeCitation,
	onSelectCitation,
	pendingDesc,
	draftDesc,
	onChangeDraftDesc,
	onQueueStewardDescription,
	staging,
	onSelectConceptAndAttr,
	onConfirmTentative,
	onDismissTentative,
	onUndoTentative,
}: ExtractedEvidenceInspectorPaneProps) {
	const allBindings = selectedDetail?.table_bindings ?? [];
	const relevantBindings = selectedAttr
		? allBindings.filter((b) => b.attribute_name === selectedAttr.name)
		: allBindings;
	const shownBindings =
		relevantBindings.length > 0 ? relevantBindings : allBindings;
	const citations = selectedDetail?.document_citations ?? [];
	const selectedAttrs = selectedDetail?.attributes ?? [];
	const groundingInfo = selectedDetail
		? describeGroundingPath(selectedDetail.grounding_path)
		: null;

	return (
		<section className="panel stack-md">
			<div className="row-between">
				<div>
					<h2 className="h2-serif">
						{selectedDetail?.summary
							? selectedAttr
								? `${selectedDetail.summary.concept_name} · ${selectedAttr.name}`
								: selectedDetail.summary.concept_name
							: "Evidence Inspector"}
					</h2>
					{selectedDetail?.summary && (
						<div className="mono text-xs text-muted">
							{selectedDetail.summary.concept_uri}
						</div>
					)}
				</div>
				{selectedDetail?.summary && (
					<div className="row gap-sm">
						{(selectedDetail.contradictions?.length ?? 0) > 0 && (
							<span className="pill pill-warn">
								Prose / Schema Contradiction
							</span>
						)}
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

			{selectedDetail?.summary ? (
				<div className="stack-md">
					<ExtractedEvidenceTentativeSection
						detail={selectedDetail}
						ontologyState={ontologyState}
						staging={staging}
						onConfirmTentative={onConfirmTentative}
						onDismissTentative={onDismissTentative}
						onUndoTentative={onUndoTentative}
					/>
					<ContradictionCards
						contradictions={selectedDetail.contradictions ?? []}
						onSelectCitation={onSelectCitation}
					/>
					<section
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
							<strong className="text-xs text-muted term-label">
								Matched Source Table / Column Bindings
								<TermHint term="table_binding" />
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

						{!selectedAttr && (
							<>
								<ConceptAttributesList
									attributes={selectedAttrs}
									onSelectAttribute={(attrName) =>
										onSelectConceptAndAttr(
											selectedDetail.summary.concept_uri,
											attrName,
										)
									}
								/>

								<ConnectedConceptsPanel
									detail={selectedDetail}
									conceptNameMap={conceptNameMap}
									onSelectConcept={(uri) => onSelectConceptAndAttr(uri, null)}
								/>
							</>
						)}

						<div className="stack-xs">
							<strong className="text-xs text-muted term-label">
								Proposed Extraction Operations
								<TermHint term="staged_ops" />
							</strong>
							{(selectedDetail.staged_ops ?? []).length === 0 ? (
								<span className="text-sm text-muted">
									No staged operations on this candidate.
								</span>
							) : (
								<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
									{(() => {
										const seenOps = new Map<string, number>();
										return (selectedDetail.staged_ops ?? []).map((op) => {
											const base = `${String(op.op_type ?? "op")}:${formatOpSummary(op)}`;
											const occ = (seenOps.get(base) ?? 0) + 1;
											seenOps.set(base, occ);
											const opKey = occ === 1 ? base : `${base}#${occ}`;
											return (
												<span
													key={opKey}
													className="pill mono"
													title={formatOpTooltip(op)}
												>
													{formatOpSummary(op)}
												</span>
											);
										});
									})()}
								</div>
							)}
						</div>

						<div className="stack-xs">
							<strong className="text-xs text-muted term-label">
								Grounding Metadata
								<TermHint term="grounding" />
							</strong>
							<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
								{groundingInfo && (
									<span
										className={statusBadgeClass(groundingInfo.tone)}
										title={groundingInfo.tooltip}
									>
										{groundingInfo.label}
									</span>
								)}
								{selectedDetail.bm25_score != null && (
									<span className="term-label">
										<span className="pill mono">
											BM25: {selectedDetail.bm25_score.toFixed(3)}
										</span>
										<TermHint term="bm25" />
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
											onClick={() => onSelectCitation(cit)}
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
					</section>

					<section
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
								onChange={(e) => onChangeDraftDesc(e.target.value)}
							/>
						</label>
						<div className="row-end">
							<button
								type="button"
								className="btn btn-primary btn-sm"
								disabled={!draftDesc.trim()}
								onClick={onQueueStewardDescription}
							>
								{selectedAttr
									? "Queue Attribute Description Edit"
									: "Queue Description Edit"}
							</button>
						</div>
					</section>
				</div>
			) : (
				<p className="text-sm text-muted">
					Select a staged concept or attribute to verify its source bindings,
					grounding metadata, and quoted document evidence.
				</p>
			)}
		</section>
	);
}
