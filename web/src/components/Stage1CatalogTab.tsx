import { useEffect, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	CatalogEntry,
	CatalogPageResp,
	ProblemDetails,
	SourceSummary,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";

export type CatalogFilterChip = "all" | "table" | "document" | "needs_ocr";

export interface Stage1CatalogTabProps {
	projectId: string;
	sources: SourceSummary[];
	selectedEntry: CatalogEntry | null;
	focusDocId?: string | null;
	onSelectEntry: (entry: CatalogEntry) => void;
	onCatalogLoaded?: (page: CatalogPageResp) => void;
	onProblem: (p: ProblemDetails | null) => void;
}

const sourceLabel = (s: SourceSummary): string =>
	s.uri_or_filename.split(/[\\/]/).pop() || s.source_id;

export function Stage1CatalogTab({
	projectId,
	sources,
	selectedEntry,
	focusDocId = null,
	onSelectEntry,
	onCatalogLoaded,
	onProblem,
}: Stage1CatalogTabProps) {
	const refreshTick = useProjectStore((s) => s.stage1CatalogRefreshTick);
	const [chip, setChip] = useState<CatalogFilterChip>(
		focusDocId ? "document" : "all",
	);
	const [sourceFilter, setSourceFilter] = useState("");
	const [qInput, setQInput] = useState("");
	const [debouncedQ, setDebouncedQ] = useState("");
	const [offset, setOffset] = useState(0);
	const [page, setPage] = useState<CatalogPageResp | null>(null);
	const [loading, setLoading] = useState(false);

	const selectedRef = useRef(selectedEntry);
	selectedRef.current = selectedEntry;
	const onSelectRef = useRef(onSelectEntry);
	onSelectRef.current = onSelectEntry;
	const onLoadedRef = useRef(onCatalogLoaded);
	onLoadedRef.current = onCatalogLoaded;
	const onProblemRef = useRef(onProblem);
	onProblemRef.current = onProblem;

	useEffect(() => {
		if (focusDocId) {
			setChip("document");
			setOffset(0);
		}
	}, [focusDocId]);

	useEffect(() => {
		const timer = setTimeout(() => {
			setDebouncedQ(qInput);
			setOffset(0);
		}, 250);
		return () => clearTimeout(timer);
	}, [qInput]);

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		setLoading(true);
		const kindParam =
			chip === "table"
				? "table"
				: chip === "document" || chip === "needs_ocr"
					? "document"
					: "all";
		const needsOcrParam = chip === "needs_ocr" ? true : undefined;
		void api
			.listEvidenceCatalog(
				projectId,
				{
					kind: kindParam,
					needs_ocr: needsOcrParam,
					source_id: sourceFilter || undefined,
					q: debouncedQ.trim() || undefined,
					limit: 50,
					offset,
				},
				ac.signal,
			)
			.then((res) => {
				if (ac.signal.aborted) return;
				setPage(res);
				onLoadedRef.current?.(res);
				const nextItems = res.items ?? [];
				if (focusDocId) {
					const matchedDoc = nextItems.find(
						(item) =>
							item.entry_kind === "document" &&
							(item.source_id === focusDocId || item.entry_id === focusDocId),
					);
					if (matchedDoc) {
						onSelectRef.current(matchedDoc);
						return;
					}
				}
				if (selectedRef.current) {
					const updatedSel = nextItems.find(
						(item) =>
							item.entry_id === selectedRef.current?.entry_id &&
							item.source_id === selectedRef.current?.source_id,
					);
					if (updatedSel) {
						onSelectRef.current(updatedSel);
						return;
					}
				}
				if (nextItems[0]) {
					onSelectRef.current(nextItems[0]);
				}
			})
			.catch((err) => {
				if (!ac.signal.aborted) onProblemRef.current(parseProblemDetails(err));
			})
			.finally(() => {
				if (!ac.signal.aborted) setLoading(false);
			});
		return () => ac.abort();
	}, [
		projectId,
		chip,
		sourceFilter,
		debouncedQ,
		offset,
		refreshTick,
		focusDocId,
	]);

	const items = page?.items ?? [];
	const counts = page?.counts ?? {
		total_tables: 0,
		total_docs: 0,
		needs_ocr_docs: 0,
	};
	const totalItems = page?.page?.total ?? 0;

	const chips: readonly [CatalogFilterChip, string][] = [
		["all", `All (${counts.total_tables + counts.total_docs})`],
		["table", `Tables (${counts.total_tables})`],
		["document", `Documents (${counts.total_docs})`],
		["needs_ocr", `Needs OCR (${counts.needs_ocr_docs})`],
	];

	return (
		<div className="stack-sm">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<fieldset
					className="row"
					style={{ border: 0, margin: 0, padding: 0 }}
					aria-label="Catalog kind filter"
				>
					{chips.map(([id, label]) => (
						<button
							key={id}
							type="button"
							aria-pressed={chip === id}
							className={`btn btn-sm ${chip === id ? "btn-primary" : ""}`}
							onClick={() => {
								setChip(id);
								setOffset(0);
							}}
						>
							{label}
						</button>
					))}
				</fieldset>
				<div className="row" style={{ gap: 6 }}>
					<input
						type="search"
						className="input"
						style={{ maxWidth: 165 }}
						aria-label="Filter catalog entries"
						placeholder="Search table or doc..."
						value={qInput}
						onChange={(e) => setQInput(e.target.value)}
					/>
					<select
						className="select"
						style={{ maxWidth: 150 }}
						aria-label="Filter by source"
						value={sourceFilter}
						onChange={(e) => {
							setSourceFilter(e.target.value);
							setOffset(0);
						}}
					>
						<option value="">All sources</option>
						{sources.map((s) => (
							<option key={s.source_id} value={s.source_id}>
								{sourceLabel(s)}
							</option>
						))}
					</select>
				</div>
			</div>

			{loading && items.length === 0 ? (
				<p className="text-sm text-muted">Loading catalog...</p>
			) : items.length === 0 ? (
				<p className="text-sm text-muted">
					No tables or documents match current filters.
				</p>
			) : (
				<div className="table-scroll-region">
					<table className="responsive-table">
						<thead>
							<tr>
								<th scope="col">Entry</th>
								<th scope="col">Kind</th>
								<th scope="col">Details</th>
								<th scope="col">Status</th>
							</tr>
						</thead>
						<tbody>
							{items.map((item) => {
								const isSelected =
									selectedEntry?.entry_id === item.entry_id &&
									selectedEntry?.source_id === item.source_id;
								return (
									<tr
										key={`${item.entry_kind}-${item.source_id}-${item.entry_id}`}
										style={{
											background: isSelected
												? "var(--surface-soft)"
												: undefined,
										}}
									>
										<td>
											<button
												type="button"
												className="btn btn-sm btn-ghost mono"
												onClick={() => onSelectEntry(item)}
											>
												{item.title}
											</button>
											<div className="text-xs text-muted mono">
												{item.source_name}
											</div>
										</td>
										<td className="mono text-xs">
											{item.entry_kind === "table" ? "table" : item.source_kind}
										</td>
										<td className="mono text-xs">
											{item.entry_kind === "table"
												? `${item.col_count ?? 0} cols · ${item.pii_col_count ?? 0} PII`
												: `${item.page_count ?? 0}p · ${item.ocr_completed_pages ?? 0}/${item.scanned_page_count ?? 0} OCR`}
										</td>
										<td>
											<div className="row" style={{ gap: 4 }}>
												{item.badge && (
													<span className="pill text-xs">{item.badge}</span>
												)}
												{item.ocr_status && (
													<span
														className={`pill text-xs ${
															item.ocr_status === "NEEDS_OCR_APPROVAL"
																? "pill-warn"
																: item.ocr_status === "OCR_READY" ||
																		item.ocr_status === "TEXT_READY"
																	? "pill-ok"
																	: item.ocr_status === "OCR_FAILED"
																		? "pill-err"
																		: "pill-sal"
														}`}
													>
														{item.ocr_status}
													</span>
												)}
											</div>
										</td>
									</tr>
								);
							})}
						</tbody>
					</table>
				</div>
			)}

			<div className="row-between">
				<span className="text-sm text-muted">
					Showing {items.length ? offset + 1 : 0}–{offset + items.length} of{" "}
					{totalItems}
				</span>
				<div className="row">
					<button
						type="button"
						className="btn btn-sm"
						disabled={offset === 0}
						onClick={() => setOffset(Math.max(0, offset - 50))}
					>
						Prev
					</button>
					<button
						type="button"
						className="btn btn-sm"
						disabled={!page?.page.has_more}
						onClick={() => setOffset(offset + 50)}
					>
						Next
					</button>
				</div>
			</div>
		</div>
	);
}
