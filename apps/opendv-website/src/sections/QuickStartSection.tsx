import type React from "react";
import { LOCAL_GUARANTEES, QUICKSTART_MODES } from "../data/site-data";

export function QuickStartSection(): React.JSX.Element {
	return (
		<section id="quick-start" className="band">
			<div className="wrap">
				<div className="section-head">
					<div className="section-head-copy">
						<p className="eyebrow">Four Progressive Adoption Paths</p>
						<h2>Four ways to run Open-DV on your own machine</h2>
						<p className="prose">
							Launch the 4-stage Web Workbench, script multi-wave projects in
							CLI/CI, connect agents over stdio MCP, or export standalone
							modeling skills.
						</p>
					</div>
				</div>

				<div className="card" data-tabs-group="quickstart">
					<div
						className="dia-ctrl-group"
						role="tablist"
						aria-label="Quick Start execution modes"
					>
						{QUICKSTART_MODES.map((m, idx) => (
							<button
								key={m.id}
								type="button"
								role="tab"
								id={`qs-tab-${m.id}`}
								className="dia-ctrl-btn"
								data-tab-target={`qs-panel-${m.id}`}
								aria-controls={`qs-panel-${m.id}`}
								aria-selected={idx === 0 ? "true" : "false"}
								tabIndex={idx === 0 ? 0 : -1}
							>
								{m.label}
							</button>
						))}
					</div>

					{QUICKSTART_MODES.map((m, idx) => (
						<div
							key={m.id}
							id={`qs-panel-${m.id}`}
							role="tabpanel"
							aria-labelledby={`qs-tab-${m.id}`}
							hidden={idx !== 0}
							tabIndex={idx === 0 ? 0 : undefined}
							style={{ marginBlockStart: "0.9rem" }}
						>
							<p>{m.summary}</p>
							<div style={{ display: "grid", gap: "0.5rem" }}>
								{m.commands.map((cmd) => (
									<div key={cmd} className="cmd-box">
										<code>{cmd}</code>
										<button
											type="button"
											className="copy-btn"
											data-copy-text={cmd}
										>
											Copy
										</button>
									</div>
								))}
							</div>
							{m.starterPrompts && m.starterPrompts.length > 0 && (
								<div style={{ marginBlockStart: "1rem" }}>
									<p
										style={{
											marginBlock: "0 0.5rem",
											fontWeight: 600,
											fontSize: "0.9rem",
										}}
									>
										Try asking your agent
									</p>
									<div style={{ display: "grid", gap: "0.5rem" }}>
										{m.starterPrompts.map((prompt) => (
											<div
												key={prompt}
												className="cmd-box"
												data-starter-prompt="true"
											>
												<span
													style={{
														whiteSpace: "normal",
														overflowWrap: "anywhere",
														fontFamily: "var(--font-sans)",
													}}
												>
													{prompt}
												</span>
												<button
													type="button"
													className="copy-btn"
													data-copy-text={prompt}
												>
													Copy
												</button>
											</div>
										))}
									</div>
								</div>
							)}
						</div>
					))}
				</div>

				<div className="grid-3" style={{ marginBlockStart: "1.5rem" }}>
					{LOCAL_GUARANTEES.map((g) => (
						<article key={g.id} className="card-subtle">
							<h3>{g.title}</h3>
							<p style={{ margin: 0 }}>{g.detail}</p>
						</article>
					))}
				</div>
			</div>
		</section>
	);
}
