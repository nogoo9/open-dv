import { useId, useState } from "react";
import type { DocumentScanPoolSummary } from "../api/visibilityTypes";

export interface DocumentScanSummaryCardProps {
	summary: DocumentScanPoolSummary | null | undefined;
	defaultExpanded?: boolean;
}

export function DocumentScanSummaryCard({
	summary,
	defaultExpanded = false,
}: DocumentScanSummaryCardProps) {
	const [expanded, setExpanded] = useState(defaultExpanded);
	const bodyId = useId();

	if (!summary) return null;
	const guesses = summary.decoded_guesses ?? [];
	const groups = Object.entries(summary.table_doc_groups ?? {});
	const policySections = summary.global_policy_sections ?? [];
	const gating = Object.entries(summary.gating_counts ?? {});
	if (
		guesses.length === 0 &&
		groups.length === 0 &&
		policySections.length === 0 &&
		gating.length === 0
	) {
		return null;
	}

	return (
		<section
			className="card-subtle stack-xs"
			aria-label="Document and Table Scan Summary"
		>
			<div className="row-between" style={{ gap: 8, flexWrap: "wrap" }}>
				<button
					type="button"
					className="btn btn-sm discovery-toggle-btn"
					aria-expanded={expanded}
					aria-controls={bodyId}
					onClick={() => setExpanded((prev) => !prev)}
				>
					<span>{expanded ? "▾" : "▸"}</span>
					<span>Document &amp; Table Scan</span>
				</button>
				<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
					<span className="pill">{guesses.length} decoded tables</span>
					<span className="pill">{groups.length} table-doc groups</span>
					{policySections.length > 0 && (
						<span className="pill">
							{policySections.length} policy sections
						</span>
					)}
				</div>
			</div>

			{expanded && (
				<div id={bodyId} className="stack-sm">
					{gating.length > 0 && (
						<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
							{gating.map(([k, v]) => (
								<span key={k} className="pill mono text-xs">
									{k.replaceAll("_", " ")}: {v}
								</span>
							))}
						</div>
					)}

					{guesses.length > 0 && (
						<div className="stack-xs">
							<strong className="text-xs text-muted">
								Decoded Table Meanings
							</strong>
							{guesses.map((g) => (
								<div key={g.table_id} className="card-cream stack-xs text-xs">
									<div className="row-between">
										<span className="mono font-semibold">{g.table_id}</span>
										<span className="pill mono">
											conf {Math.round(g.confidence * 100)}%
										</span>
									</div>
									<div>{g.plain_english_meaning}</div>
									{(g.query_terms?.length ?? 0) > 0 && (
										<div className="text-muted mono">
											Terms: {(g.query_terms ?? []).slice(0, 8).join(", ")}
										</div>
									)}
								</div>
							))}
						</div>
					)}

					{groups.length > 0 && (
						<div className="stack-xs">
							<strong className="text-xs text-muted">
								Soft Table-Document Groups
							</strong>
							<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
								{groups.map(([cid, blkIds]) => (
									<span key={cid} className="pill mono text-xs">
										{cid}: {blkIds.length} block(s)
									</span>
								))}
							</div>
						</div>
					)}

					{policySections.length > 0 && (
						<div className="stack-xs">
							<strong className="text-xs text-muted">
								Cross-Cutting Policy Sections
							</strong>
							<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
								{policySections.map((sec) => (
									<span key={sec} className="pill mono text-xs">
										{sec}
									</span>
								))}
							</div>
						</div>
					)}
				</div>
			)}
		</section>
	);
}
