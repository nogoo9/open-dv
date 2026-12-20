import { useEffect, useRef } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { ExplainScopeResp, ProblemDetails } from "../api/openapi";

export interface ExplainScopeToolbarProps {
	projectId: string;
	waveId?: string;
	fullRebuild: boolean;
	busy: boolean;
	onFullRebuildChange: (checked: boolean) => void;
	onBusyChange: (busy: boolean) => void;
	onScope: (scope: ExplainScopeResp | null) => void;
	onProblem: (problem: ProblemDetails | null) => void;
}

export function ExplainScopeToolbar({
	projectId,
	waveId,
	fullRebuild,
	busy,
	onFullRebuildChange,
	onBusyChange,
	onScope,
	onProblem,
}: ExplainScopeToolbarProps) {
	const acRef = useRef<AbortController | null>(null);
	const pidRef = useRef(projectId);
	pidRef.current = projectId;
	const prevPidRef = useRef(projectId);
	const onScopeRef = useRef(onScope);
	onScopeRef.current = onScope;
	const onProblemRef = useRef(onProblem);
	onProblemRef.current = onProblem;
	const onBusyRef = useRef(onBusyChange);
	onBusyRef.current = onBusyChange;

	useEffect(() => {
		if (prevPidRef.current !== projectId) {
			prevPidRef.current = projectId;
			acRef.current?.abort();
			acRef.current = null;
			onScopeRef.current(null);
			onProblemRef.current(null);
			onBusyRef.current(false);
		}
		return () => {
			acRef.current?.abort();
			acRef.current = null;
		};
	}, [projectId]);

	const handleExplain = async () => {
		if (!projectId || busy) return;
		acRef.current?.abort();
		const ac = new AbortController();
		acRef.current = ac;
		const reqPid = projectId;
		onBusyChange(true);
		onProblem(null);
		const out = await fetchExplainScope(reqPid, waveId, fullRebuild, ac.signal);
		if (ac.signal.aborted || pidRef.current !== reqPid) return;
		if (out.problem) {
			onScope(null);
			onProblem(out.problem);
		} else if (out.scope) {
			onScope(out.scope);
		}
		onBusyChange(false);
	};

	return (
		<>
			<label className="radio-row text-sm">
				<input
					type="checkbox"
					checked={fullRebuild}
					onChange={(e) => onFullRebuildChange(e.target.checked)}
				/>
				<span>Full Rebuild</span>
			</label>
			<button
				type="button"
				className="btn btn-sm"
				disabled={busy}
				onClick={() => void handleExplain()}
			>
				Explain Scope
			</button>
		</>
	);
}

export async function fetchExplainScope(
	projectId: string,
	waveId: string | undefined,
	fullRebuild: boolean,
	signal?: AbortSignal,
): Promise<{ scope?: ExplainScopeResp; problem?: ProblemDetails }> {
	try {
		const scope = await api.explainRunScope(
			projectId,
			{
				wave_id: waveId,
				full_rebuild: fullRebuild,
			},
			signal,
		);
		return { scope };
	} catch (err) {
		if (signal?.aborted) return {};
		return { problem: parseProblemDetails(err) };
	}
}

export interface ExplainScopePanelProps {
	scope: ExplainScopeResp | null;
	onDismiss?: () => void;
}

export function ExplainScopePanel({
	scope,
	onDismiss,
}: ExplainScopePanelProps) {
	if (!scope) return null;
	const dirtyTables = scope.dirty_tables ?? [];
	const cleanTables = scope.clean_tables ?? [];
	const invalidatedZ3 = scope.invalidated_z3 ?? [];
	const mountedDiffs = scope.mounted_epoch_diffs ?? [];
	return (
		<section
			className="panel stack-sm"
			aria-label="Run Scope Preview"
			data-testid="explain-scope-panel"
		>
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
					<strong>Dry-Run Scope Preview</strong>
					<span
						className={`pill mono ${scope.skip_stage3a ? "pill-ok" : "pill-sal"}`}
					>
						{scope.skip_stage3a ? "skip_stage3a: true" : "skip_stage3a: false"}
					</span>
					<span className="pill mono">
						estimated_shards: {scope.estimated_shards}
					</span>
					<span className="pill mono">
						estimated_tokens: {scope.estimated_tokens}
					</span>
					{scope.full_rebuild && (
						<span className="pill pill-warn mono">full_rebuild</span>
					)}
				</div>
				{onDismiss && (
					<button
						type="button"
						className="btn btn-ghost btn-sm"
						onClick={onDismiss}
					>
						Dismiss
					</button>
				)}
			</div>

			<div className="row text-sm mono" style={{ flexWrap: "wrap", gap: 12 }}>
				<span>dirty_tables ({dirtyTables.length}):</span>
				<span>
					{dirtyTables.length > 0
						? dirtyTables.slice(0, 8).join(", ") +
							(dirtyTables.length > 8 ? " …" : "")
						: "None"}
				</span>
				<span>· clean_tables: {cleanTables.length}</span>
				<span>· invalidated_z3: {invalidatedZ3.length}</span>
			</div>

			{mountedDiffs.length > 0 && (
				<div className="stack-xs">
					<strong className="text-xs">Mounted Epoch Diffs</strong>
					{mountedDiffs.map((d) => (
						<div
							key={`${d.upstream_project_id}:${d.entity_name}`}
							className="row text-xs mono"
							style={{ gap: 8, flexWrap: "wrap" }}
						>
							<span>
								{d.entity_name} ({d.upstream_project_id} · epoch{" "}
								{d.mounted_epoch}
								{d.available_epoch != null ? ` → ${d.available_epoch}` : ""})
							</span>
							{d.advisory && (
								<span
									className={`pill ${d.is_breaking ? "pill-err" : "pill-warn"}`}
								>
									{d.advisory}
								</span>
							)}
						</div>
					))}
				</div>
			)}
		</section>
	);
}
