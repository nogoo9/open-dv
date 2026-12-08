import { useEffect, useMemo, useRef, useState } from "react";
import type { GlossaryPatchOp } from "../api/openapi";
import { GlossaryCardPanel, PatchOperationCard } from "./GlossaryVisualCards";
import { YamlCodeEditor } from "./YamlCodeEditor";
import {
	GLOSSARY_CARDS_PER_PAGE,
	GLOSSARY_PATCHES_PER_PAGE,
	type GlossaryCardKind,
	type GlossaryLkgState,
	LARGE_GLOSSARY_AUTO_COLLAPSE_TERMS,
	MAX_GLOSSARY_MANUAL_SYNC_BYTES,
	filterGlossaryCards,
	getUtf8ByteLength,
	reconcileGlossaryLkg,
	summarizePatchOperations,
} from "./glossaryParser";

export interface GlossaryVisualViewProps {
	yamlText: string;
	syncKey?: string;
	draftKind?: "draft" | "patch" | null;
	patchOperations?: readonly GlossaryPatchOp[];
	mergedPreviewYaml?: string | null;
	onJumpToLine: (line: number) => void;
	onSwitchToYaml?: () => void;
	className?: string;
}

const DEBOUNCE_MS = 280;

const KIND_ORDER: readonly { kind: GlossaryCardKind; label: string }[] = [
	{ kind: "entity", label: "Entity" },
	{ kind: "event", label: "Event" },
	{ kind: "party_role", label: "Party Role" },
	{ kind: "agreement", label: "Agreement" },
	{ kind: "unassigned", label: "Unassigned" },
];

function makeInitialGlossaryLkg(
	yamlText: string,
	byteLength: number,
): GlossaryLkgState {
	if (byteLength <= MAX_GLOSSARY_MANUAL_SYNC_BYTES) {
		return reconcileGlossaryLkg(null, yamlText);
	}
	return {
		lastValid: {
			version: null,
			cards: [],
			unassigned: null,
			termsById: {},
			totalTerms: 0,
			parseError: null,
		},
		currentError: null,
		stale: false,
	};
}

