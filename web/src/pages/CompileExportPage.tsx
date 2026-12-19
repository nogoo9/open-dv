import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import {
	type DbtSqlDialect,
	type EmitterDefectReport,
	type EstateTestsResp,
	type MigrationApplyResp,
	type ProblemDetails,
	type SqlQueryResult,
	STATIC_11_TARGETS,
	type TargetManifest,
	type VerifierDiagnostic,
	type WaveRecord,
} from "../api/openapi";
import {
	CompileTargetDetailCard,
	type CompileTargetId,
} from "../components/CompileTargetDetailCard";
import { TermHint } from "../components/TermHint";
import { WaveSealBar } from "../components/WaveSealBar";
import { useProjectStore } from "../store/projectStore";
import { resolveCertifiedWaveId } from "../store/selectors";
import { DIALECTS, keyQueryRows } from "./step7Helpers";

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
	const [targetId, setTargetId] = useState<CompileTargetId>("duckdb_local");
	const [dialect, setDialect] = useState<DbtSqlDialect>(
		proj?.settings_snapshot?.dbt_sql_dialect ?? "duckdb",
	);
	const [verifyRt, setVerifyRt] = useState(false);
	const [includeEstate, setIncludeEstate] = useState(false);
	const [executeEstate, setExecuteEstate] = useState(false);
	const [estateRes, setEstateRes] = useState<EstateTestsResp | null>(null);
	const [estateErr, setEstateErr] = useState<ProblemDetails | null>(null);
	const [defects, setDefects] = useState<Record<string, EmitterDefectReport>>(
		{},
	);
	const [verifyDiags, setVerifyDiags] = useState<VerifierDiagnostic[]>([]);
	const [verifyDetail, setVerifyDetail] = useState<string | null>(null);
	const [migration, setMigration] = useState<MigrationApplyResp | null>(null);
	const [queryRes, setQueryRes] = useState<SqlQueryResult | null>(null);
	const [busy, setBusy] = useState(false);
	const pidRef = useRef(pid);
	pidRef.current = pid;
	const prevPidRef = useRef(pid);
	const projDialect = proj?.settings_snapshot?.dbt_sql_dialect ?? "duckdb";

	useEffect(() => {
		if (prevPidRef.current !== pid) {
			prevPidRef.current = pid;
			setManifests([]);
			setWaves([]);
			setEstateRes(null);
			setEstateErr(null);
			setDefects({});
			setVerifyDiags([]);
			setVerifyDetail(null);
			setMigration(null);
			setQueryRes(null);
			setIncludeEstate(false);
			setExecuteEstate(false);
			setDialect(projDialect);
			setBusy(false);
		}
	}, [pid, projDialect]);

	useEffect(() => {
		setEstateRes(null);
		setEstateErr(null);
		if (targetId !== "duckdb_local") {
			setExecuteEstate(false);
		}
	}, [targetId]);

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
	const duckReady = manMap.get("duckdb_local")?.last_materialized_wave != null;

	const onCompileErr = (err: unknown, swallow = false) => {
		const p = parseProblemDetails(err);
		if (p.error_code === "EMITTER_VERIFICATION_FAILED" && p.defect_report) {
			const dr = p.defect_report;
			setDefects((prev) => ({ ...prev, [dr.target_id]: dr }));
		} else if (p.error_code === "VERIFICATION_GATE_FAILED") {
			setFailedVerify(waveId);
			const diags = p.diagnostics ?? [];
			setVerifyDiags(diags);
			setVerifyDetail(diags.length === 0 ? p.detail : null);
		} else if (!swallow) setErr(p);
	};

	const withBusy = async (fn: (reqPid: string) => Promise<void>) => {
		const reqPid = pid;
		setBusy(true);
		try {
			await fn(reqPid);
		} catch (err) {
			if (pidRef.current === reqPid) setErr(parseProblemDetails(err));
		} finally {
			if (pidRef.current === reqPid) setBusy(false);
		}
	};

	const wid = waveId ?? undefined;
	const compileOne = (reqPid: string, id: string) =>
		api.compileStorageTarget(reqPid, {
			target_id: id,
			dbt_sql_dialect: dialect,
			verify_runtime: verifyRt,
			wave_id: wid,
			...(includeEstate ? { include_estate_tests: true } : {}),
			...(id === "duckdb_local" && executeEstate
				? { execute_estate_tests: true }
				: {}),
		});

	const compile = (id: string) =>
		!pid || locked
			? Promise.resolve()
			: withBusy(async (reqPid) => {
					try {
						await compileOne(reqPid, id);
						if (pidRef.current !== reqPid) return;
						setVerifyDetail(null);
						setDefects((prev) => {
							if (id === "all") return {};
							const next = { ...prev };
							delete next[id];
							return next;
						});
						await refresh();
					} catch (err) {
						if (pidRef.current !== reqPid) return;
						onCompileErr(err);
						await refresh().catch(() => undefined);
					}
				});

	const compileRemaining = () =>
		!pid || locked
			? Promise.resolve()
			: withBusy(async (reqPid) => {
					for (const t of STATIC_11_TARGETS) {
						if (pidRef.current !== reqPid) return;
						if (defects[t.target_id]) continue;
						try {
							await compileOne(reqPid, t.target_id);
						} catch (err) {
							if (pidRef.current === reqPid) onCompileErr(err, true);
						}
					}
					if (pidRef.current === reqPid) await refresh();
				});

	const runMigrate = (regen: boolean) =>
		withBusy(async (reqPid) => {
			const effTid = regen ? "duckdb_local" : targetId;
			const body = {
				target_id: effTid,
				seal: false,
				interrupts_mode: "auto" as const,
				wave_id: wid,
				...(includeEstate ? { include_estate_tests: true } : {}),
				...(effTid === "duckdb_local" && executeEstate
					? { execute_estate_tests: true }
					: {}),
			};
			const out = await (regen
				? api.regenerateStorageTarget(reqPid, body)
				: api.migrateStorageTarget(reqPid, body));
			if (pidRef.current !== reqPid) return;
			setMigration(out);
			await refresh();
		});

	const runEstatePack = () =>
		!pid || locked
			? Promise.resolve()
			: withBusy(async (reqPid) => {
					setEstateErr(null);
					setEstateRes(null);
					try {
						const res = await api.runEstateTests(reqPid, {
							target_id: targetId,
							wave_id: wid,
							execute_estate_tests:
								targetId === "duckdb_local" ? executeEstate : false,
						});
						if (pidRef.current !== reqPid) return;
						setEstateErr(null);
						setEstateRes(res);
						await refresh();
					} catch (err) {
						if (pidRef.current !== reqPid) return;
						setEstateRes(null);
						setEstateErr(parseProblemDetails(err));
					}
				});

	const runSql = () =>
		withBusy(async (reqPid) => {
			const out = await api.queryStorage(reqPid, {
				sql: sqlQuery,
				limit: 200,
			});
			if (pidRef.current === reqPid) setQueryRes(out);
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
					{verifyDiags.length === 0 && verifyDetail && (
						<div className="mono text-sm">{verifyDetail}</div>
					)}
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

			<CompileTargetDetailCard
				projectId={pid}
				targetId={targetId}
				manifests={manifests}
				defects={defects}
				locked={locked}
				busy={busy}
				migration={migration}
				includeEstate={includeEstate}
				executeEstate={executeEstate}
				estateRes={estateRes}
				estateErr={estateErr}
				onSelectTarget={setTargetId}
				onCompile={(id) => void compile(id)}
				onMigrate={(regen) => void runMigrate(regen)}
				onIncludeEstateChange={setIncludeEstate}
				onExecuteEstateChange={setExecuteEstate}
				onRunEstateTests={() => void runEstatePack()}
			/>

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
