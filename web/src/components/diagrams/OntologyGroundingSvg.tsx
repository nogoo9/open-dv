import type React from "react";

const FLOW_EDGES: readonly [string, string, string, boolean?][] = [
	["M 196 80 L 222 80", "#145349", "ont-v1-arr", true],
	["M 196 154 C 210 154, 210 124, 222 124", "#145349", "ont-v1-arr"],
	["M 408 110 L 436 110", "#145349", "ont-v1-arr", true],
	["M 628 96 L 664 96", "#145349", "ont-v1-arr", true],
	["M 628 144 C 646 144, 646 254, 664 254", "#e8a55a", "ont-v1-arr"],
	["M 848 90 L 878 78", "#1b5e2d", "ont-v1-arr-ok", true],
	["M 848 134 C 864 134, 864 166, 878 166", "#1b5e2d", "ont-v1-arr-ok"],
	["M 848 258 L 878 248", "#1b5e2d", "ont-v1-arr-ok"],
	["M 196 280 L 222 280", "#cc785c", "ont-v1-arr-doc", true],
	["M 196 354 C 210 354, 210 326, 222 326", "#cc785c", "ont-v1-arr-doc"],
	["M 408 312 L 436 312", "#cc785c", "ont-v1-arr-doc", true],
	["M 628 296 C 646 296, 646 160, 664 160", "#cc785c", "ont-v1-arr-doc"],
	["M 628 334 L 664 334", "#cc785c", "ont-v1-arr-doc", true],
	["M 848 334 L 878 338", "#1b5e2d", "ont-v1-arr-ok"],
	["M 848 168 C 864 168, 864 184, 878 184", "#cc785c", "ont-v1-arr-doc"],
];

interface CardSpec {
	readonly x: number;
	readonly y: number;
	readonly w: number;
	readonly h: number;
	readonly stroke: string;
	readonly fill?: string;
	readonly lines: readonly [string, string, boolean?][];
}

const LINE_YS = [20, 40, 60, 80, 100, 120, 140];

function CardBox({ c }: { readonly c: CardSpec }): React.JSX.Element {
	return (
		<g>
			<rect
				x={c.x}
				y={c.y}
				width={c.w}
				height={c.h}
				rx={7}
				fill={c.fill ?? "#faf9f5"}
				stroke={c.stroke}
				strokeWidth="1.6"
			/>
			{(() => {
				let linePos = 0;
				return c.lines.map(([txt, fill, bold]) => {
					const idx = linePos++;
					return (
						<text
							key={`${c.y}-ln-${idx}`}
							x={c.x + 8}
							y={c.y + (LINE_YS[idx] ?? 20)}
							fill={fill}
							fontSize="11.5"
							fontWeight={bold ? "700" : undefined}
						>
							{txt}
						</text>
					);
				});
			})()}
		</g>
	);
}