export function GlossaryVisualView({
	yamlText,
	syncKey,
	draftKind = null,
	patchOperations,
	mergedPreviewYaml = null,
	onJumpToLine,
	onSwitchToYaml,
	className,
}: GlossaryVisualViewProps) {
	const byteLength = useMemo(() => getUtf8ByteLength(yamlText), [yamlText]);
	const isManualSync = byteLength > MAX_GLOSSARY_MANUAL_SYNC_BYTES;

	const [syncedKey, setSyncedKey] = useState(syncKey);
	const [lkg, setLkg] = useState<GlossaryLkgState>(() =>
		makeInitialGlossaryLkg(yamlText, byteLength),
	);
	const [showMergedPreview, setShowMergedPreview] = useState(false);
	const [query, setQuery] = useState("");
	const [kindFilter, setKindFilter] = useState<GlossaryCardKind | "">("");
	const [cardPage, setCardPage] = useState(0);
	const [patchPage, setPatchPage] = useState(0);
	const [expandedOverrides, setExpandedOverrides] = useState<
		Record<string, boolean>
	>({});
	if (syncedKey !== syncKey) {
		setSyncedKey(syncKey);
		setLkg(makeInitialGlossaryLkg(yamlText, byteLength));
		setQuery("");
		setKindFilter("");
		setCardPage(0);
		setPatchPage(0);
		setExpandedOverrides({});
		setShowMergedPreview(false);
	}
	const lastSyncedRef = useRef({ syncKey, yamlText });

	useEffect(() => {
		if (
			lastSyncedRef.current.syncKey !== syncKey ||
			lastSyncedRef.current.yamlText === yamlText
		) {
			lastSyncedRef.current = { syncKey, yamlText };
			return;
		}
		lastSyncedRef.current = { syncKey, yamlText };
		if (isManualSync) return;
		const timer = setTimeout(() => {
			setLkg((prev) => reconcileGlossaryLkg(prev, yamlText));
		}, DEBOUNCE_MS);
		return () => clearTimeout(timer);
	}, [isManualSync, syncKey, yamlText]);

	const refreshManualPreview = () => {
		setLkg((prev) => reconcileGlossaryLkg(prev, yamlText));
	};

	const parsed = lkg.lastValid;
	const patchSummaries = useMemo(
		() => summarizePatchOperations(patchOperations, parsed),
		[parsed, patchOperations],
	);

	const isPatchMode = draftKind === "patch";
	const effectiveMergedYaml = mergedPreviewYaml ?? yamlText;
	const allCards = useMemo(
		() =>
			parsed.unassigned ? [...parsed.cards, parsed.unassigned] : parsed.cards,
		[parsed],
	);
	const filteredCards = useMemo(
		() => filterGlossaryCards(allCards, query, kindFilter),
		[allCards, query, kindFilter],
	);
	const kindCounts = useMemo(() => {
		const counts = new Map<GlossaryCardKind, number>();
		for (const c of allCards) {
			counts.set(c.cardKind, (counts.get(c.cardKind) ?? 0) + 1);
		}
		return KIND_ORDER.map((k) => ({
			...k,
			count: counts.get(k.kind) ?? 0,
		})).filter((k) => k.count > 0);
	}, [allCards]);

	const defaultExpanded =
		parsed.totalTerms <= LARGE_GLOSSARY_AUTO_COLLAPSE_TERMS ||
		query.trim().length > 0;
	const isCardExpanded = (cardId: string) =>
		expandedOverrides[cardId] ?? defaultExpanded;

	const totalCardPages = Math.max(
		1,
		Math.ceil(filteredCards.length / GLOSSARY_CARDS_PER_PAGE),
	);
	const safeCardPage = Math.min(cardPage, totalCardPages - 1);
	const cardStartIdx = safeCardPage * GLOSSARY_CARDS_PER_PAGE;
	const pagedCards = filteredCards.slice(
		cardStartIdx,
		cardStartIdx + GLOSSARY_CARDS_PER_PAGE,
	);
	const hasCollapsibleOnPage = pagedCards.some(
		(c) =>
			c.identifiers.length +
				c.attributes.length +
				c.codes.length +
				c.relationships.length >
			0,
	);
	const allPagedExpanded =
		pagedCards.length > 0 && pagedCards.every((c) => isCardExpanded(c.cardId));

	const togglePageExpand = () => {
		const target = !allPagedExpanded;
		setExpandedOverrides((prev) => {
			const next = { ...prev };
			for (const c of pagedCards) next[c.cardId] = target;
			return next;
		});
	};

	const totalPatchPages = Math.max(
		1,
		Math.ceil(patchSummaries.length / GLOSSARY_PATCHES_PER_PAGE),
	);
	const safePatchPage = Math.min(patchPage, totalPatchPages - 1);
	const patchStartIdx = safePatchPage * GLOSSARY_PATCHES_PER_PAGE;
	const pagedPatches = patchSummaries.slice(
		patchStartIdx,
		patchStartIdx + GLOSSARY_PATCHES_PER_PAGE,
	);

	return (
		<section
			aria-label="Glossary visual preview"
			className={className ? `stack-sm ${className}` : "stack-sm"}
		>
			<div className="row-between">
				<span className="text-sm text-muted">
					Live Preview — click any term to edit in YAML
				</span>
				<div className="row gap-sm">
					<span className="pill">{parsed.totalTerms} terms</span>
					{byteLength >= 10 * 1024 && (
						<span className="pill mono">
							{Math.round(byteLength / 1024)} KiB
						</span>
					)}
					{onSwitchToYaml && (
						<fieldset
							className="glossary-mobile-toggle row gap-sm"
							aria-label="Glossary view switcher"
							style={{ border: 0, padding: 0, margin: 0 }}
						>
							<button type="button" className="zone-chip" aria-pressed="true">
								Visual
							</button>
							<button
								type="button"
								className="zone-chip"
								aria-pressed="false"
								onClick={onSwitchToYaml}
							>
								YAML
							</button>
						</fieldset>
					)}
				</div>
			</div>

			{isManualSync && (
				<output className="banner banner-warn row-between">
					<span>
						Glossary exceeds 512 KiB ({Math.round(byteLength / 1024)} KiB).
						Auto-sync paused to keep editing responsive.
					</span>
					<button
						type="button"
						className="btn btn-sm"
						onClick={refreshManualPreview}
					>
						Refresh Visual Preview
					</button>
				</output>
			)}

			{lkg.currentError && (
				<output className="banner banner-warn row-between">
					<span>
						Line {lkg.currentError.line ?? 1}, Col {lkg.currentError.col ?? 1}:{" "}
						{lkg.currentError.message}
						{lkg.stale ? " (retaining last valid preview)" : ""}
					</span>
					{lkg.currentError.line !== null && (
						<button
							type="button"
							className="btn btn-sm"
							onClick={() => onJumpToLine(lkg.currentError?.line ?? 1)}
						>
							Jump to Line {lkg.currentError.line}
						</button>
					)}
				</output>
			)}

			{allCards.length > 0 && (
				<div className="stack-xs">
					<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
						<input
							type="search"
							className="input"
							style={{ flex: "1 1 200px" }}
							aria-label="Filter glossary terms"
							placeholder="Filter terms, aliases, definitions..."
							value={query}
							onChange={(e) => {
								setQuery(e.target.value);
								setCardPage(0);
							}}
						/>
						{(parsed.totalTerms > LARGE_GLOSSARY_AUTO_COLLAPSE_TERMS ||
							hasCollapsibleOnPage) &&
							pagedCards.length > 0 && (
								<button
									type="button"
									className="btn btn-sm"
									onClick={togglePageExpand}
								>
									{allPagedExpanded ? "Collapse Page" : "Expand Page"}
								</button>
							)}
					</div>
					{kindCounts.length > 1 && (
						<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
							<button
								type="button"
								className="zone-chip"
								aria-pressed={kindFilter === ""}
								onClick={() => {
									setKindFilter("");
									setCardPage(0);
								}}
							>
								All ({allCards.length})
							</button>
							{kindCounts.map((kc) => (
								<button
									key={kc.kind}
									type="button"
									className="zone-chip"
									aria-pressed={kindFilter === kc.kind}
									onClick={() => {
										setKindFilter(kc.kind);
										setCardPage(0);
									}}
								>
									{kc.label} ({kc.count})
								</button>
							))}
						</div>
					)}
				</div>
			)}

			<div className="glossary-visual-scroll stack-sm">
				{isPatchMode && (
					<div className="stack-sm">
						<div className="row-between">
							<span className="text-sm font-semibold">
								Proposed Incremental Changes ({patchSummaries.length})
							</span>
							<button
								type="button"
								className="btn btn-sm"
								aria-pressed={showMergedPreview}
								onClick={() => setShowMergedPreview((v) => !v)}
							>
								{showMergedPreview
									? "Hide Merged YAML Preview"
									: "Inspect Merged YAML Preview"}
							</button>
						</div>

						{pagedPatches.length > 0 ? (
							<div className="stack-xs">
								{pagedPatches.map((summary) => (
									<PatchOperationCard
										key={`${summary.index}-${summary.op}-${summary.termId}`}
										summary={summary}
										onJumpToLine={onJumpToLine}
									/>
								))}
								{patchSummaries.length > GLOSSARY_PATCHES_PER_PAGE && (
									<div className="row-between">
										<button
											type="button"
											className="btn btn-sm"
											disabled={safePatchPage === 0}
											onClick={() => setPatchPage((p) => Math.max(0, p - 1))}
										>
											Prev
										</button>
										<span className="text-xs text-muted">
											Showing {patchStartIdx + 1}–
											{patchStartIdx + pagedPatches.length} of{" "}
											{patchSummaries.length} updates
										</span>
										<button
											type="button"
											className="btn btn-sm"
											disabled={safePatchPage + 1 >= totalPatchPages}
											onClick={() =>
												setPatchPage((p) =>
													Math.min(totalPatchPages - 1, p + 1),
												)
											}
										>
											Next
										</button>
									</div>
								)}
							</div>
						) : (
							<p className="text-sm text-muted" style={{ margin: 0 }}>
								No structured patch operations listed; inspect the merged
								glossary cards below.
							</p>
						)}

						{showMergedPreview && (
							<div className="stack-xs">
								<span className="text-xs font-semibold text-muted">
									Full Merged Glossary Preview
								</span>
								<YamlCodeEditor
									readOnly
									value={effectiveMergedYaml}
									ariaLabel="Full merged glossary YAML preview"
									minHeight="220px"
									maxHeight="320px"
								/>
							</div>
						)}
					</div>
				)}

				{pagedCards.length > 0 ? (
					<div className="stack-sm">
						{pagedCards.map((card) => (
							<GlossaryCardPanel
								key={card.cardId}
								card={card}
								expanded={isCardExpanded(card.cardId)}
								onToggleExpand={() =>
									setExpandedOverrides((prev) => ({
										...prev,
										[card.cardId]: !isCardExpanded(card.cardId),
									}))
								}
								onJumpToLine={onJumpToLine}
							/>
						))}
						{filteredCards.length > GLOSSARY_CARDS_PER_PAGE && (
							<div className="row-between">
								<button
									type="button"
									className="btn btn-sm"
									disabled={safeCardPage === 0}
									onClick={() => setCardPage((p) => Math.max(0, p - 1))}
								>
									Prev
								</button>
								<span className="text-xs text-muted">
									Showing {cardStartIdx + 1}–{cardStartIdx + pagedCards.length}{" "}
									of {filteredCards.length} cards
								</span>
								<button
									type="button"
									className="btn btn-sm"
									disabled={safeCardPage + 1 >= totalCardPages}
									onClick={() =>
										setCardPage((p) => Math.min(totalCardPages - 1, p + 1))
									}
								>
									Next
								</button>
							</div>
						)}
					</div>
				) : allCards.length > 0 ? (
					<div className="card-subtle text-sm text-muted">
						No glossary terms match "{query || kindFilter}".
					</div>
				) : (
					!isPatchMode && (
						<div className="card-subtle text-sm text-muted">
							No glossary terms parsed yet. Add entries under{" "}
							<code className="mono">terms:</code> to see structured cards.
						</div>
					)
				)}
			</div>
		</section>
	);
}
