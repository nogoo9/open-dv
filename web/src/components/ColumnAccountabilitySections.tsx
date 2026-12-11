import type {
	ColumnAccountabilityEntry,
	OntologyConceptDetailResp,
	OntologyConceptSummary,
} from "../api/openapi";
import { ColumnAccountabilityRowActions } from "./ColumnAccountabilityRowActions";
import { TermHint } from "./TermHint";
import {
	colEntryKey,
	colPairKey,
	formatExclusionCategoryLabel,
} from "./ontologyQueueHelpers";

export interface ColumnAccountabilitySectionsProps {
	needsConfirmEntries: readonly ColumnAccountabilityEntry[];
	suggestedEntries: readonly ColumnAccountabilityEntry[];
	unmappedEntries: readonly ColumnAccountabilityEntry[];
	stagedUnacceptedEntries: readonly ColumnAccountabilityEntry[];
	confirmedEntries: readonly ColumnAccountabilityEntry[];
	mappedEntries: readonly ColumnAccountabilityEntry[];
	uncheckedKeys: ReadonlySet<string>;
	checkedCount: number;
	queuedPairs: ReadonlySet<string>;
	concepts: readonly OntologyConceptSummary[];
	ensureConceptDetail: (
		conceptUri: string,
	) => Promise<OntologyConceptDetailResp | null>;
	onToggleSuggestion: (key: string) => void;
	onConfirmSelected: () => void;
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
}

