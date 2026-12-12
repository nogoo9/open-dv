import type React from "react";

export function OntologyView3Svg(): React.JSX.Element {
	return (
		<svg
			className="dia"
			viewBox="0 0 1114 282"
			role="img"
			aria-label="Interactive Open-DV ontology discovery architecture across 6 plain-English software components"
		>
			<title>
				Ontology Discovery Engine Architecture: 6 Functional Components
			</title>
			<defs>
				<marker
					id="ont-v3-arr"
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
					id="ont-v3-err"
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
				fill="#eef8f5"
				stroke="#5db8a6"
				strokeWidth="1.5"
			/>
			<text
				x="186"
				y="30"
				textAnchor="middle"
				fill="#145349"
				fontSize="12"
				fontWeight="700"
			>
				1. LOCAL SCANNERS (ON-DEVICE, ZERO AI)
			</text>

			<rect
				x="378"
				y="10"
				width="352"
				height="214"
				rx="10"
				fill="#fff8ee"
				stroke="#e8a55a"
				strokeWidth="1.5"
			/>
			<text
				x="554"
				y="30"
				textAnchor="middle"
				fill="#8a5112"
				fontSize="12"
				fontWeight="700"
			>
				2. READ-ONLY SCOUTS &amp; FIBO MATCHING
			</text>

			<rect
				x="746"
				y="10"
				width="358"
				height="214"
				rx="10"
				fill="#fdf4f0"
				stroke="#cc785c"
				strokeWidth="1.5"
			/>
			<text
				x="925"
				y="30"
				textAnchor="middle"
				fill="#8f442d"
				fontSize="12"
				fontWeight="700"
			>
				3. COORDINATOR, HOLD &amp; VERIFIED COMMIT
			</text>

			<circle
				cx="186"
				cy="126"
				r="10"
				fill="#faf9f5"
				stroke="#5db8a6"
				strokeWidth="1.5"
			/>
			<text
				x="186"
				y="130"
				textAnchor="middle"
				fill="#145349"
				fontSize="12"
				fontWeight="700"
			>
				+
			</text>
			<line
				className="dia-flow"
				x1="352"
				y1="126"
				x2="386"
				y2="126"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#ont-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="544"
				y1="126"
				x2="562"
				y2="126"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#ont-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="720"
				y1="126"
				x2="754"
				y2="126"
				stroke="#8f442d"
				strokeWidth="2"
				markerEnd="url(#ont-v3-arr)"
			/>
			<line
				className="dia-flow"
				x1="914"
				y1="126"
				x2="932"
				y2="126"
				stroke="#1b5e2d"
				strokeWidth="2"
				markerEnd="url(#ont-v3-arr)"
			/>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-table-scanner"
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
					stroke="#5db8a6"
					strokeWidth="1.8"
				/>
				<text x="30" y="64" fill="#145349" fontSize="12" fontWeight="700">
					1. TABLE SCANNER
				</text>
				<text x="30" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Profiles CSV/Parq
				</text>
				<text x="30" y="110" fill="#3d3d3a" fontSize="12">
					• Measures overlaps
				</text>
				<text x="30" y="130" fill="#3d3d3a" fontSize="12">
					• Masks PII locally
				</text>
				<text x="30" y="150" fill="#3d3d3a" fontSize="12">
					• Builds Graph B
				</text>
				<text x="30" y="196" fill="#57554f" fontSize="11.5">
					sources/profiler.py
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-doc-scanner"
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
					stroke="#5db8a6"
					strokeWidth="1.8"
				/>
				<text x="206" y="64" fill="#145349" fontSize="12" fontWeight="700">
					2. DOC SCANNER
				</text>
				<text x="206" y="84" fill="#141413" fontSize="12" fontWeight="700">
					doc_scan + OCR
				</text>
				<text x="206" y="110" fill="#3d3d3a" fontSize="12">
					• liteparse + Pillow
				</text>
				<text x="206" y="130" fill="#3d3d3a" fontSize="12">
					• OCR scan gate
				</text>
				<text x="206" y="150" fill="#3d3d3a" fontSize="12">
					• Masks PII locally
				</text>
				<text x="206" y="196" fill="#57554f" fontSize="11.5">
					parsing/_engine.py
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-scouts"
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
					stroke="#e8a55a"
					strokeWidth="1.8"
				/>
				<text x="398" y="64" fill="#8a5112" fontSize="12" fontWeight="700">
					3. AI SCOUTS
				</text>
				<text x="398" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Read-only readers
				</text>
				<text x="398" y="110" fill="#3d3d3a" fontSize="12">
					• Table cluster map
				</text>
				<text x="398" y="130" fill="#3d3d3a" fontSize="12">
					• Soft-pooled blocks
				</text>
				<text x="398" y="150" fill="#3d3d3a" fontSize="12">
					• Cannot edit Graph
				</text>
				<text x="398" y="196" fill="#57554f" fontSize="11.5">
					agents/*-scout
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-matcher"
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
					stroke="#e8a55a"
					strokeWidth="1.8"
				/>
				<text x="574" y="64" fill="#8a5112" fontSize="12" fontWeight="700">
					4. FIBO MATCHER
				</text>
				<text x="574" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Scores &amp; receipts
				</text>
				<text x="574" y="110" fill="#3d3d3a" fontSize="12">
					• FIBO &gt;= 0.65 score
				</text>
				<text x="574" y="130" fill="#3d3d3a" fontSize="12">
					• Mints receipts
				</text>
				<text x="574" y="150" fill="#3d3d3a" fontSize="12">
					• Verifies quotes
				</text>
				<text x="574" y="196" fill="#57554f" fontSize="11.5">
					grounding/ + cite
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-coordinator"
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
					stroke="#cc785c"
					strokeWidth="1.8"
				/>
				<text x="766" y="64" fill="#8f442d" fontSize="12" fontWeight="700">
					5. COORDINATOR
				</text>
				<text x="766" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Merges &amp; asks UI
				</text>
				<text x="766" y="110" fill="#3d3d3a" fontSize="12">
					• Pauses on ties
				</text>
				<text x="766" y="130" fill="#3d3d3a" fontSize="12">
					• Merges table+doc
				</text>
				<text x="766" y="150" fill="#3d3d3a" fontSize="12">
					• Emits _AOps JSON
				</text>
				<text x="766" y="196" fill="#57554f" fontSize="11.5">
					ontology-first-mate
				</text>
			</g>

			{/* biome-ignore lint/a11y/useSemanticElements: HTML <button> is invalid inside SVG <g> */}
			<g
				data-comp-btn="comp-commit-gate"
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
					6. COMMIT GATE
				</text>
				<text x="944" y="84" fill="#141413" fontSize="12" fontWeight="700">
					Seals Graph A
				</text>
				<text x="944" y="110" fill="#3d3d3a" fontSize="12">
					• Checks receipts
				</text>
				<text x="944" y="130" fill="#3d3d3a" fontSize="12">
					• Checks 1-5 &amp; Gate V4
				</text>
				<text x="944" y="150" fill="#3d3d3a" fontSize="12">
					• Locks JCS hash
				</text>
				<text x="944" y="196" fill="#57554f" fontSize="11.5">
					service/ + verifier/
				</text>
			</g>

			<path
				className="dia-heal-arc"
				d="M 1014 212 L 1014 252 L 835 252 L 835 214"
				fill="none"
				stroke="#c64545"
				strokeWidth="2"
				markerEnd="url(#ont-v3-err)"
			/>
			<rect
				x="540"
				y="238"
				width="554"
				height="28"
				rx="6"
				fill="#fdf2f2"
				stroke="#c64545"
				strokeWidth="1.4"
			/>
			<text
				x="817"
				y="256"
				textAnchor="middle"
				fill="#8c2323"
				fontSize="11.5"
				fontWeight="700"
			>
				Gate Reject: Missing receipt, bad quote, or 409/422 -&gt; retry or Hold
			</text>

			<rect
				x="20"
				y="238"
				width="494"
				height="28"
				rx="6"
				fill="#fff8ee"
				stroke="#e8a55a"
				strokeWidth="1.4"
			/>
			<text
				x="267"
				y="256"
				textAnchor="middle"
				fill="#8a5112"
				fontSize="11.5"
				fontWeight="700"
			>
				Human Checkpoints: Scanned PDF OCR consent &amp; Key Ambiguity Hold
			</text>
		</svg>
	);
}
