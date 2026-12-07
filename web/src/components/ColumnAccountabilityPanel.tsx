import {
	useCallback,
	useEffect,
	useId,
	useMemo,
	useRef,
	useState,
} from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	ColumnAccountabilityEntry,
	ColumnAccountabilityResp,
	ColumnExclusionSpec,
	OntologyBundleResp,
	OntologyDelta,
	ProblemDetails,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";

export interface ColumnAccountabilityPanelProps {
	projectId: string;
}

const entryKey = (e: {
	source_id: string;
	table_id: string;
	col_name: string;
}) => `${e.source_id}::${e.table_id}::${e.col_name}`;

const pairKey = (tableId: string, colName: string) => `${tableId}::${colName}`;

function collectOpMappedPairs(ops: readonly OntologyDelta[]): Set<string> {
	const mapped = new Set<string>();
	for (const op of ops) {
		if (op.op_type === "AddTableBinding") {
			mapped.add(pairKey(op.binding.table_id, op.binding.col_name));
		} else if (op.op_type === "AddConcept") {
			for (const b of op.table_bindings ?? []) {
				mapped.add(pairKey(b.table_id, b.col_name));
			}
		} else if (op.op_type === "AddEnumeration") {
			const bindings =
				(
					op.enumeration as {
						source_table_bindings?: readonly {
							table_id: string;
							col_name: string;
						}[];
					}
				).source_table_bindings ?? [];
			for (const b of bindings) {
				mapped.add(pairKey(b.table_id, b.col_name));
			}
		} else if (
			op.op_type === "AddRelationship" &&
			op.relationship.source_table_id
		) {
			const tid = op.relationship.source_table_id;
			if (op.relationship.source_col_name) {
				mapped.add(pairKey(tid, op.relationship.source_col_name));
			}
			if (op.relationship.source_anchor_col_name) {
				mapped.add(pairKey(tid, op.relationship.source_anchor_col_name));
			}
			for (const c of op.relationship.source_col_names ?? []) {
				mapped.add(pairKey(tid, c));
			}
			for (const c of op.relationship.source_anchor_col_names ?? []) {
				mapped.add(pairKey(tid, c));
			}
			for (const a of op.relationship.link_attributes ?? []) {
				mapped.add(pairKey(tid, a.name));
			}
		}
	}
	return mapped;
}

function applyClientOverlay(
	resp: ColumnAccountabilityResp,
	confirmedExclusions: readonly ColumnExclusionSpec[],
	pendingOps: readonly OntologyDelta[],
	committedProposalIds: readonly string[],
	dismissedProposalIds: readonly string[],
	bundle: OntologyBundleResp | null,
): ColumnAccountabilityResp {
	const confirmedTriple = new Map<string, ColumnExclusionSpec>();
	const confirmedPair = new Map<string, ColumnExclusionSpec>();
	for (const ex of confirmedExclusions) {
		confirmedTriple.set(entryKey(ex), ex);
		confirmedPair.set(pairKey(ex.table_id, ex.col_name), ex);
	}

	const queuedMapped = collectOpMappedPairs(pendingOps);
	const committedSet = new Set(committedProposalIds);
	const dismissedSet = new Set(dismissedProposalIds);
	const committedConceptUris = new Set(
		(bundle?.ontology.concepts ?? []).map((c) => c.concept_uri),
	);
	const committedRelUris = new Set(
		(bundle?.ontology.relationships ?? []).map((r) => r.relationship_uri),
	);
	const committedEnumUris = new Set(
		(bundle?.ontology.enumerations ?? []).map((e) => e.enum_uri),
	);
	const activeNonDismissedPairs = new Set<string>();
	const dismissedPairs = new Set<string>();

	for (const cand of bundle?.staged_candidates ?? []) {
		const candStatus = cand.status as string;
		if (candStatus === "PROMOTED" || candStatus === "DISMISSED") continue;
		const pairs = new Set<string>();
		for (const b of cand.table_bindings ?? []) {
			pairs.add(pairKey(b.table_id, b.col_name));
		}
		for (const p of collectOpMappedPairs(
			(cand.staged_ops ?? []) as unknown as OntologyDelta[],
		)) {
			pairs.add(p);
		}
		if (committedSet.has(cand.candidate_id)) {
			for (const p of pairs) queuedMapped.add(p);
		}
		if (dismissedSet.has(cand.candidate_id)) {
			for (const p of pairs) dismissedPairs.add(p);
		} else {
			for (const p of pairs) activeNonDismissedPairs.add(p);
		}
	}

	let mappedCount = 0;
	let confirmedCount = 0;
	let suggestedCount = 0;
	let unmappedCount = 0;

	const entries: ColumnAccountabilityEntry[] = (resp.entries ?? []).map(
		(entry) => {
			const pk = pairKey(entry.table_id, entry.col_name);
			const confirmed =
				confirmedTriple.get(entryKey(entry)) ?? confirmedPair.get(pk);
			if (confirmed) {
				confirmedCount += 1;
				return {
					...entry,
					state: "CONFIRMED_EXCLUSION",
					exclusion: confirmed,
				};
			}
			if (queuedMapped.has(pk)) {
				mappedCount += 1;
				return {
					...entry,
					state: "MAPPED",
				};
			}
			const hasCommittedLink =
				(entry.mapped_concept_uris ?? []).some((u) =>
					committedConceptUris.has(u),
				) ||
				(entry.mapped_relationship_uris ?? []).some((u) =>
					committedRelUris.has(u),
				) ||
				(entry.mapped_enum_uris ?? []).some((u) => committedEnumUris.has(u));
			if (
				entry.state === "MAPPED" &&
				dismissedPairs.has(pk) &&
				!activeNonDismissedPairs.has(pk) &&
				!hasCommittedLink
			) {
				if (entry.suggested_category) {
					suggestedCount += 1;
					return { ...entry, state: "SUGGESTED_EXCLUSION" };
				}
				unmappedCount += 1;
				return { ...entry, state: "UNMAPPED" };
			}
			if (entry.state === "MAPPED") mappedCount += 1;
			else if (entry.state === "CONFIRMED_EXCLUSION") confirmedCount += 1;
			else if (entry.state === "SUGGESTED_EXCLUSION") suggestedCount += 1;
			else unmappedCount += 1;
			return entry;
		},
	);

	return {
		...resp,
		entries,
		mapped_count: mappedCount,
		confirmed_exclusion_count: confirmedCount,
		suggested_exclusion_count: suggestedCount,
		unmapped_count: unmappedCount,
		commit_allowed: suggestedCount === 0 && unmappedCount === 0,
	};
}

