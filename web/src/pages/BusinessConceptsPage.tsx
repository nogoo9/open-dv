import { useMemo, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	ClarificationQuestion,
	OntologyCommitReq,
	OntologyConceptDetailResp,
	OntologyValidateReq,
	ProblemDetails,
} from "../api/openapi";
import { AskFiboDrawer } from "../components/AskFiboDrawer";
import {
	type BipartiteCanvasEdge,
	type BipartiteCanvasNode,
	BipartiteGraphCanvas,
	extractIriTerminalLabel,
} from "../components/BipartiteGraphCanvas";
import { ColumnAccountabilityPanel } from "../components/ColumnAccountabilityPanel";
import { ExtractedEvidenceTab } from "../components/ExtractedEvidenceTab";
import { HoldActionBanner } from "../components/HoldActionBanner";
import { LiveDiscoveryProgressPanel } from "../components/LiveDiscoveryProgressPanel";
import { MilestoneNarratorBar } from "../components/MilestoneNarratorBar";
import { OntologyExplorerTab } from "../components/OntologyExplorerTab";
import { RemediationList } from "../components/RemediationList";
import { Stage1ConceptsBanner } from "../components/Stage1JobQueuePanel";
import {
	DraftGlossaryPanel,
	HoldQuestionCard,
} from "../components/Step4HoldPanels";
import {
	countUnsavedOntologyEdits,
	createInitialOntologyState,
	parseAppRoute,
	useProjectStore,
} from "../store/projectStore";

type ConceptsTab = "explorer" | "evidence" | "graph" | "holds";

