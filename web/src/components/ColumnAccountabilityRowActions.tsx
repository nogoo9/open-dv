import { useMemo, useState } from "react";
import type {
	ColumnAccountabilityEntry,
	OntologyConceptDetailResp,
	OntologyConceptSummary,
} from "../api/openapi";

export interface ColumnAccountabilityRowActionsProps {
	entry: ColumnAccountabilityEntry;
	concepts: readonly OntologyConceptSummary[];
	ensureConceptDetail: (
		conceptUri: string,
	) => Promise<OntologyConceptDetailResp | null>;
	onConfirmTentative: (
		entry: ColumnAccountabilityEntry,
		parentDetail: OntologyConceptDetailResp | null,
	) => void;
	onManualBind: (
		entry: ColumnAccountabilityEntry,
		targetDetail: OntologyConceptDetailResp,
	) => void;
	onManualExclude: (
		entry: ColumnAccountabilityEntry,
		rationale: string,
	) => void;
	onUndo: (entry: ColumnAccountabilityEntry) => void;
	isQueued: boolean;
	disabled?: boolean;
}

type ActionMode = "none" | "bind" | "exclude";

export function ColumnAccountabilityRowActions({
	entry,
	concepts,
	ensureConceptDetail,
	onConfirmTentative,
	onManualBind,
	onManualExclude,
	onUndo,
	isQueued,
	disabled = false,
}: ColumnAccountabilityRowActionsProps) {
	const [mode, setMode] = useState<ActionMode>("none");
	const [search, setSearch] = useState("");
	const [selectedUri, setSelectedUri] = useState("");
	const [rationale, setRationale] = useState("");
	const [busy, setBusy] = useState(false);

	const conceptOptions = useMemo(() => {
		const onlyConcepts = concepts.filter(
			(c) => (c.item_kind ?? "concept") === "concept",
		);
		const q = search.trim().toLowerCase();
		if (!q) return onlyConcepts;
		return onlyConcepts.filter(
			(c) =>
				c.concept_name.toLowerCase().includes(q) ||
				c.concept_uri.toLowerCase().includes(q),
		);
	}, [concepts, search]);

	const effectiveUri =
		(selectedUri && conceptOptions.some((c) => c.concept_uri === selectedUri)
			? selectedUri
			: conceptOptions[0]?.concept_uri) ?? "";

	const trimmedRationale = rationale.trim();
	const rationaleValid = trimmedRationale.length >= 15;

	const handleConfirmTentative = async () => {
		if (disabled || busy) return;
		setBusy(true);
		try {
			const uri = entry.tentative_concept_uri;
			const parentDetail = uri ? await ensureConceptDetail(uri) : null;
			onConfirmTentative(entry, parentDetail);
		} finally {
			setBusy(false);
		}
	};

	const handleBind = async () => {
		if (disabled || busy || !effectiveUri) return;
		setBusy(true);
		try {
			const detail = await ensureConceptDetail(effectiveUri);
			if (!detail) return;
			onManualBind(entry, detail);
			setMode("none");
		} finally {
			setBusy(false);
		}
	};

	const handleExclude = () => {
		if (disabled || busy || !rationaleValid) return;
		onManualExclude(entry, trimmedRationale);
		setMode("none");
	};

	const match = entry.tentative_match;
	const confPct =
		match?.confidence_point != null
			? Math.round(match.confidence_point * 100)
			: null;

	return (
		<div className="stack-xs" style={{ marginTop: 6 }}>
			{entry.state === "NEEDS_CONFIRMATION" && match && (
				<div className="stack-xs">
					<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
						<span className="pill pill-warn">
							Suggested: {match.suggested_label}
							{confPct != null ? ` (${confPct}%)` : ""}
						</span>
						{(match.sample_values ?? []).map((sv) => (
							<span key={sv} className="pill mono">
								{sv}
							</span>
						))}
					</div>
					{match.review_reason && (
						<span className="text-xs text-muted">{match.review_reason}</span>
					)}
				</div>
			)}

			<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
				{entry.state === "NEEDS_CONFIRMATION" && (
					<button
						type="button"
						className="btn btn-primary btn-sm"
						disabled={disabled || busy}
						onClick={() => void handleConfirmTentative()}
					>
						Confirm
					</button>
				)}
				<button
					type="button"
					className="btn btn-sm"
					disabled={disabled || busy || conceptOptions.length === 0}
					aria-pressed={mode === "bind"}
					onClick={() => setMode((m) => (m === "bind" ? "none" : "bind"))}
				>
					Map to Concept
				</button>
				<button
					type="button"
					className="btn btn-sm"
					disabled={disabled || busy}
					aria-pressed={mode === "exclude"}
					onClick={() => setMode((m) => (m === "exclude" ? "none" : "exclude"))}
				>
					Exclude
				</button>
				{isQueued && (
					<button
						type="button"
						className="btn btn-sm btn-ghost"
						disabled={disabled || busy}
						onClick={() => onUndo(entry)}
					>
						Undo
					</button>
				)}
			</div>

			{mode === "bind" && (
				<section
					className="card-cream stack-xs"
					aria-label={`Map ${entry.table_id}.${entry.col_name} to concept`}
				>
					<input
						type="search"
						className="input"
						aria-label={`Filter concepts for ${entry.col_name}`}
						placeholder="Search target concepts..."
						value={search}
						onChange={(e) => setSearch(e.target.value)}
					/>
					<div className="row gap-sm">
						<select
							className="select"
							aria-label={`Target concept for ${entry.col_name}`}
							value={effectiveUri}
							onChange={(e) => setSelectedUri(e.target.value)}
						>
							{conceptOptions.map((c) => (
								<option key={c.concept_uri} value={c.concept_uri}>
									{c.concept_name} ({c.layer ?? "committed"})
								</option>
							))}
						</select>
						<button
							type="button"
							className="btn btn-primary btn-sm"
							disabled={disabled || busy || !effectiveUri}
							onClick={() => void handleBind()}
						>
							Bind
						</button>
					</div>
				</section>
			)}

			{mode === "exclude" && (
				<section
					className="card-cream stack-xs"
					aria-label={`Exclude ${entry.table_id}.${entry.col_name}`}
				>
					<input
						type="text"
						className="input"
						aria-label={`Exclusion rationale for ${entry.col_name}`}
						placeholder="Steward exclusion rationale (min 15 characters)..."
						value={rationale}
						onChange={(e) => setRationale(e.target.value)}
					/>
					<div className="row-between">
						<span className="text-xs text-muted">
							{rationaleValid
								? "Ready to queue Steward Excluded."
								: `Enter at least 15 characters (${trimmedRationale.length}/15).`}
						</span>
						<button
							type="button"
							className="btn btn-primary btn-sm"
							disabled={disabled || busy || !rationaleValid}
							onClick={handleExclude}
						>
							Confirm Exclude
						</button>
					</div>
				</section>
			)}
		</div>
	);
}
