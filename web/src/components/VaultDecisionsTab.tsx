import { useCallback, useEffect, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	ModelingDecisionStatus,
	ModelingDecisionsListResp,
	ProblemDetails,
	ProjectModelingDecision,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { TermHint } from "./TermHint";

export interface VaultDecisionsTabProps {
	projectId: string;
	focusDecisionId?: string | null;
	onRebuildVault?: () => void;
}

const STATUS_FILTERS: readonly ("" | ModelingDecisionStatus)[] = [
	"",
	"ACTIVE",
	"REVOKED",
	"SUPERSEDED",
];

function parseScopeCsv(raw: string): string[] {
	return raw
		.split(",")
		.map((s) => s.trim())
		.filter(Boolean);
}

function statusPillClass(status: ModelingDecisionStatus): string {
	if (status === "ACTIVE") return "pill-ok";
	if (status === "REVOKED") return "pill-err";
	return "pill-warn";
}

export function VaultDecisionsTab({
	projectId,
	focusDecisionId = null,
	onRebuildVault,
}: VaultDecisionsTabProps) {
	const activeProject = useProjectStore((s) => s.activeProject);
	const vaultStatus = useProjectStore((s) => s.vaultStatus);
	const setActiveProject = useProjectStore((s) => s.setActiveProject);
	const refreshVaultStatus = useProjectStore((s) => s.refreshVaultStatus);
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const bumpVisibilityRefresh = useProjectStore((s) => s.bumpVisibilityRefresh);
	const announce = useProjectStore((s) => s.announce);
	const hasVault = Boolean(activeProject?.active_vault_ir_rev_id);

	const [statusFilter, setStatusFilter] = useState<"" | ModelingDecisionStatus>(
		"",
	);
	const [data, setData] = useState<ModelingDecisionsListResp | null>(null);
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [rebuildCueId, setRebuildCueId] = useState<string | null>(null);

	const [addOpen, setAddOpen] = useState(false);
	const [title, setTitle] = useState("");
	const [direction, setDirection] = useState("");
	const [rationale, setRationale] = useState("");
	const [scopeEntities, setScopeEntities] = useState("");
	const [scopeTables, setScopeTables] = useState("");
	const [scopeConcepts, setScopeConcepts] = useState("");

	const [editingId, setEditingId] = useState<string | null>(null);
	const [editDirection, setEditDirection] = useState("");
	const [editRationale, setEditRationale] = useState("");
	const [editEntities, setEditEntities] = useState("");
	const [editTables, setEditTables] = useState("");
	const [editConcepts, setEditConcepts] = useState("");

	const cardRefs = useRef<Record<string, HTMLElement | null>>({});

	const fetchDecisions = useCallback(
		async (sig?: AbortSignal) => {
			if (!projectId) return;
			const res = await api.listModelingDecisions(
				projectId,
				statusFilter ? { status: statusFilter } : {},
				sig,
			);
			if (res && Array.isArray(res.items)) {
				setProblem(null);
				setData(res);
			}
		},
		[projectId, statusFilter],
	);

	useEffect(() => {
		if (focusDecisionId) setStatusFilter("");
	}, [focusDecisionId]);

	useEffect(() => {
		void refreshTick;
		const ac = new AbortController();
		void fetchDecisions(ac.signal).catch((err) => {
			if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
		});
		return () => ac.abort();
	}, [fetchDecisions, refreshTick]);

	useEffect(() => {
		if (!focusDecisionId || !data?.items.length) return;
		const el = cardRefs.current[focusDecisionId];
		el?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
	}, [focusDecisionId, data]);

	useEffect(() => {
		if (!hasVault || vaultStatus?.freshness?.is_stale === false) {
			setRebuildCueId(null);
		}
	}, [hasVault, vaultStatus?.freshness?.is_stale]);

	const syncAfterDecisionChange = async (
		announcement: string,
		mutatedId?: string,
	) => {
		bumpVisibilityRefresh();
		await Promise.all([
			fetchDecisions(),
			refreshVaultStatus(projectId),
			api
				.getProject(projectId)
				.then((fresh) => {
					if (fresh?.project_id) setActiveProject(fresh);
				})
				.catch(() => undefined),
		]);
		if (hasVault) {
			setRebuildCueId(mutatedId ?? null);
			announce(
				"polite",
				`${announcement} Rebuild the Vault to apply this change.`,
			);
		} else {
			announce("polite", announcement);
		}
	};

	const handleCreate = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!projectId || busy || !title.trim() || !direction.trim()) return;
		setBusy(true);
		setProblem(null);
		try {
			const created = await api.createModelingDecision(projectId, {
				title: title.trim(),
				custom_direction: direction.trim(),
				rationale: rationale.trim() || null,
				risk_category: "general",
				scope_entities: parseScopeCsv(scopeEntities),
				scope_tables: parseScopeCsv(scopeTables),
				scope_concepts: parseScopeCsv(scopeConcepts),
			});
			setTitle("");
			setDirection("");
			setRationale("");
			setScopeEntities("");
			setScopeTables("");
			setScopeConcepts("");
			setAddOpen(false);
			await syncAfterDecisionChange(
				"Added Steward modeling decision.",
				created?.decision_id,
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const startRevise = (d: ProjectModelingDecision) => {
		setEditingId(d.decision_id);
		setEditDirection(d.custom_direction ?? d.selected_option_label ?? "");
		setEditRationale(d.rationale ?? "");
		setEditEntities((d.scope_entities ?? []).join(", "));
		setEditTables((d.scope_tables ?? []).join(", "));
		setEditConcepts((d.scope_concepts ?? []).join(", "));
	};

	const handleRevise = async (e: React.FormEvent, decisionId: string) => {
		e.preventDefault();
		if (!projectId || busy || !editDirection.trim()) return;
		setBusy(true);
		setProblem(null);
		try {
			const revised = await api.patchModelingDecision(projectId, decisionId, {
				action: "revise",
				custom_direction: editDirection.trim(),
				rationale: editRationale.trim() || null,
				scope_entities: parseScopeCsv(editEntities),
				scope_tables: parseScopeCsv(editTables),
				scope_concepts: parseScopeCsv(editConcepts),
			});
			setEditingId(null);
			await syncAfterDecisionChange(
				`Revised decision ${decisionId}.`,
				revised?.decision_id ?? decisionId,
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const handleRevoke = async (decisionId: string) => {
		if (!projectId || busy) return;
		setBusy(true);
		setProblem(null);
		try {
			await api.patchModelingDecision(projectId, decisionId, {
				action: "revoke",
			});
			if (editingId === decisionId) setEditingId(null);
			await syncAfterDecisionChange(
				`Revoked decision ${decisionId}.`,
				decisionId,
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const usedTokens = data?.active_prompt_tokens ?? 0;
	const tokenCap = data?.token_budget_cap ?? 1500;
	const overflowCount = data?.overflow_dropped_count ?? 0;
	const pct = Math.min(
		100,
		Math.round((usedTokens / Math.max(1, tokenCap)) * 100),
	);
	const items = data?.items ?? [];

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			{overflowCount > 0 && (
				<output className="banner banner-warn">
					<strong>Prompt Budget Overflow:</strong> {overflowCount} oldest active
					decision(s) exceed the {tokenCap.toLocaleString()} token budget and
					are omitted from prompt injection.
				</output>
			)}

			<div className="panel stack-sm">
				<div className="row-between" style={{ flexWrap: "wrap", gap: 10 }}>
					<div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
						{STATUS_FILTERS.map((st) => (
							<button
								key={st || "ALL"}
								type="button"
								className="zone-chip"
								aria-pressed={statusFilter === st}
								onClick={() => setStatusFilter(st)}
							>
								{st || "All"}
							</button>
						))}
					</div>
					<div className="row" style={{ gap: 10 }}>
						<span className="text-sm mono term-label">
							{usedTokens.toLocaleString()} / {tokenCap.toLocaleString()} tokens
							<TermHint term="prompt_budget" />
						</span>
						<progress
							aria-label="Decision prompt token budget"
							max={tokenCap}
							value={Math.min(usedTokens, tokenCap)}
							style={{ width: 110 }}
						/>
						<span className="text-xs text-muted">{pct}%</span>
						<button
							type="button"
							className="btn btn-primary btn-sm"
							onClick={() => setAddOpen((v) => !v)}
						>
							{addOpen ? "Close Form" : "Add Steward Decision"}
						</button>
					</div>
				</div>
			</div>

			{addOpen && (
				<form className="panel stack-sm" onSubmit={(e) => void handleCreate(e)}>
					<h2 className="h2-serif">Add Steward Decision</h2>
					<label className="field-col">
						<span className="field-label">Decision Title</span>
						<input
							required
							type="text"
							className="input"
							placeholder="e.g. Isolate custodian account keys per source"
							value={title}
							onChange={(e) => setTitle(e.target.value)}
						/>
					</label>
					<label className="field-col">
						<span className="field-label">Business Direction</span>
						<textarea
							required
							rows={2}
							className="textarea"
							placeholder="Plain-English instruction for Vault synthesis and critics..."
							value={direction}
							onChange={(e) => setDirection(e.target.value)}
						/>
					</label>
					<label className="field-col">
						<span className="field-label">Rationale (optional)</span>
						<input
							type="text"
							className="input"
							placeholder="Why this modeling direction is required..."
							value={rationale}
							onChange={(e) => setRationale(e.target.value)}
						/>
					</label>
					<div className="grid-3">
						<label className="field-col">
							<span className="field-label">Scope Entities (comma)</span>
							<input
								type="text"
								className="input mono"
								placeholder="hub_account, sat_acct"
								value={scopeEntities}
								onChange={(e) => setScopeEntities(e.target.value)}
							/>
						</label>
						<label className="field-col">
							<span className="field-label">Scope Tables (comma)</span>
							<input
								type="text"
								className="input mono"
								placeholder="src_accounts"
								value={scopeTables}
								onChange={(e) => setScopeTables(e.target.value)}
							/>
						</label>
						<label className="field-col">
							<span className="field-label">Scope Concepts (comma)</span>
							<input
								type="text"
								className="input mono"
								placeholder="CustodyAccount"
								value={scopeConcepts}
								onChange={(e) => setScopeConcepts(e.target.value)}
							/>
						</label>
					</div>
					<div className="row-end">
						<button
							type="button"
							className="btn"
							onClick={() => setAddOpen(false)}
						>
							Cancel
						</button>
						<button
							type="submit"
							className="btn btn-primary"
							disabled={busy || !title.trim() || !direction.trim()}
						>
							{busy ? "Saving..." : "Save Decision"}
						</button>
					</div>
				</form>
			)}

			{items.length === 0 ? (
				<section className="panel stack-sm">
					<h2 className="h2-serif">No Modeling Decisions Recorded</h2>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Steward hold choices and manual directives appear here once
						recorded.
					</p>
				</section>
			) : (
				<div className="stack-sm">
					{items.map((d) => {
						const isFocused = Boolean(
							focusDecisionId && d.decision_id === focusDecisionId,
						);
						const entities = d.scope_entities ?? [];
						const tables = d.scope_tables ?? [];
						const concepts = d.scope_concepts ?? [];
						const waivers = d.linked_waiver_ids ?? [];
						const hasScope =
							entities.length > 0 || tables.length > 0 || concepts.length > 0;
						return (
							<article
								key={d.decision_id}
								ref={(el) => {
									cardRefs.current[d.decision_id] = el;
								}}
								data-decision-id={d.decision_id}
								className={`${isFocused ? "card-selected" : "panel"} stack-sm`}
							>
								<div
									className="row-between"
									style={{ flexWrap: "wrap", gap: 8 }}
								>
									<div className="row" style={{ gap: 8 }}>
										<h3 className="h2-serif" style={{ margin: 0 }}>
											{d.title}
										</h3>
										{isFocused && (
											<span className="pill pill-pii">Focused</span>
										)}
									</div>
									<div className="row" style={{ gap: 6 }}>
										<span className={`pill ${statusPillClass(d.status)}`}>
											{d.status}
										</span>
										<span className="pill mono">{d.origin}</span>
										<span className="pill mono">{d.decision_id}</span>
									</div>
								</div>

								{(d.custom_direction || d.selected_option_label) && (
									<div className="text-sm">
										<strong>Direction:</strong>{" "}
										{d.custom_direction || d.selected_option_label}
									</div>
								)}
								{d.rationale && (
									<div className="text-sm text-muted">
										<strong>Rationale:</strong> {d.rationale}
									</div>
								)}

								<div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
									{!hasScope && <span className="pill">Global scope</span>}
									{entities.map((e) => (
										<span key={`e-${e}`} className="pill pill-sal mono">
											entity:{e}
										</span>
									))}
									{tables.map((t) => (
										<span key={`t-${t}`} className="pill mono">
											table:{t}
										</span>
									))}
									{concepts.map((c) => (
										<span key={`c-${c}`} className="pill pill-warn mono">
											concept:{c}
										</span>
									))}
									{waivers.map((w) => (
										<span key={`w-${w}`} className="pill pill-pii mono">
											waiver:{w}
										</span>
									))}
									{d.superseded_by && (
										<span className="pill mono">
											superseded_by:{d.superseded_by}
										</span>
									)}
								</div>

								{d.status === "ACTIVE" && editingId !== d.decision_id && (
									<div className="row-end">
										<button
											type="button"
											className="btn btn-sm btn-secondary"
											disabled={busy}
											title={
												hasVault
													? "Revise this decision — requires rebuilding the Vault to take effect"
													: undefined
											}
											onClick={() => startRevise(d)}
										>
											Revise
										</button>
										<button
											type="button"
											className="btn btn-sm"
											disabled={busy}
											title={
												hasVault
													? "Revoke this decision — requires rebuilding the Vault to take effect"
													: undefined
											}
											onClick={() => void handleRevoke(d.decision_id)}
										>
											Revoke
										</button>
									</div>
								)}

								{hasVault && rebuildCueId === d.decision_id && (
									<output className="banner banner-warn row-between">
										<span>
											<strong>Vault rebuild required:</strong> This decision was{" "}
											{d.status === "REVOKED" ? "revoked" : "updated"}. Rebuild
											the Vault to apply this change.
										</span>
										{onRebuildVault && (
											<button
												type="button"
												className="btn btn-primary btn-sm"
												disabled={busy}
												onClick={onRebuildVault}
											>
												Rebuild Vault
											</button>
										)}
									</output>
								)}

								{editingId === d.decision_id && (
									<form
										className="card-subtle stack-sm"
										onSubmit={(e) => void handleRevise(e, d.decision_id)}
									>
										<label className="field-col">
											<span className="field-label">Revised Direction</span>
											<textarea
												required
												rows={2}
												className="textarea"
												value={editDirection}
												onChange={(e) => setEditDirection(e.target.value)}
											/>
										</label>
										<label className="field-col">
											<span className="field-label">
												Revision Rationale (optional)
											</span>
											<input
												type="text"
												className="input"
												value={editRationale}
												onChange={(e) => setEditRationale(e.target.value)}
											/>
										</label>
										<div className="grid-3">
											<label className="field-col">
												<span className="field-label">Entities</span>
												<input
													type="text"
													className="input mono"
													value={editEntities}
													onChange={(e) => setEditEntities(e.target.value)}
												/>
											</label>
											<label className="field-col">
												<span className="field-label">Tables</span>
												<input
													type="text"
													className="input mono"
													value={editTables}
													onChange={(e) => setEditTables(e.target.value)}
												/>
											</label>
											<label className="field-col">
												<span className="field-label">Concepts</span>
												<input
													type="text"
													className="input mono"
													value={editConcepts}
													onChange={(e) => setEditConcepts(e.target.value)}
												/>
											</label>
										</div>
										<div className="row-end">
											<button
												type="button"
												className="btn btn-sm"
												onClick={() => setEditingId(null)}
											>
												Cancel
											</button>
											<button
												type="submit"
												className="btn btn-primary btn-sm"
												disabled={busy || !editDirection.trim()}
											>
												Save Revision
											</button>
										</div>
									</form>
								)}
							</article>
						);
					})}
				</div>
			)}
		</div>
	);
}
