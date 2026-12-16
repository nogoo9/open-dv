import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { ConstraintsReport, VaultScoreReport } from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { TermHint } from "./TermHint";
import { fmtScore, gradePillClass } from "./vaultAnalysisHelpers";

export interface VaultReadinessHeaderProps {
	projectId: string;
	hasVaultIr?: boolean;
	scoreReport?: VaultScoreReport | null;
	constraintsReport?: ConstraintsReport | null;
	onOpenScoreTab?: () => void;
	onOpenConstraintsTab?: () => void;
}

export function VaultReadinessHeader({
	projectId,
	hasVaultIr = false,
	scoreReport,
	constraintsReport,
	onOpenScoreTab,
	onOpenConstraintsTab,
}: VaultReadinessHeaderProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const [fetchedScore, setFetchedScore] = useState<{
		projectId: string;
		report: VaultScoreReport;
	} | null>(null);
	const [fetchedConstraints, setFetchedConstraints] = useState<{
		projectId: string;
		report: ConstraintsReport;
	} | null>(null);

	const shouldFetch =
		Boolean(projectId) &&
		hasVaultIr &&
		(scoreReport === undefined || constraintsReport === undefined);

	useEffect(() => {
		void refreshTick;
		if (!shouldFetch) {
			setFetchedScore(null);
			setFetchedConstraints(null);
			return;
		}
		setFetchedScore((prev) => (prev?.projectId === projectId ? prev : null));
		setFetchedConstraints((prev) =>
			prev?.projectId === projectId ? prev : null,
		);
		const ac = new AbortController();
		if (scoreReport === undefined) {
			void api
				.getVaultScore(projectId, { limit: 1, offset: 0 }, ac.signal)
				.then((res) => {
					if (
						!ac.signal.aborted &&
						res?.report &&
						typeof res.report.overall_score === "number"
					) {
						setFetchedScore({ projectId, report: res.report });
					}
				})
				.catch(() => undefined);
		}
		if (constraintsReport === undefined) {
			void api
				.getVaultConstraints(
					projectId,
					{ limit: 1, offset: 0, include_commitments: false },
					ac.signal,
				)
				.then((res) => {
					if (
						!ac.signal.aborted &&
						res?.report &&
						typeof res.report.risk_count === "number"
					) {
						setFetchedConstraints({ projectId, report: res.report });
					}
				})
				.catch(() => undefined);
		}
		return () => ac.abort();
	}, [projectId, shouldFetch, scoreReport, constraintsReport, refreshTick]);

	const score =
		scoreReport !== undefined
			? scoreReport
			: hasVaultIr && fetchedScore?.projectId === projectId
				? fetchedScore.report
				: null;
	const constraints =
		constraintsReport !== undefined
			? constraintsReport
			: hasVaultIr && fetchedConstraints?.projectId === projectId
				? fetchedConstraints.report
				: null;

	if (!score && !constraints) return null;

	const caps = score?.caps_applied ?? [];
	const waivedCount = score?.waived_count ?? 0;
	const acceptedCount = score?.accepted_count ?? 0;
	const hasGovAdjustment =
		score != null &&
		(score.raw_score_before_waivers != null ||
			waivedCount > 0 ||
			acceptedCount > 0);
	const coveragePct = score
		? Math.round(score.input_coverage.ratio * 100)
		: constraints
			? Math.round(constraints.input_coverage.ratio * 100)
			: 0;
	const missingInputs =
		score?.input_coverage.missing_inputs ??
		constraints?.input_coverage.missing_inputs ??
		[];

	return (
		<section
			className="panel stack-xs"
			aria-label="Advisory Vault Readiness Summary"
		>
			<div className="row-between" style={{ gap: 10 }}>
				<div className="row" style={{ gap: 8 }}>
					<strong className="text-sm term-label">
						Advisory Readiness
						<TermHint term="model_score" />
					</strong>
					<span className="pill">Advisory Only · Never blocks wave seal</span>
				</div>
				<div className="row" style={{ gap: 6 }}>
					{onOpenScoreTab && (
						<button
							type="button"
							className="btn btn-sm"
							onClick={onOpenScoreTab}
						>
							View Model Score
						</button>
					)}
					{onOpenConstraintsTab && (
						<button
							type="button"
							className="btn btn-sm"
							onClick={onOpenConstraintsTab}
						>
							View Lock-In &amp; Constraints
						</button>
					)}
				</div>
			</div>

			<div className="row" style={{ gap: 8 }}>
				{score && (
					<>
						<span className="pill pill-dark">
							Score: {fmtScore(score.overall_score)} / 100
						</span>
						<span className={`pill ${gradePillClass(score.grade)}`}>
							Grade {score.grade}
						</span>
						{hasGovAdjustment && (
							<>
								{score.raw_score_before_waivers != null && (
									<span className="pill">
										Raw: {fmtScore(score.raw_score_before_waivers)}
									</span>
								)}
								{waivedCount > 0 && (
									<span className="pill pill-warn">WAIVED: {waivedCount}</span>
								)}
								{acceptedCount > 0 && (
									<span className="pill pill-sal">
										ACCEPTED: {acceptedCount}
									</span>
								)}
							</>
						)}
						{caps.length > 0 && (
							<span className="pill pill-err">
								Blocker Cap ({caps.join(", ")})
							</span>
						)}
					</>
				)}

				<span
					className={`pill ${coveragePct < 80 ? "pill-warn" : "pill-sal"}`}
					title={
						missingInputs.length > 0
							? `Missing inputs: ${missingInputs.join(", ")}`
							: "All optional evidence inputs present"
					}
				>
					Coverage: {coveragePct}%
				</span>

				{constraints && (
					<span
						className={`pill ${
							constraints.risk_count > 0 ? "pill-err" : "pill-ok"
						}`}
					>
						{constraints.risk_count} RISK
					</span>
				)}
			</div>
		</section>
	);
}
