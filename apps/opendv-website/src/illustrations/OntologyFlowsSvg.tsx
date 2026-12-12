import type React from "react";

export function OntologyView2Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 920 225"
			role="img"
			aria-label="Interactive Verified Graph A anchor visualization; select any entity or relationship"
		>
			<title>Verified Graph A Anchor Visualization</title>
			<defs>
				<marker
					id="ont-v2-arr"
					viewBox="0 0 10 10"
					refX="8"
					refY="5"
					markerWidth="6"
					markerHeight="6"
					orient="auto-start-reverse"
				>
					<path d="M 0 1 L 10 5 L 0 9 z" fill="#8f442d" />
				</marker>
				<marker
					id="ont-v2-teal"
					viewBox="0 0 10 10"
					refX="8"
					refY="5"
					markerWidth="6"
					markerHeight="6"
					orient="auto-start-reverse"
				>
					<path d="M 0 1 L 10 5 L 0 9 z" fill="#145349" />
				</marker>
			</defs>

			<line
				className="dia-flow"
				x1="274"
				y1="65"
				x2="322"
				y2="65"
				stroke="#8f442d"
				strokeWidth="2"
			/>
			<line
				className="dia-flow"
				x1="594"
				y1="65"
				x2="642"
				y2="65"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#ont-v2-arr)"
			/>
			<path
				d="M 148 110 C 148 158, 224 170, 272 170"
				fill="none"
				stroke="#145349"
				strokeWidth="2"
				markerEnd="url(#ont-v2-teal)"
			/>
			<text
				x="190"
				y="158"
				textAnchor="middle"
				fill="#145349"
				fontSize="12"
				fontWeight="700"
			>
				opens
			</text>
			<path
				d="M 644 170 C 696 170, 772 158, 772 114"
				fill="none"
				stroke="#145349"
				strokeWidth="2"
				markerEnd="url(#ont-v2-teal)"
			/>
			<text
				x="734"
				y="158"
				textAnchor="middle"
				fill="#145349"
				fontSize="12"
				fontWeight="700"
			>
				targets
			</text>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-filer"
				role="button"
				tabIndex={0}
				aria-pressed="true"
			>
				<rect
					x="24"
					y="22"
					width="250"
					height="88"
					rx="8"
					fill="#eef8f1"
					stroke="#5db872"
					strokeWidth="2"
				/>
				<text x="36" y="44" fill="#141413" fontSize="12" fontWeight="700">
					Entity: InstitutionalFiler
				</text>
				<text x="36" y="64" fill="#145349" fontSize="11.5">
					Key: cik (TIER_3_LOCAL_SCOPED)
				</text>
				<text x="36" y="84" fill="#57554f" fontSize="11.5">
					[CSV + 0-Overlap Hold] [SEC_13F]
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-holding"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="326"
					y="30"
					width="268"
					height="70"
					rx="8"
					fill="#efe9de"
					stroke="#e8a55a"
					strokeWidth="1.8"
				/>
				<text x="338" y="52" fill="#8a5112" fontSize="12" fontWeight="700">
					Edge: SecurityHolding (N:M)
				</text>
				<text x="338" y="72" fill="#141413" fontSize="11.5">
					shares, val -&gt; lnk_holding + Enum
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-issuer"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="646"
					y="22"
					width="250"
					height="88"
					rx="8"
					fill="#eef8f1"
					stroke="#5db872"
					strokeWidth="1.8"
				/>
				<text x="658" y="44" fill="#141413" fontSize="12" fontWeight="700">
					Entity: Issuer
				</text>
				<text x="658" y="64" fill="#145349" fontSize="11.5">
					Key: cusip + cik (SEC_EDGAR)
				</text>
				<text x="658" y="84" fill="#57554f" fontSize="11.5">
					[2 CSVs Merged] [FIBO 0.96]
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-trace-btn="trace-case"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="276"
					y="132"
					width="368"
					height="78"
					rx="8"
					fill="#fdf4f0"
					stroke="#cc785c"
					strokeWidth="1.8"
				/>
				<text x="288" y="154" fill="#141413" fontSize="12" fontWeight="700">
					Entity: StewardshipCase (ENG-YYYY-NNNN)
				</text>
				<text x="288" y="174" fill="#8f442d" fontSize="11.5">
					[document_scan + Gate V4: notes.md §1] [PII: email]
				</text>
				<text x="288" y="194" fill="#57554f" fontSize="11.5">
					Derived from policy prose before Wave 2 CSV arrives
				</text>
			</g>
		</svg>
	);
}
