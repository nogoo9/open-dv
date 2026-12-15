import { useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	BlastRadiusTier,
	ConstraintDomain,
	ConstraintKind,
	ConstraintSeverity,
	ProblemDetails,
	VaultConstraintsResp,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { TermHint } from "./TermHint";
import {
	entityModelHref,
	openEntityInModel,
	PILL_LINK_STYLE,
} from "./vaultAnalysisHelpers";

export interface VaultConstraintsTabProps {
	projectId: string;
	onFocusEntity?: (entityName: string) => void;
}

const DOMAINS: readonly ConstraintDomain[] = [
	"HUB_IDENTITY_KEYS",
	"LINK_GRAIN_RELATIONSHIPS",
	"SATELLITE_GRANULARITY_HISTORY",
	"HASHING_SENTINELS_TYPES",
];

const SEVERITIES: readonly ConstraintSeverity[] = [
	"BLOCKER",
	"HIGH",
	"MEDIUM",
	"LOW",
	"INFO",
];

const BLAST_TIERS: readonly BlastRadiusTier[] = [
	"IRREVERSIBLE_REKEY",
	"NEW_STRUCTURE_REQUIRED",
	"DOWNSTREAM_QUERY_DEBT",
	"ADDITIVE_MITIGABLE",
];

function sevPillClass(sev: ConstraintSeverity): string {
	if (sev === "BLOCKER" || sev === "HIGH") return "pill-err";
	if (sev === "MEDIUM") return "pill-warn";
	return "pill-sal";
}

function readUrlFilters(urlStr: string) {
	const sp = new URL(urlStr, "http://localhost").searchParams;
	const k = sp.get("kind");
	const d = sp.get("domain");
	const sev = sp.get("severity");
	return {
		kind: (k === "COMMITMENT" ? "COMMITMENT" : "RISK") as ConstraintKind,
		domain: (DOMAINS.includes(d as ConstraintDomain) ? d : "") as
			| ""
			| ConstraintDomain,
		severity: (SEVERITIES.includes(sev as ConstraintSeverity) ? sev : "") as
			| ""
			| ConstraintSeverity,
		entity: sp.get("entity") ?? "",
		q: sp.get("q") ?? "",
	};
}

export function VaultConstraintsTab({
	projectId,
	onFocusEntity,
}: VaultConstraintsTabProps) {
	const currentUrl = useProjectStore((s) => s.currentUrl);
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const runControlAction = useProjectStore((s) => s.runControlAction);
	const bumpVisibilityRefresh = useProjectStore((s) => s.bumpVisibilityRefresh);
	const setLatestFreshness = useProjectStore((s) => s.setLatestFreshness);
	const navigate = useProjectStore((s) => s.navigate);
	const announce = useProjectStore((s) => s.announce);

	const initial = readUrlFilters(currentUrl);
	const [kind, setKind] = useState<ConstraintKind>(initial.kind);
	const [domain, setDomain] = useState<"" | ConstraintDomain>(initial.domain);
	const [severity, setSeverity] = useState<"" | ConstraintSeverity>(
		initial.severity,
	);
	const [entity, setEntity] = useState(initial.entity);
	const [q, setQ] = useState(initial.q);
	const [offset, setOffset] = useState(0);
	const [data, setData] = useState<VaultConstraintsResp | null>(null);
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	const localStateRef = useRef({
		kind: initial.kind,
		domain: initial.domain,
		severity: initial.severity,
		entity: initial.entity,
		q: initial.q,
	});
	localStateRef.current = { kind, domain, severity, entity, q };

	useEffect(() => {
		const next = readUrlFilters(currentUrl);
		const cur = localStateRef.current;
		const changed =
			cur.kind !== next.kind ||
			cur.domain !== next.domain ||
			cur.severity !== next.severity ||
			cur.entity !== next.entity ||
			cur.q !== next.q.trim();
		if (!changed) return;
		setKind(next.kind);
		setDomain(next.domain);
		setSeverity(next.severity);
		setEntity(next.entity);
		setQ(next.q);
		setOffset(0);
	}, [currentUrl]);

	const syncUrl = (next: {
		kind?: ConstraintKind;
		domain?: "" | ConstraintDomain;
		severity?: "" | ConstraintSeverity;
		entity?: string;
		q?: string;
	}) => {
		const u = new URL(
			useProjectStore.getState().currentUrl || "/",
			"http://localhost",
		);
		const sp = u.searchParams;
		const apply = (key: string, val: string | undefined) => {
			if (val?.trim()) sp.set(key, val.trim());
			else sp.delete(key);
		};
		if ("kind" in next) apply("kind", next.kind);
		if ("domain" in next) apply("domain", next.domain);
		if ("severity" in next) apply("severity", next.severity);
		if ("entity" in next) apply("entity", next.entity);
		if ("q" in next) apply("q", next.q);
		const qs = sp.toString();
		navigate(`${u.pathname}${qs ? `?${qs}` : ""}`, {
			replace: true,
			bypassDirtyGuard: true,
		});
	};

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		void api
			.getVaultConstraints(
				projectId,
				{
					kind,
					domain: domain || undefined,
					severity: severity || undefined,
					entity: entity || undefined,
					q: q.trim() || undefined,
					include_commitments: true,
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
	}, [
		projectId,
		kind,
		domain,
		severity,
		entity,
		q,
		offset,
		refreshTick,
		setLatestFreshness,
	]);

	const triggerHorizonReview = async () => {
		const runId = data?.report.horizon_summary?.run_id;
		if (!runId || busy) return;
		setBusy(true);
		setProblem(null);
		try {
			await runControlAction("step6", runId, { action: "horizon-review" });
			bumpVisibilityRefresh();
			announce("polite", "Completed Opt-In V8 Horizon Review.");
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const report = data?.report;
	const items = data?.items ?? [];
	const horizon = report?.horizon_summary;
	const verdict = horizon?.verdict ?? null;

	const entityOptions = useMemo(() => {
		const names = new Set<string>();
		for (const f of report?.findings ?? []) names.add(f.entity_name);
		for (const it of items) names.add(it.entity_name);
		if (entity) names.add(entity);
		return Array.from(names).sort((a, b) => a.localeCompare(b));
	}, [report?.findings, items, entity]);

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			<section className="panel stack-sm">
				<div className="row-between" style={{ gap: 10 }}>
					<div className="stack-xs">
						<h2 className="h2-serif term-label">
							Lock-In &amp; Structural Constraints
							<TermHint term="lock_in_constraints" />
						</h2>
						<fieldset
							aria-label="Constraint view toggle"
							className="row"
							style={{ border: 0, padding: 0, margin: 0 }}
						>
							<button
								type="button"
								className={`btn btn-sm ${kind === "RISK" ? "btn-primary" : ""}`}
								aria-pressed={kind === "RISK"}
								onClick={() => {
									setOffset(0);
									setKind("RISK");
									syncUrl({ kind: "RISK" });
								}}
							>
								Risks ({report?.risk_count ?? 0})
							</button>
							<button
								type="button"
								className={`btn btn-sm ${
									kind === "COMMITMENT" ? "btn-primary" : ""
								}`}
								aria-pressed={kind === "COMMITMENT"}
								onClick={() => {
									setOffset(0);
									setKind("COMMITMENT");
									syncUrl({ kind: "COMMITMENT" });
								}}
							>
								Pre-Seal Commitments ({report?.commitment_count ?? 0})
							</button>
						</fieldset>
					</div>

					<div className="row" style={{ gap: 6 }}>
						{BLAST_TIERS.map((tier) => (
							<span key={tier} className="pill mono">
								{tier}: {report?.by_blast_radius?.[tier] ?? 0}
							</span>
						))}
					</div>
				</div>

				<div className="row" style={{ gap: 8 }}>
					<select
						className="select"
						style={{ maxWidth: 220 }}
						aria-label="Filter constraint domain"
						value={domain}
						onChange={(e) => {
							const val = e.target.value as "" | ConstraintDomain;
							setOffset(0);
							setDomain(val);
							syncUrl({ domain: val });
						}}
					>
						<option value="">All domains</option>
						{DOMAINS.map((d) => (
							<option key={d} value={d}>
								{d}
							</option>
						))}
					</select>
					<select
						className="select"
						style={{ maxWidth: 155 }}
						aria-label="Filter constraint severity"
						value={severity}
						onChange={(e) => {
							const val = e.target.value as "" | ConstraintSeverity;
							setOffset(0);
							setSeverity(val);
							syncUrl({ severity: val });
						}}
					>
						<option value="">All severities</option>
						{SEVERITIES.map((s) => (
							<option key={s} value={s}>
								{s}
							</option>
						))}
					</select>
					<select
						className="select"
						style={{ maxWidth: 190 }}
						aria-label="Filter by entity name"
						value={entity}
						onChange={(e) => {
							const val = e.target.value;
							setOffset(0);
							setEntity(val);
							syncUrl({ entity: val });
						}}
					>
						<option value="">All entities</option>
						{entityOptions.map((ent) => (
							<option key={ent} value={ent}>
								{ent}
							</option>
						))}
					</select>
					<input
						type="search"
						className="input"
						style={{ maxWidth: 200 }}
						aria-label="Search constraints"
						placeholder="Search rule or summary..."
						value={q}
						onChange={(e) => {
							const val = e.target.value;
							setOffset(0);
							setQ(val);
							syncUrl({ q: val });
						}}
					/>
				</div>

				{items.length === 0 ? (
					<p className="text-sm text-muted">
						{kind === "RISK"
							? "No structural lock-in risks matching current filters."
							: "No pre-seal commitments matching current filters."}
					</p>
				) : (
					<div className="table-scroll-region">
						<table className="responsive-table">
							<thead>
								<tr>
									<th scope="col">Entity</th>
									<th scope="col">Rule &amp; Domain</th>
									<th scope="col">Severity &amp; Blast Radius</th>
									<th scope="col">Finding &amp; Breaking Shape</th>
									<th scope="col">Recommended Action</th>
								</tr>
							</thead>
							<tbody>
								{items.map((it) => (
									<tr key={it.finding_id}>
										<td className="mono">
											<a
												href={entityModelHref(projectId, it.entity_name)}
												onClick={(e) =>
													openEntityInModel(
														e,
														projectId,
														it.entity_name,
														navigate,
														onFocusEntity,
													)
												}
											>
												{it.entity_name}
											</a>
											<div className="text-sm text-muted">
												{it.entity_role}
												{it.attribute_name ? ` · ${it.attribute_name}` : ""}
											</div>
										</td>
										<td className="mono">
											<div>{it.rule_id}</div>
											<div className="text-sm text-muted">{it.domain}</div>
											<div className="text-sm text-muted">
												source: {it.signal_source}
											</div>
										</td>
										<td>
											<div className="stack-xs">
												<span className={`pill ${sevPillClass(it.severity)}`}>
													{it.severity}
												</span>
												<span className="pill mono">{it.blast_radius}</span>
												{it.governance_status !== "ACTIVE" && (
													<span className="pill pill-sal">
														{it.governance_status}
													</span>
												)}
											</div>
										</td>
										<td>
											<div>
												<strong>{it.title}</strong>
											</div>
											<div>{it.summary}</div>
											<div className="text-sm text-muted">
												{it.breaking_business_shape}
											</div>
										</td>
										<td className="text-sm">{it.recommended_action}</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
				)}

				{data?.page && (
					<div className="row-between">
						<button
							type="button"
							className="btn btn-sm"
							disabled={offset === 0}
							onClick={() => setOffset(Math.max(0, offset - 50))}
						>
							Prev
						</button>
						<span className="text-sm text-muted">
							{items.length ? offset + 1 : 0}–{offset + items.length} /{" "}
							{data.page.total}
						</span>
						<button
							type="button"
							className="btn btn-sm"
							disabled={!data.page.has_more}
							onClick={() => setOffset(offset + 50)}
						>
							Next
						</button>
					</div>
				)}
			</section>

			<section
				className="panel stack-sm"
				aria-label="AI Advisory Opt-In Horizon Review"
			>
				<div className="row-between" style={{ gap: 10 }}>
					<div className="stack-xs">
						<h3 className="h2-serif term-label">
							AI Advisory (Opt-In) · Horizon Review (V8)
							<TermHint term="horizon_review" />
						</h3>
						<div className="row" style={{ gap: 6 }}>
							<span className="pill mono">{horizon?.status ?? "NOT_RUN"}</span>
							<span className="pill">
								Opt-In AI Advisory · Never blocks wave seal
							</span>
						</div>
					</div>
					<div className="row">
						{horizon?.status === "NOT_RUN" && horizon.run_id && (
							<button
								type="button"
								className="btn btn-primary btn-sm"
								disabled={busy}
								onClick={() => void triggerHorizonReview()}
							>
								{busy ? "Evaluating..." : "Run Horizon Review (V8)"}
							</button>
						)}
						{horizon?.status === "EXPIRED_RUNTIME" && (
							<span className="pill pill-warn">
								Runtime log pruned — Rebuild Vault to inspect V8
							</span>
						)}
						{horizon?.status === "STALE" && (
							<span className="pill pill-warn">
								{horizon.stale_reason || "Vault IR changed since last V8 run"}
							</span>
						)}
						{horizon?.status === "LOCKED_SEALED" && (
							<span className="pill">Wave sealed — Horizon review locked</span>
						)}
					</div>
				</div>

				{verdict && (
					<div className="card-subtle stack-xs">
						<div className="row-between">
							<strong className="text-sm">V8 Horizon Verdict</strong>
							<span className="pill mono">
								{verdict.classification} ({verdict.score}/100)
							</span>
						</div>
						<div className="text-sm">
							{`${verdict.absorbed_natively?.length ?? 0} absorbed natively · ${verdict.bucket_a_ops?.length ?? 0} Bucket A ops · ${verdict.bucket_b_questions?.length ?? 0} Bucket B questions`}
						</div>
						{(verdict.bucket_a_ops?.length ?? 0) > 0 && (
							<div className="row" style={{ gap: 6 }}>
								{(() => {
									const seen = new Map<string, number>();
									return verdict.bucket_a_ops?.map((op) => {
										const targetEnt = op.target_hub ?? op.sat_name ?? null;
										const base = `${op.operator}-${targetEnt ?? "none"}-${op.table_id ?? ""}-${op.source_column ?? ""}-${JSON.stringify(op.params ?? {})}`;
										const n = seen.get(base) ?? 0;
										seen.set(base, n + 1);
										return (
											<span key={`${base}#${n}`} className="pill mono">
												{op.operator}
												{targetEnt && (
													<>
														{" "}
														<a
															href={entityModelHref(projectId, targetEnt)}
															style={PILL_LINK_STYLE}
															onClick={(e) =>
																openEntityInModel(
																	e,
																	projectId,
																	targetEnt,
																	navigate,
																	onFocusEntity,
																)
															}
														>
															{targetEnt}
														</a>
													</>
												)}
											</span>
										);
									});
								})()}
							</div>
						)}
						{(verdict.bucket_b_questions?.length ?? 0) > 0 && (
							<ul className="text-sm" style={{ margin: 0 }}>
								{verdict.bucket_b_questions?.map((bq) => (
									<li key={bq.question_id}>
										<strong className="mono">{bq.brk_code}</strong> {bq.title}:{" "}
										<span className="text-muted">{bq.impact_summary}</span>
									</li>
								))}
							</ul>
						)}
						{(verdict.bucket_c_watchlist?.length ?? 0) > 0 && (
							<ul className="text-sm text-muted" style={{ margin: 0 }}>
								{verdict.bucket_c_watchlist?.map((w) => (
									<li key={w}>{w}</li>
								))}
							</ul>
						)}
					</div>
				)}
			</section>

			<section className="panel stack-sm">
				<h3 className="h2-serif term-label">
					Safe Wave Evolution Guarantees (EVO-01..08)
					<TermHint term="evo_guarantees" />
				</h3>
				<div className="grid-2">
					{(report?.evo_guarantees ?? []).map((ev) => (
						<div key={ev.evo_id} className="card-subtle stack-xs">
							<div className="row-between">
								<strong className="mono">{ev.evo_id}</strong>
								<span className="pill pill-sal">{ev.title}</span>
							</div>
							<span className="text-sm text-muted">{ev.mechanism}</span>
							{(ev.applies_to_entities?.length ?? 0) > 0 && (
								<div className="row" style={{ gap: 6 }}>
									{ev.applies_to_entities?.map((ent) => (
										<a
											key={ent}
											className="pill mono"
											style={PILL_LINK_STYLE}
											href={entityModelHref(projectId, ent)}
											onClick={(e) =>
												openEntityInModel(
													e,
													projectId,
													ent,
													navigate,
													onFocusEntity,
												)
											}
										>
											{ent}
										</a>
									))}
								</div>
							)}
						</div>
					))}
				</div>
			</section>
		</div>
	);
}
