import type React from "react";

export function VaultView2Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 1114 245"
			role="img"
			aria-label="Interactive Data Vault model anchor across Z0 Unmapped Column Triage, Z2 Raw Vault, Z3 Business Vault, and Z4 Info Mart"
		>
			<title>
				Data Vault Architecture Anchor: Triage, Hubs, Links, Satellites, Biz
				Vault &amp; Mart
			</title>
			<defs>
				<marker
					id="vlt-v2-arr"
					viewBox="0 0 10 10"
					refX="8"
					refY="5"
					markerWidth="6"
					markerHeight="6"
					orient="auto-start-reverse"
				>
					<path d="M 0 1 L 10 5 L 0 9 z" fill="#8f442d" />
				</marker>
			</defs>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-triage"
				role="button"
				tabIndex={0}
				aria-pressed="true"
			>
				<rect
					x="10"
					y="10"
					width="174"
					height="224"
					rx="10"
					fill="#f5f0e8"
					stroke="#8f442d"
					strokeWidth="1.5"
				/>
				<text
					x="97"
					y="30"
					textAnchor="middle"
					fill="#8f442d"
					fontSize="11.5"
					fontWeight="700"
				>
					Z0 TRIAGE (DV-COL-001)
				</text>
				<rect
					x="20"
					y="44"
					width="154"
					height="178"
					rx="8"
					fill="#fdf4f0"
					stroke="#8f442d"
					strokeWidth="1.8"
				/>
				<text x="28" y="66" fill="#8f442d" fontSize="11.5" fontWeight="700">
					0. UNMAPPED COLS
				</text>
				<text x="28" y="88" fill="#141413" fontSize="11.5" fontWeight="700">
					100% Accounting:
				</text>
				<text x="28" y="108" fill="#3d3d3a" fontSize="11.5">
					• MODELED -&gt; Sat
				</text>
				<text x="28" y="126" fill="#3d3d3a" fontSize="11.5">
					• SYSTEM_METADATA
				</text>
				<text x="28" y="144" fill="#3d3d3a" fontSize="11.5">
					• SURROGATE_DROP
				</text>
				<text x="28" y="162" fill="#3d3d3a" fontSize="11.5">
					• OMITTED (&gt;=15ch)
				</text>
				<text x="28" y="186" fill="#1b5e2d" fontSize="11.5">
					0 silently dropped;
				</text>
				<text x="28" y="204" fill="#57554f" fontSize="11.5">
					Z0 raw kept intact
				</text>
			</g>

			<rect
				x="200"
				y="10"
				width="440"
				height="224"
				rx="10"
				fill="#efe9de"
				stroke="#d5cdc2"
				strokeWidth="1.5"
			/>
			<text
				x="420"
				y="30"
				textAnchor="middle"
				fill="#8f442d"
				fontSize="11.5"
				fontWeight="700"
			>
				Z2 RAW VAULT (SOURCE OF TRUTH)
			</text>

			<line
				x1="398"
				y1="80"
				x2="420"
				y2="80"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#vlt-v2-arr)"
			/>
			<line
				x1="525"
				y1="120"
				x2="525"
				y2="142"
				stroke="#145349"
				strokeWidth="2"
				markerEnd="url(#vlt-v2-arr)"
			/>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-hub"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="212"
					y="42"
					width="186"
					height="86"
					rx="8"
					fill="#181715"
					stroke="#181715"
					strokeWidth="1.8"
				/>
				<text x="222" y="64" fill="#e8a55a" fontSize="11.5" fontWeight="700">
					1. HUBS (Entities)
				</text>
				<text x="222" y="84" fill="#faf9f5" fontSize="11.5">
					hub_filer · hub_issuer
				</text>
				<text x="222" y="104" fill="#d5cdc2" fontSize="11.5">
					Unique keys + Zero -1/-2
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-link"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="422"
					y="42"
					width="206"
					height="78"
					rx="8"
					fill="#faf9f5"
					stroke="#e8a55a"
					strokeWidth="1.8"
				/>
				<text x="432" y="64" fill="#8a5112" fontSize="11.5" fontWeight="700">
					2. LINK (N:M Join)
				</text>
				<text x="432" y="84" fill="#141413" fontSize="11.5">
					lnk_holding (filer, issuer)
				</text>
				<text x="432" y="104" fill="#57554f" fontSize="11.5">
					Hash of keys + BKCC
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-sat"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="212"
					y="146"
					width="416"
					height="76"
					rx="8"
					fill="#eef8f5"
					stroke="#5db8a6"
					strokeWidth="1.8"
				/>
				<text x="224" y="168" fill="#145349" fontSize="11.5" fontWeight="700">
					3. SATELLITES + PII ISOLATION
				</text>
				<text x="224" y="188" fill="#141413" fontSize="11.5">
					sat_holding_position (hashdiff) · sat_fund_nav (216.28 -&gt; 245.00)
				</text>
				<text x="224" y="208" fill="#8f442d" fontSize="11.5">
					sat_contact_pii (emails quarantined from BI &amp; Z3/Z4)
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-biz"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="656"
					y="10"
					width="268"
					height="224"
					rx="10"
					fill="#fff8ee"
					stroke="#e8a55a"
					strokeWidth="1.5"
				/>
				<text
					x="790"
					y="30"
					textAnchor="middle"
					fill="#8a5112"
					fontSize="11.5"
					fontWeight="700"
				>
					Z3 BUSINESS VAULT (DERIVED)
				</text>
				<rect
					x="668"
					y="44"
					width="244"
					height="178"
					rx="8"
					fill="#faf9f5"
					stroke="#e8a55a"
					strokeWidth="1.8"
				/>
				<text x="678" y="68" fill="#8a5112" fontSize="11.5" fontWeight="700">
					4. Z3 BUSINESS VAULT
				</text>
				<text x="678" y="94" fill="#141413" fontSize="11.5" fontWeight="700">
					• pit_holding_daily
				</text>
				<text x="678" y="112" fill="#57554f" fontSize="11.5">
					As-of snapshot keys + Ghost rows
				</text>
				<text x="678" y="138" fill="#141413" fontSize="11.5" fontWeight="700">
					• brg_filer_exposure
				</text>
				<text x="678" y="156" fill="#57554f" fontSize="11.5">
					Pre-joins multi-hop Links
				</text>
				<text x="678" y="182" fill="#141413" fontSize="11.5" fontWeight="700">
					• bsat_holding_rules
				</text>
				<text x="678" y="200" fill="#57554f" fontSize="11.5">
					weight_pct, ESG breach flag
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-mart"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="940"
					y="10"
					width="164"
					height="224"
					rx="10"
					fill="#eef8f1"
					stroke="#5db872"
					strokeWidth="1.5"
				/>
				<text
					x="1022"
					y="30"
					textAnchor="middle"
					fill="#1b5e2d"
					fontSize="11.5"
					fontWeight="700"
				>
					Z4 INFO MART
				</text>
				<rect
					x="950"
					y="60"
					width="144"
					height="146"
					rx="8"
					fill="#faf9f5"
					stroke="#5db872"
					strokeWidth="1.8"
				/>
				<text x="958" y="84" fill="#1b5e2d" fontSize="11.5" fontWeight="700">
					5. Z4 INFO MART
				</text>
				<text x="958" y="110" fill="#141413" fontSize="11.5" fontWeight="700">
					vw_holdings_cur
				</text>
				<text x="958" y="130" fill="#57554f" fontSize="11.5">
					Plain SQL view:
				</text>
				<text x="958" y="148" fill="#57554f" fontSize="11.5">
					joins Z3 + ref_*
				</text>
				<text x="958" y="172" fill="#1b5e2d" fontSize="11.5">
					0 hash keys
				</text>
				<text x="958" y="190" fill="#8f442d" fontSize="11.5">
					0 PII columns
				</text>
			</g>

			<line
				className="dia-flow"
				x1="176"
				y1="130"
				x2="208"
				y2="130"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#vlt-v2-arr)"
			/>
			<path
				className="dia-flow"
				d="M 630 80 L 664 80"
				fill="none"
				stroke="#8a5112"
				strokeWidth="2"
				markerEnd="url(#vlt-v2-arr)"
			/>
			<path
				className="dia-flow"
				d="M 630 182 L 664 182"
				fill="none"
				stroke="#8a5112"
				strokeWidth="2"
				markerEnd="url(#vlt-v2-arr)"
			/>
			<line
				className="dia-flow"
				x1="914"
				y1="130"
				x2="948"
				y2="130"
				stroke="#1b5e2d"
				strokeWidth="2"
				markerEnd="url(#vlt-v2-arr)"
			/>
		</svg>
	);
}
