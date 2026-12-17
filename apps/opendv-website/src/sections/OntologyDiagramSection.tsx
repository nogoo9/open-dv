import type React from "react";
import { DiagramShell } from "../components/DiagramShell";
import { DOMAIN_MODES, ONTOLOGY_DIAGRAM } from "../data/ontology-diagram-data";
import {
	OntologyView1Svg,
	OntologyView2Svg,
	OntologyView3Svg,
} from "../illustrations/OntologyDiagramSvg";
import { withBase } from "../lib/base-path";

export function OntologyDiagramSection({
	basePath,
}: {
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	return (
		<section id="how-it-works" className="band">
			<div className="wrap">
				<div className="section-head">
					<div className="section-head-copy">
						<p className="eyebrow">Diagram 1 · Ontology Before SQL</p>
						<h2>Infer shared business meaning across tables &amp; PDFs</h2>
						<p className="prose">
							Inspect every step on the bundled <code>public_am</code>{" "}
							micro-slice, switch across three views, or onboard any domain via
							5 bundled reference packs &amp; 6 DomainPacks (Finance,
							Healthcare, Manufacturing, Telecom, B2B, SAP ERP), a YAML/Excel
							sidecar, or auto-bootstrapped terms.
						</p>
					</div>
				</div>

				<div className="grid-3" style={{ marginBlockEnd: "1.5rem" }}>
					{DOMAIN_MODES.map((mode) => (
						<article key={mode.id} className="card-subtle">
							<h3>{mode.label}</h3>
							<p style={{ margin: "0 0 0.5rem" }}>{mode.summary}</p>
							<code>{mode.cliFlag}</code>
						</article>
					))}
				</div>

				<DiagramShell
					data={ONTOLOGY_DIAGRAM}
					basePath={basePath}
					view1Svg={<OntologyView1Svg />}
					view2Svg={<OntologyView2Svg />}
					view3Svg={<OntologyView3Svg />}
				/>

				<div className="blog-go-deeper">
					<span>
						<strong>Go Deeper:</strong> Read the 4-part Ontology Construction
						Deep Dive covering Concepts vs. Enums, structured profiling,
						document scan enrichment, and governance handoff.
					</span>
					<a
						href={withBase(
							"/blog/ontology-concepts-attributes-enums/",
							basePath,
						)}
					>
						Read Part 1: Concepts, Attributes &amp; Enums →
					</a>
				</div>
			</div>
		</section>
	);
}
