import type React from "react";
import type { DiagramSectionData, DiagramStep } from "../data/diagram-schema";
import { SITE_ROUTES } from "../data/site-data";
import { withBase } from "../lib/base-path";
import {
	ArchComponentPanels,
	ArtifactTerminal,
	SampleTable,
	TraceWalkthroughPanels,
} from "./DiagramPanels";

export interface DiagramShellProps {
	readonly data: DiagramSectionData;
	readonly basePath?: string | undefined;
	readonly view1Svg: React.ReactNode;
	readonly view2Svg: React.ReactNode;
	readonly view3Svg: React.ReactNode;
	readonly extraHeader?: React.ReactNode;
}

function StepDetailCard({
	step,
	isFirst,
	basePath,
	inlineTerminal,
}: {
	readonly step: DiagramStep;
	readonly isFirst: boolean;
	readonly basePath: string;
	readonly inlineTerminal: boolean;
}): React.JSX.Element {
	const left = (
		<div>
			{step.badges?.length ? (
				<div className="dia-badge-row" style={{ marginTop: 0 }}>
					{step.badges.map((b, i) => (
						<span
							key={b}
							className={i === 0 ? "dia-pill-teal" : "dia-pill-gold"}
						>
							{b}
						</span>
					))}
				</div>
			) : null}
			<p style={{ margin: 0 }}>{step.plainSummary}</p>
			{step.tablePills?.length ? (
				<div className="dia-badge-row">
					{step.tablePills.map((tp) => (
						<span
							key={tp}
							className={tp.startsWith("+") ? "dia-pill-teal" : "dia-pill-soft"}
						>
							{tp}
						</span>
					))}
				</div>
			) : null}
			<SampleTable rows={step.sampleRows} />
			<details className="spec-disclosure">
				<summary>Plain English ⇄ Formal Spec</summary>
				<div className="spec-disclosure-body">
					<p style={{ margin: "0 0 0.35rem" }}>{step.formalSpec.summary}</p>
					<p style={{ margin: 0 }}>
						<strong>Formal Refs:</strong> {step.formalSpec.ruleCodes.join(", ")}{" "}
						·{" "}
						<a
							href={withBase(
								`${SITE_ROUTES.whitepaper}${step.formalSpec.whitepaperAnchor}`,
								basePath,
							)}
						>
							Open Whitepaper Section
						</a>
					</p>
				</div>
			</details>
			{inlineTerminal && step.codeSnippet ? (
				<details className="code-disclosure">
					<summary>
						Inspect JSON / SQL Internals · {step.codeTitle ?? step.title}
					</summary>
					<div className="dia-terminal" style={{ marginBlockStart: "0.6rem" }}>
						<div className="dia-terminal-head">
							<span
								className="mono-code"
								style={{ fontSize: "0.74rem", color: "#d6cfc2" }}
							>
								{step.codeTitle ?? step.title}
							</span>
							{step.codeTag ? (
								<span className="dia-pill-dark">{step.codeTag}</span>
							) : null}
						</div>
						<pre>{step.codeSnippet}</pre>
					</div>
				</details>
			) : null}
		</div>
	);

	return (
		<div
			className="gate-readout dia-panel-fade"
			data-step-detail={step.id}
			hidden={!isFirst}
		>
			{left}
		</div>
	);
}

