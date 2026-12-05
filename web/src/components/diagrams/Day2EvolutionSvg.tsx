import type React from "react";

export function Day2View1Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 1060 250"
			role="img"
			aria-label="3-Wave additive warehouse evolution from LOCK-W001 through Wave 2 and Wave 3"
		>
			<title>Multi-Wave Additive Growth and V5 Evolution Lock Protection</title>
			<defs>
				<marker
					id="d2-v1-add"
					viewBox="0 0 10 10"
					refX="8"
					refY="5"
					markerWidth="6"
					markerHeight="6"
					orient="auto-start-reverse"
				>
					<path d="M 0 1 L 10 5 L 0 9 z" fill="#1b5e2d" />
				</marker>
				<marker
					id="d2-v1-err"
					viewBox="0 0 10 10"
					refX="8"
					refY="5"
					markerWidth="6"
					markerHeight="6"
					orient="auto-start-reverse"
				>
					<path d="M 0 1 L 10 5 L 0 9 z" fill="#c64545" />
				</marker>
			</defs>

			<g data-node-id="d2-w1">
				<rect
					x="12"
					y="12"
					width="318"
					height="226"
					rx="10"
					fill="#efe9de"
					stroke="#181715"
					strokeWidth="2"
				/>
				<text
					x="171"
					y="34"
					textAnchor="middle"
					fill="#141413"
					fontSize="12"
					fontWeight="700"
				>
					WAVE 1 · SEALED (LOCK-W001)
				</text>
				<rect
					x="26"
					y="48"
					width="290"
					height="44"
					rx="7"
					fill="#faf9f5"
					stroke="#141413"
					strokeWidth="1.5"
				/>
				<text x="38" y="68" fill="#141413" fontSize="12" fontWeight="700">
					hub_filer · hub_issuer (Locked BKs)
				</text>
				<text x="38" y="84" fill="#57554f" fontSize="11.5">
					cik, cusip · Zero changes across W2/W3
				</text>

				<rect
					x="26"
					y="102"
					width="290"
					height="44"
					rx="7"
					fill="#faf9f5"
					stroke="#e8a55a"
					strokeWidth="1.5"
				/>
				<text x="38" y="122" fill="#8a5112" fontSize="12" fontWeight="700">
					lnk_holding · sat_holding_position
				</text>
				<text x="38" y="138" fill="#57554f" fontSize="11.5">
					SAT_HASH_DIFF columns sealed
				</text>

				<rect
					x="26"
					y="156"
					width="290"
					height="42"
					rx="7"
					fill="#eef8f1"
					stroke="#5db872"
					strokeWidth="1.5"
				/>
				<text x="38" y="175" fill="#1b5e2d" fontSize="12" fontWeight="700">
					vw_holdings_current (Z4 Mart)
				</text>
				<text x="38" y="191" fill="#3d3d3a" fontSize="11.5">
					BI queries stay 100% intact
				</text>

				<rect x="26" y="206" width="290" height="22" rx="5" fill="#181715" />
				<text
					x="171"
					y="221"
					textAnchor="middle"
					fill="#faf9f5"
					fontSize="11.5"
					fontWeight="700"
				>
					0 ALTER IN-PLACE · 0 DROP TABLE
				</text>
			</g>

			<g data-node-id="d2-w2">
				<rect
					x="356"
					y="12"
					width="336"
					height="226"
					rx="10"
					fill="#eef8f5"
					stroke="#5db8a6"
					strokeWidth="2"
				/>
				<text
					x="524"
					y="34"
					textAnchor="middle"
					fill="#145349"
					fontSize="12"
					fontWeight="700"
				>
					+W002 ADDITIVE (ESG &amp; DRIFT)
				</text>

				<rect
					x="370"
					y="48"
					width="308"
					height="44"
					rx="7"
					fill="#faf9f5"
					stroke="#5db8a6"
					strokeWidth="1.5"
				/>
				<text x="382" y="68" fill="#145349" fontSize="11.5" fontWeight="700">
					+ hub_stewardship_case &amp; lnk_issuer_case
				</text>
				<text x="382" y="84" fill="#3d3d3a" fontSize="11.5">
					Links directly into locked hub_issuer
				</text>

				<rect
					x="370"
					y="102"
					width="308"
					height="44"
					rx="7"
					fill="#fdf4f0"
					stroke="#cc785c"
					strokeWidth="1.5"
				/>
				<text x="382" y="122" fill="#8f442d" fontSize="11.5" fontWeight="700">
					+ sat_contact_pii (isolated)
				</text>
				<text x="382" y="138" fill="#3d3d3a" fontSize="11.5">
					Isolates new emails per DV-AP-009
				</text>

				<rect
					x="370"
					y="156"
					width="308"
					height="44"
					rx="7"
					fill="#fff8ee"
					stroke="#e8a55a"
					strokeWidth="1.5"
				/>
				<text x="382" y="176" fill="#8a5112" fontSize="11.5" fontWeight="700">
					+ sat_holding_ext (EXT epoch=2)
				</text>
				<text x="382" y="192" fill="#3d3d3a" fontSize="11.5">
					Companion Sat for new cols (DV-EVO-006)
				</text>

				<text
					x="524"
					y="222"
					textAnchor="middle"
					fill="#145349"
					fontSize="11.5"
					fontWeight="700"
				>
					CREATE TABLE ONLY (V002__wave_2.sql)
				</text>
				<path
					className="dia-flow"
					d="M 370 70 L 318 70"
					fill="none"
					stroke="#1b5e2d"
					strokeWidth="2"
					markerEnd="url(#d2-v1-add)"
				/>
				<path
					className="dia-flow"
					d="M 370 176 L 318 124"
					fill="none"
					stroke="#1b5e2d"
					strokeWidth="2"
					markerEnd="url(#d2-v1-add)"
				/>
			</g>

			<g data-node-id="d2-w3">
				<rect
					x="718"
					y="12"
					width="330"
					height="226"
					rx="10"
					fill="#eef8f1"
					stroke="#5db872"
					strokeWidth="2"
				/>
				<text
					x="883"
					y="34"
					textAnchor="middle"
					fill="#1b5e2d"
					fontSize="12"
					fontWeight="700"
				>
					+W003 ADDITIVE (EU LEI &amp; NAV)
				</text>

				<rect
					x="732"
					y="48"
					width="302"
					height="54"
					rx="7"
					fill="#faf9f5"
					stroke="#5db872"
					strokeWidth="1.5"
				/>
				<text x="744" y="68" fill="#1b5e2d" fontSize="11.5" fontWeight="700">
					+ sal_issuer_lei (Same-As Link)
				</text>
				<text x="744" y="86" fill="#3d3d3a" fontSize="11.5">
					Crosswalks US CUSIP &lt;-&gt; EU LEI
				</text>

				<rect
					x="732"
					y="114"
					width="302"
					height="68"
					rx="7"
					fill="#faf9f5"
					stroke="#e8a55a"
					strokeWidth="1.5"
				/>
				<text x="744" y="135" fill="#8a5112" fontSize="11.5" fontWeight="700">
					+ sat_fund_nav (Bi-Temporal)
				</text>
				<text x="744" y="153" fill="#3d3d3a" fontSize="11.5">
					Oct 20 close: 216.28 (preserved)
				</text>
				<text x="744" y="171" fill="#1b5e2d" fontSize="11.5">
					Nov 20 restate: 245.00 (applied_dts)
				</text>

				<text
					x="883"
					y="222"
					textAnchor="middle"
					fill="#1b5e2d"
					fontSize="11.5"
					fontWeight="700"
				>
					CREATE + LOSSLESS WIDEN (EVO-04)
				</text>
				<path
					className="dia-flow"
					d="M 732 62 C 710 62, 706 41, 686 41 L 348 41 C 332 41, 328 62, 318 62"
					fill="none"
					stroke="#1b5e2d"
					strokeWidth="2"
					markerEnd="url(#d2-v1-add)"
				/>
			</g>

			<g data-fault-overlay="v5-drop-locked-col" data-visible="false">
				<rect
					x="26"
					y="100"
					width="290"
					height="48"
					rx="8"
					fill="#fdf2f2"
					fillOpacity="1"
					stroke="#c64545"
					strokeWidth="2.5"
					strokeDasharray="6 4"
				/>
				<text
					x="171"
					y="121"
					textAnchor="middle"
					fill="#8c2323"
					fontSize="11.5"
					fontWeight="700"
				>
					BLOCKED: V5 DV-EVO-006
				</text>
				<text
					x="171"
					y="139"
					textAnchor="middle"
					fill="#8c2323"
					fontSize="11.5"
				>
					Use EXT Companion Sat instead!
				</text>
			</g>

			<g data-fault-overlay="v5-mutate-bk" data-visible="false">
				<rect
					x="26"
					y="46"
					width="290"
					height="48"
					rx="8"
					fill="#fdf2f2"
					fillOpacity="1"
					stroke="#c64545"
					strokeWidth="2.5"
					strokeDasharray="6 4"
				/>
				<text
					x="171"
					y="67"
					textAnchor="middle"
					fill="#8c2323"
					fontSize="11.5"
					fontWeight="700"
				>
					BLOCKED: V5 DV-EVO-002 / 003
				</text>
				<text x="171" y="85" textAnchor="middle" fill="#8c2323" fontSize="11.5">
					Cannot drop or rename locked Hub BK
				</text>
			</g>
		</svg>
	);
}
