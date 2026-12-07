import { useEffect, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { DocumentMap, PageTextView, ProblemDetails } from "../api/openapi";
import {
	type Step3ScanDraftEntry,
	useProjectStore,
} from "../store/projectStore";

const DOC_WINDOW = 5;
const EMPTY_DRAFT: Step3ScanDraftEntry = {
	pages: [],
	rationale: "",
	allowExternalOcr: false,
};

export interface Step3bScanViewProps {
	projectId: string;
	setProblem: (p: ProblemDetails | null) => void;
	inline?: boolean;
	selectedDocId?: string | null;
	docMap?: DocumentMap | null;
	locked?: boolean;
}

export function Step3bScanView({
	projectId,
	setProblem,
	inline = false,
	selectedDocId = null,
	docMap = null,
	locked = false,
}: Step3bScanViewProps) {
	const documentMaps = useProjectStore((s) => s.documentMaps);
	const sources = useProjectStore((s) => s.sources);
	const parsingCapabilities = useProjectStore((s) => s.parsingCapabilities);
	const stage1Queue = useProjectStore((s) => s.stage1Queue);
	const stage1OcrRefreshTick = useProjectStore((s) => s.stage1OcrRefreshTick);
	const lastCompletedOcrSourceId = useProjectStore(
		(s) => s.lastCompletedOcrSourceId,
	);
	const step3ScanDraft = useProjectStore((s) => s.step3ScanDraft);
	const setStep3ScanDraft = useProjectStore((s) => s.setStep3ScanDraft);
	const setDocumentMaps = useProjectStore((s) => s.setDocumentMaps);
	const startStage1Sse = useProjectStore((s) => s.startStage1Sse);
	const announce = useProjectStore((s) => s.announce);

	const [docId, setDocId] = useState<string | null>(
		selectedDocId ?? docMap?.doc_id ?? documentMaps[0]?.doc_id ?? null,
	);
	const [pageStart, setPageStart] = useState(1);
	const [pages, setPages] = useState<PageTextView[]>([]);
	const [loading, setLoading] = useState(false);
	const [busy, setBusy] = useState(false);

	useEffect(() => {
		if (selectedDocId || docMap?.doc_id) {
			setDocId(selectedDocId ?? docMap?.doc_id ?? null);
			setPageStart(1);
		}
	}, [selectedDocId, docMap?.doc_id]);

	const doc =
		docMap ??
		documentMaps.find((d) => d.doc_id === (selectedDocId ?? docId)) ??
		documentMaps[0] ??
		null;
	const docSrc = doc
		? (sources.find((s) => s.source_id === doc.doc_id) ??
			sources.find((s) => s.uri_or_filename === doc.filename))
		: undefined;
	const docOffline = docSrc?.status === "METADATA_ONLY_BINARY_ABSENT";
	const tesseractUnavailable =
		parsingCapabilities !== null && !parsingCapabilities.pytesseract_available;

	const activeOcrJob = doc
		? ((stage1Queue?.jobs ?? []).find(
				(j) =>
					j.kind === "ocr_local" &&
					j.source_id === doc.doc_id &&
					(j.status === "QUEUED" || j.status === "RUNNING"),
			) ?? null)
		: null;

	const ocrRefreshVersion =
		doc && lastCompletedOcrSourceId === doc.doc_id ? stage1OcrRefreshTick : 0;

	const activeDocId = doc?.doc_id ?? null;
	const activePageCount = doc?.page_count ?? 0;
	const approvedKey = (doc?.approved_scan_pages ?? []).join(",");

	useEffect(() => {
		if (!projectId || !selectedDocId || activeDocId) return;
		const ac = new AbortController();
		void api
			.listDocumentMaps(projectId, ac.signal)
			.then((nextDocs) => {
				if (!ac.signal.aborted && Array.isArray(nextDocs)) {
					setDocumentMaps(nextDocs);
				}
			})
			.catch(() => undefined);
		return () => ac.abort();
	}, [projectId, selectedDocId, activeDocId, setDocumentMaps]);

	useEffect(() => {
		if (!activeDocId || ocrRefreshVersion === 0) return;
		void api
			.listDocumentMaps(projectId)
			.then((nextDocs) => {
				if (Array.isArray(nextDocs)) setDocumentMaps(nextDocs);
			})
			.catch(() => undefined);
	}, [projectId, activeDocId, ocrRefreshVersion, setDocumentMaps]);

	useEffect(() => {
		void ocrRefreshVersion;
		void approvedKey;
		if (!activeDocId || docOffline) {
			setPages([]);
			setLoading(false);
			return;
		}
		const end = Math.min(activePageCount, pageStart + DOC_WINDOW - 1);
		const ac = new AbortController();
		setLoading(true);
		setProblem(null);
		void api
			.getDocumentPages(projectId, activeDocId, pageStart, end, ac.signal, true)
			.then((r) => {
				if (!ac.signal.aborted) setPages(r);
			})
			.catch((e) => {
				if (!ac.signal.aborted) {
					setPages([]);
					setProblem(parseProblemDetails(e));
				}
			})
			.finally(() => {
				if (!ac.signal.aborted) setLoading(false);
			});
		return () => ac.abort();
	}, [
		projectId,
		activeDocId,
		activePageCount,
		approvedKey,
		pageStart,
		docOffline,
		ocrRefreshVersion,
		setProblem,
	]);

	const scanned = (doc?.pages ?? []).filter((p) => p.is_scanned_or_low_density);
	const draft = doc ? (step3ScanDraft[doc.doc_id] ?? EMPTY_DRAFT) : EMPTY_DRAFT;
	const upd = (patch: Partial<Step3ScanDraftEntry>) => {
		if (doc) setStep3ScanDraft(doc.doc_id, { ...draft, ...patch });
	};
	const togglePage = (num: number) => {
		const nextPages = draft.pages.includes(num)
			? draft.pages.filter((n) => n !== num)
			: [...draft.pages, num].sort((a, b) => a - b);
		upd({ pages: nextPages });
	};

	const onApprove = async (e: React.FormEvent) => {
		e.preventDefault();
		if (
			!doc ||
			draft.pages.length === 0 ||
			!draft.rationale.trim() ||
			locked ||
			tesseractUnavailable
		) {
			return;
		}
		setBusy(true);
		setProblem(null);
		startStage1Sse(projectId);
		try {
			await api.enqueueStage1Ocr(projectId, {
				source_id: doc.doc_id,
				page_numbers: draft.pages,
				rationale: draft.rationale.trim(),
			});
			const [nextDocs, snap] = await Promise.all([
				api.listDocumentMaps(projectId).catch(() => null),
				api.getStage1Jobs(projectId).catch(() => null),
			]);
			if (Array.isArray(nextDocs)) setDocumentMaps(nextDocs);
			if (snap) useProjectStore.getState().setStage1Queue(snap);
			useProjectStore.setState((s) => {
				const next = { ...s.step3ScanDraft };
				delete next[doc.doc_id];
				return {
					step3ScanDraft: next,
					dirtyFlags: {
						...s.dirtyFlags,
						step3Scan: Object.keys(next).length > 0,
					},
				};
			});
			announce("polite", `Queued local Tesseract OCR for ${doc.filename}.`);
		} catch (x) {
			setProblem(parseProblemDetails(x));
		} finally {
			setBusy(false);
		}
	};

	const endPage = doc
		? Math.min(doc.page_count, pageStart + DOC_WINDOW - 1)
		: 0;

	return (
		<div className={inline ? "stack-md" : "split-grid"}>
			{!inline && (
				<section className="panel stack-sm">
					<h2 className="h2-serif">DocumentMap Outlines</h2>
					{documentMaps.length === 0 ? (
						<p className="text-sm text-muted">No documents attached yet.</p>
					) : (
						documentMaps.map((d) => (
							<div
								key={d.doc_id}
								className={
									doc?.doc_id === d.doc_id
										? "card-selected stack-sm"
										: "card-subtle stack-sm"
								}
							>
								<div className="row-between">
									<button
										type="button"
										className="btn btn-sm btn-ghost mono"
										onClick={() => {
											setDocId(d.doc_id);
											setPageStart(1);
										}}
									>
										<strong>{d.filename}</strong>
									</button>
									<span className="pill">
										{d.format} · {d.page_count}p
									</span>
								</div>
								{(d.outline ?? []).length > 0 && (
									<ul style={{ margin: 0, paddingLeft: 18 }}>
										{(d.outline ?? []).map((n) => (
											<li key={`${n.page_start}-${n.title}`}>
												p.{n.page_start} · {n.title}
											</li>
										))}
									</ul>
								)}
								{(d.pages ?? []).map((pg) => (
									<div key={pg.page_number} className="row-between text-sm">
										<span className="mono">
											p.{pg.page_number} ({pg.char_count}c ·{" "}
											{pg.canonical_text_sha256.slice(0, 8)})
										</span>
										<span className="row">
											{(d.approved_scan_pages ?? []).includes(
												pg.page_number,
											) && (
												<span className="pill pill-ok">
													p.{pg.page_number} · Approved ✓
												</span>
											)}
											{pg.is_scanned_or_low_density && (
												<span className="pill pill-warn">
													SCANNED · {pg.ocr_box_count} boxes
												</span>
											)}
										</span>
									</div>
								))}
							</div>
						))
					)}
				</section>
			)}

			{inline && !doc && selectedDocId && (
				<p className="text-sm text-muted">Loading document preview...</p>
			)}

			{doc && (
				<div className="stack-md">
					<section className="panel stack-sm">
						<div className="row-between">
							<h2 className="h2-serif">Page Window · {doc.filename}</h2>
							<div className="row">
								<button
									type="button"
									className="btn btn-sm"
									disabled={pageStart <= 1}
									onClick={() =>
										setPageStart(Math.max(1, pageStart - DOC_WINDOW))
									}
								>
									Prev 5
								</button>
								<span className="text-sm mono">
									p.{pageStart}–{endPage} / {doc.page_count}
								</span>
								<button
									type="button"
									className="btn btn-sm"
									disabled={pageStart + DOC_WINDOW > doc.page_count}
									onClick={() => setPageStart(pageStart + DOC_WINDOW)}
								>
									Next 5
								</button>
							</div>
						</div>
						{activeOcrJob && (
							<div className="callout-amber text-sm">
								Local Tesseract OCR {activeOcrJob.status.toLowerCase()} (
								{activeOcrJob.progress_current}/{activeOcrJob.progress_total}{" "}
								pages)...
							</div>
						)}
						{docOffline ? (
							<div className="callout-teal">
								Offline fallback (METADATA_ONLY_BINARY_ABSENT): live `/pages`
								suppressed.
							</div>
						) : loading ? (
							<p className="text-sm text-muted">Loading 5-page window...</p>
						) : pages.length === 0 ? (
							<p className="text-sm text-muted">
								No extractable text in this page range. Approve scanned pages
								below to run local Tesseract OCR.
							</p>
						) : (
							pages.map((pv) => (
								<article key={pv.page_number} className="card-subtle stack-sm">
									<div className="row-between">
										<strong className="mono">Page {pv.page_number}</strong>
										<div className="row" style={{ gap: 4 }}>
											{pv.scan_approved && (
												<span className="pill pill-ok">Approved ✓</span>
											)}
											{pv.is_scanned && !pv.masked_text && (
												<span className="pill pill-warn">Needs Local OCR</span>
											)}
										</div>
									</div>
									{pv.masked_text ? (
										<pre
											className="mono text-sm"
											style={{ whiteSpace: "pre-wrap", margin: 0 }}
										>
											{pv.masked_text}
										</pre>
									) : activeOcrJob ? (
										<p className="text-sm text-muted" style={{ margin: 0 }}>
											Running local Tesseract OCR on this page...
										</p>
									) : pv.scan_approved ? (
										<p className="text-sm text-muted" style={{ margin: 0 }}>
											Local OCR completed — 0 recognizable text boxes found on
											this page.
										</p>
									) : (
										<p className="text-sm text-muted" style={{ margin: 0 }}>
											Scanned raster page — approve below to extract text via
											local Tesseract OCR.
										</p>
									)}
								</article>
							))
						)}
					</section>

					{scanned.length > 0 && (
						<form
							className="callout-coral stack-sm"
							onSubmit={(e) => void onApprove(e)}
						>
							<h2 className="h2-serif">Steward Scan Consent Gate</h2>
							<p className="text-sm">
								Prior approved:{" "}
								<span className="mono">
									{(doc.approved_scan_pages ?? []).join(", ") || "None"}
								</span>
							</p>
							{tesseractUnavailable && (
								<div className="banner banner-danger text-sm" role="alert">
									<strong>DRIVER_MISSING:</strong> Install{" "}
									<code>pytesseract</code> and the Tesseract OCR binary to run
									local OCR. External vision/OCR is deferred (issue #263).
								</div>
							)}
							{scanned.map((sp) => (
								<label key={sp.page_number} className="radio-row text-sm">
									<input
										type="checkbox"
										disabled={locked || tesseractUnavailable}
										checked={draft.pages.includes(sp.page_number)}
										onChange={() => togglePage(sp.page_number)}
									/>
									<span className="mono">
										Page {sp.page_number} ·{" "}
										{sp.ocr_box_count >= 1
											? `[ocr] ready (${sp.ocr_box_count} boxes)`
											: "[ocr] absent (0 boxes)"}
									</span>
								</label>
							))}
							<label className="field-col">
								<span className="field-label">Approval Rationale</span>
								<textarea
									rows={2}
									className="textarea"
									disabled={locked || tesseractUnavailable}
									value={draft.rationale}
									onChange={(e) => upd({ rationale: e.target.value })}
								/>
							</label>
							<p className="text-xs text-muted" style={{ margin: 0 }}>
								External vision/OCR fallback is disabled — deferred to GitHub
								issue #263.
							</p>
							<div className="row-end">
								<button
									type="submit"
									className="btn btn-primary"
									disabled={
										locked ||
										busy ||
										tesseractUnavailable ||
										draft.pages.length === 0 ||
										!draft.rationale.trim()
									}
								>
									{busy
										? "Queuing OCR..."
										: draft.pages.length === 1
											? `Approve & Run OCR (Page ${draft.pages[0]})`
											: "Approve & Run Local OCR"}
								</button>
							</div>
						</form>
					)}
				</div>
			)}
		</div>
	);
}
