import { useEffect, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	PreSealBriefReq,
	PreSealBriefResp,
	ProblemDetails,
} from "../api/openapi";
import { RemediationList } from "./RemediationList";

export interface VaultPreSealBriefPanelProps {
	projectId: string;
	waveId?: string | null;
	irSha256?: string | null;
}

function cacheBadgeClass(status: PreSealBriefResp["cache_status"]): string {
	if (status === "hit") return "pill-ok";
	if (status === "miss") return "pill-sal";
	return "pill-warn";
}

function BriefBulletList({ title, items }: { title: string; items: string[] }) {
	if (items.length === 0) return null;
	return (
		<div className="stack-xs">
			<h4 className="text-sm font-semibold" style={{ margin: 0 }}>
				{title}
			</h4>
			<ul className="text-sm" style={{ margin: 0, paddingLeft: 18 }}>
				{(() => {
					const seen = new Map<string, number>();
					return items.map((item) => {
						const n = seen.get(item) ?? 0;
						seen.set(item, n + 1);
						return <li key={`${item}#${n}`}>{item}</li>;
					});
				})()}
			</ul>
		</div>
	);
}

export function VaultPreSealBriefPanel({
	projectId,
	waveId,
	irSha256,
}: VaultPreSealBriefPanelProps) {
	const [brief, setBrief] = useState<PreSealBriefResp | null>(null);
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const abortRef = useRef<AbortController | null>(null);
	const contextEpochRef = useRef(0);
	const prevProjectRef = useRef(projectId);
	const prevWaveRef = useRef<string | null>(waveId || null);
	const prevIrShaRef = useRef<string | null>(irSha256 || null);

	useEffect(() => {
		return () => {
			contextEpochRef.current += 1;
			abortRef.current?.abort();
			abortRef.current = null;
		};
	}, []);

	useEffect(() => {
		const curWave = waveId || null;
		const curIrSha = irSha256 || null;
		const projectChanged = prevProjectRef.current !== projectId;
		const waveSwitched =
			prevWaveRef.current !== null && prevWaveRef.current !== curWave;
		const irChanged =
			prevIrShaRef.current !== null &&
			curIrSha !== null &&
			prevIrShaRef.current !== curIrSha;
		const waveMismatch = Boolean(brief && curWave && brief.wave_id !== curWave);

		prevProjectRef.current = projectId;
		prevWaveRef.current = curWave;
		if (projectChanged || waveSwitched) {
			prevIrShaRef.current = curIrSha;
		} else if (curIrSha !== null) {
			prevIrShaRef.current = curIrSha;
		}

		if (projectChanged || waveSwitched || irChanged || waveMismatch) {
			contextEpochRef.current += 1;
			abortRef.current?.abort();
			abortRef.current = null;
			setBrief(null);
			setProblem(null);
			setBusy(false);
		}
	}, [projectId, waveId, irSha256, brief]);

	const generateBrief = async (forceRefresh: boolean) => {
		if (!projectId || busy) return;
		abortRef.current?.abort();
		const ac = new AbortController();
		abortRef.current = ac;
		const epoch = contextEpochRef.current;
		setBusy(true);
		setProblem(null);
		try {
			const req: Partial<PreSealBriefReq> = {
				force_refresh: forceRefresh,
				...(waveId ? { wave_id: waveId } : {}),
			};
			const res = await api.postPreSealBrief(projectId, req, ac.signal);
			if (!ac.signal.aborted && contextEpochRef.current === epoch) {
				setBrief(res);
			}
		} catch (err) {
			if (!ac.signal.aborted && contextEpochRef.current === epoch) {
				setProblem(parseProblemDetails(err));
			}
		} finally {
			if (abortRef.current === ac) {
				abortRef.current = null;
			}
			if (!ac.signal.aborted && contextEpochRef.current === epoch) {
				setBusy(false);
			}
		}
	};

	const btnLabel = busy
		? brief
			? "Refreshing Brief..."
			: "Generating Pre-Seal Brief..."
		: brief
			? "Refresh Brief"
			: "Generate Pre-Seal Brief (Uses LLM · Budgeted)";

	return (
		<section
			className="panel stack-sm"
			aria-label="Opt-In Pre-Seal Executive Brief"
		>
			<div className="row-between" style={{ flexWrap: "wrap", gap: 10 }}>
				<div className="stack-xs">
					<div className="row" style={{ gap: 8 }}>
						<h3 className="h2-serif">Pre-Seal Executive Brief</h3>
						<span className="pill">Opt-In LLM · Budgeted</span>
					</div>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Translates model score, lock-in risks, and domain ontology context
						into an executive pre-seal summary on demand.
					</p>
				</div>
				<button
					type="button"
					className="btn btn-primary btn-sm"
					disabled={busy || !projectId}
					aria-busy={busy}
					onClick={() => void generateBrief(Boolean(brief))}
				>
					{btnLabel}
				</button>
			</div>

			{problem && (
				<div className="banner banner-danger stack-xs" role="alert">
					<div>
						<strong>{problem.error_code}</strong>
						{problem.status ? ` (${problem.status})` : ""}: {problem.detail}
					</div>
					{problem.error_code === "AGENT_NOT_CONFIGURED" && (
						<div className="text-sm">
							Configure an LLM harness provider and credentials in Settings
							before generating a Pre-Seal Brief.
						</div>
					)}
					{problem.error_code === "DRIVER_MISSING" && (
						<div className="text-sm">
							Install or enable the configured LLM provider driver/CLI and
							re-test readiness in Settings.
						</div>
					)}
					<RemediationList problem={problem} />
				</div>
			)}

			{brief && (
				<div className="card-subtle stack-sm">
					<div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
						<span
							className={`pill mono ${cacheBadgeClass(brief.cache_status)}`}
						>
							cache: {brief.cache_status}
						</span>
						<span className="pill mono">
							provider: {brief.telemetry.provider}
						</span>
						<span className="pill mono">model: {brief.telemetry.model_id}</span>
						<span className="pill mono">
							{brief.telemetry.tokens_used} tokens
						</span>
						<span className="pill mono">{brief.telemetry.elapsed_ms} ms</span>
						<span className="pill mono">wave: {brief.wave_id}</span>
					</div>

					<div className="stack-xs">
						<h4 className="text-sm font-semibold" style={{ margin: 0 }}>
							Executive Summary
						</h4>
						<p className="text-sm" style={{ margin: 0 }}>
							{brief.executive_summary}
						</p>
					</div>

					<BriefBulletList
						title="Top Risks Explained"
						items={brief.top_risks_explained}
					/>
					<BriefBulletList
						title="Trade-Off Notes"
						items={brief.tradeoff_notes}
					/>
					<BriefBulletList
						title="Recommended Actions"
						items={brief.recommended_actions}
					/>
				</div>
			)}
		</section>
	);
}
