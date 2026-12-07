import { useEffect, useMemo, useRef, useState } from "react";
import type { GlossaryPatchOp } from "../api/openapi";
import { YamlCodeEditor } from "./YamlCodeEditor";
import {
	type GlossaryCardGroup,
	type GlossaryCardKind,
	type GlossaryLkgState,
	type GlossaryTermItem,
	MAX_GLOSSARY_MANUAL_SYNC_BYTES,
	type PatchOpSummary,
	getUtf8ByteLength,
	reconcileGlossaryLkg,
	summarizePatchOperations,
} from "./glossaryParser";

export interface GlossaryVisualViewProps {
	yamlText: string;
	draftKind?: "draft" | "patch" | null;
	patchOperations?: readonly GlossaryPatchOp[];
	mergedPreviewYaml?: string | null;
	onJumpToLine: (line: number) => void;
	onSwitchToYaml?: () => void;
	className?: string;
}

const DEBOUNCE_MS = 280;

const CARD_BADGE_CLASS: Record<GlossaryCardKind, string> = {
	entity: "pill pill-dark",
	event: "pill pill-warn",
	party_role: "pill pill-sal",
	agreement: "pill pill-ok",
	unassigned: "pill",
};

function GlossaryChildRow({
	category,
	item,
	onJumpToLine,
}: {
	category: "identifier" | "attribute" | "code" | "relationship";
	item: GlossaryTermItem;
	onJumpToLine: (line: number) => void;
}) {
	return (
		<button
			type="button"
			className="card-subtle stack-xs"
			onClick={() => onJumpToLine(item.startLine)}
			style={{
				width: "100%",
				textAlign: "left",
				cursor: "pointer",
				padding: "8px 10px",
				border: "1px solid var(--hairline-soft)",
			}}
		>
			<div className="row-between">
				<div className="row gap-sm">
					<strong className="text-sm">{item.label}</strong>
					<span className="mono text-xs text-muted">{item.termId}</span>
					{category === "identifier" && item.identifierScope && (
						<span className="pill">{item.identifierScope}</span>
					)}
					{category === "attribute" && item.expectedType && (
						<span className="pill">{item.expectedType}</span>
					)}
					{item.piiCategoryHint && (
						<span className="pill pill-pii">PII: {item.piiCategoryHint}</span>
					)}
					{category === "relationship" && item.targetEntity && (
						<span className="pill pill-sal">→ {item.targetEntity}</span>
					)}
					{category === "relationship" && item.playedBy && (
						<span className="pill">played by {item.playedBy}</span>
					)}
				</div>
				<span className="mono text-xs text-muted">L{item.startLine}</span>
			</div>

			{item.definition && (
				<span className="text-sm text-muted">{item.definition}</span>
			)}

			{category === "identifier" && item.pattern && (
				<div className="row gap-sm">
					<span className="text-xs text-muted">Pattern:</span>
					<code className="mono text-xs">{item.pattern}</code>
				</div>
			)}

			{category === "code" && item.allowedValues.length > 0 && (
				<div className="row gap-sm">
					{item.allowedValues.map((val) => (
						<span key={val} className="pill mono">
							{val}
						</span>
					))}
				</div>
			)}
		</button>
	);
}

function GlossaryCardPanel({
	card,
	onJumpToLine,
}: {
	card: GlossaryCardGroup;
	onJumpToLine: (line: number) => void;
}) {
	const sections: {
		key: "identifier" | "attribute" | "code" | "relationship";
		heading: string;
		items: GlossaryTermItem[];
	}[] = [
		{ key: "identifier", heading: "Identifiers", items: card.identifiers },
		{ key: "attribute", heading: "Attributes", items: card.attributes },
		{ key: "code", heading: "Codes", items: card.codes },
		{
			key: "relationship",
			heading: "Relationships",
			items: card.relationships,
		},
	];

	return (
		<article className="card stack-sm" data-card-kind={card.cardKind}>
			<button
				type="button"
				onClick={() => onJumpToLine(card.startLine)}
				className="stack-xs"
				style={{
					width: "100%",
					textAlign: "left",
					background: "transparent",
					border: 0,
					padding: 0,
					cursor: "pointer",
					color: "inherit",
				}}
			>
				<div className="row-between">
					<div className="row gap-sm">
						<span className={CARD_BADGE_CLASS[card.cardKind]}>
							{card.kindLabel}
						</span>
						<h3 className="h3" style={{ margin: 0 }}>
							{card.title}
						</h3>
						{card.term && (
							<span className="mono text-xs text-muted">
								{card.term.termId}
							</span>
						)}
					</div>
					<span className="mono text-xs text-muted">Line {card.startLine}</span>
				</div>
				{card.definition && (
					<p className="text-sm text-muted" style={{ margin: 0 }}>
						{card.definition}
					</p>
				)}
				{(card.aliases.length > 0 || card.parent || card.playedBy) && (
					<div className="row gap-sm">
						{card.parent && <span className="pill">Parent: {card.parent}</span>}
						{card.playedBy && (
							<span className="pill">Played by: {card.playedBy}</span>
						)}
						{card.aliases.map((alias) => (
							<span key={alias} className="pill">
								aka {alias}
							</span>
						))}
					</div>
				)}
			</button>

			{sections.map((sec) =>
				sec.items.length > 0 ? (
					<div key={sec.key} className="stack-xs">
						<span className="text-xs font-semibold text-muted">
							{sec.heading} ({sec.items.length})
						</span>
						<div className="stack-xs">
							{sec.items.map((item) => (
								<GlossaryChildRow
									key={item.termId}
									category={sec.key}
									item={item}
									onJumpToLine={onJumpToLine}
								/>
							))}
						</div>
					</div>
				) : null,
			)}
		</article>
	);
}

