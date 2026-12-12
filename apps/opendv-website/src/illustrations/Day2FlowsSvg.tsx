import type React from "react";

export function Day2View2Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 1114 210"
			role="img"
			aria-label="Interactive Day-2 operational scenarios: New domain, Schema drift, New ID system, Restated values"
		>
			<title>Day-2 Warehouse Evolution Playbook</title>
			<rect
				x="10"
				y="10"
				width="1094"
				height="190"
				rx="10"
				fill="#efe9de"
				stroke="#d5cdc2"
				strokeWidth="1.4"
			/>
			<text
				x="557"
				y="32"
				textAnchor="middle"
				fill="#8f442d"
				fontSize="12"
				fontWeight="700"
			>
				4 REAL DAY-2 OPS SCENARIOS ON TOP OF SEALED WAVE 1 (ZERO DOWNTIME / ZERO
				DATA LOSS)
			</text>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="pb-domain"
				role="button"
				tabIndex={0}
				aria-pressed="true"
			>
				<rect
					x="22"
					y="48"
					width="252"
					height="136"
					rx="8"
					fill="#faf9f5"
					stroke="#cc785c"
					strokeWidth="1.8"
				/>
				<text x="34" y="72" fill="#8f442d" fontSize="11.5" fontWeight="700">
					1. NEW DOMAIN / POLICY
				</text>
				<text x="34" y="96" fill="#141413" fontSize="12" fontWeight="700">
					Wave 2 ESG + PDF Rules
				</text>
				<text x="34" y="122" fill="#3d3d3a" fontSize="11.5">
					• Attach Hub + Link + PII Sat
				</text>
				<text x="34" y="142" fill="#3d3d3a" fontSize="11.5">
					• 0 changes to Wave 1 Mart
				</text>
				<text x="34" y="168" fill="#1b5e2d" fontSize="11.5" fontWeight="700">
					V002__wave_2.sql
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="pb-ext"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="294"
					y="48"
					width="252"
					height="136"
					rx="8"
					fill="#faf9f5"
					stroke="#e8a55a"
					strokeWidth="1.8"
				/>
				<text x="306" y="72" fill="#8a5112" fontSize="11.5" fontWeight="700">
					2. NEW COLS ON OLD TABLE
				</text>
				<text x="306" y="96" fill="#141413" fontSize="12" fontWeight="700">
					Upstream Schema Drift
				</text>
				<text x="306" y="122" fill="#3d3d3a" fontSize="11.5">
					• Never ALTER locked Sat
				</text>
				<text x="306" y="142" fill="#3d3d3a" fontSize="11.5">
					• Spawn EXT Sat (epoch=2)
				</text>
				<text x="306" y="168" fill="#1b5e2d" fontSize="11.5" fontWeight="700">
					Preserves SAT_HASH_DIFF
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="pb-sal"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="566"
					y="48"
					width="252"
					height="136"
					rx="8"
					fill="#faf9f5"
					stroke="#5db8a6"
					strokeWidth="1.8"
				/>
				<text x="578" y="72" fill="#145349" fontSize="11.5" fontWeight="700">
					3. NEW ID SYSTEM (EU LEI)
				</text>
				<text x="578" y="96" fill="#141413" fontSize="12" fontWeight="700">
					US CUSIP vs European LEI
				</text>
				<text x="578" y="122" fill="#3d3d3a" fontSize="11.5">
					• Add Same-As Link (sal_*)
				</text>
				<text x="578" y="142" fill="#3d3d3a" fontSize="11.5">
					• Never overwrite CUSIP BK
				</text>
				<text x="578" y="168" fill="#1b5e2d" fontSize="11.5" fontWeight="700">
					Unified Z4 Crosswalk
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="pb-restatement"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="838"
					y="48"
					width="254"
					height="136"
					rx="8"
					fill="#faf9f5"
					stroke="#5db872"
					strokeWidth="1.8"
				/>
				<text x="850" y="72" fill="#1b5e2d" fontSize="11.5" fontWeight="700">
					4. RESTATED DATA / WIDEN
				</text>
				<text x="850" y="96" fill="#141413" fontSize="12" fontWeight="700">
					NAV 216.28 -&gt; 245.00 + EVO-04
				</text>
				<text x="850" y="122" fill="#3d3d3a" fontSize="11.5">
					• Append applied_dts row
				</text>
				<text x="850" y="142" fill="#3d3d3a" fontSize="11.5">
					• INT-&gt;BIGINT / DEC widen OK
				</text>
				<text x="850" y="168" fill="#1b5e2d" fontSize="11.5" fontWeight="700">
					Audit Trail Preserved
				</text>
			</g>
		</svg>
	);
}
