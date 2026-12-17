import type React from "react";

interface PillarReading {
	readonly id: string;
	readonly name: string;
	readonly weight: string;
	readonly beforeScore: number;
	readonly afterScore: number;
	readonly note: string;
}

const PILLARS: readonly PillarReading[] = [
	{
		id: "purity",
		name: "Structural Purity",
		weight: "25%",
		beforeScore: 86,
		afterScore: 95,
		note: "Hub/Link closure & zero descriptive Hub attributes",
	},
	{
		id: "evolution",
		name: "Evolution Resilience",
		weight: "25%",
		beforeScore: 68,
		afterScore: 92,
		note: "Same-As Link effectivity & non-breaking field widening",
	},
	{
		id: "audit",
		name: "Auditability",
		weight: "15%",
		beforeScore: 88,
		afterScore: 96,
		note: "100% column accountability & SHA-256 PDF policy lineage",
	},
	{
		id: "privacy",
		name: "Volatility & Privacy",
		weight: "15%",
		beforeScore: 94,
		afterScore: 96,
		note: "Mandatory sat_*_pii quarantine & churn splitting",
	},
	{
		id: "temporal",
		name: "Temporal & Query",
		weight: "10%",
		beforeScore: 82,
		afterScore: 91,
		note: "Bi-temporal applied_dts & Zone-3 Point-in-Time readiness",
	},
	{
		id: "verify",
		name: "Verification Depth",
		weight: "10%",
		beforeScore: 78,
		afterScore: 95,
		note: "Static V1–V6b gates, DuckDB 2x proofs & anchored Horizon V8",
	},
];

function ScoreStatePanel({
	mode,
	id,
	labelledBy,
	hidden,
}: {
	readonly mode: "before" | "after";
	readonly id: string;
	readonly labelledBy: string;
	readonly hidden: boolean;
}): React.JSX.Element {
	const isAfter = mode === "after";
	const score = isAfter ? 94 : 74;
	const grade = isAfter ? "Grade A" : "Grade C (Capped)";
	return (
		<div
			id={id}
			role="tabpanel"
			aria-labelledby={labelledBy}
			hidden={hidden}
			tabIndex={!hidden ? 0 : undefined}
		>
			<div className="grid-2">
				<article
					className={`card compare-card ${isAfter ? "compare-card-proven" : "compare-card-risk"}`}
				>
					<div
						style={{
							display: "flex",
							alignItems: "center",
							justifyContent: "space-between",
							gap: "0.75rem",
							flexWrap: "wrap",
						}}
					>
						<span className={`badge ${isAfter ? "badge-teal" : "badge-gold"}`}>
							{isAfter
								? "After PatchSimulator · Verified"
								: "Before Auto-Steer · Blocker Cap"}
						</span>
						<strong className="mono-code" style={{ fontSize: "1.05rem" }}>
							{score} / 100 · {grade}
						</strong>
					</div>
					<p style={{ margin: 0, lineHeight: 1.6 }}>
						{isAfter
							? "Running deterministic Bucket-A fixes clears the active blocker cap (BLOCKER_CAP = 74.0), attaches effectivity tracking to Same-As Links, and widens financial amounts safely."
							: "Any unwaived V1–V6 blocker caps overall_score at BLOCKER_CAP = 74.0 (Grade C) so partial or risky schemas cannot fake an A before Wave Seal."}
					</p>
					<div style={{ display: "grid", gap: "0.65rem" }}>
						{isAfter ? (
							<>
								<div className="trap-item">
									<strong>
										Eliminate manual Same-As join gaps across acquisitions (+12
										pts)
									</strong>
									<p>
										Attaches Zone-3 effectivity history (<code>esat_sal_*</code>
										) to cross-system links (<code>CON-LNK-004</code>).
									</p>
								</div>
								<div className="trap-item">
									<strong>
										Prevent future decimal precision overflow on financial
										amounts (+8 pts)
									</strong>
									<p>
										Widens unlocked monetary numerics cleanly before sealing (
										<code>CON-TYP-001</code>).
									</p>
								</div>
							</>
						) : (
							<>
								<div className="trap-item">
									<strong>Active Lock-In Risk: Manual Same-As join gaps</strong>
									<p>
										Crosswalk link lacks historical effectivity windows (
										<code>CON-LNK-004</code> · Evolution pillar).
									</p>
								</div>
								<div className="trap-item">
									<strong>Active Release Guard: Narrow numeric types</strong>
									<p>
										Fixed narrow decimals risk future rounding/overflow failures
										once sealed (<code>CON-TYP-001</code>).
									</p>
								</div>
							</>
						)}
					</div>
					<code className="trace-line">
						uv run opendv --json score simulate --project am_demo
					</code>
				</article>

				<article className="card">
					<h3 style={{ margin: "0 0 0.75rem", fontSize: "1.05rem" }}>
						6-Pillar Normalized Breakdown
					</h3>
					<div className="score-pillar-list">
						{PILLARS.map((p) => {
							const val = isAfter ? p.afterScore : p.beforeScore;
							return (
								<div key={p.id} className="score-pillar-row">
									<div
										style={{
											display: "flex",
											justifyContent: "space-between",
											fontSize: "0.88rem",
											gap: "0.5rem",
										}}
									>
										<span>
											<strong>{p.name}</strong>{" "}
											<span style={{ color: "var(--ink-muted)" }}>
												({p.weight})
											</span>
										</span>
										<strong className="mono-code">{val}%</strong>
									</div>
									<div className="score-bar-track" aria-hidden="true">
										<div
											className={`score-bar-fill ${isAfter ? "score-bar-fill-after" : ""}`}
											style={{ width: `${val}%` }}
										/>
									</div>
									<div
										style={{
											fontSize: "0.8rem",
											color: "var(--ink-muted)",
										}}
									>
										{p.note}
									</div>
								</div>
							);
						})}
					</div>
				</article>
			</div>
		</div>
	);
}

export function ScoreSimulatorSection(): React.JSX.Element {
	return (
		<section id="score-simulator" className="band band-soft">
			<div className="wrap">
				<div className="section-head">
					<div className="section-head-copy">
						<p className="eyebrow">Interactive Governance Preview · v2.3.0</p>
						<h2>6-Pillar Model Quality Score &amp; PatchSimulator</h2>
						<p className="prose">
							Illustrative governance simulation grounded in v2.3.0 scoring
							rules: compare a model capped by an unwaived blocker against the
							post-<code>PatchSimulator</code> score recovered before sealing
							Wave 1.
						</p>
					</div>
				</div>

				<div
					role="tablist"
					aria-label="Model quality score simulation"
					className="dia-ctrl-group"
					style={{ marginBlockEnd: "1.25rem" }}
				>
					<button
						id="score-tab-before"
						type="button"
						role="tab"
						className="dia-ctrl-btn"
						data-tab-target="score-panel-before"
						aria-selected="true"
						tabIndex={0}
					>
						Before Auto-Steer (74 / Grade C)
					</button>
					<button
						id="score-tab-after"
						type="button"
						role="tab"
						className="dia-ctrl-btn"
						data-tab-target="score-panel-after"
						aria-selected="false"
						tabIndex={-1}
					>
						After PatchSimulator (94 / Grade A)
					</button>
				</div>

				<ScoreStatePanel
					mode="before"
					id="score-panel-before"
					labelledBy="score-tab-before"
					hidden={false}
				/>
				<ScoreStatePanel
					mode="after"
					id="score-panel-after"
					labelledBy="score-tab-after"
					hidden={true}
				/>
			</div>
		</section>
	);
}
