import { KNOWN_GUIDE_DIAGRAM_IDS } from "../build-static";
import { Day2View1Svg } from "./diagrams/Day2EvolutionSvg";
import { OntologyView1Svg } from "./diagrams/OntologyGroundingSvg";
import { VaultView1Svg } from "./diagrams/VaultLineageSvg";

export function GuideDiagram({
	id,
	strict = false,
}: {
	id: string;
	strict?: boolean | undefined;
}) {
	if (
		strict &&
		!KNOWN_GUIDE_DIAGRAM_IDS.includes(
			id as (typeof KNOWN_GUIDE_DIAGRAM_IDS)[number],
		)
	) {
		throw new Error(`Unknown guide diagram id: ${id}`);
	}
	if (id === "workflow-4stage") {
		return (
			<figure className="card-cream stack-xs" style={{ margin: "12px 0" }}>
				<svg
					viewBox="0 0 760 120"
					width="100%"
					role="img"
					aria-label="Open-DV 4-Stage Workflow"
				>
					<title>Open-DV 4-Stage Workflow</title>
					{[
						[
							"1. Setup & Data",
							"Sources, OCR, Domain",
							16,
							"#faf9f5",
							"#d5cdc2",
						],
						[
							"2. Business Concepts",
							"Graph A, Citations",
							202,
							"#eef8f5",
							"#5db8a6",
						],
						[
							"3. Vault & Proof",
							"CEGAR Z0-Z4 + DuckDB",
							388,
							"#fdf4f0",
							"#cc785c",
						],
						[
							"4. Compile & Export",
							"11 Targets + Seal",
							574,
							"#eef8f1",
							"#5db872",
						],
					].map(([title, sub, x, fill, stroke], idx) => (
						<g key={String(title)}>
							<rect
								x={Number(x)}
								y={18}
								width={164}
								height={80}
								rx={8}
								fill={String(fill)}
								stroke={String(stroke)}
								strokeWidth={1.6}
							/>
							<text
								x={Number(x) + 12}
								y={48}
								fill="#141413"
								fontSize={13}
								fontWeight={700}
							>
								{String(title)}
							</text>
							<text x={Number(x) + 12} y={70} fill="#57554f" fontSize={11}>
								{String(sub)}
							</text>
							{idx < 3 && (
								<path
									d={`M ${Number(x) + 166} 58 L ${Number(x) + 184} 58`}
									stroke="#8f442d"
									strokeWidth={2}
									markerEnd="none"
								/>
							)}
						</g>
					))}
				</svg>
				<figcaption className="text-xs text-muted">
					Figure 1 — Progressive 4-Stage Workspace backed by immutable Wave
					revisions.
				</figcaption>
			</figure>
		);
	}

	if (id === "zones-z0-z4") {
		return (
			<figure className="card-cream stack-xs" style={{ margin: "12px 0" }}>
				<svg
					viewBox="0 0 760 118"
					width="100%"
					role="img"
					aria-label="Data Vault 5-Zone Architecture Z0 to Z4"
				>
					<title>Data Vault 5-Zone Architecture Z0 to Z4</title>
					{[
						["Z0 Bronze", "brz_*, ref_*", 12, "#faf9f5", "#d5cdc2"],
						["Z1 Staging", "stg_* + Hash", 162, "#f5f0e8", "#a09d96"],
						["Z2 Raw Vault", "hub_*, lnk_*, sat_*", 312, "#fdf4f0", "#cc785c"],
						["Z3 Biz Vault", "pit_*, brg_*", 462, "#faf9f5", "#e8a55a"],
						["Z4 Info Mart", "vw_*_current", 612, "#eef8f1", "#5db872"],
					].map(([z, ex, x, fill, stroke]) => (
						<g key={String(z)}>
							<rect
								x={Number(x)}
								y={18}
								width={136}
								height={76}
								rx={8}
								fill={String(fill)}
								stroke={String(stroke)}
								strokeWidth={1.6}
							/>
							<text
								x={Number(x) + 10}
								y={46}
								fill="#141413"
								fontSize={12.5}
								fontWeight={700}
							>
								{String(z)}
							</text>
							<text x={Number(x) + 10} y={68} fill="#57554f" fontSize={11}>
								{String(ex)}
							</text>
						</g>
					))}
				</svg>
				<figcaption className="text-xs text-muted">
					Figure 2 — 5-Zone lineage separating Raw landing, Staging hash
					recipes, Raw Vault, Business Vault, and Consumption Marts.
				</figcaption>
			</figure>
		);
	}

	if (id === "five-layer-dag") {
		return (
			<figure className="card-cream stack-xs" style={{ margin: "12px 0" }}>
				<svg
					viewBox="0 0 760 185"
					width="100%"
					role="img"
					aria-label="Five-Layer Strict Downward DAG Architecture"
				>
					<title>Five-Layer Strict Downward DAG Architecture</title>
					{[
						[
							"Layer 5 · Adapters",
							"api/, cli/ (118 cmds + mcp_stdio.py)",
							12,
							"#181715",
							"#faf9f5",
						],
						[
							"Layer 4 · Workflow Service",
							"OpenDVService, Visibility Read Models, Freshness",
							46,
							"#fdf4f0",
							"#141413",
						],
						[
							"Layer 3 · Intelligence Engines",
							"agents/, modeling/ (3-Loop CEGAR + V7/V8)",
							80,
							"#eef8f5",
							"#141413",
						],
						[
							"Layer 2 · Domain Cores",
							"project/, grounding/, sources/, parsing/, verifier/, storage/",
							114,
							"#faf9f5",
							"#141413",
						],
						[
							"Layer 1 · Canonical Contracts",
							"models/ StrictModel DTOs, sha256_jcs, 36 ErrorCodes",
							148,
							"#efe9de",
							"#141413",
						],
					].map(([label, desc, y, fill, ink]) => (
						<g key={String(label)}>
							<rect
								x={20}
								y={Number(y)}
								width={720}
								height={28}
								rx={6}
								fill={String(fill)}
								stroke="#d5cdc2"
								strokeWidth={1.2}
							/>
							<text
								x={34}
								y={Number(y) + 18}
								fill={String(ink)}
								fontSize={12}
								fontWeight={700}
							>
								{String(label)}
							</text>
							<text
								x={250}
								y={Number(y) + 18}
								fill={fill === "#181715" ? "#d5cdc2" : "#57554f"}
								fontSize={11.5}
							>
								{String(desc)}
							</text>
						</g>
					))}
				</svg>
				<figcaption className="text-xs text-muted">
					Figure 3 — Enforced downward import DAG across Open-DV Python layers
					1–5.
				</figcaption>
			</figure>
		);
	}

	if (id === "ontology-grounding") {
		return (
			<figure className="card-cream stack-xs" style={{ margin: "12px 0" }}>
				<OntologyView1Svg />
				<figcaption className="text-xs text-muted">
					Dual-stream structured profiling and policy document parsing
					converging via Clarification Hold into verified Graph A.
				</figcaption>
			</figure>
		);
	}

	if (id === "vault-lineage") {
		return (
			<figure className="card-cream stack-xs" style={{ margin: "12px 0" }}>
				<VaultView1Svg />
				<figcaption className="text-xs text-muted">
					End-to-end 5-Zone (Z0–Z4) column lineage on public_am, showing
					Algorithm A.5 key framing, Hub/Link/Satellite separation, and
					automatic PII quarantine to sat_contact_pii.
				</figcaption>
			</figure>
		);
	}

	if (id === "day2-evolution") {
		return (
			<figure className="card-cream stack-xs" style={{ margin: "12px 0" }}>
				<Day2View1Svg />
				<figcaption className="text-xs text-muted">
					Multi-wave additive growth from sealed Wave 1 (LOCK-W001) through Wave
					2 ESG/EXT companion tables and Wave 3 EU LEI crosswalks and
					bi-temporal NAV restatements.
				</figcaption>
			</figure>
		);
	}

	if (id === "horizon-breakage") {
		return (
			<figure className="card-cream stack-xs" style={{ margin: "12px 0" }}>
				<svg
					viewBox="0 0 920 280"
					width="100%"
					role="img"
					aria-label="Gate V8 Horizon Critic Schema Breakage Analysis and 4-Bucket Triage"
				>
					<title>
						Gate V8 Frontier Horizon Critic Schema Breakage Analysis
					</title>
					<defs>
						<marker
							id="hz-arr"
							viewBox="0 0 10 10"
							refX="8"
							refY="5"
							markerWidth="6"
							markerHeight="6"
							orient="auto-start-reverse"
						>
							<path d="M 0 1 L 10 5 L 0 9 z" fill="#57554f" />
						</marker>
					</defs>
					<rect
						x="14"
						y="14"
						width="250"
						height="112"
						rx="9"
						fill="#faf9f5"
						stroke="#d5cdc2"
						strokeWidth="1.5"
					/>
					<text x="28" y="38" fill="#141413" fontSize="12.5" fontWeight="700">
						V1–V7 CERTIFIED IR
					</text>
					<text x="28" y="60" fill="#3d3d3a" fontSize="11.5">
						Structural + DuckDB Verified
					</text>
					<text x="28" y="82" fill="#57554f" fontSize="11">
						• Sealed locks (LOCK-W001)
					</text>
					<text x="28" y="102" fill="#57554f" fontSize="11">
						• ModelingPreferences + Guide
					</text>

					<rect
						x="14"
						y="144"
						width="250"
						height="122"
						rx="9"
						fill="#f5f0e8"
						stroke="#8e8b82"
						strokeWidth="1.5"
					/>
					<text x="28" y="168" fill="#141413" fontSize="12.5" fontWeight="700">
						FragilitySurfaceSummary
					</text>
					<text x="28" y="190" fill="#3d3d3a" fontSize="11">
						6 static python scan vectors:
					</text>
					<text x="28" y="212" fill="#57554f" fontSize="11">
						• hub_bks &amp; candidate_alt_bks
					</text>
					<text x="28" y="232" fill="#57554f" fontSize="11">
						• link_arities &amp; single_active_sats
					</text>
					<text x="28" y="252" fill="#57554f" fontSize="11">
						• narrow_numeric &amp; bitemporal_gaps
					</text>

					<rect
						x="300"
						y="36"
						width="232"
						height="208"
						rx="10"
						fill="#181715"
						stroke="#252320"
						strokeWidth="1.6"
					/>
					<text x="318" y="64" fill="#faf9f5" fontSize="14" fontWeight="700">
						@dv-horizon-critic
					</text>
					<text x="318" y="84" fill="#e8a55a" fontSize="11" fontWeight="700">
						GATE V8 · ISOLATED CRITIC
					</text>
					<text x="318" y="106" fill="#a09d96" fontSize="11">
						FRONTIER_CRITIC · 0 tools
					</text>
					<line x1="318" y1="122" x2="514" y2="122" stroke="#33312d" />
					<text x="318" y="144" fill="#faf9f5" fontSize="11.5" fontWeight="600">
						Stress-tests future waves:
					</text>
					<text x="318" y="168" fill="#d5cdc2" fontSize="11">
						• Evaluates BRK-01..08 modes
					</text>
					<text x="318" y="190" fill="#d5cdc2" fontSize="11">
						• Resilience Score (0–100)
					</text>
					<text x="318" y="212" fill="#5db872" fontSize="11" fontWeight="600">
						• Score &gt;= 85 fast-paths STABLE
					</text>

					{[
						[
							12,
							"#eef8f1",
							"#5db872",
							"#1b5e2d",
							"1. Absorbed Natively (0 Noise)",
							"EXT sats, SAL crosswalks, PII splits in EVO-02/03",
						],
						[
							78,
							"#eef8f5",
							"#5db8a6",
							"#145349",
							"2. Bucket A · Deterministic Steer (<= 1)",
							"SET_BKCC, WIDEN_TYPE, SPLIT_SAT + Instant Revert",
						],
						[
							144,
							"#fdf4f0",
							"#cc785c",
							"#8f442d",
							"3. Bucket B · Human Hold (S6-06)",
							"GuidedDecisionCard: Lock-In vs. Flexible choice",
						],
						[
							210,
							"#faf9f5",
							"#d5cdc2",
							"#141413",
							"4. Bucket C · Long-Term Watchlist",
							"Non-blocking alerts -> GuidedReadinessBrief",
						],
					].map(([y, fill, stroke, tc, title, sub]) => (
						<g key={String(title)}>
							<rect
								x="568"
								y={Number(y)}
								width="338"
								height="58"
								rx="8"
								fill={String(fill)}
								stroke={String(stroke)}
								strokeWidth="1.5"
							/>
							<text
								x="582"
								y={Number(y) + 23}
								fill={String(tc)}
								fontSize="12"
								fontWeight="700"
							>
								{String(title)}
							</text>
							<text x="582" y={Number(y) + 43} fill="#3d3d3a" fontSize="11">
								{String(sub)}
							</text>
						</g>
					))}

					<path
						d="M 264 70 C 282 70, 282 110, 298 110"
						fill="none"
						stroke="#57554f"
						strokeWidth="1.8"
						markerEnd="url(#hz-arr)"
					/>
					<path
						d="M 264 205 C 282 205, 282 170, 298 170"
						fill="none"
						stroke="#57554f"
						strokeWidth="1.8"
						markerEnd="url(#hz-arr)"
					/>
					{[41, 107, 173, 239].map((ty) => (
						<path
							key={ty}
							d={`M 532 140 C 550 140, 550 ${ty}, 566 ${ty}`}
							fill="none"
							stroke="#57554f"
							strokeWidth="1.6"
							markerEnd="url(#hz-arr)"
						/>
					))}
				</svg>
				<figcaption className="text-xs text-muted">
					Gate V8 Frontier Horizon Critic: deterministic constraint &amp; score
					scanning paired with 4-bucket breakage triage, bounded Bucket-A
					auto-steer, and human Lock-In vs. Flexible holds before Wave 1 seals.
				</figcaption>
			</figure>
		);
	}

	return (
		<figure className="card-cream stack-xs" style={{ margin: "12px 0" }}>
			<svg
				viewBox="0 0 760 120"
				width="100%"
				role="img"
				aria-label="3-Loop CEGAR Synthesis and V1-V6b Verification"
			>
				<title>3-Loop CEGAR Synthesis and V1-V6b Verification</title>
				{[
					["Candidate Draft", "Agent + Strategies", 16, "#faf9f5", "#d5cdc2"],
					["Symbolic Gates", "L1 + V1-V5 & V6b", 204, "#eef8f5", "#5db8a6"],
					["DuckDB Prover", "V6 DV-DYN-001..015", 392, "#fdf4f0", "#cc785c"],
					["Certified IR", "Wave Lock + Emit", 580, "#eef8f1", "#5db872"],
				].map(([label, sub, x, fill, stroke]) => (
					<g key={String(label)}>
						<rect
							x={Number(x)}
							y={18}
							width={162}
							height={78}
							rx={8}
							fill={String(fill)}
							stroke={String(stroke)}
							strokeWidth={1.6}
						/>
						<text
							x={Number(x) + 12}
							y={48}
							fill="#141413"
							fontSize={12.5}
							fontWeight={700}
						>
							{String(label)}
						</text>
						<text x={Number(x) + 12} y={69} fill="#57554f" fontSize={11}>
							{String(sub)}
						</text>
					</g>
				))}
			</svg>
			<figcaption className="text-xs text-muted">
				Figure 4 — Counterexample-guided synthesis converging onto certified
				VaultSchemaIR v2.0.
			</figcaption>
		</figure>
	);
}
