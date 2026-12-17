import type React from "react";
import {
	AGENTIC_PILLARS,
	VAULT_PRIMITIVES,
	WHY_FAILURE_MODES,
} from "../data/site-data";

export function WhyOpenDvSection(): React.JSX.Element {
	return (
		<section id="why" className="band band-soft">
			<div className="wrap">
				<div className="section-head">
					<div className="section-head-copy">
						<p className="eyebrow">Why a Governed Workbench</p>
						<h2>
							Why raw prompt-to-SQL and manual DDL break across sources &amp;
							time
						</h2>
						<p className="prose">
							Four recurring failure modes hit data teams when combining raw
							feeds, domain documents, and evolving audit requirements.
						</p>
					</div>
				</div>

				<div className="grid-2">
					{WHY_FAILURE_MODES.map((m) => (
						<article key={m.id} className="card">
							<h3>{m.title}</h3>
							<p style={{ margin: "0 0 0.65rem", lineHeight: 1.62 }}>
								{m.symptom}
							</p>
							<p
								style={{
									margin: 0,
									color: "var(--ink-muted)",
									lineHeight: 1.62,
								}}
							>
								{m.impact}
							</p>
						</article>
					))}
				</div>

				<h3 className="subsection-title">Verified Agentic Lifecycle</h3>
				<div className="pillar-grid">
					{AGENTIC_PILLARS.map((p) => (
						<a
							key={p.id}
							href={p.href}
							className="card-subtle"
							style={{ textDecoration: "none", color: "inherit" }}
						>
							<h3>{p.title}</h3>
							<p style={{ margin: 0, lineHeight: 1.62 }}>{p.summary}</p>
						</a>
					))}
				</div>

				<h3 className="subsection-title">
					Four Plain-SQL Data Vault Building Blocks
				</h3>
				<div className="primitive-grid">
					{VAULT_PRIMITIVES.map((v) => (
						<article key={v.id} className="card-subtle">
							{v.roleBadge ? (
								<div style={{ marginBlockEnd: "0.45rem" }}>
									<span className="badge badge-gold">{v.roleBadge}</span>
								</div>
							) : null}
							<h3>{v.title}</h3>
							<p style={{ margin: "0 0 0.75rem", lineHeight: 1.62 }}>
								{v.plainRole}
							</p>
							<code className="trace-line">{v.sqlPattern}</code>
						</article>
					))}
				</div>
			</div>
		</section>
	);
}