export function DiagramShell({
	data,
	basePath = "",
	view1Svg,
	view2Svg,
	view3Svg,
	extraHeader,
}: DiagramShellProps): React.JSX.Element {
	const firstView = data.views[0]?.id ?? "v1";
	const firstStep = data.steps[0];
	const firstTrace = data.traces[0];
	const firstComp = data.components[0];
	const hasTracks = data.steps.some((s) => Boolean(s.track));
	const hasArtifacts = Boolean(data.artifacts?.length);

	return (
		<div
			className="diagram-frame"
			data-stepper-root={data.id}
			data-query-key={data.queryKey}
			data-active-view={firstView}
			data-active-step={firstStep?.id ?? ""}
			data-active-trace={firstTrace?.id ?? ""}
			data-active-comp={firstComp?.id ?? ""}
			data-playing="false"
		>
			{extraHeader}
			<div className="diagram-toolbar">
				<div
					className="view-switcher dia-ctrl-group"
					role="tablist"
					aria-label={`${data.id} views`}
				>
					{data.views.map((v, i) => (
						<button
							key={v.id}
							type="button"
							role="tab"
							className="dia-ctrl-btn"
							data-view-btn={v.id}
							aria-selected={i === 0 ? "true" : "false"}
							tabIndex={i === 0 ? 0 : -1}
						>
							{v.label}
						</button>
					))}
				</div>
				<button
					type="button"
					className="dia-ctrl-btn"
					data-lightbox-open={data.id}
					data-lightbox-title={data.views[0]?.label ?? "Diagram Zoom"}
				>
					Expand SVG
				</button>
			</div>

			<div data-view-panel={data.views[0]?.id ?? "v1"}>
				<div className="diagram-toolbar">
					{hasTracks ? (
						<div
							className="dia-ctrl-group"
							role="toolbar"
							aria-label="Track filter"
						>
							{(["all", "tables", "docs"] as const).map((trk) => (
								<button
									key={trk}
									type="button"
									className="dia-ctrl-btn"
									data-track-filter={trk}
									aria-pressed={trk === "all" ? "true" : "false"}
								>
									{trk === "all" ? "All Tracks" : `[${trk.toUpperCase()}]`}
								</button>
							))}
						</div>
					) : (
						<span />
					)}
					<div className="dia-ctrl-group">
						<button
							type="button"
							className="dia-ctrl-btn"
							data-step-prev="true"
						>
							Prev
						</button>
						<button
							type="button"
							className="dia-ctrl-btn"
							data-step-next="true"
						>
							Next
						</button>
						<button
							type="button"
							className="dia-ctrl-btn"
							data-step-play="true"
							aria-pressed="false"
						>
							Auto-play
						</button>
					</div>
				</div>

				<div className="step-cards-row">
					{data.steps.map((s) => (
						<button
							key={s.id}
							type="button"
							className="step-card"
							data-step-btn={s.id}
							data-step-title={s.title}
							data-step-nodes={s.activeNodeIds.join(",")}
							data-step-track={s.track}
							data-default-artifact={s.defaultArtifact}
							aria-pressed={s.id === firstStep?.id ? "true" : "false"}
						>
							{s.track ? (
								<span className="track-pill" data-track={s.track}>
									[{s.track.toUpperCase()}]
								</span>
							) : null}
							<strong>{s.title}</strong>
							<span>{s.shortDesc}</span>
						</button>
					))}
				</div>

				<p className="visually-hidden" aria-live="polite" data-step-live="true">
					{firstStep?.title ?? ""}
				</p>

				{data.colTraces?.length ? (
					<div
						className="dia-coltrace-bar"
						role="toolbar"
						aria-label="Trace column lineage"
					>
						<strong style={{ fontSize: "0.78rem" }}>Column Trace:</strong>
						{data.colTraces.map((ct, i) => (
							<button
								key={ct.id}
								type="button"
								className="dia-ctrl-btn"
								data-col-trace={ct.id}
								data-col-summary={ct.summary}
								aria-pressed={i === 0 ? "true" : "false"}
							>
								{ct.label}
							</button>
						))}
						<span className="dia-coltrace-note" data-col-note="true">
							{data.colTraces[0]?.summary}
						</span>
					</div>
				) : null}

				<div className="dia-canvas" data-lightbox-source={data.id}>
					{view1Svg}
				</div>

				{data.faults?.length ? (
					<div
						className="dia-ctrl-group"
						style={{ marginBlockStart: "0.75rem" }}
					>
						<button
							type="button"
							className="dia-ctrl-btn"
							data-fault-reset="true"
						>
							Reset Clean Run
						</button>
						{data.faults.map((f) => (
							<button
								key={f.id}
								type="button"
								className="dia-ctrl-btn"
								data-fault-toggle={f.id}
								aria-pressed="false"
							>
								{f.label}
							</button>
						))}
					</div>
				) : null}

				{data.cleanFaultStatus ? (
					<div className="dia-status-ok" data-fault-clean="true">
						{data.cleanFaultStatus}
					</div>
				) : null}

				{data.faults?.map((f) => (
					<div
						key={f.id}
						className="fault-detail"
						data-fault-panel={f.id}
						hidden
					>
						<p className="fault-meta">
							<strong>Caught Violation ({f.ruleCode}):</strong> {f.symptom}
						</p>
						<p>
							<strong>Deterministic Fix:</strong> {f.repaired}
						</p>
						<p>{f.proofNote}</p>
					</div>
				))}

				{hasArtifacts ? (
					<div className="dia-split-2">
						<div>
							{data.steps.map((s) => (
								<StepDetailCard
									key={s.id}
									step={s}
									isFirst={s.id === firstStep?.id}
									basePath={basePath}
									inlineTerminal={false}
								/>
							))}
						</div>
						<ArtifactTerminal
							artifacts={data.artifacts ?? []}
							defaultId={firstStep?.defaultArtifact}
						/>
					</div>
				) : (
					data.steps.map((s) => (
						<StepDetailCard
							key={s.id}
							step={s}
							isFirst={s.id === firstStep?.id}
							basePath={basePath}
							inlineTerminal
						/>
					))
				)}
			</div>

			<div data-view-panel={data.views[1]?.id ?? "v2"} hidden>
				<div className="dia-canvas">{view2Svg}</div>
				<div className="mobile-node-selectors">
					{data.traces.map((t, i) => (
						<button
							key={t.id}
							type="button"
							className="dia-ctrl-btn"
							data-trace-btn={t.id}
							aria-pressed={i === 0 ? "true" : "false"}
						>
							{t.label}
						</button>
					))}
				</div>
				<TraceWalkthroughPanels traces={data.traces} basePath={basePath} />
			</div>

			<div data-view-panel={data.views[2]?.id ?? "v3"} hidden>
				<div className="dia-canvas">{view3Svg}</div>
				<div className="mobile-node-selectors">
					{data.components.map((c, i) => (
						<button
							key={c.id}
							type="button"
							className="dia-ctrl-btn"
							data-comp-btn={c.id}
							aria-pressed={i === 0 ? "true" : "false"}
						>
							{c.plainName}
						</button>
					))}
				</div>
				<ArchComponentPanels components={data.components} basePath={basePath} />
			</div>
		</div>
	);
}
