import type {
	EstateTestsResp,
	ProblemDetails,
	TargetManifest,
} from "../api/openapi";

export interface EstateTestsControlsProps {
	targetId: string;
	selectedManifest: TargetManifest | null;
	includeEstateTests: boolean;
	executeEstateTests: boolean;
	busy: boolean;
	runDisabled?: boolean;
	estateResult: EstateTestsResp | null;
	estateProblem: ProblemDetails | null;
	onIncludeChange: (checked: boolean) => void;
	onExecuteChange: (checked: boolean) => void;
	onRunEstateTests: () => void;
}

function summarizeEstateRow(
	r: Record<string, unknown>,
	idx: number,
): { key: string; label: string; violations: number; detail: string | null } {
	const stmtIdx =
		typeof r.statement_index === "number" ? r.statement_index : idx;
	const cols = Array.isArray(r.columns) ? r.columns.map(String) : [];
	const rows = Array.isArray(r.rows) ? r.rows : [];
	const vi = cols.indexOf("violation_count");
	const ei = cols.indexOf("entity_name");
	const pi = cols.indexOf("port_row_count");

	if (vi >= 0) {
		let total = 0;
		const names: string[] = [];
		for (const row of rows) {
			if (!Array.isArray(row)) continue;
			const num = Number(row[vi] ?? 0);
			if (Number.isFinite(num) && num > 0) total += num;
			const nameCell = ei >= 0 ? row[ei] : vi !== 0 ? row[0] : null;
			if (
				typeof nameCell === "string" &&
				nameCell &&
				!names.includes(nameCell)
			) {
				names.push(nameCell);
			}
		}
		const label =
			names.length > 0
				? `Statement #${stmtIdx} · ${names.slice(0, 3).join(", ")}${names.length > 3 ? " …" : ""}`
				: `Statement #${stmtIdx} (${cols.join(", ") || "violation_count"})`;
		return { key: `stmt-${stmtIdx}`, label, violations: total, detail: null };
	}

	if (pi >= 0) {
		const countVal =
			rows.length > 0 && Array.isArray(rows[0]) ? Number(rows[0][pi] ?? 0) : 0;
		return {
			key: `stmt-${stmtIdx}`,
			label: `Statement #${stmtIdx} (${cols.join(", ")})`,
			violations: 0,
			detail: `port_row_count: ${Number.isFinite(countVal) ? countVal : 0}`,
		};
	}

	if ("violation_count" in r || "violations" in r) {
		const v = Number(r.violation_count ?? r.violations ?? 0);
		return {
			key: String(r.check ?? r.check_id ?? stmtIdx),
			label: String(r.check ?? r.check_id ?? r.sql ?? `Statement #${stmtIdx}`),
			violations: Number.isFinite(v) ? v : 0,
			detail: null,
		};
	}

	const fallbackCount =
		typeof r.row_count === "number" ? r.row_count : rows.length;
	return {
		key: `stmt-${stmtIdx}`,
		label: `Statement #${stmtIdx}${cols.length > 0 ? ` (${cols.join(", ")})` : ""}`,
		violations: Number.isFinite(fallbackCount) ? fallbackCount : 0,
		detail: null,
	};
}

export function EstateTestsControls({
	targetId,
	selectedManifest,
	includeEstateTests,
	executeEstateTests,
	busy,
	runDisabled = false,
	estateResult,
	estateProblem,
	onIncludeChange,
	onExecuteChange,
	onRunEstateTests,
}: EstateTestsControlsProps) {
	const packSha =
		estateResult?.estate_sql_pack_sha256 ??
		selectedManifest?.estate_sql_pack_sha256 ??
		null;
	const proofScope =
		estateResult?.proof_scope ?? selectedManifest?.proof_scope ?? null;

	return (
		<div className="card-subtle stack-sm" data-testid="estate-tests-controls">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<div className="row" style={{ flexWrap: "wrap", gap: 12 }}>
					<label className="radio-row text-sm">
						<input
							type="checkbox"
							checked={includeEstateTests}
							onChange={(e) => onIncludeChange(e.target.checked)}
						/>
						<span className="mono">include_estate_tests</span>
					</label>
					<label className="radio-row text-sm">
						<input
							type="checkbox"
							checked={executeEstateTests}
							disabled={targetId !== "duckdb_local"}
							onChange={(e) => {
								const next = e.target.checked;
								onExecuteChange(next);
								if (next && !includeEstateTests) onIncludeChange(true);
							}}
						/>
						<span className="mono">execute_estate_tests (duckdb_local)</span>
					</label>
				</div>
				<button
					type="button"
					className="btn btn-secondary btn-sm"
					disabled={busy || runDisabled}
					onClick={onRunEstateTests}
				>
					Run Estate Verification Pack
				</button>
			</div>

			{(packSha || proofScope) && (
				<div className="row text-xs mono" style={{ gap: 8, flexWrap: "wrap" }}>
					{proofScope && <span className="pill pill-sal">{proofScope}</span>}
					{packSha && (
						<span className="pill" title={packSha}>
							estate_sql_pack_sha256: {packSha.slice(0, 12)}…
						</span>
					)}
				</div>
			)}

			{estateProblem && (
				<div className="banner banner-danger text-sm" role="alert">
					<strong>
						{estateProblem.title}
						{estateProblem.error_code ? ` (${estateProblem.error_code})` : ""}:
					</strong>{" "}
					{estateProblem.detail}
				</div>
			)}

			{estateResult &&
				(() => {
					const files = estateResult.files ?? [];
					const results = estateResult.results ?? [];
					return (
						<div className="stack-xs">
							<div className="text-xs mono text-muted">
								Pack files: {files.join(", ") || "none"} · executed:{" "}
								{String(estateResult.executed)} · checks: {results.length}
							</div>
							{results.length > 0 && (
								<div className="table-scroll-region" style={{ maxHeight: 160 }}>
									<table className="responsive-table">
										<thead>
											<tr>
												<th>Check</th>
												<th>Violations</th>
											</tr>
										</thead>
										<tbody>
											{results.map((r, idx) => {
												const row = summarizeEstateRow(r, idx);
												return (
													<tr key={row.key}>
														<td className="mono text-xs">
															{row.label}
															{row.detail ? ` (${row.detail})` : ""}
														</td>
														<td className="mono text-xs">
															<span
																className={`pill ${row.violations > 0 ? "pill-err" : "pill-ok"}`}
															>
																{row.violations}{" "}
																{row.violations === 1
																	? "violation"
																	: "violations"}
															</span>
														</td>
													</tr>
												);
											})}
										</tbody>
									</table>
								</div>
							)}
						</div>
					);
				})()}
		</div>
	);
}
