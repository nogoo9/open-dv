import { useEffect, useRef, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type {
	DocumentCitationRef,
	OntologyConceptDetailResp,
	OntologyConceptsPageResp,
	OntologyDelta,
	ProblemDetails,
} from "../api/openapi";
import { useProjectStore } from "../store/projectStore";
import { EvidencePreviewPane } from "./EvidencePreviewPane";

export interface ExtractedEvidenceTabProps {
	projectId: string;
}

export function ExtractedEvidenceTab({ projectId }: ExtractedEvidenceTabProps) {
	const refreshTick = useProjectStore((s) => s.visibilityRefreshTick);
	const updateOntologyState = useProjectStore((s) => s.updateOntologyState);
	const announce = useProjectStore((s) => s.announce);

	const [sourceOrigin, setSourceOrigin] = useState<
		"" | "structured" | "unstructured" | "mixed"
	>("");
	const [tier, setTier] = useState("");
	const [offset, setOffset] = useState(0);
	const [pageData, setPageData] = useState<OntologyConceptsPageResp | null>(
		null,
	);
	const [selectedUri, setSelectedUri] = useState<string | null>(null);
	const [detail, setDetail] = useState<OntologyConceptDetailResp | null>(null);
	const [citation, setCitation] = useState<DocumentCitationRef | null>(null);
	const [acceptedUris, setAcceptedUris] = useState<Set<string>>(
		() => new Set(),
	);
	const [dismissedUris, setDismissedUris] = useState<Set<string>>(
		() => new Set(),
	);
	const [staging, setStaging] = useState(false);
	const [problem, setProblem] = useState<ProblemDetails | null>(null);
	const selectedUriRef = useRef(selectedUri);
	selectedUriRef.current = selectedUri;

	useEffect(() => {
		void refreshTick;
		if (!projectId) return;
		const ac = new AbortController();
		void api
			.listOntologyConcepts(
				projectId,
				{
					layer: "staged",
					source_origin: sourceOrigin || undefined,
					tier: tier || undefined,
					limit: 50,
					offset,
				},
				ac.signal,
			)
			.then((res) => {
				if (ac.signal.aborted) return;
				setPageData(res);
				if (!selectedUriRef.current && res.items[0])
					setSelectedUri(res.items[0].concept_uri);
			})
			.catch((err) => {
				if (!ac.signal.aborted) setProblem(parseProblemDetails(err));
			});
		return () => ac.abort();
	}, [projectId, sourceOrigin, tier, offset, refreshTick]);

	useEffect(() => {
		if (!projectId || !selectedUri) {
			setDetail(null);
			return;
		}
		const ac = new AbortController();
		void api
			.getOntologyConceptDetail(projectId, selectedUri, ac.signal)
			.then((res) => {
				if (ac.signal.aborted) return;
				setDetail(res);
				setCitation(res.document_citations?.[0] ?? null);
			})
			.catch(() => undefined);
		return () => ac.abort();
	}, [projectId, selectedUri]);

	const acceptCandidates = async (targetUri: string | "all_grounded") => {
		if (!projectId || staging) return;
		setStaging(true);
		setProblem(null);
		try {
			const bundle = await api.getOntologyBundle(projectId);
			const cands = (bundle.staged_candidates ?? []).filter((c) =>
				targetUri === "all_grounded"
					? c.grounding_path !== "PATH_B2"
					: c.concept_uri === targetUri,
			);
			const nextOps: OntologyDelta[] = [];
			const acceptedNow = new Set<string>();
			for (const c of cands) {
				acceptedNow.add(c.concept_uri);
				for (const op of c.staged_ops ?? []) {
					nextOps.push(op as unknown as OntologyDelta);
				}
			}
			if (nextOps.length > 0) {
				updateOntologyState((prev) => {
					const seen = new Set(prev.pendingOps.map((o) => JSON.stringify(o)));
					const merged = [...prev.pendingOps];
					for (const op of nextOps) {
						const k = JSON.stringify(op);
						if (!seen.has(k)) {
							seen.add(k);
							merged.push(op);
						}
					}
					return {
						...prev,
						draftChannel: "operations",
						dirty: true,
						pendingOps: merged,
					};
				});
			}
			setAcceptedUris((prev) => {
				const next = new Set(prev);
				for (const u of acceptedNow) next.add(u);
				return next;
			});
			setDismissedUris((prev) => {
				const next = new Set(prev);
				for (const u of acceptedNow) next.delete(u);
				return next;
			});
			announce(
				"polite",
				`Queued ${nextOps.length} op(s) from ${acceptedNow.size} staged candidate(s).`,
			);
		} catch (err) {
			setProblem(parseProblemDetails(err));
		} finally {
			setStaging(false);
		}
	};

	const dismissCandidate = (uri: string) => {
		setDismissedUris((prev) => new Set(prev).add(uri));
		setAcceptedUris((prev) => {
			const next = new Set(prev);
			next.delete(uri);
			return next;
		});
		announce("polite", `Dismissed staged candidate ${uri} from queue.`);
	};

	const items = pageData?.items ?? [];

	return (
		<div className="stack-md">
			{problem && (
				<div className="banner banner-danger" role="alert">
					{problem.detail}
				</div>
			)}

			<div className="panel row">
				<select
					className="select"
					style={{ maxWidth: 180 }}
					aria-label="Filter staged origin"
					value={sourceOrigin}
					onChange={(e) => {
						setOffset(0);
						setSourceOrigin(e.target.value as typeof sourceOrigin);
					}}
				>
					<option value="">All origins</option>
					<option value="structured">Structured</option>
					<option value="unstructured">Unstructured</option>
					<option value="mixed">Mixed</option>
				</select>
				<select
					className="select"
					style={{ maxWidth: 200 }}
					aria-label="Filter confidence tier"
					value={tier}
					onChange={(e) => {
						setOffset(0);
						setTier(e.target.value);
					}}
				>
					<option value="">All confidence tiers</option>
					<option value="HIGH_CONFIDENCE">HIGH_CONFIDENCE</option>
					<option value="NEEDS_REVIEW">NEEDS_REVIEW</option>
					<option value="CUSTOM_CONCEPT">CUSTOM_CONCEPT</option>
					<option value="QUARANTINED">QUARANTINED</option>
				</select>
			</div>

			<div className="split-grid">
				<section className="panel stack-sm">
					<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
						<h2 className="h2-serif">
							Staged Extraction Inbox ({pageData?.page.total ?? 0})
						</h2>
						<button
							type="button"
							className="btn btn-primary btn-sm"
							disabled={staging || items.length === 0}
							onClick={() => void acceptCandidates("all_grounded")}
						>
							{staging ? "Queuing..." : "Accept All Grounded"}
						</button>
					</div>
					{items.length === 0 ? (
						<p className="text-sm text-muted">
							No pre-commit staged candidates awaiting review.
						</p>
					) : (
						items.map((item) => {
							const accepted = acceptedUris.has(item.concept_uri);
							const dismissed = dismissedUris.has(item.concept_uri);
							return (
								<div
									key={item.concept_uri}
									className={
										selectedUri === item.concept_uri
											? "card-selected stack-xs"
											: "card-subtle stack-xs"
									}
								>
									<div className="row-between">
										<button
											type="button"
											className="btn btn-sm btn-ghost"
											onClick={() => setSelectedUri(item.concept_uri)}
										>
											<strong>{item.concept_name}</strong>
										</button>
										<div className="row">
											<span className="pill">{item.source_origin}</span>
											<span className="pill pill-warn">
												{item.confidence_tier ?? "NEEDS_REVIEW"}
											</span>
										</div>
									</div>
									<div className="row-between">
										<span className="mono text-xs text-muted">
											{item.concept_uri}
										</span>
										<div className="row">
											<button
												type="button"
												className="btn btn-primary btn-sm"
												disabled={staging || accepted}
												onClick={() => void acceptCandidates(item.concept_uri)}
											>
												{accepted ? "Queued Accept" : "Accept"}
											</button>
											<button
												type="button"
												className="btn btn-sm"
												disabled={staging || dismissed}
												onClick={() => dismissCandidate(item.concept_uri)}
											>
												{dismissed ? "Queued Dismiss" : "Dismiss"}
											</button>
										</div>
									</div>
								</div>
							);
						})
					)}
					<div className="row-between">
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
							disabled={!pageData?.page.has_more}
							onClick={() => setOffset(offset + 50)}
						>
							Next
						</button>
					</div>
				</section>

				<section className="panel stack-sm">
					<h2 className="h2-serif">
						{detail ? detail.summary.concept_name : "Evidence Inspector"}
					</h2>
					{detail ? (
						<>
							<div className="row">
								{(detail.document_citations ?? []).map((cit) => (
									<button
										key={`${cit.doc_id}-${cit.page_number}-${cit.verbatim_quote.slice(0, 12)}`}
										type="button"
										className="btn btn-cite"
										onClick={() => setCitation(cit)}
									>
										{cit.doc_id} p.{cit.page_number}
									</button>
								))}
							</div>
							<EvidencePreviewPane projectId={projectId} citation={citation} />
						</>
					) : (
						<p className="text-sm text-muted">
							Select a staged candidate to verify its source bindings and cited
							document span.
						</p>
					)}
				</section>
			</div>
		</div>
	);
}
