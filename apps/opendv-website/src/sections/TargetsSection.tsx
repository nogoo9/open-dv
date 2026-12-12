import type React from "react";
import { DIALECT_SQL_TABS, STORAGE_TARGETS } from "../data/site-data";

export function TargetsSection(): React.JSX.Element {
	return (
		<section id="targets" className="band band-soft">
			<div className="wrap">
				<div className="section-head">
					<div className="section-head-copy">
						<p className="eyebrow">11 Compilation Targets · 5 Previews</p>
						<h2>
							Identical hashing &amp; zero-key semantics across every dialect
						</h2>
						<p className="prose">
							Every SQL dialect and dbt output is generated via SQLGlot AST
							compilers using canonical <code>staging.stg_*</code> views reading{" "}
							<code>bronze.*</code> with identical byte-length prefix framing.
						</p>
					</div>
				</div>

				<section
					className="target-chip-grid"
					aria-label="11 supported storage targets"
				>
					{STORAGE_TARGETS.map((t) => (
						<span key={t.id} className="target-chip">
							{t.label}
						</span>
					))}
				</section>

				<div className="card" data-tabs-group="dialects">
					<div
						className="dia-ctrl-group"
						role="tablist"
						aria-label="5 dialect and format previews"
					>
						{DIALECT_SQL_TABS.map((tab, idx) => (
							<button
								key={tab.id}
								type="button"
								role="tab"
								id={`tab-${tab.id}`}
								className="dia-ctrl-btn"
								data-tab-target={`panel-${tab.id}`}
								aria-controls={`panel-${tab.id}`}
								aria-selected={idx === 0 ? "true" : "false"}
								tabIndex={idx === 0 ? 0 : -1}
							>
								{tab.label}
							</button>
						))}
					</div>

					{DIALECT_SQL_TABS.map((tab, idx) => (
						<div
							key={tab.id}
							id={`panel-${tab.id}`}
							role="tabpanel"
							aria-labelledby={`tab-${tab.id}`}
							hidden={idx !== 0}
							tabIndex={idx === 0 ? 0 : undefined}
							style={{ marginBlockStart: "0.9rem" }}
						>
							<div
								className="dia-ctrl-group"
								style={{
									justifyContent: "space-between",
									marginBottom: "0.5rem",
								}}
							>
								<code>{tab.language}</code>
								<button
									type="button"
									className="copy-btn"
									data-copy-text={tab.sql}
								>
									Copy Snippet
								</button>
							</div>
							<pre className="trace-line" style={{ whiteSpace: "pre-wrap" }}>
								<code>{tab.sql}</code>
							</pre>
						</div>
					))}
				</div>
			</div>
		</section>
	);
}
