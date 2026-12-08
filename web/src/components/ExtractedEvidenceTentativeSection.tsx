import type {
	OntologyConceptDetailResp,
	TentativeConceptItem,
} from "../api/openapi";
import type { OntologyEditorState } from "../store/projectStore";

export interface ExtractedEvidenceTentativeSectionProps {
	detail: OntologyConceptDetailResp;
	ontologyState: OntologyEditorState;
	staging: boolean;
	onConfirmTentative: (
		item: TentativeConceptItem,
		detail: OntologyConceptDetailResp,
	) => void;
	onDismissTentative: (item: TentativeConceptItem) => void;
	onUndoTentative: (item: TentativeConceptItem) => void;
}

export function ExtractedEvidenceTentativeSection({
	detail,
	ontologyState,
	staging,
	onConfirmTentative,
	onDismissTentative,
	onUndoTentative,
}: ExtractedEvidenceTentativeSectionProps) {
	const items = detail.tentative_items ?? [];
	if (items.length === 0) return null;

	const committedSet = new Set(ontologyState.committedProposalIds);
	const dismissedSet = new Set(ontologyState.dismissedProposalIds);

	return (
		<section
			className="card-subtle stack-sm"
			aria-label="Needs Confirmation"
			style={{ borderLeft: "3px solid var(--warn, #d97706)" }}
		>
			<div className="row-between">
				<strong className="text-sm">Needs Confirmation ({items.length})</strong>
				<span className="pill pill-warn">Individual Review Required</span>
			</div>
			<div className="stack-xs">
				{items.map((item) => {
					const queuedAccept = committedSet.has(item.candidate_id);
					const queuedDismiss = dismissedSet.has(item.candidate_id);
					const confPct = Math.round((item.match.confidence_point ?? 0) * 100);
					const samples = item.match.sample_values ?? [];
					return (
						<div key={item.candidate_id} className="card-cream stack-xs">
							<div className="row-between" style={{ gap: 8 }}>
								<span className="mono text-sm font-semibold">
									{item.match.table_id}.{item.match.col_name}
								</span>
								<div className="row gap-sm">
									<span className="pill pill-warn">
										{item.match.suggested_label} ({confPct}%)
									</span>
									{queuedAccept && (
										<span className="pill pill-ok">Queued Accept</span>
									)}
									{queuedDismiss && (
										<span className="pill pill-err">Queued Dismiss</span>
									)}
								</div>
							</div>
							{item.match.review_reason && (
								<span className="text-xs text-muted">
									{item.match.review_reason}
								</span>
							)}
							{samples.length > 0 && (
								<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
									<span className="text-xs text-muted">Samples:</span>
									{samples.map((sv) => (
										<span key={sv} className="pill mono">
											{sv}
										</span>
									))}
								</div>
							)}
							<div className="row gap-sm">
								<button
									type="button"
									className="btn btn-primary btn-sm"
									disabled={staging || queuedAccept}
									onClick={() => onConfirmTentative(item, detail)}
								>
									{queuedAccept ? "Confirmed" : "Confirm"}
								</button>
								<button
									type="button"
									className="btn btn-sm"
									disabled={staging || queuedDismiss}
									onClick={() => onDismissTentative(item)}
								>
									{queuedDismiss ? "Dismissed" : "Dismiss"}
								</button>
								{(queuedAccept || queuedDismiss) && (
									<button
										type="button"
										className="btn btn-sm btn-ghost"
										disabled={staging}
										onClick={() => onUndoTentative(item)}
									>
										Undo
									</button>
								)}
							</div>
						</div>
					);
				})}
			</div>
		</section>
	);
}
