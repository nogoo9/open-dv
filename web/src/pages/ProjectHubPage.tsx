import { useEffect, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { ProblemDetails, WaveRecord } from "../api/openapi";
import {
	MountedContractBadge,
	UpstreamWaveBanner,
} from "../components/MountedContractBadge";
import { TermHint } from "../components/TermHint";
import { useProjectStore } from "../store/projectStore";

export function ProjectHubPage() {
	const proj = useProjectStore((s) => s.activeProject);
	const sources = useProjectStore((s) => s.sources);
	const vaultStatus = useProjectStore((s) => s.vaultStatus);
	const latestFreshness = useProjectStore((s) => s.latestFreshness);
	const glossaryState = useProjectStore((s) => s.glossaryState);
	const mountedContracts = useProjectStore((s) => s.mountedContracts);
	const refreshMountedContracts = useProjectStore(
		(s) => s.refreshMountedContracts,
	);
	const upgradeMountedContractAction = useProjectStore(
		(s) => s.upgradeMountedContractAction,
	);
	const navigate = useProjectStore((s) => s.navigate);

	const [waves, setWaves] = useState<WaveRecord[]>([]);
	const [mountBusy, setMountBusy] = useState(false);
	const [mountProblem, setMountProblem] = useState<ProblemDetails | null>(null);

	const pid = proj?.project_id ?? "";
	const pidRef = useRef(pid);
	pidRef.current = pid;
	const isBrandNewEmpty =
		Boolean(proj) &&
		sources.length === 0 &&
		(proj?.source_count ?? 0) === 0 &&
		!proj?.active_ontology_rev_id &&
		!proj?.active_vault_ir_rev_id &&
		!proj?.latest_sealed_wave_id;

	useEffect(() => {
		if (pid && isBrandNewEmpty) {
			navigate(`/projects/${encodeURIComponent(pid)}/setup`, {
				replace: true,
				bypassDirtyGuard: true,
			});
		}
	}, [pid, isBrandNewEmpty, navigate]);

	useEffect(() => {
		setWaves([]);
		setMountProblem(null);
		setMountBusy(false);
		if (!pid) return;
		const ac = new AbortController();
		void api
			.listWaves(pid, ac.signal)
			.then((w) => {
				if (!ac.signal.aborted && pidRef.current === pid) setWaves(w);
			})
			.catch(() => {
				if (!ac.signal.aborted && pidRef.current === pid) setWaves([]);
			});
		void refreshMountedContracts(pid, ac.signal);
		return () => ac.abort();
	}, [pid, refreshMountedContracts]);

	const handleUpgradeMount = async (entityName?: string) => {
		if (!pid || mountBusy) return;
		const reqPid = pid;
		setMountBusy(true);
		setMountProblem(null);
		try {
			await upgradeMountedContractAction(
				reqPid,
				entityName ? { entity_name: entityName } : {},
			);
		} catch (err) {
			if (pidRef.current === reqPid) setMountProblem(parseProblemDetails(err));
		} finally {
			if (pidRef.current === reqPid) setMountBusy(false);
		}
	};

	if (!proj) {
		return <p className="text-muted">Loading project hub...</p>;
	}

	const enc = encodeURIComponent(proj.project_id);
	const freshness = vaultStatus?.freshness ?? latestFreshness;
	const stale = freshness?.is_stale ?? false;

	return (
		<div className="stack-lg">
			<section
				className="card-cream row-between"
				style={{ flexWrap: "wrap", gap: 12 }}
			>
				<div className="stack-xs">
					<h1 className="h1-serif">Project Hub · {proj.project_id}</h1>
					<div className="row text-sm text-muted">
						<span>Domain: {proj.domain_namespace}</span>
						<span>·</span>
						<span>Mode: {proj.settings_snapshot.domain_mode}</span>
						<span>·</span>
						<span className="term-label mono">
							Open Wave: {proj.open_wave_id ?? "None (all sealed)"}
							<TermHint term="wave" />
						</span>
						<span>·</span>
						<span className="mono">
							Latest Sealed: {proj.latest_sealed_wave_id ?? "None"}
						</span>
					</div>
				</div>
				<div className="row">
					<span className={`pill ${stale ? "pill-warn" : "pill-ok"}`}>
						{freshness
							? stale
								? `Stale (${(freshness.stale_reasons ?? []).join(", ") || "drift"})`
								: "Fresh"
							: "Pre-Vault"}
					</span>
					{stale && <TermHint term="stale_wave" />}
					<button
						type="button"
						className="btn btn-primary btn-sm"
						onClick={() => navigate(`/projects/${enc}/setup`)}
					>
						+ Attach New Source (Wave N+1)
					</button>
				</div>
			</section>

			{mountProblem && (
				<div className="banner banner-danger" role="alert">
					{mountProblem.detail}
				</div>
			)}

			<UpstreamWaveBanner
				mounts={mountedContracts}
				busy={mountBusy}
				onUpgrade={(ent) => void handleUpgradeMount(ent)}
			/>

			{mountedContracts.length > 0 && (
				<section className="panel stack-sm" aria-label="Mounted Contracts">
					<div className="row-between">
						<h2 className="h2-serif">
							Mounted Upstream Contracts ({mountedContracts.length})
						</h2>
					</div>
					<div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
						{mountedContracts.map((mc) => (
							<div
								key={`${mc.upstream_project_id}:${mc.entity_name}`}
								className="row"
								style={{ gap: 6 }}
							>
								<span className="mono text-sm">{mc.entity_name}</span>
								<MountedContractBadge
									upstreamProjectId={mc.upstream_project_id}
									upstreamWaveNumber={mc.upstream_wave_number}
									mountRole={mc.mount_role}
								/>
							</div>
						))}
					</div>
				</section>
			)}

			<section className="grid-2">
				<article className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif">1. Setup & Data</h2>
						<span className="pill">
							{proj.source_count} sources · {proj.table_count} tables
						</span>
					</div>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Manage harness readiness, business context hints, 10k-table catalog
						previews, and PDF scan consent.
					</p>
					<div>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => navigate(`/projects/${enc}/setup`)}
						>
							Open Setup & Data →
						</button>
					</div>
				</article>

				<article className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif">2. Business Concepts</h2>
						<span className="term-label">
							<span className="pill mono">
								Ont: {proj.active_ontology_rev_id ?? "Genesis"}
							</span>
							<TermHint term="ontology" />
						</span>
					</div>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Inspect Graph A concepts, citation spans, extracted evidence, and{" "}
						Glossary ({glossaryState?.status ?? "UNCHECKED"}).
					</p>
					<div>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => navigate(`/projects/${enc}/concepts`)}
						>
							Review Concepts →
						</button>
					</div>
				</article>

				<article className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif term-label">
							3. Vault Model &amp; Proof
							<TermHint term="vault_ir" />
						</h2>
						<span className={`pill ${stale ? "pill-warn" : "pill-sal"}`}>
							{vaultStatus?.certification_status ??
								(proj.active_vault_ir_rev_id ? "Ready" : "Not Built")}
						</span>
					</div>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Explore Z0–Z4 entities, V1–V6b scorecard, model score, lock-in
						constraints, and bounded <code>:memory:</code> DuckDB Sample-Row
						Proofs.
					</p>
					<div>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => navigate(`/projects/${enc}/vault?tab=model`)}
						>
							Inspect Vault →
						</button>
					</div>
				</article>

				<article className="panel stack-sm">
					<div className="row-between">
						<h2 className="h2-serif">4. Compile & Export</h2>
						<span className="pill">11 Targets · .opendv.zip</span>
					</div>
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Emit multi-dialect SQL/dbt, test Local DuckDB queries, and seal
						immutable release waves.
					</p>
					<div>
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => navigate(`/projects/${enc}/export`)}
						>
							Compile & Seal →
						</button>
					</div>
				</article>
			</section>

			<section className="panel stack-sm">
				<div className="row-between">
					<h2 className="h2-serif term-label">
						Release Waves ({waves.length})
						<TermHint term="wave" />
					</h2>
					{vaultStatus && (vaultStatus.waived_rules?.length ?? 0) > 0 && (
						<span className="pill pill-warn">
							{vaultStatus.waived_rules?.length} waived anti-patterns
						</span>
					)}
				</div>
				{waves.length === 0 ? (
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						No wave history loaded yet.
					</p>
				) : (
					<div className="table-scroll-region">
						<table className="responsive-table">
							<thead>
								<tr>
									<th>Wave</th>
									<th>Status</th>
									<th>Certification</th>
									<th>Ontology</th>
									<th>Vault IR</th>
								</tr>
							</thead>
							<tbody>
								{waves.map((w) => (
									<tr key={w.wave_id}>
										<td className="mono">{w.wave_id}</td>
										<td>
											<span
												className={`pill ${w.status === "SEALED" ? "pill-sal" : "pill-ok"}`}
											>
												{w.status}
											</span>
										</td>
										<td className="mono">{w.certification_status ?? "—"}</td>
										<td className="mono">{w.ontology_rev_id ?? "—"}</td>
										<td className="mono">{w.active_vault_ir_rev_id ?? "—"}</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
				)}
			</section>
		</div>
	);
}
