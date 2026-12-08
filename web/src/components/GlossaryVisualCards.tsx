import {
	type GlossaryCardGroup,
	type GlossaryCardKind,
	type GlossaryTermItem,
	MAX_INLINE_ALLOWED_VALUES,
	type PatchOpSummary,
} from "./glossaryParser";

const CARD_BADGE_CLASS: Record<GlossaryCardKind, string> = {
	entity: "pill pill-dark",
	event: "pill pill-warn",
	party_role: "pill pill-sal",
	agreement: "pill pill-ok",
	unassigned: "pill",
};

function renderAllowedValuesChips(values: readonly string[], prefix = "") {
	const visible = values.slice(0, MAX_INLINE_ALLOWED_VALUES);
	const hidden = values.slice(MAX_INLINE_ALLOWED_VALUES);
	return (
		<>
			{visible.map((val) => (
				<span key={val} className="pill mono">
					{prefix ? `${prefix}${val}` : val}
				</span>
			))}
			{hidden.length > 0 && (
				<span className="pill mono" title={hidden.join(", ")}>
					+{hidden.length} more
				</span>
			)}
		</>
	);
}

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
				<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
					{renderAllowedValuesChips(item.allowedValues)}
				</div>
			)}
		</button>
	);
}

/**
 * Collapsible glossary concept card displaying overview metadata and grouped child terms.
 */
export function GlossaryCardPanel({
	card,
	expanded,
	onToggleExpand,
	onJumpToLine,
}: {
	card: GlossaryCardGroup;
	expanded: boolean;
	onToggleExpand: () => void;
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
	const totalChildren =
		card.identifiers.length +
		card.attributes.length +
		card.codes.length +
		card.relationships.length;
	const collapsedSummary = sections
		.filter((s) => s.items.length > 0)
		.map((s) => `${s.items.length} ${s.heading}`)
		.join(" · ");

	return (
		<article className="card stack-sm" data-card-kind={card.cardKind}>
			<div className="row gap-sm" style={{ alignItems: "flex-start" }}>
				{totalChildren > 0 && (
					<button
						type="button"
						className="btn btn-sm btn-ghost"
						aria-expanded={expanded}
						aria-label={`${expanded ? "Collapse" : "Expand"} ${card.title}`}
						onClick={onToggleExpand}
						style={{ flexShrink: 0 }}
					>
						{expanded ? "▾" : "▸"}
					</button>
				)}
				<button
					type="button"
					onClick={() => onJumpToLine(card.startLine)}
					className="stack-xs"
					style={{
						flex: "1 1 auto",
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
						<span className="mono text-xs text-muted">
							Line {card.startLine}
						</span>
					</div>
					{card.definition && (
						<p className="text-sm text-muted" style={{ margin: 0 }}>
							{card.definition}
						</p>
					)}
					{(card.aliases.length > 0 || card.parent || card.playedBy) && (
						<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
							{card.parent && (
								<span className="pill">Parent: {card.parent}</span>
							)}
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
			</div>

			{!expanded && totalChildren > 0 && (
				<div className="text-xs text-muted">{collapsedSummary}</div>
			)}

			{expanded &&
				sections.map((sec) =>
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

/**
 * Summary card for a single glossary delta patch operation.
 */
export function PatchOperationCard({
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
				<div className="row gap-sm" style={{ flexWrap: "wrap" }}>
					<span className="text-xs text-muted">Allowed Values:</span>
					{renderAllowedValuesChips(summary.allowedValues, "+ ")}
				</div>
			)}
		</article>
	);
}
