import type React from "react";
import {
	CURVED_EDGES,
	type MiniBox,
	Z0_BOXES,
	Z1_BOXES,
	Z2_HUBS,
	Z3_BOXES,
	Z4_BOXES,
} from "./vault-lineage-data";

function renderMini(b: MiniBox): React.JSX.Element {
	return (
		<g key={`${b.x}-${b.y}-${b.title}`} data-col-group={b.colGroup}>
			<rect
				x={b.x}
				y={b.y}
				width={b.w}
				height={b.h}
				rx={7}
				fill={b.fill}
				stroke={b.stroke}
				strokeWidth="1.6"
			/>
			<text
				x={b.x + 8}
				y={b.y + 21}
				fill={b.tc}
				fontSize="11.5"
				fontWeight="700"
			>
				{b.title}
			</text>
			{(() => {
				let linePos = 0;
				return b.lines.map(([txt, fill]) => {
					const idx = linePos++;
					return (
						<text
							key={`${b.y}-ln-${idx}`}
							x={b.x + 8}
							y={b.y + 40 + idx * 19}
							fill={fill ?? "#57554f"}
							fontSize="11"
						>
							{txt}
						</text>
					);
				});
			})()}
		</g>
	);
}

export function VaultView1Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 1060 440"
			role="img"
			aria-label="Full 5-Zone Z0 Bronze through Z4 Info Mart column-level Data Vault lineage"
		>
			<title>5-Zone Data Vault Column Lineage and Bug Proof</title>
			<defs>
				{[
					["vlt-arrow", "#8e8b82"],
					["vlt-arr-hi", "#cc785c"],
					["vlt-arr-err", "#c64545"],
				].map(([id, fill]) => (
					<marker
						key={id}
						id={id}
						viewBox="0 0 10 10"
						refX="8"
						refY="5"
						markerWidth="6"
						markerHeight="6"
						orient="auto-start-reverse"
					>
						<path d="M 0 1 L 10 5 L 0 9 z" fill={fill} />
					</marker>
				))}
			</defs>

			<g data-node-id="vlt-z0">
				<rect
					x="8"
					y="8"
					width="184"
					height="424"
					rx="10"
					fill="#f5f0e8"
					stroke="#d5cdc2"
					strokeWidth="1.5"
				/>
				<text
					x="100"
					y="28"
					textAnchor="middle"
					fill="#57554f"
					fontSize="11.5"
					fontWeight="700"
				>
					Z0 BRONZE (RAW)
				</text>
				<text x="18" y="58" fill="#141413" fontSize="11.5" fontWeight="700">
					brz_sec_13f_holdings
				</text>
				{Z0_BOXES.map(renderMini)}
			</g>

			<g data-node-id="vlt-z1">
				<rect
					x="216"
					y="8"
					width="202"
					height="424"
					rx="10"
					fill="#f5f0e8"
					stroke="#d5cdc2"
					strokeWidth="1.5"
				/>
				<text
					x="317"
					y="28"
					textAnchor="middle"
					fill="#57554f"
					fontSize="11.5"
					fontWeight="700"
				>
					Z1 STAGING (ALG A.5)
				</text>
				<text x="226" y="58" fill="#141413" fontSize="11.5" fontWeight="700">
					staging.stg_sec_13f
				</text>
				{Z1_BOXES.map(renderMini)}
			</g>

			<rect
				x="442"
				y="8"
				width="210"
				height="424"
				rx="10"
				fill="#efe9de"
				stroke="#d5cdc2"
				strokeWidth="1.5"
			/>
			<text
				x="547"
				y="28"
				textAnchor="middle"
				fill="#8f442d"
				fontSize="11.5"
				fontWeight="700"
			>
				Z2 RAW VAULT
			</text>

			{[
				[94, "cik"],
				[148, "cusip"],
				[264, "metrics"],
			].map(([y, colGroup]) => (
				<line
					key={y}
					className="dia-flow"
					data-col-group={colGroup}
					x1="182"
					y1={y}
					x2="226"
					y2={y}
					stroke="#8e8b82"
					strokeWidth="2"
					markerEnd="url(#vlt-arrow)"
				/>
			))}
			{CURVED_EDGES.map(([d, stroke, colGroup, hi]) => (
				<path
					key={d}
					className="dia-flow"
					data-col-group={colGroup}
					d={d}
					fill="none"
					stroke={stroke}
					strokeWidth="1.8"
					markerEnd={hi ? "url(#vlt-arr-hi)" : "url(#vlt-arrow)"}
				/>
			))}

			<g data-node-id="vlt-z2-hub">{Z2_HUBS.map(renderMini)}</g>
			<g data-node-id="vlt-z2-sat">
				{renderMini({
					x: 452,
					y: 246,
					w: 190,
					h: 68,
					fill: "#eef8f5",
					stroke: "#5db8a6",
					tc: "#145349",
					title: "sat_holding_position",
					colGroup: "metrics",
					lines: [
						["hashdiff, shares, value", "#141413"],
						["Insert-only history"],
					],
				})}
			</g>
			<g data-node-id="vlt-z2-pii">
				{renderMini({
					x: 452,
					y: 334,
					w: 190,
					h: 68,
					fill: "#fdf4f0",
					stroke: "#cc785c",
					tc: "#8f442d",
					title: "sat_contact_pii (PII)",
					colGroup: "pii",
					lines: [
						["Isolated email / phone", "#141413"],
						["Quarantined from Mart", "#8f442d"],
					],
				})}
			</g>

			<g data-node-id="vlt-z3">
				<rect
					x="676"
					y="8"
					width="194"
					height="424"
					rx="10"
					fill="#fff8ee"
					stroke="#e8a55a"
					strokeWidth="1.8"
				/>
				<text
					x="773"
					y="28"
					textAnchor="middle"
					fill="#8a5112"
					fontSize="11.5"
					fontWeight="700"
				>
					Z3 BUSINESS VAULT
				</text>
				{Z3_BOXES.map(renderMini)}
			</g>

			<g data-node-id="vlt-z4">
				<rect
					x="894"
					y="8"
					width="158"
					height="424"
					rx="10"
					fill="#eef8f1"
					stroke="#5db872"
					strokeWidth="1.5"
				/>
				<text
					x="973"
					y="28"
					textAnchor="middle"
					fill="#1b5e2d"
					fontSize="11.5"
					fontWeight="700"
				>
					Z4 INFO MART
				</text>
				{Z4_BOXES.map(renderMini)}
			</g>

			<g data-node-id="vlt-proof">
				{renderMini({
					x: 902,
					y: 344,
					w: 142,
					h: 68,
					fill: "#eef8f5",
					stroke: "#145349",
					tc: "#145349",
					title: "VERIFY & PROVE",
					lines: [
						["L1 + V1–V8 static", "#141413"],
						["DuckDB 2x OK", "#1b5e2d"],
					],
				})}
			</g>

			<g data-fault-overlay="l1-bk-collision" data-visible="false">
				<rect
					x="220"
					y="66"
					width="194"
					height="110"
					rx="8"
					fill="#fdf2f2"
					fillOpacity="1"
					stroke="#c64545"
					strokeWidth="2.5"
					strokeDasharray="6 4"
				/>
				<text
					x="317"
					y="114"
					textAnchor="middle"
					fill="#8c2323"
					fontSize="11.5"
					fontWeight="700"
				>
					L1 BLOCKED: BK COLLISION
				</text>
				<text
					x="317"
					y="136"
					textAnchor="middle"
					fill="#8c2323"
					fontSize="11.5"
				>
					Filer CIK != Issuer CIK
				</text>
			</g>

			<g data-fault-overlay="v6b-pii-mixed" data-visible="false">
				<path
					d="M 408 364 C 430 340, 428 292, 452 292"
					fill="none"
					stroke="#c64545"
					strokeWidth="3"
					strokeDasharray="6 4"
					markerEnd="url(#vlt-arr-err)"
				/>
				<rect
					x="448"
					y="242"
					width="198"
					height="76"
					rx="8"
					fill="#fdf2f2"
					fillOpacity="1"
					stroke="#c64545"
					strokeWidth="2.5"
				/>
				<text
					x="547"
					y="274"
					textAnchor="middle"
					fill="#8c2323"
					fontSize="11.5"
					fontWeight="700"
				>
					V6B DV-AP-009 BLOCKED
				</text>
				<text x="547" y="296" textAnchor="middle" fill="#8c2323" fontSize="11">
					Auto-split PII -&gt; sat_contact_pii
				</text>
			</g>

			<g data-fault-overlay="v1-hub-to-hub" data-visible="false">
				<path
					d="M 452 78 C 424 92, 424 128, 452 142"
					fill="none"
					stroke="#c64545"
					strokeWidth="3"
					strokeDasharray="6 4"
					markerEnd="url(#vlt-arr-err)"
				/>
				<rect
					x="448"
					y="56"
					width="198"
					height="114"
					rx="8"
					fill="#fdf2f2"
					fillOpacity="1"
					stroke="#c64545"
					strokeWidth="2.5"
				/>
				<text
					x="547"
					y="106"
					textAnchor="middle"
					fill="#8c2323"
					fontSize="11.5"
					fontWeight="700"
				>
					V1 BANNED DIRECT FK
				</text>
				<text x="547" y="128" textAnchor="middle" fill="#8c2323" fontSize="11">
					Hub -&gt; Hub must use lnk_holding
				</text>
			</g>
		</svg>
	);
}
