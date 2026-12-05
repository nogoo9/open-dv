import type React from "react";
import { DiagramShell } from "../components/DiagramShell";
import { VAULT_DIAGRAM } from "../data/vault-diagram-data";
import {
	VaultView1Svg,
	VaultView2Svg,
	VaultView3Svg,
} from "../illustrations/VaultDiagramSvg";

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
							modeling faults to see symbolic gates and DuckDB repairs.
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
			</div>
		</section>
	);
}
