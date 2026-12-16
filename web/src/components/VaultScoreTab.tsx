import { useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	ConstraintSeverity,
	EntityScore,
	PillarId,
	PillarStatus,
	ProblemDetails,
	VaultScoreResp,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { TermHint } from "./TermHint";
import { VaultPreSealBriefPanel } from "./VaultPreSealBriefPanel";
import {
	PILLAR_TERM_KEYS,
	VaultPillarExplainer,
	VaultScoreHowItWorks,
} from "./VaultScoreGuide";
import {
	ENTITY_PILLARS,
	entityModelHref,
	fmtScore,
	gradePillClass,
	openEntityInModel,
	PILL_LINK_STYLE,
	PILLAR_LABELS,
	readWaveIdFromUrl,
} from "./vaultAnalysisHelpers";

export interface VaultScoreTabProps {
	projectId: string;
	onFocusEntity?: (entityName: string) => void;
}

type SortMode = "score_asc" | "score_desc" | "deductions_desc" | "entity_asc";

const SEV_RANK: Record<ConstraintSeverity, number> = {
	BLOCKER: 0,
	HIGH: 1,
	MEDIUM: 2,
	LOW: 3,
	INFO: 4,
};

function statusBadgeClass(status: PillarStatus): string {
	if (status === "SCORED") return "pill-ok";
	if (status === "PARTIAL") return "pill-warn";
	return "";
}

function sevBadgeClass(sev: ConstraintSeverity | null | undefined): string {
	if (sev === "BLOCKER" || sev === "HIGH") return "pill-err";
	if (sev === "MEDIUM") return "pill-warn";
	if (sev === "LOW" || sev === "INFO") return "pill-sal";
	return "pill-ok";
}

function sortEntities(items: EntityScore[], mode: SortMode): EntityScore[] {
	const copy = [...items];
	copy.sort((a, b) => {
		if (mode === "score_asc") {
			return a.score - b.score || a.entity_name.localeCompare(b.entity_name);
		}
		if (mode === "score_desc") {
			return b.score - a.score || a.entity_name.localeCompare(b.entity_name);
		}
		if (mode === "deductions_desc") {
			return (
				b.active_deduction_count - a.active_deduction_count ||
				a.score - b.score ||
				a.entity_name.localeCompare(b.entity_name)
			);
		}
		return a.entity_name.localeCompare(b.entity_name);
	});
	return copy;
}

export function VaultScoreTab({
	projectId,
	onFocusEntity,
}: VaultScoreTabProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const setLatestFreshness = useProjectStore((s) => s.setLatestFreshness);
	const navigate = useProjectStore((s) => s.navigate);
	const activeProject = useProjectStore((s) => s.activeProject);
	const currentUrl = useProjectStore((s) => s.currentUrl);
	const urlWaveId = readWaveIdFromUrl(currentUrl);
	const effectiveWaveId = urlWaveId ?? activeProject?.open_wave_id ?? null;

	const [pillar, setPillar] = useState<"" | PillarId>("");
	const [entityFilter, setEntityFilter] = useState("");
	const [ignoreWaivers, setIgnoreWaivers] = useState(false);
	const [sortMode, setSortMode] = useState<SortMode>("score_asc");
	const [offset, setOffset] = useState(0);
	const [data, setData] = useState<VaultScoreResp | null>(null);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const prevContextRef = useRef({ projectId, urlWaveId });

	useEffect(() => {
		void refreshTick;
		if (
			prevContextRef.current.projectId !== projectId ||
			prevContextRef.current.urlWaveId !== urlWaveId
		) {
			prevContextRef.current = { projectId, urlWaveId };
			setData(null);
			setProblem(null);
		}
		if (!projectId) return;
		const ac = new AbortController();
		void api
			.getVaultScore(
				projectId,
				{
					wave_id: urlWaveId,
					pillar: pillar || undefined,
					ignore_waivers: ignoreWaivers,
					limit: 50,
					offset,
				},
				ac.signal,
			)
			.then((res) => {
				if (ac.signal.aborted || !res?.report) return;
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
		urlWaveId,
		pillar,
		ignoreWaivers,
		offset,
		refreshTick,
		setLatestFreshness,
	]);

	const report = data?.report ?? null;
	const needle = entityFilter.trim().toLowerCase();

	const { visibleEntities, totalFilteredCount } = useMemo(() => {
		if (!needle) {
			const base = sortEntities(data?.entity_items ?? [], sortMode);
			return {
				visibleEntities: base,
				totalFilteredCount: data?.page?.total ?? base.length,
			};
		}
		const allFiltered = (report?.entity_scores ?? []).filter(
			(item) =>
				item.entity_name.toLowerCase().includes(needle) &&
				(!pillar || pillar in item.pillar_scores),
		);
		const sorted = sortEntities(allFiltered, sortMode);
		return {
			visibleEntities: sorted.slice(offset, offset + 50),
			totalFilteredCount: sorted.length,
		};
	}, [
		data?.entity_items,
		data?.page?.total,
		needle,
		offset,
		pillar,
		report?.entity_scores,
		sortMode,
	]);

	const hasMoreEntities = needle
		? offset + visibleEntities.length < totalFilteredCount
		: Boolean(data?.page?.has_more);

	const coverage = report?.input_coverage;
	const missingInputs = coverage?.missing_inputs ?? [];
	const capsApplied = report?.caps_applied ?? [];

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
							Model Quality Score
							<TermHint term="model_score" />
						</h2>
						<div className="row" style={{ gap: 8 }}>
							{report ? (
								<>
									<span className="pill pill-dark">
										Overall: {fmtScore(report.overall_score)} / 100
									</span>
									<span className={`pill ${gradePillClass(report.grade)}`}>
										Grade {report.grade}
									</span>
									{report.raw_score_before_waivers != null && (
										<span className="pill">
											Raw before waivers:{" "}
											{fmtScore(report.raw_score_before_waivers)}
										</span>
									)}
									{report.waived_count > 0 && (
										<span className="pill pill-warn">
											WAIVED: {report.waived_count}
										</span>
									)}
									{report.accepted_count > 0 && (
										<span className="pill pill-sal">
											ACCEPTED: {report.accepted_count}
										</span>
									)}
									{capsApplied.length > 0 && (
										<span className="pill pill-err">
											Blocker Cap: {capsApplied.join(", ")}
										</span>
									)}
								</>
							) : (
								<span className="text-sm text-muted">
									Loading quality score...
								</span>
							)}
						</div>
					</div>
					<div className="row" style={{ gap: 8 }}>
						<button
							type="button"
							className="btn btn-sm"
							aria-pressed={ignoreWaivers}
							onClick={() => {
								setOffset(0);
								setIgnoreWaivers((prev) => !prev);
							}}
						>
							{ignoreWaivers
								? "Showing Raw (Unwaived)"
								: "Compare Raw (Ignore Waivers)"}
						</button>
					</div>
				</div>

				{coverage && (
					<div className="row" style={{ gap: 6 }}>
						<span
							className={`pill ${coverage.ratio < 0.8 ? "pill-warn" : "pill-sal"}`}
						>
							Input Coverage: {Math.round(coverage.ratio * 100)}%
						</span>
						<span className="pill">
							Profiles: {coverage.has_profiles ? "Yes" : "Missing"}
						</span>
						<span className="pill">
							Ontology: {coverage.has_ontology ? "Yes" : "Missing"}
						</span>
						<span className="pill">
							Symbolic Verifier:{" "}
							{coverage.has_symbolic_verifier ? "Yes" : "Missing"}
						</span>
						<span className="pill">
							V6 Prover: {coverage.has_matched_v6_prover ? "Yes" : "Missing"}
						</span>
						<span className="pill">
							V8 Horizon: {coverage.has_matched_v8_horizon ? "Yes" : "Missing"}
						</span>
						{missingInputs.map((inp) => (
							<span key={inp} className="pill pill-warn">
								Missing input: {inp}
							</span>
						))}
					</div>
				)}
				<VaultScoreHowItWorks />
			</section>

			<VaultPreSealBriefPanel
				projectId={projectId}
				waveId={effectiveWaveId}
				irSha256={report?.ir_sha256 ?? null}
			/>

			{report && (
				<section className="panel stack-sm" aria-label="6-Pillar Breakdown">
					<h3 className="h2-serif">6-Pillar Breakdown</h3>
					<div className="grid-3">
						{report.pillars.map((p) => {
							const selected = pillar === p.pillar;
							const entityFilterable = p.pillar !== "verification";
							return (
								<div
									key={p.pillar}
									className={
										selected ? "card-selected stack-xs" : "card-subtle stack-xs"
									}
								>
									<div className="row-between">
										<strong className="text-sm term-label">
											{PILLAR_LABELS[p.pillar] ?? p.pillar}
											<TermHint term={PILLAR_TERM_KEYS[p.pillar]} />
										</strong>
										<span className="pill mono">
											{Math.round(p.weight * 100)}% wt
										</span>
									</div>
									<div className="row-between">
										<span className={`pill ${statusBadgeClass(p.status)}`}>
											{p.status}
										</span>
										<strong className="mono">
											{p.score != null ? `${fmtScore(p.score)} / 100` : "N/A"}
										</strong>
									</div>
									<div className="row-between text-sm text-muted">
										<span>
											{p.deduction_count} deduction
											{p.deduction_count === 1 ? "" : "s"}
										</span>
										{entityFilterable ? (
											<button
												type="button"
												className="btn btn-sm"
												aria-pressed={selected}
												onClick={() => {
													setOffset(0);
													setPillar(selected ? "" : p.pillar);
												}}
											>
												{selected ? "Clear Filter" : "Filter Entities"}
											</button>
										) : (
											<span className="text-sm">Vault-wide gate</span>
										)}
									</div>
									<VaultPillarExplainer pillar={p.pillar} />
								</div>
							);
						})}
					</div>
				</section>
			)}

			<section className="panel stack-sm">
				<div className="row-between">
					<h3 className="h2-serif">
						Entity Quality Scores ({totalFilteredCount})
					</h3>
					<div className="row">
						<select
							className="select"
							style={{ maxWidth: 185 }}
							aria-label="Filter score by pillar"
							value={pillar}
							onChange={(e) => {
								setOffset(0);
								setPillar(e.target.value as "" | PillarId);
							}}
						>
							<option value="">All entity pillars</option>
							{ENTITY_PILLARS.map((pidKey) => (
								<option key={pidKey} value={pidKey}>
									{PILLAR_LABELS[pidKey]}
								</option>
							))}
						</select>
						<select
							className="select"
							style={{ maxWidth: 185 }}
							aria-label="Sort entity scores"
							value={sortMode}
							onChange={(e) => setSortMode(e.target.value as SortMode)}
						>
							<option value="score_asc">Score (Worst first)</option>
							<option value="score_desc">Score (Best first)</option>
							<option value="deductions_desc">
								Active Deductions (Most first)
							</option>
							<option value="entity_asc">Entity Name (A–Z)</option>
						</select>
						<input
							type="search"
							className="input"
							style={{ maxWidth: 180 }}
							aria-label="Filter entities by name"
							placeholder="Filter entity..."
							value={entityFilter}
							onChange={(e) => {
								setOffset(0);
								setEntityFilter(e.target.value);
							}}
						/>
					</div>
				</div>

				{visibleEntities.length === 0 ? (
					<p className="text-sm text-muted">
						No entity scores matching current filters.
					</p>
				) : (
					<div className="table-scroll-region">
						<table className="responsive-table">
							<thead>
								<tr>
									<th scope="col">Entity</th>
									<th scope="col">Role</th>
									<th scope="col">Score</th>
									<th scope="col">Active Deductions</th>
									<th scope="col">Highest Severity</th>
								</tr>
							</thead>
							<tbody>
								{visibleEntities.map((item) => {
									const sevLabel = item.highest_severity ?? "NONE";
									const sevOrder = item.highest_severity
										? SEV_RANK[item.highest_severity]
										: 9;
									return (
										<tr key={item.entity_name} data-severity-rank={sevOrder}>
											<td className="mono">
												<a
													href={entityModelHref(projectId, item.entity_name)}
													onClick={(e) =>
														openEntityInModel(
															e,
															projectId,
															item.entity_name,
															navigate,
															onFocusEntity,
														)
													}
												>
													{item.entity_name}
												</a>
											</td>
											<td className="mono">{item.entity_role}</td>
											<td>
												<span className="mono">{fmtScore(item.score)}</span>
												{item.raw_score_before_waivers != null &&
													item.raw_score_before_waivers !== item.score && (
														<span className="text-sm text-muted">
															{" "}
															(raw {fmtScore(item.raw_score_before_waivers)})
														</span>
													)}
											</td>
											<td className="mono">{item.active_deduction_count}</td>
											<td>
												<span
													className={`pill ${sevBadgeClass(item.highest_severity)}`}
												>
													{sevLabel}
												</span>
											</td>
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
				)}

				{(data?.page || needle) && (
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
							{visibleEntities.length ? offset + 1 : 0}–
							{offset + visibleEntities.length} / {totalFilteredCount}
						</span>
						<button
							type="button"
							className="btn btn-sm"
							disabled={!hasMoreEntities}
							onClick={() => setOffset(offset + 50)}
						>
							Next
						</button>
					</div>
				)}
			</section>

			<section className="panel stack-sm">
				<h3 className="h2-serif">Root-Cause Remediation Clusters</h3>
				{(report?.remediation_clusters?.length ?? 0) === 0 ? (
					<p className="text-sm text-muted">
						No remediation clusters detected.
					</p>
				) : (
					<div className="stack-sm">
						{report?.remediation_clusters.map((cluster) => (
							<article
								key={cluster.cluster_id}
								className="card-subtle stack-xs"
							>
								<div className="row-between">
									<div className="row" style={{ gap: 8 }}>
										<strong className="mono">{cluster.defect_family}</strong>
										<span className="text-sm text-muted">
											Target: <code>{cluster.root_target}</code>
										</span>
									</div>
									<span className="pill pill-sal">
										+{fmtScore(cluster.recoverable_points)} pts recoverable
									</span>
								</div>
								<p className="text-sm" style={{ margin: 0 }}>
									{cluster.recommended_action}
								</p>
								{cluster.affected_entities.length > 0 && (
									<div className="row" style={{ gap: 6 }}>
										<span className="text-sm text-muted">Affected:</span>
										{cluster.affected_entities.map((ent) => (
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
							</article>
						))}
					</div>
				)}
			</section>
		</div>
	);
}
