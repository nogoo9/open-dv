import { useCallback, useEffect, useMemo, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import {
	type DbtSqlDialect,
	type EmitterDefectReport,
	type MigrationApplyResp,
	type SqlQueryResult,
	STATIC_11_TARGETS,
	type TargetManifest,
	type VerifierDiagnostic,
	type WaveRecord,
} from "../api/openapi";
import { TargetDdlPanel } from "../components/TargetDdlPanel";
import { TermHint } from "../components/TermHint";
import { WaveSealBar } from "../components/WaveSealBar";
import { useProjectStore } from "../store/projectStore";
import { resolveCertifiedWaveId } from "../store/selectors";
import { DIALECTS, keyQueryRows } from "./step7Helpers";

type TargetId = (typeof STATIC_11_TARGETS)[number]["target_id"];

export function CompileExportPage() {
	const proj = useProjectStore((s) => s.activeProject);
	const url = useProjectStore((s) => s.currentUrl);
	const vaultIr = useProjectStore((s) => s.vaultIr);
	const vaultStatus = useProjectStore((s) => s.vaultStatus);
	const latestFreshness = useProjectStore((s) => s.latestFreshness);
	const run6 = useProjectStore((s) => s.activeStep6Run);
	const step6Rev = useProjectStore((s) => s.activeStep6OntologyRevId);
	const superseded = useProjectStore((s) => s.supersededRunIds);
	const failedVerifyWave = useProjectStore((s) => s.failedVerifyWaveId);
	const sqlQuery = useProjectStore((s) => s.sqlQuery);
	const setSql = useProjectStore((s) => s.setSqlQuery);
	const setIr = useProjectStore((s) => s.setVaultIr);
	const setProj = useProjectStore((s) => s.setActiveProject);
	const setFailedVerify = useProjectStore((s) => s.setFailedVerifyWaveId);
	const verifyVault = useProjectStore((s) => s.verifyVaultAction);
	const deriveGate = useProjectStore((s) => s.deriveStep7Gate);
	const openExportModal = useProjectStore((s) => s.openExportImportModal);
	const navigate = useProjectStore((s) => s.navigate);
	const setErr = useProjectStore((s) => s.setLastProblem);

	const parsed = new URL(url, "http://localhost");
	const pid =
		proj?.project_id ?? /^\/projects\/([^/]+)/.exec(parsed.pathname)?.[1] ?? "";

	const [manifests, setManifests] = useState<TargetManifest[]>([]);
	const [waves, setWaves] = useState<WaveRecord[]>([]);
	const [targetId, setTargetId] = useState<TargetId>("duckdb_local");
	const [dialect, setDialect] = useState<DbtSqlDialect>(
		proj?.settings_snapshot.dbt_sql_dialect ?? "duckdb",
	);
	const [verifyRt, setVerifyRt] = useState(false);
	const [defects, setDefects] = useState<Record<string, EmitterDefectReport>>(
		{},
	);
	const [verifyDiags, setVerifyDiags] = useState<VerifierDiagnostic[]>([]);
	const [migration, setMigration] = useState<MigrationApplyResp | null>(null);
	const [queryRes, setQueryRes] = useState<SqlQueryResult | null>(null);
	const [busy, setBusy] = useState(false);

	const refresh = useCallback(
		async (sig?: AbortSignal) => {
			if (!pid) return;
			const [list, waveList] = await Promise.all([
				api.listStorageTargets(pid, sig),
				api.listWaves(pid, sig).catch(() => [] as WaveRecord[]),
			]);
			if (!sig?.aborted) {
				if (Array.isArray(list)) setManifests(list);
				if (Array.isArray(waveList)) setWaves(waveList);
			}
		},
		[pid],
	);

	useEffect(() => {
		if (!pid) return;
		const ac = new AbortController();
		if (!proj?.active_vault_ir_rev_id) {
			void api
				.getProject(pid, ac.signal)
				.then((p) => !ac.signal.aborted && setProj(p))
				.catch(() => undefined);
		} else if (!vaultIr) {
			void api
				.getVaultIr(pid, ac.signal)
				.then((ir) => !ac.signal.aborted && setIr(ir))
				.catch(() => undefined);
		}
		void refresh(ac.signal).catch(
			(err) => !ac.signal.aborted && setErr(parseProblemDetails(err)),
		);
		return () => ac.abort();
	}, [
		pid,
		proj?.active_vault_ir_rev_id,
		vaultIr,
		setIr,
		setProj,
		refresh,
		setErr,
	]);

	const gate = deriveGate();
	const staleOnt = Boolean(
		vaultIr &&
			proj?.active_ontology_rev_id &&
			step6Rev &&
			step6Rev !== proj.active_ontology_rev_id,
	);
	const step6Failed =
		run6?.status === "FAILED" && !superseded.includes(run6.run_id);
	const waveId = resolveCertifiedWaveId(proj, vaultIr, waves);
	const verifyFailed = Boolean(waveId) && failedVerifyWave === waveId;
	const staleVault = Boolean(
		proj?.active_vault_ir_rev_id &&
			(vaultStatus?.freshness ?? latestFreshness)?.is_stale,
	);
	const locked = !gate.unlocked || staleOnt || busy;

	const manMap = new Map(manifests.map((m) => [m.target_id, m]));
	const selMeta =
		STATIC_11_TARGETS.find((t) => t.target_id === targetId) ??
		STATIC_11_TARGETS[0];
	const selMetaLabel = selMeta?.display_name ?? targetId;
	const selMetaId = selMeta?.target_id ?? targetId;
	const selMan = manMap.get(targetId) ?? null;
	const duckReady = manMap.get("duckdb_local")?.last_materialized_wave != null;

	const onCompileErr = (err: unknown, swallow = false) => {
		const p = parseProblemDetails(err);
		if (p.error_code === "EMITTER_VERIFICATION_FAILED" && p.defect_report) {
			const dr = p.defect_report;
			setDefects((prev) => ({ ...prev, [dr.target_id]: dr }));
		} else if (p.error_code === "VERIFICATION_GATE_FAILED") {
			setFailedVerify(waveId);
			setVerifyDiags(p.diagnostics ?? []);
		} else if (!swallow) setErr(p);
	};

	const withBusy = async (fn: () => Promise<void>) => {
		setBusy(true);
		try {
			await fn();
		} catch (err) {
			setErr(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const wid = waveId ?? undefined;
	const compileOne = (id: string) =>
		api.compileStorageTarget(pid, {
			target_id: id,
			dbt_sql_dialect: dialect,
			verify_runtime: verifyRt,
			wave_id: wid,
		});

	const compile = (id: string) =>
		!pid || locked
			? Promise.resolve()
			: withBusy(async () => {
					try {
						await compileOne(id);
						setDefects((prev) => {
							if (id === "all") return {};
							const next = { ...prev };
							delete next[id];
							return next;
						});
						await refresh();
					} catch (err) {
						onCompileErr(err);
						await refresh().catch(() => undefined);
					}
				});

	const compileRemaining = () =>
		!pid || locked
			? Promise.resolve()
			: withBusy(async () => {
					for (const t of STATIC_11_TARGETS) {
						if (defects[t.target_id]) continue;
						try {
							await compileOne(t.target_id);
						} catch (err) {
							onCompileErr(err, true);
						}
					}
					await refresh();
				});

	const runMigrate = (regen: boolean) =>
		withBusy(async () => {
			const body = {
				target_id: regen ? "duckdb_local" : targetId,
				seal: false,
				interrupts_mode: "auto" as const,
				wave_id: wid,
			};
			setMigration(
				await (regen
					? api.regenerateStorageTarget(pid, body)
					: api.migrateStorageTarget(pid, body)),
			);
			await refresh();
		});

	const runSql = () =>
		withBusy(async () => {
			setQueryRes(await api.queryStorage(pid, { sql: sqlQuery, limit: 200 }));
		});

	const qRows = useMemo(() => keyQueryRows(queryRes), [queryRes]);
	const defectList = Object.values(defects);
	const goVault = () => navigate(`/projects/${encodeURIComponent(pid)}/vault`);

	const gateAlert =
		!proj?.active_vault_ir_rev_id || !vaultIr
			? {
					cls: "callout-amber",
					title: "Pre-Seal:",
					msg: "Stage 3 has not certified a Vault IR wave yet.",
					cta: "Go to Stage 3 →",
				}
			: staleOnt
				? {
						cls: "callout-coral",
						title: "Stale Wave:",
						msg: `Ontology ${proj.active_ontology_rev_id} is newer than certified wave.`,
						cta: "Re-run Stage 3 →",
					}
				: step6Failed
					? {
							cls: "banner banner-danger",
							title: "Vault Run Failed:",
							msg: "Latest Stage 3 run failed.",
							cta: "Return to Stage 3",
						}
					: staleVault
						? {
								cls: "callout-amber",
								title: "Vault Rebuild Required:",
								msg: "Modeling decisions or upstream inputs changed since the last build. Rebuild the Vault in Stage 3 before sealing or exporting.",
								cta: "Rebuild in Stage 3 →",
							}
						: null;

	return (
		<div className="stack-md">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 10 }}>
				<div>
					<h1 className="h1-serif">Stage 4 · Compile SQL / dbt &amp; Export</h1>
					<p className="wb-sub">
						Compile 11 target bundles under <code>targets/</code>, run local
						DuckDB queries, seal waves, and export <code>.opendv.zip</code>.
					</p>
				</div>
				<div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
					<label className="row text-sm">
						<span>dbt Dialect:</span>
						<select
							className="select"
							style={{ width: "auto" }}
							value={dialect}
							onChange={(e) => setDialect(e.target.value as DbtSqlDialect)}
						>
							{DIALECTS.map((d) => (
								<option key={d} value={d}>
									{d}
								</option>
							))}
						</select>
					</label>
					<div className="term-label">
						<label className="radio-row text-sm">
							<input
								type="checkbox"
								checked={verifyRt}
								onChange={(e) => setVerifyRt(e.target.checked)}
							/>
							<span>verify_runtime</span>
						</label>
						<TermHint term="verify_runtime" />
					</div>
					<div className="term-label">
						<button
							type="button"
							className="btn btn-secondary"
							onClick={() => openExportModal(null)}
						>
							Export .opendv.zip
						</button>
						<TermHint term="opendv_bundle" />
					</div>
				</div>
			</div>

			{gateAlert && (
				<div className={`${gateAlert.cls} row-between`}>
					<span>
						<strong>{gateAlert.title}</strong> {gateAlert.msg}
					</span>
					<button type="button" className="btn btn-secondary" onClick={goVault}>
						{gateAlert.cta}
					</button>
				</div>
			)}

			{verifyFailed && (
				<div className="banner banner-danger stack-xs">
					<div className="row-between">
						<span>
							<strong>Verifier Gate Blocked:</strong> Wave <code>{waveId}</code>{" "}
							failed strict verify.
						</span>
						<button
							type="button"
							className="btn btn-secondary"
							disabled={busy || !pid}
							onClick={() => {
								if (pid) void verifyVault(pid);
							}}
						>
							Re-run Verify
						</button>
					</div>
					{verifyDiags.slice(0, 4).map((d) => (
						<div
							key={`${d.gate}-${d.entity_name}-${d.message}`}
							className="mono text-sm"
						>
							[{d.gate}] {d.message}
						</div>
					))}
				</div>
			)}

			{defectList.length > 0 && (
				<div className="banner banner-danger stack-xs">
					<div className="row-between">
						<span>
							<strong>Emitter Defect Detected:</strong> {defectList.length}{" "}
							target(s) reported SQL defects.
						</span>
						<button
							type="button"
							className="btn btn-secondary"
							disabled={locked}
							onClick={() => void compileRemaining()}
						>
							Compile Remaining
						</button>
					</div>
					{defectList.map((d) => (
						<div key={d.target_id} className="mono text-sm">
							{d.target_id} ({d.rule_id}): {d.message}
						</div>
					))}
				</div>
			)}

			<WaveSealBar
				projectId={pid}
				project={proj}
				onSealed={async () => {
					const fresh = await api.getProject(pid).catch(() => null);
					if (fresh) setProj(fresh);
					await refresh();
				}}
			/>

			<div className="card stack-sm">
				<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
					<h2 className="h2-serif term-label">
						11 Storage &amp; Format Targets (
						{manifests.filter((m) => m.last_compiled_wave != null).length}/11
						compiled)
						<TermHint term="verification_tier" />
					</h2>
					<div className="row">
						<button
							type="button"
							className="btn btn-secondary"
							disabled={locked}
							onClick={() => void compile(targetId)}
						>
							Compile Selected ({selMetaId})
						</button>
						<button
							type="button"
							className="btn btn-primary"
							disabled={locked}
							onClick={() => void compile("all")}
						>
							Compile All 11 Targets
						</button>
					</div>
				</div>

				<div
					style={{
						display: "grid",
						gridTemplateColumns: "repeat(auto-fill, minmax(210px, 1fr))",
						gap: 8,
					}}
				>
					{STATIC_11_TARGETS.map((t) => {
						const m = manMap.get(t.target_id);
						const active = targetId === t.target_id;
						const bad = Boolean(defects[t.target_id]);
						return (
							<button
								key={t.target_id}
								type="button"
								className={
									active ? "card-selected stack-xs" : "card-subtle stack-xs"
								}
								style={{
									textAlign: "left",
									cursor: "pointer",
									borderColor: active
										? "var(--color-accent)"
										: bad
											? "var(--color-danger)"
											: undefined,
								}}
								onClick={() => setTargetId(t.target_id)}
							>
								<div className="row-between">
									<strong className="text-sm">{t.display_name}</strong>
									<span
										role="note"
										className="pill mono"
										title={t.verification_tier}
										aria-label={t.verification_tier}
									>
										{t.verification_tier === "RUNTIME_VERIFIED"
											? "RUNTIME"
											: "CONTRACT"}
									</span>
								</div>
								<span className="mono text-xs text-muted">
									{bad
										? "Defect"
										: m?.last_compiled_wave
											? `wave ${m.last_compiled_wave}`
											: "Pending"}
								</span>
							</button>
						);
					})}
				</div>

				<div className="card-subtle stack-sm">
					<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
						<div>
							<strong className="h2-serif">{selMetaLabel}</strong>{" "}
							<span className="pill mono">{selMetaId}</span>
						</div>
						<div className="row">
							<div className="term-label">
								<button
									type="button"
									className="btn btn-secondary"
									disabled={locked || !selMeta?.supports_migrate}
									onClick={() => void runMigrate(false)}
								>
									Materialize Target
								</button>
								<TermHint term="materialize_target" />
							</div>
							<button
								type="button"
								className="btn btn-secondary"
								disabled={locked}
								onClick={() => void runMigrate(true)}
							>
								Regenerate Local DuckDB
							</button>
						</div>
					</div>
					{migration && (
						<div className="banner text-sm mono">
							Loaded {migration.rows_loaded} rows into {migration.target_id}{" "}
							(wave {migration.wave_number}
							{migration.verified ? ", verified" : ""})
						</div>
					)}
					<TargetDdlPanel
						projectId={pid}
						targetId={targetId}
						compiledWaveKey={selMan?.last_compiled_wave ?? null}
						fallbackFiles={selMan?.generated_files ?? []}
					/>
				</div>
			</div>

			<div className="card stack-sm">
				<div className="row-between">
					<h2 className="h2-serif">Local DuckDB SQL Runner</h2>
					<span className="pill mono">
						{duckReady ? "DuckDB Ready" : "Not materialized"}
					</span>
				</div>
				<form
					className="row"
					style={{ gap: 8 }}
					onSubmit={(e) => {
						e.preventDefault();
						void runSql();
					}}
				>
					<input
						className="input mono"
						aria-label="DuckDB SQL query"
						value={sqlQuery}
						onChange={(e) => setSql(e.target.value)}
						placeholder="SELECT table_name FROM information_schema.tables"
					/>
					<button
						type="submit"
						className="btn btn-primary"
						disabled={busy || !sqlQuery.trim()}
					>
						Run Query
					</button>
				</form>
				{queryRes && (
					<div className="table-scroll-region" style={{ maxHeight: 260 }}>
						<table className="responsive-table">
							<thead>
								<tr>
									{queryRes.columns.map((c) => (
										<th key={c} className="mono">
											{c}
										</th>
									))}
								</tr>
							</thead>
							<tbody>
								{qRows.map((r) => (
									<tr key={r.key}>
										{r.cells.map((cell) => (
											<td key={`${r.key}:${cell.col}`} className="mono">
												{cell.text}
											</td>
										))}
									</tr>
								))}
							</tbody>
						</table>
					</div>
				)}
			</div>
		</div>
	);
}
