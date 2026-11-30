import type { DbtSqlDialect, SqlQueryResult } from "../api/openapi";

export const DIALECTS: readonly DbtSqlDialect[] = [
	"duckdb",
	"databricks",
	"snowflake",
	"postgres",
	"bigquery",
	"tsql",
	"redshift",
	"clickhouse",
];

/** Stable React keys for query rows, disambiguating duplicate rows by ordinal. */
export function keyQueryRows(queryRes: SqlQueryResult | null) {
	if (!queryRes) return [];
	const seen = new Map<string, number>();
	return queryRes.rows.map((row) => {
		const sig = row.map(String).join("\0");
		const n = (seen.get(sig) ?? 0) + 1;
		seen.set(sig, n);
		return {
			key: `${sig}#${n}`,
			cells: queryRes.columns.map((col, i) => ({
				col,
				text: row[i] === null ? "NULL" : String(row[i]),
			})),
		};
	});
}
