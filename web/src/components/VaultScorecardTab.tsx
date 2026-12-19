import { useCallback, useEffect, useId, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	ProblemDetails,
	ScorecardCheckRow,
	VaultScorecardResp,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { TermHint } from "./TermHint";

export interface VaultScorecardTabProps {
	projectId: string;
	onNavigateDecision?: (decisionId: string) => void;
}

function decisionHref(projectId: string, decisionId: string): string {
	return `/projects/${encodeURIComponent(projectId)}/vault?tab=decisions&decision=${encodeURIComponent(decisionId)}`;
}

export function VaultScorecardTab({
	projectId,
	onNavigateDecision,
}: VaultScorecardTabProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const verifyVaultAction = useProjectStore((s) => s.verifyVaultAction);
	const bumpVisibilityRefresh = useProjectStore((s) => s.bumpVisibilityRefresh);
	const setLatestFreshness = useProjectStore((s) => s.setLatestFreshness);
	const announce = useProjectStore((s) => s.announce);

	const [gate, setGate] = useState("");
	const [status, setStatus] = useState<"" | ScorecardCheckRow["status"]>("");
	const [q, setQ] = useState("");
	const [offset, setOffset] = useState(0);
	const [data, setData] = useState<VaultScorecardResp | null>(null);
	const [busy, setBusy] = useState(false);
	const [waiveTarget, setWaiveTarget] = useState<ScorecardCheckRow | null>(
		null,
	);
	const [rationale, setRationale] = useState("");
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	const dlgRef = useRef<HTMLDialogElement>(null);
	const titleId = useId();

	const fetchScorecard = useCallback(
		async (sig?: AbortSignal) => {
			if (!projectId) return;
			const res = await api.getVaultScorecard(
				projectId,
				{
					gate: gate || undefined,
					status: status || undefined,
					q: q.trim() || undefined,
					limit: 50,
					offset,
				},
				sig,
			);
			if (res && Array.isArray(res.checks)) {
				setProblem(null);
				setData(res);
				setLatestFreshness(res.freshness ?? null);
			}
		},
		[projectId, gate, status, q, offset, setLatestFreshness],
	);

	useEffect(() => {
		void refreshTick;
		const ac = new AbortController();
		void fetchScorecard(ac.signal).catch((err) => {
			if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
		});
		return () => ac.abort();
	}, [fetchScorecard, refreshTick]);

	useEffect(() => {
		const el = dlgRef.current;
		if (!el) return;
		if (waiveTarget && !el.open) el.showModal();
		else if (!waiveTarget && el.open) el.close();
	}, [waiveTarget]);

	const runVerify = async () => {
		if (!projectId || busy) return;
		setBusy(true);
		setProblem(null);
		try {
			await verifyVaultAction(projectId);
			bumpVisibilityRefresh();
			await fetchScorecard();
			announce("polite", "Re-verified Vault rules V1-V6b.");
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const submitWaiver = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!projectId || !waiveTarget || busy || rationale.trim().length < 20) {
			return;
		}
		setBusy(true);
		setProblem(null);
		try {
			const ent = waiveTarget.entity_refs?.[0] ?? "vault";
			const linked = waiveTarget.conflicting_decision_ids ?? [];
			await api.submitVaultWaiver(projectId, {
				waiver_id: `w-${waiveTarget.rule_id}-${Date.now()}`,
				rule_id: waiveTarget.rule_id,
				entity_name: ent,
				rationale: rationale.trim(),
				...(linked.length > 0 ? { linked_decision_ids: linked } : {}),
			});
			setWaiveTarget(null);
			setRationale("");
			bumpVisibilityRefresh();
			await fetchScorecard();
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const isStale = data?.freshness?.is_stale ?? false;
	const checks = data?.checks ?? [];
	const proofScope = data?.proof_scope ?? "FULL_LOCAL";
	const proofScopePill =
		proofScope === "ESTATE_WAREHOUSE_PUSHDOWN"
			? "pill-warn"
			: proofScope === "DELTA_SUBGRAPH"
				? "pill-sal"
				: "pill-ok";
	const provedCq = data?.proved_cq_count ?? 0;
	const carriedCq = data?.carried_forward_cq_count ?? 0;
	const deferredCq = data?.deferred_estate_cq_count ?? 0;
	const hasCqCoverage =
		provedCq + carriedCq + deferredCq > 0 ||
		Object.keys(data?.cq_coverage_counts ?? {}).length > 0;

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			<div className="panel row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
					{data && (
						<span className={`pill ${proofScopePill} mono`}>
							Proof Scope: {proofScope}
						</span>
					)}
					{hasCqCoverage && (
						<>
							<span className="pill pill-ok mono">CQ Proved: {provedCq}</span>
							{carriedCq > 0 && (
								<span className="pill pill-sal mono">
									CQ Carried Forward: {carriedCq}
								</span>
							)}
							{deferredCq > 0 && (
								<span className="pill pill-warn mono">
									CQ Deferred Estate: {deferredCq}
								</span>
							)}
						</>
					)}
					{Object.entries(data?.summary_counts ?? {}).map(([k, v]) => (
						<span key={k} className="pill mono">
							{k}: {v}
						</span>
					))}
				</div>
				<div className="row">
					<select
						className="select"
						style={{ maxWidth: 120 }}
						aria-label="Filter gate"
						value={gate}
						onChange={(e) => {
							setOffset(0);
							setGate(e.target.value);
						}}
					>
						<option value="">All gates</option>
						{["V1", "V2", "V3", "V4", "V5", "V6", "V6b"].map((g) => (
							<option key={g} value={g}>
								{g}
							</option>
						))}
					</select>
					<select
						className="select"
						style={{ maxWidth: 140 }}
						aria-label="Filter check status"
						value={status}
						onChange={(e) => {
							setOffset(0);
							setStatus(e.target.value as typeof status);
						}}
					>
						<option value="">All statuses</option>
						<option value="PASS">PASS</option>
						<option value="FAIL">FAIL</option>
						<option value="SKIPPED">SKIPPED</option>
						<option value="WAIVED">WAIVED</option>
						<option value="ADVISORY">ADVISORY</option>
					</select>
					<input
						type="search"
						className="input"
						style={{ maxWidth: 170 }}
						aria-label="Search rule checks"
						placeholder="Filter rule or entity..."
						value={q}
						onChange={(e) => {
							setOffset(0);
							setQ(e.target.value);
						}}
					/>
					<button
						type="button"
						className="btn btn-primary btn-sm"
						disabled={busy || isStale}
						title={
							isStale
								? "Rebuild the stale Vault before re-running V6 verification."
								: "Run live V1-V6b verification"
						}
						onClick={() => void runVerify()}
					>
						{busy ? "Verifying..." : "Re-Verify (V6)"}
					</button>
				</div>
			</div>

			<section className="panel stack-sm">
				<div className="table-scroll-region">
					<table className="responsive-table">
						<thead>
							<tr>
								<th>Rule</th>
								<th>
									<span className="term-label">
										Gate
										<TermHint term="scorecard_gates" />
									</span>
								</th>
								<th>Status</th>
								<th>Detail</th>
								<th>Action</th>
							</tr>
						</thead>
						<tbody>
							{checks.map((c) => {
								const cls =
									c.status === "PASS"
										? "pill-ok"
										: c.status === "FAIL"
											? "pill-err"
											: "pill-warn";
								const refs = c.entity_refs?.join(",") || "all";
								const conflicts = c.conflicting_decision_ids ?? [];
								return (
									<tr key={`${c.gate}-${c.rule_id}-${refs}`}>
										<td className="mono">{c.rule_id}</td>
										<td className="mono">{c.gate}</td>
										<td>
											<span className={`pill ${cls}`}>{c.status}</span>
										</td>
										<td>
											<div>{c.title}</div>
											<div className="text-xs text-muted">{c.plain_reason}</div>
											{conflicts.length > 0 && (
												<div
													className="row"
													style={{ gap: 6, marginTop: 6, flexWrap: "wrap" }}
												>
													{conflicts.map((did) => (
														<span key={did} className="pill pill-err mono">
															Conflict: {did}
														</span>
													))}
												</div>
											)}
										</td>
										<td>
											<div className="stack-xs">
												{conflicts.map((did) => {
													const href = decisionHref(projectId, did);
													const go = (
														e: React.MouseEvent<HTMLAnchorElement>,
													) => {
														if (!onNavigateDecision) return;
														e.preventDefault();
														onNavigateDecision(did);
													};
													return (
														<div key={did} className="row" style={{ gap: 6 }}>
															<a
																className="btn btn-sm btn-secondary"
																href={href}
																onClick={go}
															>
																Revise Decision
															</a>
															<a
																className="btn btn-sm"
																href={href}
																onClick={go}
															>
																Revoke Decision
															</a>
														</div>
													);
												})}
												{c.waivable && c.status !== "WAIVED" && (
													<button
														type="button"
														className="btn btn-sm"
														disabled={isStale}
														title={
															isStale
																? "Rebuild stale wave before waiving"
																: "Submit Steward waiver"
														}
														onClick={() => {
															setRationale("");
															setWaiveTarget(c);
														}}
													>
														{conflicts.length > 0
															? "Linked Waiver"
															: "Waive Rule"}
													</button>
												)}
											</div>
										</td>
									</tr>
								);
							})}
						</tbody>
					</table>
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
						{checks.length ? offset + 1 : 0}–{offset + checks.length} /{" "}
						{data?.page.total ?? 0}
					</span>
					<button
						type="button"
						className="btn btn-sm"
						disabled={!data?.page.has_more}
						onClick={() => setOffset(offset + 50)}
					>
						Next
					</button>
				</div>
			</section>

			<dialog
				ref={dlgRef}
				aria-labelledby={titleId}
				onCancel={(e) => {
					e.preventDefault();
					setWaiveTarget(null);
				}}
			>
				<form className="stack-md" onSubmit={(e) => void submitWaiver(e)}>
					<h1 id={titleId} className="h2-serif">
						Waive Rule {waiveTarget?.rule_id}
					</h1>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						{waiveTarget?.plain_reason}
					</p>
					{(waiveTarget?.conflicting_decision_ids?.length ?? 0) > 0 && (
						<div className="card-cream text-sm">
							<strong>Linked Decisions:</strong>{" "}
							<span className="mono">
								{waiveTarget?.conflicting_decision_ids?.join(", ")}
							</span>
						</div>
					)}
					<label className="field-col">
						<span className="field-label">
							Steward Justification (min 20 characters)
						</span>
						<textarea
							required
							// biome-ignore lint/a11y/noAutofocus: initial focus inside modal form
							autoFocus
							minLength={20}
							rows={3}
							className="textarea"
							value={rationale}
							onChange={(e) => setRationale(e.target.value)}
						/>
					</label>
					<div className="row-end">
						<button
							type="button"
							className="btn"
							onClick={() => setWaiveTarget(null)}
						>
							Cancel
						</button>
						<button
							type="submit"
							className="btn btn-primary"
							disabled={busy || rationale.trim().length < 20}
						>
							{busy ? "Saving..." : "Sign & Submit Waiver"}
						</button>
					</div>
				</form>
			</dialog>
		</div>
	);
}
