import type React from "react";

export function Day2View3Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 1114 282"
			role="img"
			aria-label="Interactive Open-DV Day-2 ops code architecture across 6 plain-English components"
		>
			<title>
				Day-2 Evolution Engine Architecture: 6 Functional Components
			</title>
			<defs>
				<marker
					id="d2-v3-arr"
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
					id="d2-v3-err"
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
				1. SEAL BASELINE &amp; DETECT CHANGE
			</text>

			<rect
				x="378"
				y="10"
				width="352"
				height="214"
				rx="10"
				fill="#eef8f5"
				stroke="#5db8a6"
				strokeWidth="1.5"
			/>
			<text
				x="554"
				y="30"
				textAnchor="middle"
				fill="#145349"
				fontSize="12"
				fontWeight="700"
			>
				2. ADDITIVE PLANNER &amp; LOCK GUARD
			</text>

			<rect
				x="746"
				y="10"
				width="358"
				height="214"
				rx="10"
				fill="#eef8f1"
				stroke="#5db872"
				strokeWidth="1.5"
			/>
			<text
				x="925"
				y="30"
				textAnchor="middle"
				fill="#1b5e2d"
				fontSize="12"
				fontWeight="700"
			>
				3. MIGRATION EMITTER &amp; UPGRADE TEST
			</text>

			<line
				className="dia-flow"
				x1="176"
				y1="126"
				x2="194"
				y2="126"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#d2-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="352"
				y1="126"
				x2="386"
				y2="126"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#d2-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="544"
				y1="126"
				x2="562"
				y2="126"
				stroke="#145349"
				strokeWidth="2"
				markerEnd="url(#d2-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="720"
				y1="126"
				x2="754"
				y2="126"
				stroke="#1b5e2d"
				strokeWidth="2"
				markerEnd="url(#d2-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="914"
				y1="126"
				x2="932"
				y2="126"
				stroke="#1b5e2d"
				strokeWidth="2"
				markerEnd="url(#d2-v3-arr)"
			/>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="d2-sealer"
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
					1. WAVE SEALER
				</text>
				<text x="30" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Locks Wave 1
				</text>
				<text x="30" y="110" fill="#3d3d3a" fontSize="12">
					• Saves LOCK-W001
				</text>
				<text x="30" y="130" fill="#3d3d3a" fontSize="12">
					• Pins Hub &amp; Col IDs
				</text>
				<text x="30" y="150" fill="#3d3d3a" fontSize="12">
					• Opens Wave N+1
				</text>
				<text x="30" y="196" fill="#57554f" fontSize="11.5">
					service/ + project/
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="d2-watch"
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
					2. DRIFT WATCH
				</text>
				<text x="206" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Spots new data
				</text>
				<text x="206" y="110" fill="#3d3d3a" fontSize="12">
					• Flags stale waves
				</text>
				<text x="206" y="130" fill="#3d3d3a" fontSize="12">
					• Diffs new files
				</text>
				<text x="206" y="150" fill="#3d3d3a" fontSize="12">
					• 5 freshness axes
				</text>
				<text x="206" y="196" fill="#57554f" fontSize="11.5">
					freshness + sources/
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="d2-planner"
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
					3. WAVE PLANNER
				</text>
				<text x="398" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Designs +W00N
				</text>
				<text x="398" y="110" fill="#3d3d3a" fontSize="12">
					• Keeps W1 untouched
				</text>
				<text x="398" y="130" fill="#3d3d3a" fontSize="12">
					• Adds EXT / SAL Sats
				</text>
				<text x="398" y="150" fill="#3d3d3a" fontSize="12">
					• V8 Horizon check
				</text>
				<text x="398" y="196" fill="#57554f" fontSize="11.5">
					modeling/horizon.py
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="d2-guard"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="564"
					y="42"
					width="156"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#5db8a6"
					strokeWidth="1.8"
				/>
				<text x="574" y="64" fill="#145349" fontSize="12" fontWeight="700">
					4. LOCK GUARD
				</text>
				<text x="574" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Checks EVO-01..08
				</text>
				<text x="574" y="110" fill="#3d3d3a" fontSize="12">
					• Bans DROP/in-place
				</text>
				<text x="574" y="130" fill="#3d3d3a" fontSize="12">
					• Allows type widen
				</text>
				<text x="574" y="150" fill="#3d3d3a" fontSize="12">
					• Checks field IDs
				</text>
				<text x="574" y="196" fill="#57554f" fontSize="11.5">
					verifier/_v5_evo
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="d2-migrator"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="756"
					y="42"
					width="158"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#5db872"
					strokeWidth="1.8"
				/>
				<text x="766" y="64" fill="#1b5e2d" fontSize="12" fontWeight="700">
					5. MIGRATOR
				</text>
				<text x="766" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Emits V002..V00N
				</text>
				<text x="766" y="110" fill="#3d3d3a" fontSize="12">
					• CREATE new tables
				</text>
				<text x="766" y="130" fill="#3d3d3a" fontSize="12">
					• EVO-04 widen SQL
				</text>
				<text x="766" y="150" fill="#3d3d3a" fontSize="12">
					• 0 Z2 column drops
				</text>
				<text x="766" y="196" fill="#57554f" fontSize="11.5">
					wave_migrator.py
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="d2-prover"
				role="button"
				tabIndex={0}
				aria-pressed="false"
			>
				<rect
					x="934"
					y="42"
					width="160"
					height="170"
					rx="8"
					fill="#faf9f5"
					stroke="#5db872"
					strokeWidth="1.8"
				/>
				<text x="944" y="64" fill="#1b5e2d" fontSize="12" fontWeight="700">
					6. UPGRADE TEST
				</text>
				<text x="944" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Proves W1 -&gt; W2
				</text>
				<text x="944" y="110" fill="#3d3d3a" fontSize="12">
					• Runs V001 + V002
				</text>
				<text x="944" y="130" fill="#3d3d3a" fontSize="12">
					• Proves W1 rows ok
				</text>
				<text x="944" y="150" fill="#3d3d3a" fontSize="12">
					• Exports .opendv.zip
				</text>
				<text x="944" y="196" fill="#57554f" fontSize="11.5">
					prover/duckdb_prover
				</text>
			</g>

			<path
				className="dia-heal-arc"
				d="M 642 212 L 642 252 L 466 252 L 466 214"
				fill="none"
				stroke="#c64545"
				strokeWidth="2"
				markerEnd="url(#d2-v3-err)"
			/>
			<path
				className="dia-heal-arc"
				d="M 1014 212 L 1014 252 L 642 252"
				fill="none"
				stroke="#c64545"
				strokeWidth="2"
			/>
			<rect
				x="486"
				y="238"
				width="520"
				height="28"
				rx="6"
				fill="#fdf2f2"
				stroke="#c64545"
				strokeWidth="1.4"
			/>
			<text
				x="746"
				y="256"
				textAnchor="middle"
				fill="#8c2323"
				fontSize="11.5"
				fontWeight="700"
			>
				Lock Violation (DV-EVO-001..008): Rejects breaking edit -&gt; retry
				additively
			</text>

			<rect
				x="20"
				y="238"
				width="430"
				height="28"
				rx="6"
				fill="#fff8ee"
				stroke="#e8a55a"
				strokeWidth="1.4"
			/>
			<text
				x="235"
				y="256"
				textAnchor="middle"
				fill="#8a5112"
				fontSize="11.5"
				fontWeight="700"
			>
				Seal Checkpoint: Human seals Wave -&gt; writes immutable LOCK-W00N
			</text>
		</svg>
	);
}