export function ColumnAccountabilitySections({
	needsConfirmEntries,
	suggestedEntries,
	unmappedEntries,
	stagedUnacceptedEntries,
	confirmedEntries,
	mappedEntries,
	uncheckedKeys,
	checkedCount,
	queuedPairs,
	concepts,
	ensureConceptDetail,
	onToggleSuggestion,
	onConfirmSelected,
	onConfirmTentative,
	onManualBind,
	onManualExclude,
	onUndo,
}: ColumnAccountabilitySectionsProps) {
	const queuedMapped = mappedEntries.filter((e) =>
		queuedPairs.has(colPairKey(e.table_id, e.col_name)),
	);

	return (
		<>
			{needsConfirmEntries.length > 0 && (
				<section className="card-subtle stack-sm">
					<h3 style={{ margin: 0, fontSize: 15 }}>
						Needs Confirmation ({needsConfirmEntries.length})
					</h3>
					<div className="stack-sm">
						{needsConfirmEntries.map((e) => (
							<div key={colEntryKey(e)} className="card-cream stack-xs">
								<div className="row-between">
									<span className="mono font-semibold text-sm">
										{e.table_id} · {e.col_name}
									</span>
									<div className="row gap-sm">
										<span className="pill mono">{e.sql_type ?? "VARCHAR"}</span>
										<span className="pill">
											{e.nullable === false ? "NOT NULL" : "NULLABLE"}
										</span>
										{e.is_pii && <span className="pill pill-pii">PII</span>}
									</div>
								</div>
								<ColumnAccountabilityRowActions
									entry={e}
									concepts={concepts}
									ensureConceptDetail={ensureConceptDetail}
									onConfirmTentative={onConfirmTentative}
									onManualBind={onManualBind}
									onManualExclude={onManualExclude}
									onUndo={onUndo}
									isQueued={queuedPairs.has(colPairKey(e.table_id, e.col_name))}
								/>
							</div>
						))}
					</div>
				</section>
			)}

			<section className="card-subtle stack-sm">
				<div className="row-between">
					<h3 className="term-label" style={{ margin: 0, fontSize: 15 }}>
						Suggested System Exclusion ({suggestedEntries.length})
						<TermHint term="steward_exclusion" />
					</h3>
					<button
						type="button"
						className="btn btn-primary btn-sm"
						disabled={checkedCount === 0}
						onClick={onConfirmSelected}
					>
						Confirm Selected Exclusions ({checkedCount})
					</button>
				</div>
				{suggestedEntries.length === 0 ? (
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						No unconfirmed suggested system exclusions.
					</p>
				) : (
					<div className="stack-sm">
						{suggestedEntries.map((e) => {
							const key = colEntryKey(e);
							const checked = !uncheckedKeys.has(key);
							return (
								<div
									key={key}
									className="card-cream stack-xs"
									style={{ padding: "10px 12px" }}
								>
									<label
										className="row-between"
										style={{
											cursor: "pointer",
											alignItems: "flex-start",
											gap: 10,
										}}
									>
										<div
											className="row"
											style={{ alignItems: "flex-start", gap: 10 }}
										>
											<input
												type="checkbox"
												checked={checked}
												onChange={() => onToggleSuggestion(key)}
											/>
											<div className="stack-xs">
												<span className="font-semibold mono text-sm">
													{e.table_id} · {e.col_name}
												</span>
												{e.suggested_rationale && (
													<span className="text-sm text-muted">
														{e.suggested_rationale}
													</span>
												)}
											</div>
										</div>
										<span className="pill pill-warn">
											{formatExclusionCategoryLabel(e.suggested_category)}
										</span>
									</label>
									{!checked && (
										<ColumnAccountabilityRowActions
											entry={e}
											concepts={concepts}
											ensureConceptDetail={ensureConceptDetail}
											onConfirmTentative={onConfirmTentative}
											onManualBind={onManualBind}
											onManualExclude={onManualExclude}
											onUndo={onUndo}
											isQueued={queuedPairs.has(
												colPairKey(e.table_id, e.col_name),
											)}
										/>
									)}
								</div>
							);
						})}
					</div>
				)}
			</section>

			<section className="card-subtle stack-sm">
				<h3 style={{ margin: 0, fontSize: 15 }}>
					Unmapped Columns ({unmappedEntries.length})
				</h3>
				{unmappedEntries.length === 0 ? (
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						Zero unmapped columns remaining.
					</p>
				) : (
					<div className="stack-sm">
						{unmappedEntries.map((e) => (
							<div key={colEntryKey(e)} className="card-cream stack-xs">
								<div className="row-between">
									<span className="mono font-semibold text-sm">
										{e.table_id} · {e.col_name}
									</span>
									<div className="row gap-sm">
										<span className="pill mono">{e.sql_type ?? "VARCHAR"}</span>
										{e.is_pii && <span className="pill pill-pii">PII</span>}
									</div>
								</div>
								<ColumnAccountabilityRowActions
									entry={e}
									concepts={concepts}
									ensureConceptDetail={ensureConceptDetail}
									onConfirmTentative={onConfirmTentative}
									onManualBind={onManualBind}
									onManualExclude={onManualExclude}
									onUndo={onUndo}
									isQueued={queuedPairs.has(colPairKey(e.table_id, e.col_name))}
								/>
							</div>
						))}
					</div>
				)}
			</section>

			{stagedUnacceptedEntries.length > 0 && (
				<section className="card-subtle stack-sm">
					<h3 style={{ margin: 0, fontSize: 15 }}>
						Staged — Not Yet Accepted ({stagedUnacceptedEntries.length})
					</h3>
					<div className="stack-xs">
						{stagedUnacceptedEntries.map((e) => (
							<div key={colEntryKey(e)} className="row-between">
								<span className="mono text-sm">
									{e.table_id} · {e.col_name}
								</span>
								<span className="pill pill-sal">
									Accept in Extracted Evidence
								</span>
							</div>
						))}
					</div>
				</section>
			)}

			{confirmedEntries.length > 0 && (
				<section className="card-subtle stack-sm">
					<h3 className="term-label" style={{ margin: 0, fontSize: 15 }}>
						Steward Excluded ({confirmedEntries.length})
						<TermHint term="steward_exclusion" />
					</h3>
					<div className="stack-xs">
						{confirmedEntries.map((e) => {
							const isPending = queuedPairs.has(
								colPairKey(e.table_id, e.col_name),
							);
							return (
								<div
									key={colEntryKey(e)}
									className="row-between"
									style={{
										padding: "6px 0",
										borderBottom: "1px solid var(--hairline-soft)",
									}}
								>
									<div className="stack-xs">
										<div className="row gap-sm">
											<span className="mono text-sm font-semibold">
												{e.table_id} · {e.col_name}
											</span>
											<span className="pill pill-sal">
												{formatExclusionCategoryLabel(e.exclusion?.category)}
											</span>
										</div>
										{e.exclusion?.rationale && (
											<span className="text-xs text-muted">
												{e.exclusion.rationale}
											</span>
										)}
									</div>
									{isPending && (
										<button
											type="button"
											className="btn btn-sm"
											onClick={() => onUndo(e)}
										>
											Undo
										</button>
									)}
								</div>
							);
						})}
					</div>
				</section>
			)}

			{queuedMapped.length > 0 && (
				<section className="card-subtle stack-sm">
					<h3 style={{ margin: 0, fontSize: 15 }}>
						Queued Column Mappings (Undo Available)
					</h3>
					<div className="stack-xs">
						{queuedMapped.map((e) => (
							<div key={colEntryKey(e)} className="row-between">
								<span className="mono text-sm">
									{e.table_id} · {e.col_name}
								</span>
								<button
									type="button"
									className="btn btn-sm"
									onClick={() => onUndo(e)}
								>
									Undo
								</button>
							</div>
						))}
					</div>
				</section>
			)}
		</>
	);
}
