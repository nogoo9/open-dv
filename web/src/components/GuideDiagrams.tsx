export function GuideDiagram({ id }: { id: string }) {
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
							"api/, cli/ (84 cmds), mcp_server/",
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
							"grounding/, parsing/, modeling/ (3-Loop CEGAR)",
							80,
							"#eef8f5",
							"#141413",
						],
						[
							"Layer 2 · Domain Cores",
							"project/ SQLite, storage/ Prover, verifier/ V1-V6b",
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
					["Symbolic Gates", "V1-V5 & V6b Lint", 204, "#eef8f5", "#5db8a6"],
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
