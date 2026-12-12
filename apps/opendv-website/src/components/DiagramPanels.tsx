import type React from "react";
import type {
	DiagramArtifactTab,
	DiagramNodeTrace,
	EngineComponentCard,
} from "../data/diagram-schema";
import { SITE_ROUTES } from "../data/site-data";
import { withBase } from "../lib/base-path";

export function SampleTable({
	rows,
}: {
	readonly rows: readonly Record<string, string | number | boolean | null>[];
}): React.JSX.Element | null {
	const firstRow = rows[0];
	if (!firstRow) return null;
	const cols = Object.keys(firstRow);
	if (!cols.length) return null;

	return (
		<div className="sample-table-wrap">
			<table className="sample-table">
				<thead>
					<tr>
						{cols.map((col) => (
							<th key={col}>{col}</th>
						))}
					</tr>
				</thead>
				<tbody>
					{rows.map((row, rIdx) => (
						<tr key={cols.map((c) => String(row[c] ?? rIdx)).join("|")}>
							{cols.map((col) => (
								<td key={col}>{String(row[col] ?? "")}</td>
							))}
						</tr>
					))}
				</tbody>
			</table>
		</div>
	);
}

export function ArtifactTerminal({
	artifacts,
	defaultId,
}: {
	readonly artifacts: readonly DiagramArtifactTab[];
	readonly defaultId?: string | undefined;
}): React.JSX.Element | null {
	if (!artifacts.length) return null;
	const initId = defaultId ?? artifacts[0]?.id ?? "";

	return (
		<div className="dia-terminal">
			<div className="dia-terminal-head">
				<span
					className="mono-code"
					style={{ fontSize: "0.74rem", color: "#d6cfc2" }}
				>
					Concrete Artifact Inspector
				</span>
				<span className="dia-pill-dark">NO RAW DATA UPLOAD</span>
			</div>
			<div
				className="dia-terminal-tabs"
				role="toolbar"
				aria-label="Inspect artifact JSON"
			>
				{artifacts.map((art) => (
					<button
						key={art.id}
						type="button"
						className="dia-terminal-tab"
						data-artifact-btn={art.id}
						aria-pressed={art.id === initId ? "true" : "false"}
					>
						{art.label}
					</button>
				))}
			</div>
			{artifacts.map((art) => (
				<div
					key={art.id}
					data-artifact-panel={art.id}
					hidden={art.id !== initId}
				>
					<div className="dia-badge-row" style={{ marginTop: 0 }}>
						<span className="dia-pill-dark">{art.badge}</span>
						<span style={{ fontSize: "0.75rem", color: "#d6cfc2" }}>
							{art.title}
						</span>
					</div>
					<pre>{art.code}</pre>
				</div>
			))}
		</div>
	);
}

export function TraceWalkthroughPanels({
	traces,
	basePath,
}: {
	readonly traces: readonly DiagramNodeTrace[];
	readonly basePath: string;
}): React.JSX.Element {
	return (
		<>
			{traces.map((t, i) => (
				<div
					key={t.id}
					className="gate-readout"
					data-trace-detail={t.id}
					hidden={i !== 0}
				>
					<h3 style={{ marginBottom: "0.45rem" }}>
						{t.label} · {t.subtitle}
					</h3>
					<div className="trace-3col">
						<div className="card-subtle panel-cream">
							<div className="dia-badge-row" style={{ marginTop: 0 }}>
								<span className="dia-pill-soft">
									{t.inputBadge ?? "INPUT SAMPLE"}
								</span>
							</div>
							<strong>{t.inputTitle ?? "Input Fragment"}</strong>
							<pre className="dia-pre-dark" style={{ marginTop: "0.45rem" }}>
								{t.inputCode ?? t.inputFragment}
							</pre>
							{t.inputNote ? (
								<p style={{ marginTop: "0.45rem", fontSize: "0.78rem" }}>
									{t.inputNote}
								</p>
							) : null}
						</div>

						<div className="card-subtle panel-amber">
							<div className="dia-badge-row" style={{ marginTop: 0 }}>
								<span className="dia-pill-gold">
									{t.logicBadge ?? "RULE & LOGIC"}
								</span>
							</div>
							<strong>{t.logicTitle ?? "Transformation Rules"}</strong>
							{t.logicSteps?.length ? (
								<ul className="dia-list-compact">
									{t.logicSteps.map((stepTxt) => (
										<li key={stepTxt}>{stepTxt}</li>
									))}
								</ul>
							) : (
								<p style={{ marginTop: "0.45rem" }}>{t.logicRule}</p>
							)}
						</div>

						<div className="card-subtle panel-green">
							<div className="dia-badge-row" style={{ marginTop: 0 }}>
								<span className="dia-pill-teal">
									{t.outputBadge ?? "OUTPUT & HANDOFF"}
								</span>
							</div>
							<strong>{t.outputTitle ?? "Derived Output"}</strong>
							<pre className="dia-pre-dark" style={{ marginTop: "0.45rem" }}>
								{t.outputCode ?? t.outputHandoff}
							</pre>
							{t.gateNote ? (
								<div className="dia-status-ok" style={{ marginTop: "0.55rem" }}>
									{t.gateNote}
								</div>
							) : null}
						</div>
					</div>
					<details className="spec-disclosure">
						<summary>Plain English ⇄ Formal Spec</summary>
						<div className="spec-disclosure-body">
							{t.formalSpec.summary} ({t.formalSpec.ruleCodes.join(", ")}) ·{" "}
							<a
								href={withBase(
									`${SITE_ROUTES.whitepaper}${t.formalSpec.whitepaperAnchor}`,
									basePath,
								)}
							>
								Whitepaper
							</a>
						</div>
					</details>
				</div>
			))}
		</>
	);
}

