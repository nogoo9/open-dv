import type React from "react";

export function VaultView3Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 1114 282"
			role="img"
			aria-label="Interactive Open-DV code architecture across 6 plain-English components and retry feedback"
		>
			<title>Open-DV Engine Architecture: 6 Functional Components</title>
			<defs>
				<marker
					id="vlt-v3-arr"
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
					id="vlt-v3-err"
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

			<rect
				x="10"
				y="10"
				width="352"
				height="214"
				rx="10"
				fill="#fdf4f0"
				stroke="#cc785c"
				strokeWidth="1.5"
			/>
			<text
				x="186"
				y="30"
				textAnchor="middle"
				fill="#8f442d"
				fontSize="12"
				fontWeight="700"
			>
				1. START JOB &amp; AI DRAFTING (ZERO SQL)
			</text>

			<rect
				x="378"
				y="10"
				width="524"
				height="214"
				rx="10"
				fill="#eef8f5"
				stroke="#5db8a6"
				strokeWidth="1.5"
			/>
			<text
				x="640"
				y="30"
				textAnchor="middle"
				fill="#145349"
				fontSize="12"
				fontWeight="700"
			>
				2. AUTOMATED SAFETY CHECKS &amp; SANDBOX TEST
			</text>

			<rect
				x="918"
				y="10"
				width="186"
				height="214"
				rx="10"
				fill="#eef8f1"
				stroke="#5db872"
				strokeWidth="1.5"
			/>
			<text
				x="1011"
				y="30"
				textAnchor="middle"
				fill="#1b5e2d"
				fontSize="12"
				fontWeight="700"
			>
				3. CODE GENERATOR
			</text>

			<line
				className="dia-flow"
				x1="176"
				y1="126"
				x2="194"
				y2="126"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#vlt-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="352"
				y1="126"
				x2="386"
				y2="126"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#vlt-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="544"
				y1="126"
				x2="560"
				y2="126"
				stroke="#145349"
				strokeWidth="2"
				markerEnd="url(#vlt-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="720"
				y1="126"
				x2="736"
				y2="126"
				stroke="#145349"
				strokeWidth="2"
				markerEnd="url(#vlt-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="892"
				y1="126"
				x2="926"
				y2="126"
				stroke="#1b5e2d"
				strokeWidth="2"
				markerEnd="url(#vlt-v3-arr)"
			/>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-job-runner"
				role="button"
				tabIndex={0}
				aria-pressed="true"
			>
				<rect
					x="20"
					y="42"
					width="156"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#cc785c"
					strokeWidth="1.8"
				/>
				<text x="30" y="64" fill="#8f442d" fontSize="12" fontWeight="700">
					1. JOB RUNNER
				</text>
				<text x="30" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Starts &amp; validates
				</text>
				<text x="30" y="110" fill="#3d3d3a" fontSize="12">
					• Checks file drift
				</text>
				<text x="30" y="130" fill="#3d3d3a" fontSize="12">
					• Enforces schemas
				</text>
				<text x="30" y="150" fill="#3d3d3a" fontSize="12">
					• Streams UI status
				</text>
				<text x="30" y="196" fill="#57554f" fontSize="11.5">
					service/ + models/
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-drafter"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="196"
					y="42"
					width="156"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#cc785c"
					strokeWidth="1.8"
				/>
				<text x="206" y="64" fill="#8f442d" fontSize="12" fontWeight="700">
					2. AI DRAFTER
				</text>
				<text x="206" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Drafts JSON only
				</text>
				<text x="206" y="110" fill="#3d3d3a" fontSize="12">
					• Plans tables
				</text>
				<text x="206" y="130" fill="#3d3d3a" fontSize="12">
					• Splits &gt;40 tables
				</text>
				<text x="206" y="150" fill="#3d3d3a" fontSize="12">
					• 0 SQL written
				</text>
				<text x="206" y="196" fill="#57554f" fontSize="11.5">
					modeling/ + agents/
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-autofixer"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="388"
					y="42"
					width="156"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#5db8a6"
					strokeWidth="1.8"
				/>
				<text x="398" y="64" fill="#145349" fontSize="12" fontWeight="700">
					3. AUTO-FIXER
				</text>
				<text x="398" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Repairs L1 drift
				</text>
				<text x="398" y="110" fill="#3d3d3a" fontSize="12">
					• Joins worker JSON
				</text>
				<text x="398" y="130" fill="#3d3d3a" fontSize="12">
					• Adds hash recipes
				</text>
				<text x="398" y="150" fill="#3d3d3a" fontSize="12">
					• Tags missed cols
				</text>
				<text x="398" y="196" fill="#57554f" fontSize="11.5">
					verifier/l1_*.py
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-linter"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="562"
					y="42"
					width="158"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#5db8a6"
					strokeWidth="1.8"
				/>
				<text x="572" y="64" fill="#145349" fontSize="12" fontWeight="700">
					4. RULE CHECKER
				</text>
				<text x="572" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Linter (no DB)
				</text>
				<text x="572" y="110" fill="#3d3d3a" fontSize="12">
					• Blocks bad joins
				</text>
				<text x="572" y="130" fill="#3d3d3a" fontSize="12">
					• Splits PII emails
				</text>
				<text x="572" y="150" fill="#3d3d3a" fontSize="12">
					• V1–V5 + V6b + V7/V8
				</text>
				<text x="572" y="196" fill="#57554f" fontSize="11.5">
					verifier/v1..v6b
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-sandbox"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="738"
					y="42"
					width="154"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#5db8a6"
					strokeWidth="1.8"
				/>
				<text x="748" y="64" fill="#145349" fontSize="12" fontWeight="700">
					5. TEST SANDBOX
				</text>
				<text x="748" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Runs sample 2x
				</text>
				<text x="748" y="110" fill="#3d3d3a" fontSize="12">
					• Temp DuckDB
				</text>
				<text x="748" y="130" fill="#3d3d3a" fontSize="12">
					• Proves 0 dupes
				</text>
				<text x="748" y="150" fill="#3d3d3a" fontSize="12">
					• Checks Zero Keys
				</text>
				<text x="748" y="196" fill="#57554f" fontSize="11.5">
					prover/duckdb_prover
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-compiler"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="928"
					y="42"
					width="166"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#5db872"
					strokeWidth="1.8"
				/>
				<text x="938" y="64" fill="#1b5e2d" fontSize="12" fontWeight="700">
					6. SQL GENERATOR
				</text>
				<text x="938" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Writes 11 targets
				</text>
				<text x="938" y="110" fill="#3d3d3a" fontSize="12">
					• SQL &amp; dbt files
				</text>
				<text x="938" y="130" fill="#3d3d3a" fontSize="12">
					• Alg A.5 parity
				</text>
				<text x="938" y="150" fill="#3d3d3a" fontSize="12">
					• Exports .opendv.zip
				</text>
				<text x="938" y="196" fill="#57554f" fontSize="11.5">
					sql_compiler/
				</text>
			</g>

			<path
				className="dia-heal-arc"
				d="M 641 212 L 641 252 L 274 252 L 274 214"
				fill="none"
				stroke="#c64545"
				strokeWidth="2"
				markerEnd="url(#vlt-v3-err)"
			/>
			<path
				className="dia-heal-arc"
				d="M 815 212 L 815 252 L 641 252"
				fill="none"
				stroke="#c64545"
				strokeWidth="2"
			/>
			<rect
				x="296"
				y="238"
				width="516"
				height="28"
				rx="6"
				fill="#fdf2f2"
				stroke="#c64545"
				strokeWidth="1.4"
			/>
			<text
				x="554"
				y="256"
				textAnchor="middle"
				fill="#8c2323"
				fontSize="11.5"
				fontWeight="700"
			>
				Auto-Retry Loop: Rule or test fails -&gt; send exact error back to AI to
				fix
			</text>

			<rect
				x="20"
				y="238"
				width="234"
				height="28"
				rx="6"
				fill="#fff8ee"
				stroke="#e8a55a"
				strokeWidth="1.4"
			/>
			<text
				x="137"
				y="256"
				textAnchor="middle"
				fill="#8a5112"
				fontSize="11.5"
				fontWeight="700"
			>
				Pause for Human: Ambiguous -&gt; UI Hold
			</text>
		</svg>
	);
}
