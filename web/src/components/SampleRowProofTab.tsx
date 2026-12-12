import { useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { ProblemDetails, SampleProofResp } from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { TermHint } from "./TermHint";

export interface SampleRowProofTabProps {
	projectId: string;
	defaultFocusEntity?: string | null;
}

export function SampleRowProofTab({
	projectId,
	defaultFocusEntity = "",
}: SampleRowProofTabProps) {
	const setLatestFreshness = useProjectStore((s) => s.setLatestFreshness);
	const announce = useProjectStore((s) => s.announce);

	const [scopeType, setScopeType] = useState<"entity" | "cluster">("entity");
	const [focusEntity, setFocusEntity] = useState(defaultFocusEntity ?? "");
	const [cluster, setCluster] = useState("");
	const [sampleDataMode, setSampleDataMode] = useState<
		"real_masked" | "synthetic"
	>("real_masked");
	const [busy, setBusy] = useState(false);
	const [proof, setProof] = useState<SampleProofResp | null>(null);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	const executeProof = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!projectId || busy) return;
		setBusy(true);
		setProblem(null);
		try {
			const res = await api.runSampleProof(projectId, {
				scope_type: scopeType,
				focus_entity:
					scopeType === "entity" ? focusEntity.trim() || null : null,
				cluster: scopeType === "cluster" ? cluster.trim() || null : null,
				sample_data_mode: sampleDataMode,
				max_rows_per_table: 15,
				max_tables: 20,
			});
			setProof(res);
			setLatestFreshness(res.freshness);
			announce(
				"polite",
				`Sample proof ${res.cache_status} (${res.elapsed_ms}ms).`,
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	return (
		<div className="stack-md">
			<form className="panel stack-sm" onSubmit={(e) => void executeProof(e)}>
				<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
					<h2 className="h2-serif term-label">
						Bounded :memory: DuckDB Sample-Row Proof
						<TermHint term="sample_row_proof" />
					</h2>
					<div className="row">
						<select
							className="select"
							style={{ maxWidth: 130 }}
							aria-label="Proof scope type"
							value={scopeType}
							onChange={(e) =>
								setScopeType(e.target.value as "entity" | "cluster")
							}
						>
							<option value="entity">By Entity</option>
							<option value="cluster">By Cluster</option>
						</select>
						{scopeType === "entity" ? (
							<input
								className="input mono"
								style={{ maxWidth: 200 }}
								aria-label="Focus entity name"
								placeholder="Entity (blank = default Z4 mart)"
								value={focusEntity}
								onChange={(e) => setFocusEntity(e.target.value)}
							/>
						) : (
							<input
								className="input mono"
								style={{ maxWidth: 200 }}
								aria-label="Cluster ID"
								placeholder="Cluster ID..."
								value={cluster}
								onChange={(e) => setCluster(e.target.value)}
							/>
						)}
						<select
							className="select"
							style={{ maxWidth: 160 }}
							aria-label="Sample data mode"
							value={sampleDataMode}
							onChange={(e) =>
								setSampleDataMode(e.target.value as "real_masked" | "synthetic")
							}
						>
							<option value="real_masked">Masked Real Source</option>
							<option value="synthetic">Synthetic Edge Data</option>
						</select>
						<button
							type="submit"
							className="btn btn-primary btn-sm"
							disabled={busy}
						>
							{busy ? "Tracing..." : "Run Sample-Row Proof"}
						</button>
					</div>
				</div>
				<p className="text-xs text-muted term-label" style={{ margin: 0 }}>
					<span>
						Isolated 128 MB :memory: DuckDB slice (≤ 20 tables, ≤ 15 rows/table,
						10s timeout). Shows -1 Unknown / -2 Error Zero-Keys, Ghost seeds,
						and &lt;MASKED_PII&gt;.
					</span>
					<TermHint term="zero_keys_and_ghosts" />
				</p>
			</form>

			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			{proof && (
				<div className="stack-md">
					<div
						className="card-subtle row-between"
						style={{ flexWrap: "wrap", gap: 8 }}
					>
						<div className="row">
							<span className="pill pill-sal">{proof.badge_label}</span>
							<span className="pill mono">{proof.cache_status}</span>
							<span className="pill mono">{proof.elapsed_ms} ms</span>
						</div>
						{proof.truncated_neighbors.length > 0 && (
							<span className="pill pill-warn">
								Truncated neighbors: {proof.truncated_neighbors.join(", ")}
							</span>
						)}
					</div>

					{proof.tables.map((tbl) => (
						<section key={tbl.entity_name} className="panel stack-xs">
							<div className="row-between">
								<strong className="mono">
									{tbl.zone} · {tbl.entity_name}
								</strong>
								{tbl.masked_cols && tbl.masked_cols.length > 0 && (
									<span className="pill pill-pii">
										Masked: {tbl.masked_cols.join(", ")}
									</span>
								)}
							</div>
							<div className="table-scroll-region">
								<table className="responsive-table">
									<thead>
										<tr>
											<th>Kind</th>
											{tbl.columns.map((c) => (
												<th key={c} className="mono">
													{c}
												</th>
											))}
										</tr>
									</thead>
									<tbody>
										{(() => {
											const seenRows = new Map<string, number>();
											return tbl.rows.map((row, idx) => {
												const ann =
													tbl.row_annotations?.[String(idx)] ?? "NORMAL";
												const rowSig = tbl.columns
													.map((col) => String(row[col] ?? ""))
													.join("|");
												const occ = (seenRows.get(rowSig) ?? 0) + 1;
												seenRows.set(rowSig, occ);
												return (
													<tr key={`${tbl.entity_name}-${rowSig}#${occ}`}>
														<td>
															<span
																className={`pill ${ann === "NORMAL" ? "" : "pill-warn"}`}
															>
																{ann}
															</span>
														</td>
														{tbl.columns.map((col) => (
															<td key={col} className="mono">
																{String(row[col] ?? "NULL")}
															</td>
														))}
													</tr>
												);
											});
										})()}
									</tbody>
								</table>
							</div>
						</section>
					))}
				</div>
			)}
		</div>
	);
}
