import type React from "react";
import { STAGES } from "../data/stage-reasoning-data";

export function StageReasoningExplorer(): React.JSX.Element {
	return (
		<section
			id="stage-reasoning-explorer"
			className="stage-explorer"
			aria-label="Interactive Multi-Stage Reasoning Explorer"
		>
			<div className="stage-explorer-head">
				<p className="eyebrow" style={{ marginBottom: "0.25rem" }}>
					Interactive Stage Walkthrough
				</p>
				<h2 className="stage-explorer-title">
					Inspect how each reasoning layer handles our running dataset
				</h2>
				<p className="stage-explorer-sub">
					Select any stage to see its reasoning strategy, why the rule lives
					here instead of earlier or later, and the exact before/after trace.
				</p>
			</div>

			<div role="tablist" aria-label="Open-DV Reasoning Stages">
				{STAGES.map((stage, i) => (
					<button
						key={stage.id}
						type="button"
						role="tab"
						id={`stage-tab-${stage.id}`}
						aria-selected={i === 0 ? "true" : "false"}
						aria-controls={`stage-panel-${stage.id}`}
						data-tab-target={`stage-panel-${stage.id}`}
						tabIndex={i === 0 ? 0 : -1}
					>
						{stage.tabLabel}
					</button>
				))}
			</div>

			<div className="tab-panels">
				{STAGES.map((stage, i) => (
					<div
						key={stage.id}
						role="tabpanel"
						id={`stage-panel-${stage.id}`}
						aria-labelledby={`stage-tab-${stage.id}`}
						className="tab-panel"
						hidden={i !== 0}
						tabIndex={i === 0 ? 0 : undefined}
					>
						<div className="tab-panel-card stage-panel-card">
							<div className="stage-panel-top">
								<h3 className="stage-panel-heading">{stage.heading}</h3>
								<span
									className={`stage-mode-pill stage-mode-pill--${stage.modeTone}`}
								>
									{stage.modeLabel}
								</span>
							</div>

							<div className="stage-rule-row">
								{stage.rules.map((r) => (
									<span key={r} className="stage-rule-chip">
										{r}
									</span>
								))}
							</div>

							<p className="stage-panel-summary">{stage.whatHappens}</p>

							<div className="stage-why-grid">
								<div className="stage-why-card">
									<h4>Why at this stage?</h4>
									<p>{stage.whyHere}</p>
								</div>
								<div className="stage-why-card stage-why-card--warn">
									<h4>What breaks if moved?</h4>
									<p>{stage.whyNotElsewhere}</p>
								</div>
							</div>

							<div className="stage-trace-wrap">
								<table className="stage-trace-table">
									<thead>
										<tr>
											<th>Running Dataset Signal</th>
											<th>Input State</th>
											<th>Stage Outcome</th>
										</tr>
									</thead>
									<tbody>
										{stage.traceRows.map((row) => (
											<tr key={row.signal}>
												<td>
													<code className="mono">{row.signal}</code>
												</td>
												<td>{row.before}</td>
												<td>{row.after}</td>
											</tr>
										))}
									</tbody>
								</table>
							</div>

							<p className="stage-source-line">
								<strong>Modules:</strong>{" "}
								{stage.sourceModules.map((mod, idx) => (
									<span key={mod}>
										{idx > 0 ? " · " : ""}
										<code className="mono">{mod}</code>
									</span>
								))}
							</p>
						</div>
					</div>
				))}
			</div>
		</section>
	);
}
