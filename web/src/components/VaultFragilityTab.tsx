import { useEffect, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { ProblemDetails, VaultFragilityResp } from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { TermHint } from "./TermHint";

export interface VaultFragilityTabProps {
	projectId: string;
}

export function VaultFragilityTab({ projectId }: VaultFragilityTabProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const runControlAction = useProjectStore((s) => s.runControlAction);
	const bumpVisibilityRefresh = useProjectStore((s) => s.bumpVisibilityRefresh);
	const setLatestFreshness = useProjectStore((s) => s.setLatestFreshness);
	const announce = useProjectStore((s) => s.announce);

	const [q, setQ] = useState("");
	const [category, setCategory] = useState("");
	const [offset, setOffset] = useState(0);
	const [data, setData] = useState<VaultFragilityResp | null>(null);
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		void api
			.getVaultFragility(
				projectId,
				{
					category: category || undefined,
					q: q.trim() || undefined,
					limit: 50,
					offset,
				},
				ac.signal,
			)
			.then((res) => {
				if (ac.signal.aborted || !res || !Array.isArray(res.items)) return;
				setProblem(null);
				setData(res);
				setLatestFreshness(res.freshness ?? null);
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			});
		return () => ac.abort();
	}, [projectId, category, q, offset, refreshTick, setLatestFreshness]);

	const triggerHorizonReview = async () => {
		if (!data?.v8_run_id || busy) return;
		setBusy(true);
		setProblem(null);
		try {
			await runControlAction("step6", data.v8_run_id, {
				action: "horizon-review",
			});
			bumpVisibilityRefresh();
			announce("polite", "Completed Tier-B V8 Horizon Review.");
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const items = data?.items ?? [];

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			<section
				className="panel row-between"
				style={{ flexWrap: "wrap", gap: 10 }}
			>
				<div className="stack-xs">
					<h2 className="h2-serif term-label">
						Tier-B Horizon Review (V8)
						<TermHint term="horizon_review" />
					</h2>
					<span className="pill mono">
						{data?.tier_b_v8_status ?? "NOT_RUN"}
					</span>
				</div>
				<div className="row">
					{data?.tier_b_v8_status === "NOT_RUN" && data.v8_run_id && (
						<button
							type="button"
							className="btn btn-primary btn-sm"
							disabled={busy}
							onClick={() => void triggerHorizonReview()}
						>
							{busy ? "Evaluating..." : "Run Horizon Review (V8)"}
						</button>
					)}
					{data?.tier_b_v8_status === "EXPIRED_RUNTIME" && (
						<span className="pill pill-warn">
							Runtime log pruned — Rebuild Vault to inspect V8
						</span>
					)}
				</div>
			</section>

			{data?.v8_verdict && (
				<section className="card-subtle stack-xs">
					<strong className="text-sm">V8 Horizon Verdict</strong>
					<div className="text-sm">
						{`${data.v8_verdict.absorbed_natively?.length ?? 0} absorbed natively · ${data.v8_verdict.bucket_a_ops?.length ?? 0} Bucket A ops · ${data.v8_verdict.bucket_b_questions?.length ?? 0} Bucket B questions`}
					</div>
				</section>
			)}

			<section className="panel stack-sm">
				<div className="row-between">
					<h2 className="h2-serif term-label">
						Tier-A Structural Fragility ({data?.page?.total ?? 0})
						<TermHint term="fragility" />
					</h2>
					<div className="row">
						<select
							className="select"
							style={{ maxWidth: 190 }}
							aria-label="Filter fragility category"
							value={category}
							onChange={(e) => {
								setOffset(0);
								setCategory(e.target.value);
							}}
						>
							<option value="">All categories</option>
							{[
								"HUB_KEY_TIER",
								"SINGLE_ACTIVE_SAT",
								"CARDINALITY_LOCK",
								"LINK_ARITY",
								"NUMERIC_PRECISION",
								"BITEMPORAL_GAP",
								"DEMOTED_NATURAL_KEY",
								"CLOSED_ENUM",
							].map((cat) => (
								<option key={cat} value={cat}>
									{cat}
								</option>
							))}
						</select>
						<input
							type="search"
							className="input"
							style={{ maxWidth: 170 }}
							aria-label="Search fragility items"
							placeholder="Filter entity..."
							value={q}
							onChange={(e) => {
								setOffset(0);
								setQ(e.target.value);
							}}
						/>
					</div>
				</div>

				{items.length === 0 ? (
					<p className="text-sm text-muted">
						No structural fragility risks matching filters.
					</p>
				) : (
					<div className="table-scroll-region">
						<table className="responsive-table">
							<thead>
								<tr>
									<th>Entity</th>
									<th>Category</th>
									<th>Constraint &amp; Breaking Shape</th>
									<th>Recommended Fix</th>
								</tr>
							</thead>
							<tbody>
								{items.map((it) => (
									<tr key={it.item_id}>
										<td className="mono">{it.entity_name}</td>
										<td className="mono text-sm">{it.category}</td>
										<td>
											<div>{it.limit_summary}</div>
											<div className="text-xs text-muted">
												{it.breaking_business_shape}
											</div>
										</td>
										<td className="text-sm">{it.recommended_fix}</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
				)}
			</section>

			<section className="panel stack-sm">
				<h2 className="h2-serif term-label">
					Safe Wave Evolution Guarantees (EVO-01..08)
					<TermHint term="evo_guarantees" />
				</h2>
				<div className="grid-2">
					{(data?.safe_absorptions ?? []).map((ev) => (
						<div key={ev.evo_id} className="card-subtle stack-xs">
							<div className="row-between">
								<strong className="mono">{ev.evo_id}</strong>
								<span className="pill pill-sal">{ev.title}</span>
							</div>
							<span className="text-sm text-muted">{ev.mechanism}</span>
						</div>
					))}
				</div>
			</section>
		</div>
	);
}
