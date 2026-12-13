import type {
	ContradictionProvenance,
	DocumentCitationRef,
} from "../api/openapi";

const CHECK_TITLES: Record<ContradictionProvenance["check_id"], string> = {
	ENUM_DOMAIN_MISMATCH: "Enumeration Values vs. Observed Data",
	BK_UNIQUENESS_OR_LOCK: "Business Key Uniqueness / Lock Conflict",
	POPULATED_COL_DEPRECATION: "Populated Column Deprecation Claim",
	KEYLESS_VALUE_OBJECT_SPLIT: "Keyless Multi-Column Split",
	PII_DISMISSAL: "Sensitivity Safeguard Preserved",
	RELATIONSHIP_CONTAINMENT_MISMATCH: "Relationship Values vs. Observed Data",
};

export interface ContradictionCardsProps {
	contradictions: readonly ContradictionProvenance[];
	onSelectCitation?: (citation: DocumentCitationRef) => void;
}

export function ContradictionCards({
	contradictions,
	onSelectCitation,
}: ContradictionCardsProps) {
	if (!contradictions || contradictions.length === 0) return null;

	const seenKeys = new Map<string, number>();
	return (
		<section className="stack-sm" aria-label="Prose and Schema Contradictions">
			{contradictions.map((c) => {
				const base = `${c.check_id}-${c.table_id}-${c.column_name ?? ""}-${c.disposition}`;
				const occ = (seenKeys.get(base) ?? 0) + 1;
				seenKeys.set(base, occ);
				const cardKey = occ === 1 ? base : `${base}#${occ}`;
				return (
					<div key={cardKey} className="banner banner-warn stack-xs">
						<div className="row-between" style={{ gap: 8, flexWrap: "wrap" }}>
							<div className="row gap-sm">
								<span className="pill pill-warn">
									Prose / Schema Contradiction
								</span>
								<strong className="text-sm">
									{CHECK_TITLES[c.check_id] ?? c.check_id}
								</strong>
							</div>
							<span className="pill text-xs">
								{c.disposition === "REJECTED"
									? "Quarantined"
									: "Needs Steward Confirmation"}
							</span>
						</div>

						<div
							className="split-grid text-xs"
							style={{ gridTemplateColumns: "1fr 1fr", gap: 8 }}
						>
							<div className="card-cream stack-xs">
								<strong className="text-muted">
									Schema Profile Fact ({c.table_id}
									{c.column_name ? `.${c.column_name}` : ""})
								</strong>
								<div>{c.schema_fact}</div>
							</div>
							<div className="card-cream stack-xs">
								<strong className="text-muted">Prose Claim</strong>
								<div>{c.prose_claim}</div>
							</div>
						</div>

						{c.citation && (
							<div className="row-between" style={{ gap: 8, flexWrap: "wrap" }}>
								<span className="text-xs text-muted">
									“{c.citation.verbatim_quote}”
								</span>
								{onSelectCitation && (
									<button
										type="button"
										className="btn btn-cite btn-sm"
										onClick={() => c.citation && onSelectCitation(c.citation)}
									>
										Inspect {c.citation.doc_id} p.{c.citation.page_number}
									</button>
								)}
							</div>
						)}
					</div>
				);
			})}
		</section>
	);
}
