import type React from "react";

interface RiskScenario {
	readonly id: string;
	readonly tabLabel: string;
	readonly riskTitle: string;
	readonly riskSummary: string;
	readonly riskReceipt: string;
	readonly provenTitle: string;
	readonly provenSummary: string;
	readonly provenReceipt: string;
}

const SCENARIOS: readonly RiskScenario[] = [
	{
		id: "collision",
		tabLabel: "1. Silent Key Collision",
		riskTitle: "Blind join merges two unrelated entities",
		riskSummary:
			"Prompted straight from column headers, SQL joins sec_13f_holdings.cik (asset manager 0001067983, Berkshire Hathaway) onto sec_security_master.cik (issuer 0000320193, Apple Inc.) even though true value overlap is 0.00.",
		riskReceipt:
			"SELECT * FROM 13f JOIN master ON 13f.cik = master.cik -- 0.00 overlap, silent corruption",
		provenTitle: "Clarification Hold + BKCC key isolation",
		provenSummary:
			"Empirical overlap checks catch the 0.00 match, pause for steward sign-off before SQL exists, and prepend Business Key Collision Codes (BKCC) inside Algorithm A.5 hash recipes.",
		provenReceipt:
			"7:SEC_13F||10:0001067983 -> hub_filer | 6:GLOBAL||9:037833100 -> hub_issuer",
	},
	{
		id: "update",
		tabLabel: "2. Destructive Update",
		riskTitle: "In-place UPDATE erases audited balances",
		riskSummary:
			"When a November restatement updates an October fund close from $216.28 to $245.00, mutable staging tables overwrite the prior figure—leaving auditors unable to reconstruct what investors saw on October 20.",
		riskReceipt:
			"UPDATE holdings SET nav_per_share = 245.00 WHERE as_of_date = '2026-10-20'; -- $216.28 lost",
		provenTitle: "Insert-only bi-temporal Satellite history",
		provenSummary:
			"Raw Satellites disallow UPDATE/DELETE (INV-05). Both the initial October close and the November restatement remain queryable by as_of_date and applied_dts.",
		provenReceipt:
			"sat_fund_nav: (2026-10-20, 216.28, INITIAL_CLOSE) & (2026-11-20, 245.00, RESTATEMENT)",
	},
	{
		id: "pii",
		tabLabel: "3. Customer PII Leakage",
		riskTitle: "Contact emails leak into cloud prompts & BI views",
		riskSummary:
			"Copying sample rows straight into an LLM prompt or bundling stewardship_officer_email inside analytical Satellites exposes protected personal data across dashboards and downstream exports.",
		riskReceipt:
			"CREATE VIEW vw_holdings AS SELECT ..., stewardship_officer_email FROM sat_proxy; -- PII exposed",
		provenTitle: "Pre-masked prompts + mandatory sat_*_pii split",
		provenSummary:
			"Nine local recognizers mask emails to <MASKED_PII> before any prompt, while non-waivable V1b/V6b gates isolate PII into sat_proxy_ballot_pii blocked from Z3/Z4 marts.",
		provenReceipt:
			"sat_proxy_ballot_pii isolated | PII rows verified in Z3/Z4 Information Mart = 0",
	},
];

export function RiskCompareSection(): React.JSX.Element {
	return (
		<section id="risk-compare" className="band">
			<div className="wrap">
				<div className="section-head">
					<div className="section-head-copy">
						<p className="eyebrow">Interactive Risk Comparison</p>
						<h2>
							Prompt-to-SQL failure vs. <em>Open-DV</em> verified blueprint
						</h2>
						<p className="prose">
							Switch between three everyday warehouse hazards observed on real{" "}
							<code>public_am</code> filings to compare naive AI SQL against
							deterministic Open-DV safeguards.
						</p>
					</div>
				</div>

				<div
					role="tablist"
					aria-label="Warehouse risk scenarios"
					className="dia-ctrl-group"
					style={{ marginBlockEnd: "1.25rem" }}
				>
					{SCENARIOS.map((sc, i) => (
						<button
							key={sc.id}
							id={`risk-tab-${sc.id}`}
							type="button"
							role="tab"
							className="dia-ctrl-btn"
							data-tab-target={`risk-panel-${sc.id}`}
							aria-selected={i === 0 ? "true" : "false"}
							tabIndex={i === 0 ? 0 : -1}
						>
							{sc.tabLabel}
						</button>
					))}
				</div>

				{SCENARIOS.map((sc, i) => (
					<div
						key={sc.id}
						id={`risk-panel-${sc.id}`}
						role="tabpanel"
						aria-labelledby={`risk-tab-${sc.id}`}
						hidden={i !== 0}
						tabIndex={i === 0 ? 0 : undefined}
					>
						<div className="grid-2">
							<article className="card compare-card compare-card-risk">
								<div>
									<span className="badge badge-danger">
										Unguarded Prompt-to-SQL
									</span>
								</div>
								<h3 style={{ margin: 0 }}>{sc.riskTitle}</h3>
								<p style={{ margin: 0, lineHeight: 1.62 }}>{sc.riskSummary}</p>
								<code className="trace-line">{sc.riskReceipt}</code>
							</article>

							<article className="card compare-card compare-card-proven">
								<div>
									<span className="badge badge-teal">
										Open-DV Verified Blueprint
									</span>
								</div>
								<h3 style={{ margin: 0 }}>{sc.provenTitle}</h3>
								<p style={{ margin: 0, lineHeight: 1.62 }}>
									{sc.provenSummary}
								</p>
								<code className="trace-line">{sc.provenReceipt}</code>
							</article>
						</div>
					</div>
				))}
			</div>
		</section>
	);
}