const NODE_GROUPS: readonly {
	readonly id: string;
	readonly cards: readonly CardSpec[];
}[] = [
	{
		id: "ont-n-src-tbl",
		cards: [
			{
				x: 16,
				y: 42,
				w: 180,
				h: 72,
				stroke: "#5db8a6",
				lines: [
					["sec_13f_holdings.csv", "#141413", true],
					["cik (0001067983)", "#8f442d"],
					["cusip, shares, value", "#57554f"],
				],
			},
			{
				x: 16,
				y: 122,
				w: 180,
				h: 66,
				stroke: "#5db8a6",
				lines: [
					["sec_security_master", "#141413", true],
					["cik (0000320193)", "#8f442d"],
					["ticker, company_name", "#57554f"],
				],
			},
		],
	},
	{
		id: "ont-n-src-doc",
		cards: [
			{
				x: 16,
				y: 242,
				w: 180,
				h: 72,
				stroke: "#cc785c",
				lines: [
					["custody_voting.pdf", "#141413", true],
					["Scanned pages (OCR)", "#57554f"],
					["contact_email (PII)", "#8f442d"],
				],
			},
			{
				x: 16,
				y: 322,
				w: 180,
				h: 68,
				stroke: "#cc785c",
				lines: [
					["stewardship_notes.md", "#141413", true],
					["carbon > 350 -> ENG", "#57554f"],
				],
			},
		],
	},
	{
		id: "ont-n-profile",
		cards: [
			{
				x: 222,
				y: 42,
				w: 186,
				h: 146,
				stroke: "#145349",
				lines: [
					["SourceProfile (Local)", "#145349", true],
					["format_shape: ALPHANUM_9", "#3d3d3a"],
					["! cik: 0 shared values", "#8c2323", true],
					["cusip: 100% overlap", "#1b5e2d"],
					["PII -> <MASKED_PII>", "#8f442d"],
					["Max 5 masked samples", "#57554f"],
				],
			},
		],
	},
	{
		id: "ont-n-parse",
		cards: [
			{
				x: 222,
				y: 242,
				w: 186,
				h: 148,
				stroke: "#cc785c",
				lines: [
					["DocumentBlockIndex (doc_scan)", "#8f442d", true],
					["Outline + PageMapSpec", "#3d3d3a"],
					["Header/footer + chat split", "#3d3d3a"],
					["PageTextView.masked", "#8f442d"],
					["canonical_text_sha256", "#57554f"],
					["Zero raw PII egress", "#57554f"],
				],
			},
		],
	},
	{
		id: "ont-n-ground",
		cards: [
			{
				x: 436,
				y: 42,
				w: 192,
				h: 146,
				stroke: "#145349",
				lines: [
					["table-cluster-scout", "#145349", true],
					["+ ground_columns:", "#141413", true],
					["cusip: FIBO 0.96 MATCHED", "#1b5e2d"],
					["cik: 0.61/0.34 AMBIGUOUS", "#8a5112", true],
					["Mints server receipt_id", "#57554f"],
					["threshold = 0.65 (90% CI)", "#57554f"],
				],
			},
			{
				x: 436,
				y: 242,
				w: 192,
				h: 148,
				stroke: "#cc785c",
				lines: [
					["browse_documents (<= 4)", "#8f442d", true],
					["Soft-pooled blocks +", "#141413", true],
					["Path B1 Gate V4 spans:", "#3d3d3a"],
					['"carbon > 350 -> ENG"', "#8f442d"],
					["Checks 1-5 contradictions", "#57554f"],
					["0 <MASKED_PII> in cites", "#57554f"],
				],
			},
		],
	},
	{
		id: "ont-n-hold",
		cards: [
			{
				x: 664,
				y: 42,
				w: 184,
				h: 162,
				stroke: "#e8a55a",
				lines: [
					["ontology-first-mate", "#8a5112", true],
					["Read-only coordinator", "#141413"],
					["+ AddConcept", "#145349"],
					["+ AddTableBinding", "#145349"],
					["+ AddExternalMapping", "#145349"],
					["--steward-control", "#8f442d"],
					["+ AddRelationship (_AOps)", "#57554f"],
				],
			},
			{
				x: 664,
				y: 218,
				w: 184,
				h: 172,
				stroke: "#c64545",
				fill: "#fdf2f2",
				lines: [
					["Clarification Hold", "#8c2323", true],
					["ask_domain_clarification", "#141413"],
					["Q1: Split Filer vs Issuer", "#1b5e2d", true],
					["Q2: Approve ENG case", "#1b5e2d", true],
					["Tag contact_email:", "#8f442d"],
					["PII_RISK (split sat later)", "#8f442d"],
				],
			},
		],
	},
	{
		id: "ont-n-graph-a",
		cards: [
			{
				x: 878,
				y: 42,
				w: 184,
				h: 74,
				stroke: "#5db872",
				lines: [
					["InstitutionalFiler", "#141413", true],
					["[TABLE] + [FIBO receipt]", "#145349"],
					["TIER_3_LOCAL_SCOPED (cik)", "#57554f"],
				],
			},
			{
				x: 878,
				y: 126,
				w: 184,
				h: 74,
				stroke: "#5db872",
				lines: [
					["Issuer", "#141413", true],
					["[cusip] + [DOC cite]", "#145349"],
					["TIER_1_GLOBAL + EDGAR", "#57554f"],
				],
			},
			{
				x: 878,
				y: 210,
				w: 184,
				h: 74,
				stroke: "#5db872",
				lines: [
					["SecurityHolding", "#141413", true],
					["Filer <-> Issuer link", "#145349"],
					["0 SQL DDL in Graph A", "#57554f"],
				],
			},
			{
				x: 878,
				y: 294,
				w: 184,
				h: 96,
				stroke: "#cc785c",
				lines: [
					["StewardshipCase", "#141413", true],
					["[DOC CITE: notes.md §1]", "#8f442d"],
					["contact_email: PII_RISK", "#8f442d"],
					["Verified ONT-AP-001..5", "#1b5e2d", true],
				],
			},
		],
	},
];

