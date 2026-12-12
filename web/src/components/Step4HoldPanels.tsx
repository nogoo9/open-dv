import { useEffect, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	ClarificationQuestion,
	GuidedRunView,
	OntologyGlossaryResp,
	ProblemDetails,
	RunStateResp,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { DocumentScanSummaryCard } from "./DocumentScanSummaryCard";
import { GlossaryVisualView } from "./GlossaryVisualView";
import { YamlCodeEditor } from "./YamlCodeEditor";

export interface Step4HoldDiagnosticsCardProps {
	run: RunStateResp | null;
	guidedView: GuidedRunView | null;
}

export function Step4HoldDiagnosticsCard({
	run,
	guidedView,
}: Step4HoldDiagnosticsCardProps) {
	if (!run && !guidedView?.document_scan_summary) return null;
	const maxTurns = run?.effective_max_turns ?? null;
	const maxTokens = run?.effective_max_tokens ?? null;
	const remTurns =
		maxTurns !== null && run
			? Math.max(0, maxTurns - run.budget_turns_used)
			: null;
	const remTokens =
		maxTokens !== null && run
			? Math.max(0, maxTokens - run.budget_tokens_used)
			: null;
	const browseUsed = guidedView?.technical_drawer?.doc_browse_calls_used;

	return (
		<div className="stack-sm">
			{run && (
				<div className="card-subtle row gap-sm" style={{ flexWrap: "wrap" }}>
					<span className="text-xs font-semibold text-muted">
						Discovery Budget
					</span>
					<span className="pill mono text-xs">
						Turns: {run.budget_turns_used}
						{remTurns !== null ? ` (${remTurns} remaining)` : ""}
					</span>
					<span className="pill mono text-xs">
						Tokens: {run.budget_tokens_used}
						{remTokens !== null ? ` (${remTokens} remaining)` : ""}
					</span>
					{typeof browseUsed === "number" && (
						<span className="pill mono text-xs">
							Document Browse Calls: {browseUsed} / 4
						</span>
					)}
				</div>
			)}
			<DocumentScanSummaryCard summary={guidedView?.document_scan_summary} />
		</div>
	);
}

const A: Record<string, Record<string, unknown>> = {
	s: { tabIndex: 0 },
	t: { role: "table" },
	r: { role: "row" },
	c: { role: "cell" },
	h: { role: "rowheader" },
};

export interface HoldQuestionCardProps {
	questions: ClarificationQuestion[];
	busy: boolean;
	draining: boolean;
	onSubmit: (answers: Record<string, string>) => Promise<void>;
}

export function HoldQuestionCard({
	questions,
	busy,
	draining,
	onSubmit,
}: HoldQuestionCardProps) {
	const setDirtyFlag = useProjectStore((s) => s.setDirtyFlag);
	const [idx, setIdx] = useState(0);
	const [ans, setAns] = useState<Record<string, string>>(() =>
		Object.fromEntries(
			questions.map((q) => [
				q.question_id,
				q.recommended_answer?.trim() ? q.recommended_answer : "",
			]),
		),
	);
	const [custom, setCustom] = useState<Record<string, boolean>>(() =>
		Object.fromEntries(
			questions.map((q) => [q.question_id, !q.recommended_answer?.trim()]),
		),
	);

	useEffect(() => {
		setDirtyFlag("step4HoldAnswers", false);
		return () => setDirtyFlag("step4HoldAnswers", false);
	}, [setDirtyFlag]);

	const cur = questions[idx];
	if (!cur) return null;
	const hasRec = Boolean(cur.recommended_answer?.trim());
	const allOk = questions.every(
		(q) => (ans[q.question_id] ?? "").trim().length > 0,
	);
	const pick = (val: string, isCust: boolean) => {
		setCustom((p) => ({ ...p, [cur.question_id]: isCust }));
		setAns((p) => ({ ...p, [cur.question_id]: val }));
		setDirtyFlag("step4HoldAnswers", true);
	};

	const rows = cur.sample_rows;
	const tbl =
		rows.length > 0 && rows.every((r) => r.includes("|"))
			? rows.map((r) => r.split("|").map((s) => s.trim()))
			: null;
	const hdr = tbl && tbl.length > 1 ? (tbl[0] ?? []) : [];
	const body = tbl ? (hdr.length ? tbl.slice(1) : tbl) : [];

	return (
		<section className="card-cream stack-md">
			<div className="row-between">
				<div>
					<h2 className="h2-serif">{cur.title}</h2>
					<span className="text-sm text-muted">
						Concept: {cur.concept_name}
					</span>
				</div>
				<div className="row">
					<span className="pill">
						Question {idx + 1} of {questions.length}
					</span>
					<button
						type="button"
						className="btn btn-sm"
						disabled={idx === 0}
						onClick={() => setIdx((i) => Math.max(0, i - 1))}
					>
						Prev
					</button>
					<button
						type="button"
						className="btn btn-sm"
						disabled={idx >= questions.length - 1}
						onClick={() => setIdx((i) => Math.min(questions.length - 1, i + 1))}
					>
						Next
					</button>
				</div>
			</div>
			<p style={{ margin: 0 }}>{cur.prompt}</p>
			<div className="callout-amber text-sm">
				<strong>Impact if locked:</strong> {cur.impact_if_locked}
			</div>
			{rows.length > 0 &&
				(!tbl ? (
					<div className="card-subtle stack-sm">
						<strong className="text-sm">Sample Evidence</strong>
						<ul className="mono text-sm" style={{ margin: 0, paddingLeft: 18 }}>
							{rows.map((r) => (
								<li key={r}>{r}</li>
							))}
						</ul>
					</div>
				) : (
					<div className="table-scroll-region" {...A.s}>
						<table className="responsive-table" {...A.t}>
							{hdr.length > 0 && (
								<thead>
									<tr {...A.r}>
										{hdr.map((c) => (
											<th key={c} scope="col">
												{c}
											</th>
										))}
									</tr>
								</thead>
							)}
							<tbody>
								{(() => {
									const seenRows = new Map<string, number>();
									return body.map((r) => {
										const rowSig = r.join("|");
										const occ = (seenRows.get(rowSig) ?? 0) + 1;
										seenRows.set(rowSig, occ);
										const rowKey = `${rowSig}#${occ}`;
										let colPos = 0;
										return (
											<tr key={rowKey} {...A.r}>
												{r.map((v) => {
													const ci = colPos++;
													const colHdr = hdr[ci] ?? `Col ${ci + 1}`;
													return (
														<td
															key={`${rowKey}:c${ci}:${colHdr}`}
															{...A.c}
															data-label={colHdr}
															className="mono"
														>
															{v}
														</td>
													);
												})}
											</tr>
										);
									});
								})()}
							</tbody>
						</table>
					</div>
				))}
			<fieldset className="radio-group" disabled={draining || busy}>
				<legend className="text-sm font-semibold">
					Steward Clarification Answer
				</legend>
				{hasRec ? (
					<>
						<label className="radio-row">
							<input
								type="radio"
								name={`hold-${cur.question_id}`}
								checked={!custom[cur.question_id]}
								onChange={() => pick(cur.recommended_answer ?? "", false)}
							/>
							<span>Recommended: {cur.recommended_answer}</span>
						</label>
						<label className="radio-row">
							<input
								type="radio"
								name={`hold-${cur.question_id}`}
								checked={Boolean(custom[cur.question_id])}
								onChange={() => {
									setCustom((p) => ({ ...p, [cur.question_id]: true }));
									setDirtyFlag("step4HoldAnswers", true);
								}}
							/>
							<span>Custom Steward Answer</span>
						</label>
					</>
				) : (
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						No preset recommendation — enter a custom Steward answer below.
					</p>
				)}
				{(!hasRec || custom[cur.question_id]) && (
					<textarea
						rows={2}
						className="textarea"
						aria-label={`Answer for ${cur.title}`}
						value={ans[cur.question_id] ?? ""}
						onChange={(e) => pick(e.target.value, true)}
						placeholder="Enter plain-English Steward guidance..."
					/>
				)}
			</fieldset>
			<div className="row-end">
				<button
					type="button"
					className="btn btn-primary"
					disabled={busy || draining || !allOk}
					onClick={() => void onSubmit(ans)}
				>
					Submit Answer &amp; Resume Discovery →
				</button>
			</div>
		</section>
	);
}

export interface DraftGlossaryPanelProps {
	projectId: string;
	glossary: OntologyGlossaryResp | null;
	onUpdated: () => Promise<void>;
}

const resolveDraftYaml = (glossary: OntologyGlossaryResp | null) =>
	glossary?.draft_kind === "patch"
		? (glossary?.draft_merged_preview_yaml ?? "")
		: (glossary?.draft_yaml ?? "");

export function DraftGlossaryPanel({
	projectId,
	glossary,
	onUpdated,
}: DraftGlossaryPanelProps) {
	const setStage1QueueActiveDetail = useProjectStore(
		(s) => s.setStage1QueueActiveDetail,
	);
	const resumeAfterGlossaryApproval = useProjectStore(
		(s) => s.resumeAfterGlossaryApproval,
	);
	const revisionKey =
		glossary?.draft_sha256 ?? glossary?.active_sha256 ?? "empty";
	const serverDraftYaml = resolveDraftYaml(glossary);
	const [draftState, setDraftState] = useState<{ key: string; yaml: string }>(
		() => ({ key: revisionKey, yaml: serverDraftYaml }),
	);
	const draftYaml =
		draftState.key === revisionKey ? draftState.yaml : serverDraftYaml;
	const setDraftYaml = (nextYaml: string) => {
		setDraftState({ key: revisionKey, yaml: nextYaml });
	};
	const [feedback, setFeedback] = useState("");
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [jumpToLine, setJumpToLine] = useState<{
		line: number;
		seq: number;
	} | null>(null);
	const [mobileView, setMobileView] = useState<"visual" | "yaml">("visual");

	const handleJumpToLine = (line: number) => {
		setJumpToLine((prev) => ({ line, seq: (prev?.seq ?? 0) + 1 }));
		setMobileView("yaml");
	};

	const handleProblem = (err: unknown) => {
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
	};

	const bootstrap = async () => {
		if (!projectId || busy) return;
		setBusy(true);
		setProblem(null);
		setStage1QueueActiveDetail(null);
		try {
			await api.bootstrapGlossary(projectId, { mode: "cold_start" });
			await onUpdated();
		} catch (err) {
			handleProblem(err);
		} finally {
			setBusy(false);
		}
	};

	const approve = async () => {
		if (!projectId || !glossary?.draft_sha256 || busy) return;
		setBusy(true);
		setProblem(null);
		setStage1QueueActiveDetail(null);
		const isPatch = glossary.draft_kind === "patch";
		const uneditedPatch =
			isPatch && draftYaml === (glossary.draft_merged_preview_yaml ?? "");
		try {
			const res = await api.approveGlossary(
				projectId,
				{
					expected_draft_sha256: glossary.draft_sha256,
					approved_by: "steward",
					draft_yaml: uneditedPatch ? null : draftYaml,
					approve_patch: isPatch,
				},
				glossary.draft_sha256,
			);
			if (res.resumed_run_id) {
				await resumeAfterGlossaryApproval(projectId, res.resumed_run_id);
			}
			await onUpdated();
		} catch (err) {
			handleProblem(err);
		} finally {
			setBusy(false);
		}
	};

	const reject = async () => {
		if (!projectId || !glossary?.draft_sha256 || !feedback.trim() || busy)
			return;
		setBusy(true);
		setProblem(null);
		try {
			await api.rejectGlossary(
				projectId,
				{
					expected_draft_sha256: glossary.draft_sha256,
					feedback: feedback.trim(),
				},
				glossary.draft_sha256,
			);
			setFeedback("");
			await onUpdated();
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const confirmImported = async () => {
		if (!projectId || !glossary?.active_sha256 || busy) return;
		setBusy(true);
		setProblem(null);
		try {
			await api.confirmGlossary(projectId, {
				expected_glossary_sha256: glossary.active_sha256,
				confirmed_by: "steward",
			});
			await onUpdated();
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	return (
		<section className="panel stack-md">
			<div className="row-between">
				<div>
					<h2 className="h2-serif">Enterprise Domain Glossary</h2>
					<div className="row text-sm text-muted">
						<span className="pill">{glossary?.status ?? "EMPTY"}</span>
						{glossary?.draft_kind === "patch" && (
							<span className="pill pill-warn">
								Incremental Glossary Update
							</span>
						)}
						<span className="pill mono">{glossary?.provenance ?? "none"}</span>
						{glossary?.active_sha256 && (
							<span className="mono text-xs">
								Active: {glossary.active_sha256.slice(0, 12)}
							</span>
						)}
					</div>
				</div>
				<div className="row">
					{!glossary?.draft_sha256 && glossary?.status !== "ACTIVE" && (
						<button
							type="button"
							className="btn btn-sm"
							disabled={busy}
							onClick={() => void bootstrap()}
						>
							{busy
								? "Bootstrapping Glossary Draft…"
								: "Bootstrap Glossary Draft"}
						</button>
					)}
					{glossary?.provenance === "imported_unverified" &&
						glossary.active_sha256 && (
							<button
								type="button"
								className="btn btn-primary btn-sm"
								disabled={busy}
								onClick={() => void confirmImported()}
							>
								Confirm Imported Glossary
							</button>
						)}
				</div>
			</div>

			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			{glossary?.draft_sha256 || glossary?.active_yaml ? (
				<div className="stack-sm">
					<div className="glossary-split" data-mobile-view={mobileView}>
						<div
							className={`glossary-pane glossary-pane-yaml stack-sm${mobileView === "visual" ? " glossary-pane-hidden" : ""}`}
						>
							<div className="row-between">
								<span className="text-xs font-semibold text-muted">
									{glossary?.draft_sha256
										? "Draft Glossary YAML"
										: "Pinned Glossary YAML (Read-Only)"}
								</span>
								<fieldset
									className="glossary-mobile-toggle row gap-sm"
									aria-label="Glossary YAML view switcher"
									style={{ border: 0, padding: 0, margin: 0 }}
								>
									<button
										type="button"
										className="zone-chip"
										aria-pressed={mobileView === "visual"}
										onClick={() => setMobileView("visual")}
									>
										Visual
									</button>
									<button
										type="button"
										className="zone-chip"
										aria-pressed={mobileView === "yaml"}
										onClick={() => setMobileView("yaml")}
									>
										YAML
									</button>
								</fieldset>
							</div>
							<YamlCodeEditor
								value={
									glossary?.draft_sha256
										? draftYaml
										: (glossary?.active_yaml ?? "")
								}
								readOnly={!glossary?.draft_sha256}
								onChange={glossary?.draft_sha256 ? setDraftYaml : undefined}
								jumpToLine={jumpToLine}
								ariaLabel={
									glossary?.draft_sha256
										? "Draft glossary YAML"
										: "Pinned glossary YAML"
								}
								onSave={
									glossary?.draft_sha256 ? () => void approve() : undefined
								}
								minHeight="360px"
								maxHeight="min(68vh, 680px)"
							/>
						</div>
						<div
							className={`glossary-pane glossary-pane-visual stack-sm${mobileView === "yaml" ? " glossary-pane-hidden" : ""}`}
						>
							<GlossaryVisualView
								yamlText={
									glossary?.draft_sha256
										? draftYaml
										: (glossary?.active_yaml ?? "")
								}
								syncKey={revisionKey}
								draftKind={glossary?.draft_kind ?? null}
								patchOperations={glossary?.patch_operations ?? []}
								mergedPreviewYaml={glossary?.draft_merged_preview_yaml ?? null}
								onJumpToLine={handleJumpToLine}
								onSwitchToYaml={() => setMobileView("yaml")}
							/>
						</div>
					</div>
					{glossary?.draft_sha256 && (
						<div className="row-between">
							<div className="row" style={{ flex: "1 1 260px" }}>
								<input
									className="input"
									aria-label="Rejection feedback"
									placeholder="Required: describe what to change in this draft..."
									value={feedback}
									onChange={(e) => setFeedback(e.target.value)}
								/>
								<button
									type="button"
									className="btn btn-danger btn-sm"
									disabled={busy || !feedback.trim()}
									onClick={() => void reject()}
								>
									Reject Draft
								</button>
							</div>
							<button
								type="button"
								className="btn btn-primary btn-sm"
								disabled={busy}
								onClick={() => void approve()}
							>
								Approve &amp; Pin Glossary
							</button>
						</div>
					)}
				</div>
			) : (
				<p className="text-sm text-muted">
					No glossary draft or pinned glossary yet. Click Bootstrap Glossary
					Draft to infer candidate domain terms.
				</p>
			)}
		</section>
	);
}
