import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { DocumentMap, SourceSummary } from "../api/openapi";
import { useProjectStore } from "../store/projectStore";

export interface DetachConfirmDialogProps {
	source: SourceSummary | null;
	busy?: boolean;
	onCancel: () => void;
	onConfirm: (source: SourceSummary) => Promise<void>;
}

export function DetachConfirmDialog({
	source,
	busy = false,
	onCancel,
	onConfirm,
}: DetachConfirmDialogProps) {
	const dlgRef = useRef<HTMLDialogElement>(null);
	const titleId = useId();
	const open = Boolean(source);

	useEffect(() => {
		const el = dlgRef.current;
		if (!el) return;
		if (open && !el.open) {
			el.showModal ? el.showModal() : el.setAttribute("open", "");
		} else if (!open && el.open) {
			el.close ? el.close() : el.removeAttribute("open");
		}
	}, [open]);

	if (!source) return null;
	const name = source.uri_or_filename.split(/[\\/]/).pop() || source.source_id;

	return (
		<dialog
			ref={dlgRef}
			className="dialog-panel"
			aria-labelledby={titleId}
			onCancel={(e) => {
				e.preventDefault();
				onCancel();
			}}
		>
			<div className="stack-md">
				<h3 id={titleId} className="dialog-title">
					Detach Source · {name}
				</h3>
				<p className="text-sm">
					Are you sure you want to detach{" "}
					<strong className="mono">{name}</strong> ({source.kind})? This removes{" "}
					<strong>{source.table_count}</strong> cataloged table(s) and its
					source artifacts from the OPEN wave.
				</p>
				<div className="row-end" style={{ gap: 8 }}>
					<button
						type="button"
						className="btn btn-sm"
						disabled={busy}
						onClick={onCancel}
					>
						Cancel
					</button>
					<button
						type="button"
						className="btn btn-danger btn-sm"
						disabled={busy}
						onClick={() => void onConfirm(source)}
					>
						{busy ? "Detaching..." : "Confirm Detach"}
					</button>
				</div>
			</div>
		</dialog>
	);
}

export interface Stage1SourcesTabProps {
	sources: SourceSummary[];
	documentMaps: DocumentMap[];
	locked?: boolean;
	onInspect: (s: SourceSummary) => void;
	onEdit: (s: SourceSummary) => void;
	onDetach: (s: SourceSummary) => Promise<void>;
}

const sourceName = (s: SourceSummary): string =>
	s.uri_or_filename.split(/[\\/]/).pop() || s.source_id;

export function Stage1SourcesTab({
	sources,
	documentMaps,
	locked = false,
	onInspect,
	onEdit,
	onDetach,
}: Stage1SourcesTabProps) {
	const stage1Queue = useProjectStore((s) => s.stage1Queue);
	const [query, setQuery] = useState("");
	const [confirmSource, setConfirmSource] = useState<SourceSummary | null>(
		null,
	);
	const [detaching, setDetaching] = useState(false);

	const filtered = useMemo(() => {
		const needle = query.trim().toLowerCase();
		if (!needle) return sources;
		return sources.filter(
			(s) =>
				sourceName(s).toLowerCase().includes(needle) ||
				s.kind.toLowerCase().includes(needle) ||
				s.source_id.toLowerCase().includes(needle),
		);
	}, [sources, query]);

	const activeOcrIds = useMemo(
		() =>
			new Set(
				(stage1Queue?.jobs ?? [])
					.filter(
						(j) =>
							j.kind === "ocr_local" &&
							(j.status === "QUEUED" || j.status === "RUNNING") &&
							j.source_id,
					)
					.map((j) => j.source_id as string),
			),
		[stage1Queue],
	);

	return (
		<div className="stack-sm">
			<div className="row-between">
				<input
					type="search"
					className="input"
					style={{ maxWidth: 240 }}
					aria-label="Search attached sources"
					placeholder="Filter sources..."
					value={query}
					onChange={(e) => setQuery(e.target.value)}
				/>
				<span className="text-sm text-muted">
					{filtered.length} of {sources.length} source(s)
				</span>
			</div>

			{filtered.length === 0 ? (
				<p className="text-sm text-muted">No attached sources match filter.</p>
			) : (
				<div className="table-scroll-region">
					<table className="responsive-table">
						<thead>
							<tr>
								<th scope="col">Source</th>
								<th scope="col">Kind</th>
								<th scope="col">Scope</th>
								<th scope="col">Status</th>
								<th scope="col">Actions</th>
							</tr>
						</thead>
						<tbody>
							{filtered.map((s) => {
								const dmap = documentMaps.find((d) => d.doc_id === s.source_id);
								const ocrPending = activeOcrIds.has(s.source_id);
								const cannotDetach =
									locked || Boolean(s.locked_in_wave) || ocrPending;
								return (
									<tr key={s.source_id}>
										<td>
											<div className="mono text-sm">{sourceName(s)}</div>
											<div className="mono text-xs text-muted">
												{s.source_id}
											</div>
										</td>
										<td className="mono text-sm">{s.kind}</td>
										<td className="mono text-sm">
											{dmap
												? `${dmap.page_count} pages`
												: `${s.table_count} tables`}
										</td>
										<td>
											<div className="row" style={{ gap: 4 }}>
												<span className="pill text-xs">{s.status}</span>
												{s.locked_in_wave && (
													<span className="pill mono text-xs">
														{`LOCK-${s.locked_in_wave}`}
													</span>
												)}
												{ocrPending && (
													<span className="pill pill-sal text-xs">
														OCR Active
													</span>
												)}
											</div>
										</td>
										<td>
											<div className="row" style={{ gap: 4 }}>
												<button
													type="button"
													className="btn btn-sm btn-ghost"
													onClick={() => onInspect(s)}
												>
													Inspect
												</button>
												<button
													type="button"
													className="btn btn-sm btn-ghost"
													disabled={locked || ocrPending}
													onClick={() => onEdit(s)}
												>
													Edit
												</button>
												<button
													type="button"
													className="btn btn-sm btn-danger"
													disabled={cannotDetach}
													onClick={() => setConfirmSource(s)}
												>
													Detach
												</button>
											</div>
										</td>
									</tr>
								);
							})}
						</tbody>
					</table>
				</div>
			)}

			<DetachConfirmDialog
				source={confirmSource}
				busy={detaching}
				onCancel={() => !detaching && setConfirmSource(null)}
				onConfirm={async (src) => {
					setDetaching(true);
					try {
						await onDetach(src);
						setConfirmSource(null);
					} finally {
						setDetaching(false);
					}
				}}
			/>
		</div>
	);
}