function PatchOperationCard({
	summary,
	onJumpToLine,
}: {
	summary: PatchOpSummary;
	onJumpToLine: (line: number) => void;
}) {
	const clickable = summary.startLine !== null;
	return (
		<article className="card-subtle stack-xs">
			<div className="row-between">
				<div className="row gap-sm">
					<span className="pill pill-warn">{summary.opLabel}</span>
					<strong>{summary.label}</strong>
					<span className="mono text-xs text-muted">{summary.termId}</span>
					{summary.kindLabel && (
						<span className="pill">{summary.kindLabel}</span>
					)}
					{summary.piiCategoryHint && (
						<span className="pill pill-pii">
							PII: {summary.piiCategoryHint}
						</span>
					)}
				</div>
				{clickable && summary.startLine !== null && (
					<button
						type="button"
						className="btn btn-sm"
						onClick={() => onJumpToLine(summary.startLine as number)}
					>
						Line {summary.startLine} →
					</button>
				)}
			</div>
			{summary.definition && (
				<p className="text-sm text-muted" style={{ margin: 0 }}>
					{summary.definition}
				</p>
			)}
			{summary.aliases.length > 0 && (
				<div className="row gap-sm">
					<span className="text-xs text-muted">Aliases:</span>
					{summary.aliases.map((a) => (
						<span key={a} className="pill">
							+ {a}
						</span>
					))}
				</div>
			)}
			{summary.allowedValues.length > 0 && (
				<div className="row gap-sm">
					<span className="text-xs text-muted">Allowed Values:</span>
					{summary.allowedValues.map((v) => (
						<span key={v} className="pill mono">
							+ {v}
						</span>
					))}
				</div>
			)}
		</article>
	);
}

export function GlossaryVisualView({
	yamlText,
	draftKind = null,
	patchOperations,
	mergedPreviewYaml = null,
	onJumpToLine,
	onSwitchToYaml,
	className,
}: GlossaryVisualViewProps) {
	const byteLength = useMemo(() => getUtf8ByteLength(yamlText), [yamlText]);
	const isManualSync = byteLength > MAX_GLOSSARY_MANUAL_SYNC_BYTES;

	const [lkg, setLkg] = useState<GlossaryLkgState>(() =>
		getUtf8ByteLength(yamlText) <= MAX_GLOSSARY_MANUAL_SYNC_BYTES
			? reconcileGlossaryLkg(null, yamlText)
			: {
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
				},
	);
	const [showMergedPreview, setShowMergedPreview] = useState(false);
	const mountedRef = useRef(false);

	useEffect(() => {
		if (!mountedRef.current) {
			mountedRef.current = true;
			return;
		}
		if (isManualSync) return;
		const timer = setTimeout(() => {
			setLkg((prev) => reconcileGlossaryLkg(prev, yamlText));
		}, DEBOUNCE_MS);
		return () => clearTimeout(timer);
	}, [isManualSync, yamlText]);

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
	const allCards = parsed.unassigned
		? [...parsed.cards, parsed.unassigned]
		: parsed.cards;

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

					{patchSummaries.length > 0 ? (
						<div className="stack-xs">
							{patchSummaries.map((summary) => (
								<PatchOperationCard
									key={`${summary.index}-${summary.op}-${summary.termId}`}
									summary={summary}
									onJumpToLine={onJumpToLine}
								/>
							))}
						</div>
					) : (
						<p className="text-sm text-muted" style={{ margin: 0 }}>
							No structured patch operations listed; inspect the merged glossary
							cards below.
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
							/>
						</div>
					)}
				</div>
			)}

			{allCards.length > 0 ? (
				<div className="stack-sm">
					{allCards.map((card) => (
						<GlossaryCardPanel
							key={card.cardId}
							card={card}
							onJumpToLine={onJumpToLine}
						/>
					))}
				</div>
			) : (
				!isPatchMode && (
					<div className="card-subtle text-sm text-muted">
						No glossary terms parsed yet. Add entries under{" "}
						<code className="mono">terms:</code> to see structured cards.
					</div>
				)
			)}
		</section>
	);
}
