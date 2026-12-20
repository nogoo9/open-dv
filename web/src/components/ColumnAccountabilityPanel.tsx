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
	OntologyConceptDetailResp,
	OntologyConceptSummary,
	ProblemDetails,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import {
	ColumnAccountabilityFilterBar,
	ColumnAccountabilityPager,
	ColumnAccountabilitySummary,
} from "./ColumnAccountabilityControls";
import { ColumnAccountabilitySections } from "./ColumnAccountabilitySections";
import {
	applyConfirmSelectedExclusions,
	applyConfirmTentative,
	applyManualBind,
	applyManualExclude,
	computeQueuedPairs,
	hasUnsavedAccountabilityChanges,
} from "./columnAccountabilityHelpers";
import { colEntryKey, undoManualColumnAction } from "./ontologyQueueHelpers";
import { TermHint } from "./TermHint";

export interface ColumnAccountabilityPanelProps {
	projectId: string;
	onValidateAndSave?: () => void;
}

const PREVIEW_DEBOUNCE_MS = 180;

export function ColumnAccountabilityPanel({
	projectId,
	onValidateAndSave,
}: ColumnAccountabilityPanelProps) {
	const open = useProjectStore((s) => s.accountabilityDrawerOpen);
	const setOpen = useProjectStore((s) => s.setAccountabilityDrawerOpen);
	const activeProject = useProjectStore((s) => s.activeProject);
	const ontologyState = useProjectStore((s) => s.ontologyState);
	const updateOntologyState = useProjectStore((s) => s.updateOntologyState);
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const announce = useProjectStore((s) => s.announce);

	const dialogRef = useRef<HTMLDialogElement>(null);
	const titleId = useId();

	const [data, setData] = useState<ColumnAccountabilityResp | null>(null);
	const [concepts, setConcepts] = useState<OntologyConceptSummary[]>([]);
	const [detailCache, setDetailCache] = useState<
		Record<string, OntologyConceptDetailResp>
	>({});
	const [loading, setLoading] = useState(false);
	const [refreshing, setRefreshing] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const [yamlWarning, setYamlWarning] = useState<string | null>(null);
	const [pageLimit, setPageLimit] = useState(50);
	const [pageOffset, setPageOffset] = useState(0);
	const [tableFilter, setTableFilter] = useState("");
	const [statusFilter, setStatusFilter] = useState("");
	const [searchFilter, setSearchFilter] = useState("");
	const [uncheckedKeys, setUncheckedKeys] = useState<Set<string>>(
		() => new Set(),
	);
	const [pendingYamlAction, setPendingYamlAction] = useState<
		(() => void) | null
	>(null);

	const prevOpenRef = useRef(false);
	const prevProjRef = useRef(projectId);
	const prevTickRef = useRef(refreshTick);
	const prevPageRef = useRef({ pageLimit, pageOffset, statusFilter });
	const dataRef = useRef(data);
	dataRef.current = data;
	const detailCacheRef = useRef(detailCache);
	detailCacheRef.current = detailCache;

	const close = useCallback(() => setOpen(false), [setOpen]);

	useEffect(() => {
		void projectId;
		void refreshTick;
		setUncheckedKeys(new Set());
		setDetailCache({});
		setPendingYamlAction(null);
		setPageOffset(0);
	}, [projectId, refreshTick]);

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
		void api
			.listOntologyConcepts(projectId, { layer: "all", limit: 200 }, ac.signal)
			.then((res) => {
				if (ac.signal.aborted) return;
				setConcepts(
					(res.items ?? []).filter(
						(c) => (c.item_kind ?? "concept") === "concept",
					),
				);
			})
			.catch(() => undefined);
		return () => ac.abort();
	}, [open, projectId, refreshTick]);

	const baseRevisionId =
		activeProject?.active_ontology_rev_id ??
		ontologyState.base_revision_id ??
		"genesis";

	useEffect(() => {
		if (!open || !projectId) {
			prevOpenRef.current = open;
			return;
		}
		const pageChanged =
			prevPageRef.current.pageLimit !== pageLimit ||
			prevPageRef.current.pageOffset !== pageOffset ||
			prevPageRef.current.statusFilter !== statusFilter;
		prevPageRef.current = { pageLimit, pageOffset, statusFilter };
		const immediate =
			!prevOpenRef.current ||
			prevProjRef.current !== projectId ||
			prevTickRef.current !== refreshTick ||
			pageChanged;
		prevOpenRef.current = true;
		prevProjRef.current = projectId;
		prevTickRef.current = refreshTick;

		const ac = new AbortController();
		let timer: ReturnType<typeof setTimeout> | null = null;

		const runPreview = () => {
			if (ac.signal.aborted) return;
			setRefreshing(true);
			setLoading((prev) => prev || dataRef.current === null);
			setProblem(null);
			const req = {
				base_revision_id: baseRevisionId,
				...(ontologyState.draftChannel === "yaml_text"
					? { yaml_text: ontologyState.yamlText }
					: { operations: ontologyState.pendingOps }),
				confirmed_exclusions: ontologyState.confirmedExclusions,
			};
			const query = {
				limit: pageLimit,
				offset: pageOffset,
				table_id: tableFilter.trim() || undefined,
				status: statusFilter || undefined,
				search: searchFilter.trim() || undefined,
			};
			void api
				.previewOntologyAccountability(projectId, req, ac.signal, query)
				.then((resp) => {
					if (ac.signal.aborted) return;
					setData(resp);
					setYamlWarning(null);
				})
				.catch((err) => {
					if (ac.signal.aborted) return;
					const parsed = parseProblemDetails(err);
					if (
						ontologyState.draftChannel === "yaml_text" &&
						(parsed.status === 400 || parsed.status === 422)
					) {
						setYamlWarning(
							parsed.detail || "Current YAML draft has syntax errors.",
						);
					} else {
						setProblem(parsed);
					}
				})
				.finally(() => {
					if (!ac.signal.aborted) {
						setLoading(false);
						setRefreshing(false);
					}
				});
		};

		if (immediate) {
			runPreview();
		} else {
			timer = setTimeout(runPreview, PREVIEW_DEBOUNCE_MS);
		}
		return () => {
			if (timer !== null) clearTimeout(timer);
			ac.abort();
		};
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [
		open,
		projectId,
		refreshTick,
		baseRevisionId,
		ontologyState.draftChannel,
		ontologyState.yamlText,
		ontologyState.pendingOps,
		ontologyState.confirmedExclusions,
		pageLimit,
		pageOffset,
		tableFilter,
		statusFilter,
		searchFilter,
	]);

	const ensureConceptDetail = useCallback(
		async (conceptUri: string): Promise<OntologyConceptDetailResp | null> => {
			if (!projectId || !conceptUri) return null;
			const cached = detailCacheRef.current[conceptUri];
			if (cached) return cached;
			try {
				const res = await api.getOntologyConceptDetail(projectId, conceptUri);
				setDetailCache((prev) => ({ ...prev, [conceptUri]: res }));
				return res;
			} catch {
				return null;
			}
		},
		[projectId],
	);

	const runWithYamlGuard = (action: () => void) => {
		if (
			ontologyState.draftChannel === "yaml_text" &&
			ontologyState.yamlText.trim().length > 0
		) {
			setPendingYamlAction(() => action);
			return;
		}
		action();
	};

	const confirmTentative = (
		entry: ColumnAccountabilityEntry,
		parentDetail: OntologyConceptDetailResp | null,
	) => {
		runWithYamlGuard(() => {
			updateOntologyState((prev) =>
				applyConfirmTentative(prev, entry, parentDetail),
			);
			announce(
				"polite",
				`Confirmed tentative binding for ${entry.table_id}.${entry.col_name}.`,
			);
		});
	};

	const manualBind = (
		entry: ColumnAccountabilityEntry,
		targetDetail: OntologyConceptDetailResp,
	) => {
		runWithYamlGuard(() => {
			updateOntologyState((prev) => applyManualBind(prev, entry, targetDetail));
			announce(
				"polite",
				`Bound ${entry.table_id}.${entry.col_name} to ${targetDetail.summary.concept_name}.`,
			);
		});
	};

	const manualExclude = (
		entry: ColumnAccountabilityEntry,
		rationale: string,
	) => {
		runWithYamlGuard(() => {
			updateOntologyState((prev) => applyManualExclude(prev, entry, rationale));
			announce(
				"polite",
				`Excluded ${entry.table_id}.${entry.col_name} as Steward Excluded.`,
			);
		});
	};

	const undoColumn = (entry: ColumnAccountabilityEntry) => {
		updateOntologyState((prev) => undoManualColumnAction(prev, entry));
		announce(
			"polite",
			`Undid queued change for ${entry.table_id}.${entry.col_name}.`,
		);
	};

	const entries = data?.entries ?? [];
	const needsConfirmEntries = useMemo(
		() => entries.filter((e) => e.state === "NEEDS_CONFIRMATION"),
		[entries],
	);
	const stagedUnacceptedEntries = useMemo(
		() => entries.filter((e) => e.state === "STAGED_UNACCEPTED"),
		[entries],
	);
	const suggestedEntries = useMemo(
		() => entries.filter((e) => e.state === "SUGGESTED_EXCLUSION"),
		[entries],
	);
	const unmappedEntries = useMemo(
		() => entries.filter((e) => e.state === "UNMAPPED"),
		[entries],
	);
	const confirmedEntries = useMemo(
		() => entries.filter((e) => e.state === "CONFIRMED_EXCLUSION"),
		[entries],
	);
	const mappedEntries = useMemo(
		() => entries.filter((e) => e.state === "MAPPED"),
		[entries],
	);

	const checkedSuggestions = suggestedEntries.filter(
		(e) => !uncheckedKeys.has(colEntryKey(e)),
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
		runWithYamlGuard(() => {
			updateOntologyState((prev) =>
				applyConfirmSelectedExclusions(prev, checkedSuggestions),
			);
			announce(
				"polite",
				`Confirmed ${checkedSuggestions.length} column exclusion(s).`,
			);
		});
	};

	const queuedPairs = useMemo(
		() => computeQueuedPairs(entries, ontologyState),
		[entries, ontologyState],
	);

	const hasUnsaved = hasUnsavedAccountabilityChanges(ontologyState);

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
						<h2 id={titleId} className="dialog-title term-label">
							Column Coverage &amp; Exclusions
							<TermHint term="column_coverage" />
						</h2>
						<p className="wb-sub">
							Every active source column must be mapped to a concept or
							confirmed for exclusion before saving.
						</p>
					</div>
					<div className="row gap-sm">
						{refreshing && data && (
							<span className="pill">Updating coverage…</span>
						)}
						<button
							type="button"
							className="btn btn-ghost btn-sm"
							onClick={close}
						>
							Close
						</button>
					</div>
				</div>

				{problem && (
					<div className="banner banner-danger" role="alert">
						<strong>{problem.title}:</strong> {problem.detail}
					</div>
				)}

				{yamlWarning && (
					<div className="banner banner-warn" role="alert">
						<strong>YAML Draft Preview Warning:</strong> {yamlWarning}
					</div>
				)}

				{pendingYamlAction && (
					<div className="callout-amber row-between" role="alert">
						<span className="text-sm">
							Unsaved YAML edits will be replaced by queued actions. Continue?
						</span>
						<div className="row gap-sm">
							<button
								type="button"
								className="btn btn-primary btn-sm"
								onClick={() => {
									const act = pendingYamlAction;
									setPendingYamlAction(null);
									updateOntologyState((prev) => ({
										...prev,
										yamlText: "",
										draftChannel: "operations",
									}));
									act();
								}}
							>
								Replace &amp; Apply
							</button>
							<button
								type="button"
								className="btn btn-sm"
								onClick={() => setPendingYamlAction(null)}
							>
								Cancel
							</button>
						</div>
					</div>
				)}

				{loading && !data && (
					<p className="text-sm text-muted">Loading column coverage...</p>
				)}

				{data && (
					<div className="stack-md">
						<ColumnAccountabilitySummary
							data={data}
							hasUnsaved={hasUnsaved}
							onValidateAndSave={onValidateAndSave}
						/>

						<ColumnAccountabilityFilterBar
							searchFilter={searchFilter}
							tableFilter={tableFilter}
							statusFilter={statusFilter}
							pageLimit={pageLimit}
							onSearchChange={(val) => {
								setPageOffset(0);
								setSearchFilter(val);
							}}
							onTableChange={(val) => {
								setPageOffset(0);
								setTableFilter(val);
							}}
							onStatusChange={(val) => {
								setPageOffset(0);
								setStatusFilter(val);
							}}
							onLimitChange={(val) => {
								setPageOffset(0);
								setPageLimit(val);
							}}
						/>

						<ColumnAccountabilitySections
							needsConfirmEntries={needsConfirmEntries}
							suggestedEntries={suggestedEntries}
							unmappedEntries={unmappedEntries}
							stagedUnacceptedEntries={stagedUnacceptedEntries}
							confirmedEntries={confirmedEntries}
							mappedEntries={mappedEntries}
							uncheckedKeys={uncheckedKeys}
							checkedCount={checkedSuggestions.length}
							queuedPairs={queuedPairs}
							concepts={concepts}
							ensureConceptDetail={ensureConceptDetail}
							onToggleSuggestion={toggleSuggestion}
							onConfirmSelected={confirmSelected}
							onConfirmTentative={confirmTentative}
							onManualBind={manualBind}
							onManualExclude={manualExclude}
							onUndo={undoColumn}
						/>

						<ColumnAccountabilityPager
							offset={pageOffset}
							limit={pageLimit}
							entryCount={entries.length}
							total={data.page?.total ?? entries.length}
							hasMore={data.page?.has_more ?? false}
							onOffsetChange={setPageOffset}
						/>
					</div>
				)}
			</div>
		</dialog>
	);
}
