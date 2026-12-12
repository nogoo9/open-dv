import { useEffect, useMemo, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	CatalogEntry,
	DocumentMap,
	ProblemDetails,
	SourceSummary,
	TablePreviewPage,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { DetachConfirmDialog } from "./Stage1SourcesTab";
import { Step3bScanView } from "./Step3bScanView";

export interface Stage1PreviewPanelProps {
	projectId: string;
	selectedEntry: CatalogEntry | null;
	sources: SourceSummary[];
	documentMaps: DocumentMap[];
	locked?: boolean;
	onInspectSource: (s: SourceSummary) => void;
	onEditSource: (s: SourceSummary) => void;
	onDetachSource: (s: SourceSummary) => Promise<void>;
	onProblem: (p: ProblemDetails | null) => void;
}

export function Stage1PreviewPanel({
	projectId,
	selectedEntry,
	sources,
	documentMaps,
	locked = false,
	onInspectSource,
	onEditSource,
	onDetachSource,
	onProblem,
}: Stage1PreviewPanelProps) {
	const stage1Queue = useProjectStore((s) => s.stage1Queue);
	const [colFilter, setColFilter] = useState("");
	const [tablePreview, setTablePreview] = useState<TablePreviewPage | null>(
		null,
	);
	const [loadingTable, setLoadingTable] = useState(false);
	const [confirmSource, setConfirmSource] = useState<SourceSummary | null>(
		null,
	);
	const [detaching, setDetaching] = useState(false);

	const parentSource = useMemo(() => {
		if (!selectedEntry) return null;
		return sources.find((s) => s.source_id === selectedEntry.source_id) ?? null;
	}, [selectedEntry, sources]);

	const matchingDocMap = useMemo(() => {
		if (!selectedEntry || selectedEntry.entry_kind !== "document") return null;
		return (
			documentMaps.find((d) => d.doc_id === selectedEntry.source_id) ?? null
		);
	}, [selectedEntry, documentMaps]);

	const activeOcrForParent = useMemo(() => {
		if (!parentSource) return false;
		return (stage1Queue?.jobs ?? []).some(
			(j) =>
				j.kind === "ocr_local" &&
				j.source_id === parentSource.source_id &&
				(j.status === "QUEUED" || j.status === "RUNNING"),
		);
	}, [parentSource, stage1Queue]);

	const selKind = selectedEntry?.entry_kind ?? null;
	const selId = selectedEntry?.entry_id ?? null;
	const selSourceId = selectedEntry?.source_id ?? null;

	useEffect(() => {
		if (!projectId || selKind !== "table" || !selId || !selSourceId) {
			setTablePreview(null);
			return;
		}
		const ac = new AbortController();
		setTablePreview(null);
		onProblem(null);
		setLoadingTable(true);
		setColFilter("");
		void api
			.previewTable(
				projectId,
				selId,
				{ limit: 25, offset: 0, sourceId: selSourceId },
				ac.signal,
			)
			.then((data) => {
				if (!ac.signal.aborted) {
					setTablePreview(data && Array.isArray(data.columns) ? data : null);
				}
			})
			.catch((err) => {
				if (!ac.signal.aborted) onProblem(parseProblemDetails(err));
			})
			.finally(() => {
				if (!ac.signal.aborted) setLoadingTable(false);
			});
		return () => ac.abort();
	}, [projectId, selKind, selId, selSourceId, onProblem]);

	const visibleCols = useMemo(() => {
		if (!tablePreview || !Array.isArray(tablePreview.columns)) return [];
		const term = colFilter.trim().toLowerCase();
		return tablePreview.columns
			.map((name, idx) => ({ name, idx }))
			.filter((c) => !term || c.name.toLowerCase().includes(term));
	}, [tablePreview, colFilter]);

	const cannotDetach =
		locked || Boolean(parentSource?.locked_in_wave) || activeOcrForParent;

	return (
		<section className="panel stack-sm">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<div className="stack-xs">
					<h2 className="h2-serif">Source &amp; Document Preview</h2>
					{selectedEntry && (
						<div className="text-xs text-muted mono">
							From: {selectedEntry.source_name} ({selectedEntry.source_id})
						</div>
					)}
				</div>
				{parentSource && (
					<div className="row" style={{ gap: 6 }}>
						<button
							type="button"
							className="btn btn-sm btn-ghost"
							onClick={() => onInspectSource(parentSource)}
						>
							Inspect
						</button>
						<button
							type="button"
							className="btn btn-sm btn-ghost"
							disabled={locked || activeOcrForParent}
							onClick={() => onEditSource(parentSource)}
						>
							Edit
						</button>
						<button
							type="button"
							className="btn btn-sm btn-danger"
							disabled={cannotDetach}
							onClick={() => setConfirmSource(parentSource)}
						>
							Detach Source
						</button>
					</div>
				)}
			</div>

			{!selectedEntry ? (
				<p className="text-sm text-muted">
					Select a table or document from the Catalog to preview masked sample
					rows or pages.
				</p>
			) : selectedEntry.entry_kind === "table" ? (
				loadingTable && !tablePreview ? (
					<p className="text-sm text-muted">Loading table preview...</p>
				) : tablePreview ? (
					<div className="stack-sm">
						<div className="row-between">
							<span className="mono text-sm">
								{tablePreview.table_id} ({tablePreview.total_rows} rows)
							</span>
							<input
								type="search"
								className="input"
								style={{ maxWidth: 180 }}
								aria-label="Filter columns"
								placeholder="Filter columns..."
								value={colFilter}
								onChange={(e) => setColFilter(e.target.value)}
							/>
						</div>
						<div className="table-scroll-region">
							<table className="responsive-table">
								<thead>
									<tr>
										{visibleCols.map((c) => (
											<th key={c.name} className="mono">
												{c.name}
											</th>
										))}
									</tr>
								</thead>
								<tbody>
									{(() => {
										const seenRows = new Map<string, number>();
										return tablePreview.rows.map((row) => {
											const rowSig = visibleCols
												.map((c) => String(row[c.idx] ?? ""))
												.join("|");
											const occ = (seenRows.get(rowSig) ?? 0) + 1;
											seenRows.set(rowSig, occ);
											const rowKey = `${tablePreview.table_id}-${rowSig}#${occ}`;
											return (
												<tr key={rowKey}>
													{visibleCols.map((c) => (
														<td key={`${rowKey}-${c.name}`} className="mono">
															{row[c.idx] ?? "NULL"}
														</td>
													))}
												</tr>
											);
										});
									})()}
								</tbody>
							</table>
						</div>
					</div>
				) : (
					<p className="text-sm text-muted">No rows cached for this table.</p>
				)
			) : (
				<Step3bScanView
					inline
					projectId={projectId}
					selectedDocId={selectedEntry.source_id}
					docMap={matchingDocMap}
					locked={locked}
					setProblem={onProblem}
				/>
			)}

			<DetachConfirmDialog
				source={confirmSource}
				busy={detaching}
				onCancel={() => !detaching && setConfirmSource(null)}
				onConfirm={async (src) => {
					setDetaching(true);
					try {
						await onDetachSource(src);
						setConfirmSource(null);
					} finally {
						setDetaching(false);
					}
				}}
			/>
		</section>
	);
}