export function BusinessConceptsPage() {
	const proj = useProjectStore((s) => s.activeProject);
	const currentUrl = useProjectStore((s) => s.currentUrl);
	const activeStep4Run = useProjectStore((s) => s.activeStep4Run);
	const stage1Queue = useProjectStore((s) => s.stage1Queue);
	const ontologyState = useProjectStore((s) => s.ontologyState);
	const glossaryState = useProjectStore((s) => s.glossaryState);
	const navigate = useProjectStore((s) => s.navigate);
	const startRunSse = useProjectStore((s) => s.startRunSse);
	const setActiveStep4Run = useProjectStore((s) => s.setActiveStep4Run);
	const setActiveProject = useProjectStore((s) => s.setActiveProject);
	const updateOntologyState = useProjectStore((s) => s.updateOntologyState);
	const refreshGlossary = useProjectStore((s) => s.refreshGlossary);
	const bumpVisibilityRefresh = useProjectStore((s) => s.bumpVisibilityRefresh);
	const setAccountabilityDrawerOpen = useProjectStore(
		(s) => s.setAccountabilityDrawerOpen,
	);
	const setStage1QueueActiveDetail = useProjectStore(
		(s) => s.setStage1QueueActiveDetail,
	);
	const announce = useProjectStore((s) => s.announce);

	const pid = proj?.project_id ?? "";
	const route = parseAppRoute(
		new URL(currentUrl, "http://localhost").pathname,
		new URL(currentUrl, "http://localhost").search,
	);
	const rawTab = route.query.get("tab") ?? "explorer";
	const activeTab: ConceptsTab =
		rawTab === "evidence" || rawTab === "graph" || rawTab === "holds"
			? rawTab
			: "explorer";

	const [selectedUri, setSelectedUri] = useState<string | null>(null);
	const [detail, setDetail] = useState<OntologyConceptDetailResp | null>(null);
	const [fiboOpen, setFiboOpen] = useState(false);
	const [busy, setBusy] = useState(false);
	const [rationale, setRationale] = useState(
		"Steward-reviewed ontology updates in Stage 2",
	);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	const switchTab = (tab: ConceptsTab) => {
		if (!pid) return;
		navigate(`/projects/${encodeURIComponent(pid)}/concepts?tab=${tab}`, {
			bypassDirtyGuard: true,
		});
	};

	const hasActiveStage1 =
		(stage1Queue?.queued_count ?? 0) + (stage1Queue?.running_count ?? 0) > 0;

	const startDiscovery = async () => {
		if (!pid || busy || hasActiveStage1) return;
		setBusy(true);
		setProblem(null);
		setStage1QueueActiveDetail(null);
		try {
			const run = await api.startOntologyConstruct(pid, {
				discovery_mode:
					proj?.settings_snapshot.discovery_mode ?? "incremental_new",
				wave_id: proj?.open_wave_id ?? undefined,
			});
			setActiveStep4Run(run);
			void startRunSse(pid, run.run_id, "step4", {
				backfillLogs: true,
				initialLastSeq: run.last_seq,
			});
			announce("polite", `Started discovery run ${run.run_id}.`);
		} catch (err) {
			const p = parseProblemDetails(err);
			if (
				p.status === 409 &&
				p.error_code === "PROJECT_JOB_ACTIVE" &&
				p.context?.reason === "stage1_queue_active"
			) {
				setStage1QueueActiveDetail(p);
			} else {
				setProblem(p);
			}
		} finally {
			setBusy(false);
		}
	};

	const submitHoldAnswers = async (answers: Record<string, string>) => {
		if (!pid || !activeStep4Run) return;
		setBusy(true);
		setProblem(null);
		try {
			const next = await api.answerOntologyHold(pid, activeStep4Run.run_id, {
				answers,
			});
			setActiveStep4Run(next);
			void startRunSse(pid, next.run_id, "step4", {
				backfillLogs: false,
				initialLastSeq: next.last_seq,
			});
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const unsavedCount = countUnsavedOntologyEdits(ontologyState);

	const validateAndCommit = async () => {
		if (!pid || busy || unsavedCount === 0) return;
		const baseRev =
			proj?.active_ontology_rev_id ??
			ontologyState.base_revision_id ??
			"genesis";
		setBusy(true);
		setProblem(null);
		try {
			const valReq: OntologyValidateReq = {
				base_revision_id: baseRev,
				operations: ontologyState.pendingOps,
				confirmed_exclusions: ontologyState.confirmedExclusions,
			};
			const val = await api.validateOntology(pid, valReq);
			if (!val.valid) {
				setProblem({
					type: "urn:opendv:error:verification-gate-failed",
					title: "Ontology Validation Failed",
					status: 422,
					detail:
						val.diagnostics.map((d) => `[${d.gate}] ${d.message}`).join("; ") ||
						"Validation failed.",
					error_code: "VERIFICATION_GATE_FAILED",
					category: "Verification",
					waivable: false,
					rationale_required: false,
					diagnostics: val.diagnostics,
					instance: null,
					run_id: null,
					context: null,
					defect_report: null,
					remediation: null,
				});
				return;
			}
			const commitReq: OntologyCommitReq = {
				base_revision_id: baseRev,
				operations: ontologyState.pendingOps,
				committed_proposal_ids: ontologyState.committedProposalIds,
				dismissed_proposal_ids: ontologyState.dismissedProposalIds,
				confirmed_exclusions: ontologyState.confirmedExclusions,
				rationale: rationale.trim() || "Steward ontology commit",
				waive_quarantine: false,
				low_confidence_grounding_waiver: false,
			};
			const rev = await api.commitOntology(pid, commitReq);
			const nextProj = await api.getProject(pid);
			setActiveProject(nextProj);
			updateOntologyState({
				...createInitialOntologyState(),
				base_revision_id: rev.revision_id,
			});
			bumpVisibilityRefresh();
			announce("polite", `Committed ontology ${rev.ontology_version}.`);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const graphSlice = useMemo(() => {
		const nodes: BipartiteCanvasNode[] = [];
		const edges: BipartiteCanvasEdge[] = [];
		if (!detail) return { nodes, edges };
		nodes.push({
			id: detail.summary.concept_uri,
			type: "bipartite",
			position: { x: 0, y: 0 },
			data: {
				label: detail.summary.concept_name,
				iri: detail.summary.concept_uri,
				kind: detail.summary.is_locked ? "concept_locked" : "concept_default",
				badge: detail.summary.key_tier,
			},
		});
		for (const uri of (detail.neighbor_uris ?? []).slice(0, 30)) {
			nodes.push({
				id: uri,
				type: "bipartite",
				position: { x: 0, y: 0 },
				data: {
					label: extractIriTerminalLabel(uri),
					iri: uri,
					kind: "concept_a2",
				},
			});
			edges.push({
				id: `e-${detail.summary.concept_uri}-${uri}`,
				source: detail.summary.concept_uri,
				target: uri,
			});
		}
		const byTable = new Map<string, string[]>();
		for (const b of detail.table_bindings ?? []) {
			const cols = byTable.get(b.table_id) ?? [];
			if (!cols.includes(b.col_name)) cols.push(b.col_name);
			byTable.set(b.table_id, cols);
		}
		for (const [tableId, cols] of Array.from(byTable.entries()).slice(0, 28)) {
			const tid = `tbl:${tableId}`;
			const firstCol = cols[0] ?? "";
			const extraCount = cols.length - 1;
			const edgeLabel =
				extraCount > 0
					? `${firstCol} (+${extraCount} col${extraCount === 1 ? "" : "s"})`
					: firstCol;
			nodes.push({
				id: tid,
				type: "bipartite",
				position: { x: 0, y: 0 },
				data: { label: tableId, kind: "bronze", badge: edgeLabel },
			});
			edges.push({
				id: `eb-${tid}-${detail.summary.concept_uri}`,
				source: tid,
				target: detail.summary.concept_uri,
				label: edgeLabel,
			});
		}
		return { nodes: nodes.slice(0, 60), edges };
	}, [detail]);

	if (!proj)
		return <p className="text-muted">Select or create a project first.</p>;

	const questions = (activeStep4Run?.pending_questions ?? []).filter(
		(q): q is ClarificationQuestion =>
			"prompt" in q &&
			"question_id" in q &&
			q.question_id !== "glossary_approval",
	);
	const hasPendingGlossary = glossaryState?.status === "DRAFT_PENDING";
	const holdsBadgeCount =
		activeStep4Run?.status === "HOLD_CHECKPOINTED"
			? Math.max(1, questions.length + (hasPendingGlossary ? 1 : 0))
			: hasPendingGlossary
				? 1
				: 0;
	const isAccountabilityProblem = Boolean(
		problem &&
			(problem.context?.gate === "column_accountability" ||
				problem.diagnostics?.some((d) => d.rule_id === "ONT-ACCOUNTABILITY")),
	);

	return (
		<div className="stack-md">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 10 }}>
				<div>
					<h1 className="h1-serif">Stage 2 · Business Concepts</h1>
					<p className="wb-sub">
						Ontology:{" "}
						<span className="mono">
							{proj.active_ontology_rev_id ?? "Genesis v0.0.0"}
						</span>{" "}
						· Mode: {proj.settings_snapshot.domain_mode}
					</p>
				</div>
				<div className="row">
					<button
						type="button"
						className="btn btn-sm"
						onClick={() => setAccountabilityDrawerOpen(true)}
					>
						Column Coverage
						{ontologyState.confirmedExclusions.length > 0
							? ` (${ontologyState.confirmedExclusions.length} excl.)`
							: ""}
					</button>
					{proj.settings_snapshot.domain_mode === "fibo" && (
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => setFiboOpen(true)}
						>
							Ask FIBO
						</button>
					)}
					<button
						type="button"
						className="btn btn-primary btn-sm"
						disabled={busy || hasActiveStage1}
						onClick={() => void startDiscovery()}
					>
						{busy ? "Running..." : "Discover Business Concepts"}
					</button>
					<button
						type="button"
						className="btn btn-sm"
						onClick={() =>
							navigate(`/projects/${encodeURIComponent(pid)}/vault?tab=model`)
						}
					>
						Continue to Vault Model →
					</button>
				</div>
			</div>

			<MilestoneNarratorBar projectId={pid} step="step4" run={activeStep4Run} />

			<Stage1ConceptsBanner projectId={pid} />

			<LiveDiscoveryProgressPanel />

			<HoldActionBanner
				projectId={pid}
				onJumpToHolds={() => switchTab("holds")}
			/>

			{unsavedCount > 0 && (
				<div
					className="callout-amber row-between"
					style={{ flexWrap: "wrap", gap: 8 }}
				>
					<span className="text-sm">
						<strong>{unsavedCount} unsaved edit(s)</strong> pending validation
						and commit.
					</span>
					<div className="row">
						<input
							className="input"
							style={{ maxWidth: 260 }}
							aria-label="Commit rationale"
							value={rationale}
							onChange={(e) => setRationale(e.target.value)}
						/>
						<button
							type="button"
							className="btn btn-primary btn-sm"
							disabled={busy}
							onClick={() => void validateAndCommit()}
						>
							Validate &amp; Save
						</button>
					</div>
				</div>
			)}

			{problem && (
				<div className="banner banner-danger stack-sm" role="alert">
					<div>
						<strong>{problem.title}:</strong> {problem.detail}
					</div>
					{isAccountabilityProblem && (
						<div>
							<button
								type="button"
								className="btn btn-sm"
								onClick={() => setAccountabilityDrawerOpen(true)}
							>
								Review Column Coverage &amp; Exclusions →
							</button>
						</div>
					)}
					<RemediationList problem={problem} />
				</div>
			)}

			<div className="tab-strip" role="tablist" aria-label="Stage 2 Views">
				{(
					[
						["explorer", "Ontology Explorer"],
						["evidence", "Extracted Evidence"],
						["graph", "Focused Concept Graph"],
						["holds", "Draft Glossary & Holds"],
					] as const
				).map(([id, label]) => (
					<button
						key={id}
						type="button"
						role="tab"
						aria-selected={activeTab === id}
						className="tab-btn"
						onClick={() => switchTab(id)}
					>
						<span>{label}</span>
						{id === "holds" && holdsBadgeCount > 0 && (
							<span
								className="pill pill-warn"
								style={{ padding: "1px 7px", fontSize: 11 }}
							>
								{holdsBadgeCount}
							</span>
						)}
					</button>
				))}
			</div>

			{activeTab === "explorer" && (
				<OntologyExplorerTab
					projectId={pid}
					selectedUri={selectedUri}
					onSelectUri={setSelectedUri}
					onDetailLoaded={setDetail}
				/>
			)}

			{activeTab === "evidence" && <ExtractedEvidenceTab projectId={pid} />}

			{activeTab === "graph" && (
				<section className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif">1-Hop Neighborhood Graph (≤ 60 nodes)</h2>
						<span className="pill">
							{graphSlice.nodes.length} nodes · {graphSlice.edges.length} edges
						</span>
					</div>
					{graphSlice.nodes.length === 0 ? (
						<p className="text-sm text-muted">
							Select a concept in Ontology Explorer first to view its bounded
							1-hop neighborhood.
						</p>
					) : (
						<BipartiteGraphCanvas
							nodes={graphSlice.nodes}
							edges={graphSlice.edges}
							selectedNodeId={selectedUri}
							onSelectNode={(nid) => {
								if (!nid.startsWith("tbl:")) setSelectedUri(nid);
							}}
							ariaLabel="Focused Concept 1-Hop Neighborhood"
						/>
					)}
				</section>
			)}

			{activeTab === "holds" && (
				<div className="stack-md">
					{activeStep4Run?.status === "HOLD_CHECKPOINTED" &&
						activeStep4Run.phase !== "glossary_approval" &&
						questions.length > 0 && (
							<HoldQuestionCard
								questions={questions}
								busy={busy}
								draining={false}
								onSubmit={submitHoldAnswers}
							/>
						)}
					<DraftGlossaryPanel
						projectId={pid}
						glossary={glossaryState}
						onUpdated={() => refreshGlossary(pid)}
					/>
				</div>
			)}

			<ColumnAccountabilityPanel projectId={pid} />

			<AskFiboDrawer
				open={fiboOpen}
				onClose={() => setFiboOpen(false)}
				projectId={pid}
				domainNamespace={proj.domain_namespace}
				canStageToDraft
				onStageConcept={(match) => {
					updateOntologyState((prev) => ({
						...prev,
						draftChannel: "operations",
						dirty: true,
						pendingOps: [
							...prev.pendingOps,
							{
								op_type: "SetDescription",
								concept_uri: match.concept_uri,
								description: match.definition || match.label,
								rationale: `Grounded from FIBO match ${match.concept_uri}`,
							},
						],
					}));
					setFiboOpen(false);
					announce("polite", `Queued FIBO concept note for ${match.label}.`);
				}}
			/>
		</div>
	);
}
