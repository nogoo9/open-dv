import type React from "react";
import { DiagramShell } from "../components/DiagramShell";
import { SITE_ROUTES } from "../data/site-data";
import { VAULT_DIAGRAM } from "../data/vault-diagram-data";
import {
	VaultView1Svg,
	VaultView2Svg,
	VaultView3Svg,
} from "../illustrations/VaultDiagramSvg";
import { withBase } from "../lib/base-path";

export function VaultDiagramSection({
	basePath,
}: {
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	return (
		<section id="strategy" className="band band-soft">
			<div className="wrap">
				<div className="section-head">
					<div className="section-head-copy">
						<p className="eyebrow">Diagram 2 · 5-Zone Vault &amp; Proof</p>
						<h2>Synthesize Zones Z0–Z4 and catch bugs before deployment</h2>
						<p className="prose">
							Step a single SEC 13F position from immutable Bronze through
							Business Vault PITs and Consumption Marts, then inject real
							modeling faults to see symbolic gates (incl. Gate V1b), 6-pillar
							Model Quality Score, 13 CON-* Lock-In Constraints, and DuckDB
							repairs.
						</p>
					</div>
				</div>

				<DiagramShell
					data={VAULT_DIAGRAM}
					basePath={basePath}
					view1Svg={<VaultView1Svg />}
					view2Svg={<VaultView2Svg />}
					view3Svg={<VaultView3Svg />}
				/>

				<div className="blog-go-deeper">
					<span>
						<strong>Go Deeper:</strong> Inspect the full 3-Loop CEGAR (V1–V8),
						Lock-In Constraints, and 6-pillar Model Score equations.
					</span>
					<a href={withBase(SITE_ROUTES.whitepaper, basePath)}>
						Read the V2 Technical Whitepaper →
					</a>
				</div>
			</div>
		</section>
	);
}
