import { useState } from "react";
import type {
	DbtSqlDialect,
	MountedContractSummaryResp,
	VaultEntityDetailResp,
} from "../api/openapi";
import { DIALECTS } from "../pages/step7Helpers";
import { MountedContractBadge } from "./MountedContractBadge";

type DetailTab = "overview" | "columns" | "sql" | "ir";

export interface VaultEntityDetailPanelProps {
	detail: VaultEntityDetailResp | null;
	mountedContract?: MountedContractSummaryResp | null;
	dialect: DbtSqlDialect;
	onDialectChange: (dialect: DbtSqlDialect) => void;
	onSelectEntity: (entityName: string) => void;
	onFocusInGraph?: (entityName: string) => void;
	onRunSampleProofFor?: (entityName: string) => void;
}

/** Right-hand entity inspector panel for Stage 3 Data Vault entities. */
export function VaultEntityDetailPanel({
	detail,
	mountedContract = null,
	dialect,
	onDialectChange,
	onSelectEntity,
	onFocusInGraph,
	onRunSampleProofFor,
}: VaultEntityDetailPanelProps) {
	const [detailTab, setDetailTab] = useState<DetailTab>("overview");

	return (
		<section className="panel stack-md">
			{detail ? (
				<>
					<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
						<div>
							<h2 className="h2-serif">{detail.summary.entity_name}</h2>
							<div className="mono text-xs text-muted">
								{detail.summary.zone} · {detail.summary.dv_role}
							</div>
							{(() => {
								const upId =
									detail.summary.upstream_project_id ??
									mountedContract?.upstream_project_id;
								const upWave =
									detail.summary.upstream_wave_number ??
									mountedContract?.upstream_wave_number;
								const mRole =
									detail.summary.mount_role ?? mountedContract?.mount_role;
								return upId && upWave != null ? (
									<div style={{ marginTop: 4 }}>
										<MountedContractBadge
											upstreamProjectId={upId}
											upstreamWaveNumber={upWave}
											mountRole={mRole}
										/>
									</div>
								) : null;
							})()}
						</div>
						<div className="row" style={{ gap: 6 }}>
							{onFocusInGraph && (
								<button
									type="button"
									className="btn btn-sm"
									onClick={() => onFocusInGraph(detail.summary.entity_name)}
								>
									Focus in Graph
								</button>
							)}
							{onRunSampleProofFor && (
								<button
									type="button"
									className="btn btn-sm"
									onClick={() =>
										onRunSampleProofFor(detail.summary.entity_name)
									}
								>
									Trace Sample Rows →
								</button>
							)}
						</div>
					</div>

					<div
						className="tab-strip"
						role="tablist"
						aria-label="Entity Inspector"
					>
						{(
							[
								["overview", "Why & Query Hint"],
								["columns", `Columns (${detail.columns.length})`],
								["sql", "Scoped SQL"],
								["ir", "IR JSON"],
							] as const
						).map(([id, label]) => (
							<button
								key={id}
								type="button"
								role="tab"
								aria-selected={detailTab === id}
								className="tab-btn"
								onClick={() => setDetailTab(id)}
							>
								{label}
							</button>
						))}
					</div>

					{detailTab === "overview" && (
						<div className="stack-sm">
							<p style={{ margin: 0 }}>{detail.why_plain_english}</p>
							<strong className="text-sm">Example Query</strong>
							<pre className="code-block mono">{detail.query_hint_sql}</pre>
							{detail.neighbor_entities.length > 0 && (
								<div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
									{detail.neighbor_entities.map((ne) => (
										<button
											key={ne}
											type="button"
											className="btn btn-sm mono"
											onClick={() => onSelectEntity(ne)}
										>
											{ne}
										</button>
									))}
								</div>
							)}
						</div>
					)}

					{detailTab === "columns" && (
						<div className="table-scroll-region">
							<table className="responsive-table">
								<thead>
									<tr>
										<th>Column</th>
										<th>SQL Type</th>
										<th>Role</th>
										<th>Flags</th>
									</tr>
								</thead>
								<tbody>
									{detail.columns.map((c) => (
										<tr key={c.col_name}>
											<td className="mono">{c.col_name}</td>
											<td className="mono">{c.sql_type}</td>
											<td className="mono">{c.role}</td>
											<td>
												{c.is_pii ? "PII " : ""}
												{c.nullable ? "NULL" : "NOT NULL"}
											</td>
										</tr>
									))}
								</tbody>
							</table>
						</div>
					)}

					{detailTab === "sql" && (
						<div className="stack-sm">
							<div className="row-between">
								<span className="text-sm text-muted">Target SQL Dialect</span>
								<select
									className="select mono"
									style={{ maxWidth: 160 }}
									aria-label="Entity DDL SQL dialect"
									value={dialect}
									onChange={(e) =>
										onDialectChange(e.target.value as DbtSqlDialect)
									}
								>
									{DIALECTS.map((d) => (
										<option key={d} value={d}>
											{d}
										</option>
									))}
								</select>
							</div>
							<pre className="code-block mono">{detail.scoped_ddl}</pre>
							{detail.scoped_dml && (
								<pre className="code-block mono">{detail.scoped_dml}</pre>
							)}
						</div>
					)}

					{detailTab === "ir" && (
						<pre className="code-block mono">
							{JSON.stringify(detail.scoped_ir_json, null, 2)}
						</pre>
					)}
				</>
			) : (
				<p className="text-sm text-muted">
					Select any Vault entity to inspect its purpose, SQL query hint,
					columns, 8-dialect DDL, and IR JSON.
				</p>
			)}
		</section>
	);
}