export function OntologyView1Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 1080 410"
			role="img"
			aria-label="5-Column Ontology Inference and Generation diagram from Structured SourceProfile and Unstructured DocumentMap to Verified Graph A"
		>
			<title>
				How Open-DV infers Graph A via Graph B, Read-Only Scouts, Grounding, and
				Typed _AOps
			</title>
			<defs>
				{[
					["ont-v1-arr", "#145349"],
					["ont-v1-arr-doc", "#cc785c"],
					["ont-v1-arr-ok", "#1b5e2d"],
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

			<rect
				x="8"
				y="8"
				width="632"
				height="192"
				rx="10"
				fill="#eef8f5"
				stroke="#5db8a6"
				strokeWidth="1.4"
			/>
			<text x="18" y="28" fill="#145349" fontSize="11.5" fontWeight="700">
				TRACK A · STRUCTURED DATA (TABLES -&gt; SOURCEPROFILE -&gt;
				GROUND_COLUMNS)
			</text>
			<rect
				x="8"
				y="210"
				width="632"
				height="192"
				rx="10"
				fill="#fdf4f0"
				stroke="#cc785c"
				strokeWidth="1.4"
			/>
			<text x="18" y="230" fill="#8f442d" fontSize="11.5" fontWeight="700">
				TRACK B · UNSTRUCTURED ENRICHMENT (DOCS -&gt; DOCUMENT_SCAN -&gt; GATE
				V4)
			</text>
			<rect
				x="652"
				y="8"
				width="204"
				height="394"
				rx="10"
				fill="#fff8ee"
				stroke="#e8a55a"
				strokeWidth="1.5"
			/>
			<text
				x="754"
				y="28"
				textAnchor="middle"
				fill="#8a5112"
				fontSize="11.5"
				fontWeight="700"
			>
				4. TYPED _AOPS + HOLD
			</text>
			<rect
				x="868"
				y="8"
				width="204"
				height="394"
				rx="10"
				fill="#eef8f1"
				stroke="#5db872"
				strokeWidth="1.5"
			/>
			<text
				x="970"
				y="28"
				textAnchor="middle"
				fill="#1b5e2d"
				fontSize="11.5"
				fontWeight="700"
			>
				5. VERIFIED GRAPH A
			</text>

			{FLOW_EDGES.map(([d, stroke, mk, dash]) => (
				<path
					key={d}
					className={dash ? "dia-flow" : undefined}
					d={d}
					fill="none"
					stroke={stroke}
					strokeWidth="2"
					markerEnd={`url(#${mk})`}
				/>
			))}
			{NODE_GROUPS.map((g) => (
				<g key={g.id} data-node-id={g.id}>
					{g.cards.map((c) => (
						<CardBox key={`${c.x}-${c.y}`} c={c} />
					))}
				</g>
			))}
		</svg>
	);
}