export function ColumnAccountabilityPanel({
	projectId,
}: ColumnAccountabilityPanelProps) {
	const open = useProjectStore((s) => s.accountabilityDrawerOpen);
	const setOpen = useProjectStore((s) => s.setAccountabilityDrawerOpen);
	const setConfirmedExclusions = useProjectStore(
		(s) => s.setConfirmedExclusions,
	);
	const ontologyState = useProjectStore((s) => s.ontologyState);
	const ontologyBundle = useProjectStore((s) => s.ontologyBundle);
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const announce = useProjectStore((s) => s.announce);

	const dialogRef = useRef<HTMLDialogElement>(null);
	const titleId = useId();

	const [data, setData] = useState<ColumnAccountabilityResp | null>(null);
	const [fetchedBundle, setFetchedBundle] = useState<OntologyBundleResp | null>(
		null,
	);
	const [loading, setLoading] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [uncheckedKeys, setUncheckedKeys] = useState<Set<string>>(
		() => new Set(),
	);

	const close = useCallback(() => setOpen(false), [setOpen]);

	useEffect(() => {
		void projectId;
		setUncheckedKeys(new Set());
	}, [projectId]);

	useEffect(() => {
		const el = dialogRef.current;
		if (!el) return;
		if (open && !el.open) {
			if (typeof el.showModal === "function") el.showModal();
			else el.setAttribute("open", "");
		} else if (!open && el.open) {
			el.returnValue = "";
			if (typeof el.close === "function") el.close();
			else el.removeAttribute("open");
		}
		if ("closedBy" in HTMLDialogElement.prototype) return;
		let pressedOutside = false;
		const isOutside = (e: PointerEvent) => {
			const r = el.getBoundingClientRect();
			if (r.width === 0 && r.height === 0) return e.target === el;
			return (
				e.clientX < r.left ||
				e.clientX > r.right ||
				e.clientY < r.top ||
				e.clientY > r.bottom
			);
		};
		const onDown = (e: PointerEvent) => {
			pressedOutside = isOutside(e);
		};
		const onUp = (e: PointerEvent) => {
			if (pressedOutside && isOutside(e)) close();
			pressedOutside = false;
		};
		el.addEventListener("pointerdown", onDown);
		el.addEventListener("pointerup", onUp);
		return () => {
			el.removeEventListener("pointerdown", onDown);
			el.removeEventListener("pointerup", onUp);
		};
	}, [open, close]);

	useEffect(() => {
		void refreshTick;
		if (!open || !projectId) return;
		const ac = new AbortController();
		setLoading(true);
		setProblem(null);
		const needsBundle =
			!ontologyBundle &&
			(ontologyState.committedProposalIds.length > 0 ||
				ontologyState.dismissedProposalIds.length > 0);
		void Promise.all([
			api.getOntologyAccountability(projectId, undefined, ac.signal),
			needsBundle
				? api.getOntologyBundle(projectId, ac.signal).catch(() => null)
				: Promise.resolve(null),
		])
			.then(([accResp, bundleResp]) => {
				if (ac.signal.aborted) return;
				setData(accResp);
				if (bundleResp) setFetchedBundle(bundleResp);
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			})
			.finally(() => {
				if (!ac.signal.aborted) setLoading(false);
			});
		return () => ac.abort();
	}, [
		open,
		projectId,
		refreshTick,
		ontologyBundle,
		ontologyState.committedProposalIds.length,
		ontologyState.dismissedProposalIds.length,
	]);

	const overlaid = useMemo(() => {
		if (!data) return null;
		return applyClientOverlay(
			data,
			ontologyState.confirmedExclusions,
			ontologyState.pendingOps,
			ontologyState.committedProposalIds,
			ontologyState.dismissedProposalIds,
			ontologyBundle ?? fetchedBundle,
		);
	}, [
		data,
		ontologyState.confirmedExclusions,
		ontologyState.pendingOps,
		ontologyState.committedProposalIds,
		ontologyState.dismissedProposalIds,
		ontologyBundle,
		fetchedBundle,
	]);

	const suggestedEntries = useMemo(
		() =>
			(overlaid?.entries ?? []).filter(
				(e) => e.state === "SUGGESTED_EXCLUSION",
			),
		[overlaid],
	);
	const unmappedEntries = useMemo(
		() => (overlaid?.entries ?? []).filter((e) => e.state === "UNMAPPED"),
		[overlaid],
	);
	const confirmedEntries = useMemo(
		() =>
			(overlaid?.entries ?? []).filter(
				(e) => e.state === "CONFIRMED_EXCLUSION",
			),
		[overlaid],
	);

	const checkedSuggestions = suggestedEntries.filter(
		(e) => !uncheckedKeys.has(entryKey(e)),
	);

	const toggleSuggestion = (key: string) => {
		setUncheckedKeys((prev) => {
			const next = new Set(prev);
			if (next.has(key)) next.delete(key);
			else next.add(key);
			return next;
		});
	};

	const confirmSelected = () => {
		if (checkedSuggestions.length === 0) return;
		const existingByKey = new Map<string, ColumnExclusionSpec>();
		for (const ex of ontologyState.confirmedExclusions) {
			existingByKey.set(entryKey(ex), ex);
		}
		for (const e of checkedSuggestions) {
			const fallbackRationale = `Confirmed exclusion of ${e.table_id}.${e.col_name} by steward.`;
			const rationale =
				e.suggested_rationale && e.suggested_rationale.trim().length >= 15
					? e.suggested_rationale.trim()
					: fallbackRationale;
			existingByKey.set(entryKey(e), {
				source_id: e.source_id,
				table_id: e.table_id,
				col_name: e.col_name,
				category: e.suggested_category ?? "system_audit_metadata",
				rationale,
				confirmed_by: "human",
			});
		}
		const merged = Array.from(existingByKey.values());
		setConfirmedExclusions(merged);
		announce(
			"polite",
			`Confirmed ${checkedSuggestions.length} column exclusion(s).`,
		);
	};

	const undoClientExclusion = (target: ColumnExclusionSpec) => {
		const k = entryKey(target);
		setConfirmedExclusions(
			ontologyState.confirmedExclusions.filter((ex) => entryKey(ex) !== k),
		);
		announce(
			"polite",
			`Removed pending exclusion for ${target.table_id} · ${target.col_name}.`,
		);
	};

	const clientConfirmedKeys = useMemo(
		() => new Set(ontologyState.confirmedExclusions.map((e) => entryKey(e))),
		[ontologyState.confirmedExclusions],
	);

	return (
		<dialog
			ref={dialogRef}
			className="drawer-dialog"
			aria-labelledby={titleId}
			{...({ closedby: "any" } as Record<string, string>)}
			onCancel={(e) => {
				e.preventDefault();
				close();
			}}
		>
			<div className="drawer-panel">
				<div className="row-between">
					<div>
						<h2 id={titleId} className="dialog-title">
							Column Coverage &amp; Exclusions
						</h2>
						<p className="wb-sub">
							Every active source column must be mapped to a concept or
							confirmed for exclusion before saving.
						</p>
					</div>
					<button
						type="button"
						className="btn btn-ghost btn-sm"
						onClick={close}
					>
						Close
					</button>
				</div>

				{problem && (
					<div className="banner banner-danger" role="alert">
						<strong>{problem.title}:</strong> {problem.detail}
					</div>
				)}

				{loading && !overlaid && (
					<p className="text-sm text-muted">Loading column coverage...</p>
				)}

				{overlaid && (
					<div className="stack-md">
						<div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
							<span className="pill pill-ok">
								Mapped: {overlaid.mapped_count}
							</span>
							<span className="pill pill-sal">
								Confirmed Excluded: {overlaid.confirmed_exclusion_count}
							</span>
							<span className="pill pill-warn">
								Suggested System Exclusions:{" "}
								{overlaid.suggested_exclusion_count}
							</span>
							<span
								className={`pill ${overlaid.unmapped_count > 0 ? "pill-err" : "pill-ok"}`}
							>
								Unmapped: {overlaid.unmapped_count}
							</span>
						</div>

						{overlaid.commit_allowed ? (
							<div className="banner banner-ok">
								All {overlaid.total_columns} active source column(s) are
								accounted for. Ready to validate and save.
							</div>
						) : (
							<div className="callout-amber text-sm">
								Confirm suggested system exclusions below or map remaining
								unmapped columns in Ontology Explorer before saving.
							</div>
						)}

						<section className="card-subtle stack-sm">
							<div className="row-between">
								<h3 style={{ margin: 0, fontSize: 15 }}>
									Pending Your Confirmation ({suggestedEntries.length})
								</h3>
								<button
									type="button"
									className="btn btn-primary btn-sm"
									disabled={checkedSuggestions.length === 0}
									onClick={confirmSelected}
								>
									Confirm Selected Exclusions ({checkedSuggestions.length})
								</button>
							</div>
							{suggestedEntries.length === 0 ? (
								<p className="text-sm text-muted" style={{ margin: 0 }}>
									No unconfirmed suggested system exclusions.
								</p>
							) : (
								<>
									<p className="text-sm text-muted" style={{ margin: 0 }}>
										Pre-selected system and surrogate columns remain unconfirmed
										until you confirm them. Uncheck any false positive to keep
										it unmapped so you can assign it to a concept.
									</p>
									<div className="stack-sm">
										{suggestedEntries.map((e) => {
											const key = entryKey(e);
											const checked = !uncheckedKeys.has(key);
											return (
												<label
													key={key}
													className="card-cream row-between"
													style={{
														padding: "10px 12px",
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
															onChange={() => toggleSuggestion(key)}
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
														{e.suggested_category === "technical_surrogate"
															? "Technical Surrogate"
															: "System Audit Metadata"}
													</span>
												</label>
											);
										})}
									</div>
								</>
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
								<ul className="stack-xs" style={{ margin: 0, paddingLeft: 18 }}>
									{unmappedEntries.map((e) => (
										<li key={entryKey(e)} className="text-sm">
											<span className="mono font-semibold">
												{e.table_id} · {e.col_name}
											</span>{" "}
											<span className="text-muted">({e.source_id})</span>
										</li>
									))}
								</ul>
							)}
						</section>

						{confirmedEntries.length > 0 && (
							<section className="card-subtle stack-sm">
								<h3 style={{ margin: 0, fontSize: 15 }}>
									Confirmed Exclusions ({confirmedEntries.length})
								</h3>
								<div className="stack-xs">
									{confirmedEntries.map((e) => {
										const k = entryKey(e);
										const isPendingLocal =
											clientConfirmedKeys.has(k) && e.exclusion;
										return (
											<div
												key={k}
												className="row-between"
												style={{
													padding: "6px 0",
													borderBottom: "1px solid var(--hairline-soft)",
												}}
											>
												<div className="stack-xs">
													<span className="mono text-sm font-semibold">
														{e.table_id} · {e.col_name}
													</span>
													{e.exclusion?.rationale && (
														<span className="text-xs text-muted">
															{e.exclusion.rationale}
														</span>
													)}
												</div>
												{isPendingLocal && e.exclusion && (
													<button
														type="button"
														className="btn btn-sm"
														onClick={() =>
															e.exclusion && undoClientExclusion(e.exclusion)
														}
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
					</div>
				)}
			</div>
		</dialog>
	);
}