export function ArchComponentPanels({
	components,
	basePath,
}: {
	readonly components: readonly EngineComponentCard[];
	readonly basePath: string;
}): React.JSX.Element {
	return (
		<>
			{components.map((c, i) => (
				<div
					key={c.id}
					className="gate-readout"
					data-comp-detail={c.id}
					hidden={i !== 0}
				>
					<div
						className="dia-badge-row"
						style={{
							alignItems: "center",
							marginTop: 0,
							marginBottom: "0.45rem",
						}}
					>
						<h3 style={{ margin: 0 }}>{c.plainName}</h3>
						{c.layerBadge ? (
							<span className="dia-pill-soft">{c.layerBadge}</span>
						) : null}
						<code style={{ fontSize: "0.74rem" }}>{c.modulePath}</code>
					</div>

					<div className="arch-3col">
						<div className="card-subtle panel-cream">
							<strong>What It Does & Guardrail</strong>
							<p style={{ marginTop: "0.35rem" }}>
								{c.summary ?? c.roleAndGuardrail}
							</p>
							{c.responsibilities?.length ? (
								<ul className="dia-list-compact">
									{c.responsibilities.map((item) => (
										<li key={item}>{item}</li>
									))}
								</ul>
							) : null}
							{c.guardrail ? (
								<div className="dia-guardrail">{c.guardrail}</div>
							) : null}
						</div>

						<div className="card-subtle panel-terracotta">
							<div
								className="dia-badge-row"
								style={{ justifyContent: "space-between", marginTop: 0 }}
							>
								<strong>3-Step public_am Example</strong>
								{c.exBadge ? (
									<span className="dia-pill-rust">{c.exBadge}</span>
								) : null}
							</div>
							<div className="dia-pipe-stack">
								<div className="dia-pipe-box-in">
									<div style={{ fontWeight: 700, marginBottom: "0.25rem" }}>
										{c.exInLabel ?? "Input"}
									</div>
									<pre className="dia-pre-dark">
										{c.exInText ?? c.exampleInput}
									</pre>
								</div>
								<div className="dia-pipe-action">
									{c.exAction ?? c.exampleAction}
								</div>
								<div className="dia-pipe-box-in">
									<div style={{ fontWeight: 700, marginBottom: "0.25rem" }}>
										{c.exOutLabel ?? "Output"}
									</div>
									<pre className="dia-pre-dark">
										{c.exOutText ?? c.exampleOutput}
									</pre>
								</div>
							</div>
						</div>

						<div className="card-subtle panel-green">
							<div
								className="dia-badge-row"
								style={{ justifyContent: "space-between", marginTop: 0 }}
							>
								<strong>Pass vs. Problem Path</strong>
								{c.outBadge ? (
									<span className="dia-pill-teal">{c.outBadge}</span>
								) : null}
							</div>
							<div className="dia-verdict-box">
								<strong>Pass:</strong> {c.passPath}
							</div>
							<div className="dia-verdict-box">
								<strong>If Problem:</strong> {c.problemPath}
							</div>
							{c.techNote ? (
								<p
									className="mono-code"
									style={{ marginTop: "0.55rem", fontSize: "0.72rem" }}
								>
									{c.techNote}
								</p>
							) : null}
						</div>
					</div>
					<details className="spec-disclosure">
						<summary>Plain English ⇄ Formal Spec</summary>
						<div className="spec-disclosure-body">
							{c.formalSpec.summary} ({c.formalSpec.ruleCodes.join(", ")}) ·{" "}
							<a
								href={withBase(
									`${SITE_ROUTES.whitepaper}${c.formalSpec.whitepaperAnchor}`,
									basePath,
								)}
							>
								Whitepaper
							</a>
						</div>
					</details>
				</div>
			))}
		</>
	);
}
