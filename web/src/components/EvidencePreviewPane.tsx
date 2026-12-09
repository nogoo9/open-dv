import { useEffect, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	CitationSpanResp,
	DocumentCitationRef,
	PageTextView,
	ProblemDetails,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";

export interface EvidencePreviewPaneProps {
	projectId: string;
	citation: DocumentCitationRef | null;
}

export function normalizeAlgA9bText(text: string): string {
	return text
		.replace(/\r\n/g, "\n")
		.replace(/\r/g, "\n")
		.replace(/[ \t]+/g, " ");
}

function splitHighlightedText(
	text: string,
	quote: string,
	span: CitationSpanResp | null,
): [string, string, string] | null {
	if (!text) return null;
	if (
		span?.matched &&
		span.char_start != null &&
		span.char_end != null &&
		span.char_end > span.char_start &&
		span.char_end <= text.length
	) {
		return [
			text.slice(0, span.char_start),
			text.slice(span.char_start, span.char_end),
			text.slice(span.char_end),
		];
	}
	const normPage = normalizeAlgA9bText(text);
	const normQuote = normalizeAlgA9bText(quote).trim();
	if (!normQuote) return null;
	const idx = normPage.indexOf(normQuote);
	if (idx === -1) return null;
	return [
		normPage.slice(0, idx),
		normPage.slice(idx, idx + normQuote.length),
		normPage.slice(idx + normQuote.length),
	];
}

export function EvidencePreviewPane({
	projectId,
	citation,
}: EvidencePreviewPaneProps) {
	const navigate = useProjectStore((s) => s.navigate);
	const [span, setSpan] = useState<CitationSpanResp | null>(null);
	const [pageView, setPageView] = useState<PageTextView | null>(null);
	const [loading, setLoading] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);

	useEffect(() => {
		if (!projectId || !citation) {
			setSpan(null);
			setPageView(null);
			setProblem(null);
			return;
		}
		const ac = new AbortController();
		setLoading(true);
		setProblem(null);
		void Promise.allSettled([
			api.resolveCitationSpan(
				projectId,
				{
					doc_id: citation.doc_id,
					page_number: citation.page_number,
					verbatim_quote: citation.verbatim_quote,
					occurrence: citation.occurrence ?? 1,
					allow_newline_snap: false,
				},
				ac.signal,
			),
			api.getDocumentPages(
				projectId,
				citation.doc_id,
				citation.page_number,
				citation.page_number,
				ac.signal,
			),
		])
			.then(([spanRes, pageRes]) => {
				if (ac.signal.aborted) return;
				if (spanRes.status === "fulfilled") setSpan(spanRes.value);
				else setSpan(null);
				if (pageRes.status === "fulfilled") {
					setPageView(pageRes.value[0] ?? null);
				} else {
					setPageView(null);
					setProblem(parseProblemDetails(pageRes.reason));
				}
			})
			.finally(() => {
				if (!ac.signal.aborted) setLoading(false);
			});
		return () => ac.abort();
	}, [projectId, citation]);

	if (!citation) {
		return (
			<p className="text-sm text-muted">
				Select a citation on the left to inspect its resolved span and redacted
				source page.
			</p>
		);
	}

	const highlight = pageView
		? splitHighlightedText(pageView.masked_text, citation.verbatim_quote, span)
		: null;
	const needsScan =
		problem?.error_code === "UNREDACTED_SCAN_BLOCKED" ||
		span?.source_kind === "absent";

	return (
		<div className="card-subtle stack-sm">
			<div className="row-between">
				<strong className="mono text-sm">
					{citation.doc_id} · p.{citation.page_number}
				</strong>
				<span className={`pill ${span?.matched ? "pill-ok" : "pill-warn"}`}>
					{span
						? `${span.source_kind} · ${span.matched ? "matched" : "unmatched"}`
						: "resolving"}
				</span>
			</div>

			<blockquote
				className="text-sm"
				style={{
					margin: 0,
					borderLeft: "3px solid var(--primary)",
					paddingLeft: 10,
				}}
			>
				"{citation.verbatim_quote}"
			</blockquote>

			{problem && (
				<div className="banner banner-warn stack-xs">
					<div>{problem.detail}</div>
					{needsScan && (
						<button
							type="button"
							className="btn btn-sm"
							onClick={() =>
								navigate(`/projects/${encodeURIComponent(projectId)}/setup`)
							}
						>
							Approve Scan Pages in Stage 1 →
						</button>
					)}
				</div>
			)}

			{loading ? (
				<p className="text-sm text-muted">Loading citation page excerpt...</p>
			) : pageView ? (
				<pre
					className="mono text-sm"
					style={{
						whiteSpace: "pre-wrap",
						maxHeight: 240,
						overflowY: "auto",
						margin: 0,
						padding: 10,
						background: "var(--surface-soft)",
						borderRadius: "var(--radius-sm)",
					}}
				>
					{highlight ? (
						<>
							{highlight[0]}
							<mark className="cite-mark">{highlight[1]}</mark>
							{highlight[2]}
						</>
					) : (
						pageView.masked_text
					)}
				</pre>
			) : null}
		</div>
	);
}
