import {
	LineCounter,
	type Node,
	type Pair,
	type YAMLMap,
	isMap,
	isPair,
	isScalar,
	isSeq,
	parseDocument,
} from "yaml";
import type { GlossaryPatchOp } from "../api/openapi";

export const MAX_GLOSSARY_MANUAL_SYNC_BYTES = 512 * 1024;
export const LARGE_GLOSSARY_AUTO_COLLAPSE_TERMS = 40;
export const GLOSSARY_CARDS_PER_PAGE = 25;
export const GLOSSARY_PATCHES_PER_PAGE = 25;
export const MAX_INLINE_ALLOWED_VALUES = 8;

export type GlossaryTermKind =
	| "entity"
	| "party_role"
	| "event"
	| "agreement"
	| "identifier"
	| "attribute"
	| "code"
	| "temporal"
	| "quantity_measure"
	| "relationship";

export type GlossaryCardKind =
	| "entity"
	| "event"
	| "party_role"
	| "agreement"
	| "unassigned";

export interface GlossaryParseError {
	message: string;
	line: number | null;
	col: number | null;
}

export interface GlossaryTermItem {
	termId: string;
	label: string;
	definition: string;
	aliases: string[];
	kind: GlossaryTermKind | null;
	domainEntity: string | null;
	targetEntity: string | null;
	parent: string | null;
	expectedType: string | null;
	identifies: string | null;
	identifierScope: string | null;
	piiCategoryHint: string | null;
	allowedValues: string[];
	pattern: string | null;
	playedBy: string | null;
	role: string | null;
	startLine: number;
	endLine: number;
}

export interface GlossaryCardGroup {
	cardId: string;
	cardKind: GlossaryCardKind;
	kindLabel: string;
	title: string;
	definition: string;
	aliases: string[];
	parent: string | null;
	playedBy: string | null;
	role: string | null;
	startLine: number;
	term: GlossaryTermItem | null;
	identifiers: GlossaryTermItem[];
	attributes: GlossaryTermItem[];
	codes: GlossaryTermItem[];
	relationships: GlossaryTermItem[];
}

export interface ParsedGlossary {
	version: number | null;
	cards: GlossaryCardGroup[];
	unassigned: GlossaryCardGroup | null;
	termsById: Record<string, GlossaryTermItem>;
	totalTerms: number;
	parseError: GlossaryParseError | null;
}

export interface GlossaryLkgState {
	lastValid: ParsedGlossary;
	currentError: GlossaryParseError | null;
	stale: boolean;
}

export interface PatchOpSummary {
	index: number;
	op: "add_term" | "add_alias" | "add_allowed_values";
	opLabel: string;
	termId: string;
	label: string;
	definition: string | null;
	kindLabel: string | null;
	expectedType: string | null;
	piiCategoryHint: string | null;
	pattern: string | null;
	aliases: string[];
	allowedValues: string[];
	startLine: number | null;
}

const CARD_KIND_LABELS: Record<GlossaryCardKind, string> = {
	entity: "Entity",
	event: "Event",
	party_role: "Party Role",
	agreement: "Agreement",
	unassigned: "Unassigned Terms",
};

const ALL_TERM_KINDS = new Set<GlossaryTermKind>([
	"entity",
	"party_role",
	"event",
	"agreement",
	"identifier",
	"attribute",
	"code",
	"temporal",
	"quantity_measure",
	"relationship",
]);

const CARD_TERM_KINDS = new Set<GlossaryTermKind>([
	"entity",
	"event",
	"party_role",
	"agreement",
]);

const PATCH_OP_LABELS: Record<PatchOpSummary["op"], string> = {
	add_term: "Add Term",
	add_alias: "Add Alias",
	add_allowed_values: "Add Allowed Values",
};

export function getUtf8ByteLength(text: string): number {
	let bytes = 0;
	for (let i = 0; i < text.length; i++) {
		const code = text.charCodeAt(i);
		if (code < 0x80) {
			bytes += 1;
		} else if (code < 0x800) {
			bytes += 2;
		} else if (code >= 0xd800 && code <= 0xdbff) {
			const next = i + 1 < text.length ? text.charCodeAt(i + 1) : 0;
			if (next >= 0xdc00 && next <= 0xdfff) {
				bytes += 4;
				i += 1;
			} else {
				bytes += 3;
			}
		} else {
			bytes += 3;
		}
	}
	return bytes;
}

function scalarText(node: unknown): string | null {
	if (!isScalar(node)) return null;
	const v = node.value;
	if (v === null || v === undefined) return null;
	const str = String(v).trim();
	return str.length > 0 ? str : null;
}

function pairKeyText(pair: Pair<unknown, unknown>): string | null {
	if (isScalar(pair.key)) {
		const val = pair.key.value;
		if (val === null || val === undefined) return null;
		const str = String(val).trim();
		return str.length > 0 ? str : null;
	}
	return null;
}

function stringListFromNode(node: unknown): string[] {
	if (!isSeq(node)) return [];
	const out: string[] = [];
	for (const item of node.items) {
		const s = scalarText(item);
		if (s !== null) out.push(s);
	}
	return out;
}

function lineBounds(
	node: Node | null | undefined,
	lc: LineCounter,
): { startLine: number; endLine: number } {
	const range = node?.range;
	if (!range) return { startLine: 1, endLine: 1 };
	const startPos = lc.linePos(range[0]);
	const endOffset = Math.max(range[0], range[1] - 1);
	const endPos = lc.linePos(endOffset);
	return {
		startLine: startPos.line,
		endLine: Math.max(startPos.line, endPos.line),
	};
}

function normalizeRefKey(raw: string | null): string | null {
	if (!raw) return null;
	const trimmed = raw.trim();
	if (!trimmed) return null;
	if (trimmed.startsWith("urn:opendv:glossary:")) {
		return trimmed.slice("urn:opendv:glossary:".length);
	}
	return trimmed;
}

function resolveCardKey(
	rawRef: string | null,
	cardMap: Map<string, GlossaryCardGroup>,
	lowerMap: Map<string, string>,
): string | null {
	const key = normalizeRefKey(rawRef);
	if (!key) return null;
	if (cardMap.has(key)) return key;
	return lowerMap.get(key.toLowerCase()) ?? null;
}

function readTermSpec(
	termId: string,
	keyNode: Node | null,
	valNode: unknown,
	lc: LineCounter,
): GlossaryTermItem {
	const keyBounds = lineBounds(keyNode, lc);
	const valBounds = isMap(valNode) ? lineBounds(valNode, lc) : keyBounds;
	const fields = new Map<string, unknown>();
	if (isMap(valNode)) {
		for (const p of valNode.items) {
			if (!isPair(p)) continue;
			const k = pairKeyText(p);
			if (k) fields.set(k, p.value);
		}
	}

	const rawKind = scalarText(fields.get("kind"))?.toLowerCase() ?? null;
	const kind =
		rawKind && ALL_TERM_KINDS.has(rawKind as GlossaryTermKind)
			? (rawKind as GlossaryTermKind)
			: null;

	return {
		termId,
		label: scalarText(fields.get("label")) ?? termId,
		definition: scalarText(fields.get("definition")) ?? "",
		aliases: stringListFromNode(fields.get("aliases")),
		kind,
		domainEntity: scalarText(fields.get("domain_entity")),
		targetEntity: scalarText(fields.get("target_entity")),
		parent: scalarText(fields.get("parent")),
		expectedType: scalarText(fields.get("expected_type")),
		identifies: scalarText(fields.get("identifies")),
		identifierScope: scalarText(fields.get("identifier_scope")),
		piiCategoryHint: scalarText(fields.get("pii_category_hint")),
		allowedValues: stringListFromNode(fields.get("allowed_values")),
		pattern: scalarText(fields.get("pattern")),
		playedBy: scalarText(fields.get("played_by")),
		role: scalarText(fields.get("role")),
		startLine: keyBounds.startLine,
		endLine: Math.max(keyBounds.startLine, valBounds.endLine),
	};
}

function classifyChild(
	term: GlossaryTermItem,
): "identifier" | "attribute" | "code" | "relationship" {
	if (term.kind === "identifier") return "identifier";
	if (term.kind === "code") return "code";
	if (term.kind === "relationship") return "relationship";
	if (
		term.kind === "attribute" ||
		term.kind === "temporal" ||
		term.kind === "quantity_measure"
	) {
		return "attribute";
	}
	if (term.allowedValues.length > 0) return "code";
	if (term.pattern || term.identifierScope || term.identifies) {
		return "identifier";
	}
	if (term.targetEntity || term.playedBy) return "relationship";
	return "attribute";
}

function appendChild(group: GlossaryCardGroup, term: GlossaryTermItem): void {
	const cat = classifyChild(term);
	if (cat === "identifier") group.identifiers.push(term);
	else if (cat === "code") group.codes.push(term);
	else if (cat === "relationship") group.relationships.push(term);
	else group.attributes.push(term);
}

function createCardGroup(
	cardKind: GlossaryCardKind,
	term: GlossaryTermItem,
): GlossaryCardGroup {
	return {
		cardId: term.termId,
		cardKind,
		kindLabel: CARD_KIND_LABELS[cardKind],
		title: term.label,
		definition: term.definition,
		aliases: term.aliases,
		parent: term.parent,
		playedBy: term.playedBy,
		role: term.role,
		startLine: term.startLine,
		term,
		identifiers: [],
		attributes: [],
		codes: [],
		relationships: [],
	};
}

function emptyParsedGlossary(
	parseError: GlossaryParseError | null = null,
): ParsedGlossary {
	return {
		version: null,
		cards: [],
		unassigned: null,
		termsById: {},
		totalTerms: 0,
		parseError,
	};
}

function findTermsMap(
	root: YAMLMap,
	lc: LineCounter,
): {
	termsMap: YAMLMap | null;
	version: number | null;
	error: GlossaryParseError | null;
} {
	let version: number | null = null;
	let termsPair: Pair<unknown, unknown> | null = null;
	for (const p of root.items) {
		if (!isPair(p)) continue;
		const k = pairKeyText(p);
		if (k === "version" && isScalar(p.value)) {
			const num = Number(p.value.value);
			if (Number.isFinite(num)) version = num;
		} else if (k === "terms") {
			termsPair = p;
		}
	}

	if (termsPair) {
		if (
			termsPair.value === null ||
			(isScalar(termsPair.value) && termsPair.value.value === null)
		) {
			return { termsMap: null, version, error: null };
		}
		if (!isMap(termsPair.value)) {
			const bounds = lineBounds(termsPair.key as Node | null, lc);
			return {
				termsMap: null,
				version,
				error: {
					message: "'terms' must be a YAML mapping of term_id to term spec.",
					line: bounds.startLine,
					col: 1,
				},
			};
		}
		return { termsMap: termsPair.value, version, error: null };
	}

	return { termsMap: root, version, error: null };
}

export function parseGlossaryYaml(yamlText: string): ParsedGlossary {
	if (!yamlText.trim()) return emptyParsedGlossary(null);

	const lc = new LineCounter();
	const doc = parseDocument(yamlText, {
		keepSourceTokens: true,
		lineCounter: lc,
	});

	if (doc.errors.length > 0) {
		const err = doc.errors[0];
		const pos = err?.linePos?.[0] ?? (err?.pos ? lc.linePos(err.pos[0]) : null);
		const firstLine =
			(err?.message ?? "Invalid YAML syntax").split("\n")[0] ??
			"Invalid YAML syntax";
		return emptyParsedGlossary({
			message: firstLine,
			line: pos?.line ?? 1,
			col: pos?.col ?? 1,
		});
	}

	if (
		!doc.contents ||
		(isScalar(doc.contents) && doc.contents.value === null)
	) {
		return emptyParsedGlossary(null);
	}

	if (!isMap(doc.contents)) {
		return emptyParsedGlossary({
			message: "Glossary YAML root must be a mapping.",
			line: 1,
			col: 1,
		});
	}

	const { termsMap, version, error } = findTermsMap(doc.contents, lc);
	if (error) return emptyParsedGlossary(error);
	if (!termsMap) {
		return {
			version,
			cards: [],
			unassigned: null,
			termsById: {},
			totalTerms: 0,
			parseError: null,
		};
	}

	const isFlatFallback = termsMap === doc.contents;
	const terms: GlossaryTermItem[] = [];
	const termsById: Record<string, GlossaryTermItem> = {};

	for (const p of termsMap.items) {
		if (!isPair(p)) continue;
		const termId = pairKeyText(p);
		if (!termId) continue;
		if (
			isFlatFallback &&
			(termId === "version" || termId === "schema_version") &&
			isScalar(p.value)
		) {
			continue;
		}
		const item = readTermSpec(
			termId,
			isScalar(p.key) ? (p.key as Node) : null,
			p.value,
			lc,
		);
		terms.push(item);
		termsById[termId] = item;
	}

	// Determine referenced domain entities so un-kinded parent terms still form cards
	const referencedParents = new Set<string>();
	for (const t of terms) {
		const ref = normalizeRefKey(t.domainEntity ?? t.identifies);
		if (ref) referencedParents.add(ref.toLowerCase());
	}

	const cardMap = new Map<string, GlossaryCardGroup>();
	const lowerCardMap = new Map<string, string>();
	const cards: GlossaryCardGroup[] = [];
	const children: GlossaryTermItem[] = [];

	for (const t of terms) {
		const isExplicitCard = t.kind !== null && CARD_TERM_KINDS.has(t.kind);
		const isImplicitCard =
			t.kind === null &&
			t.domainEntity === null &&
			referencedParents.has(t.termId.toLowerCase());

		if (isExplicitCard || isImplicitCard) {
			const cardKind: GlossaryCardKind =
				t.kind && CARD_TERM_KINDS.has(t.kind)
					? (t.kind as GlossaryCardKind)
					: "entity";
			const group = createCardGroup(cardKind, t);
			cards.push(group);
			cardMap.set(t.termId, group);
			lowerCardMap.set(t.termId.toLowerCase(), t.termId);
		} else {
			children.push(t);
		}
	}

	const unassignedTerms: GlossaryTermItem[] = [];
	for (const child of children) {
		const targetKey =
			resolveCardKey(child.domainEntity, cardMap, lowerCardMap) ??
			resolveCardKey(child.identifies, cardMap, lowerCardMap);
		const targetCard = targetKey ? cardMap.get(targetKey) : undefined;
		if (targetCard) {
			appendChild(targetCard, child);
		} else {
			unassignedTerms.push(child);
		}
	}

	let unassigned: GlossaryCardGroup | null = null;
	if (unassignedTerms.length > 0) {
		unassigned = {
			cardId: "__unassigned__",
			cardKind: "unassigned",
			kindLabel: CARD_KIND_LABELS.unassigned,
			title: "Unassigned Terms",
			definition:
				"Standalone terms or entries whose domain_entity is not yet assigned.",
			aliases: [],
			parent: null,
			playedBy: null,
			role: null,
			startLine: unassignedTerms[0]?.startLine ?? 1,
			term: null,
			identifiers: [],
			attributes: [],
			codes: [],
			relationships: [],
		};
		for (const item of unassignedTerms) {
			appendChild(unassigned, item);
		}
	}

	return {
		version,
		cards,
		unassigned,
		termsById,
		totalTerms: terms.length,
		parseError: null,
	};
}

export function reconcileGlossaryLkg(
	prev: GlossaryLkgState | null,
	yamlText: string,
): GlossaryLkgState {
	const parsed = parseGlossaryYaml(yamlText);
	if (parsed.parseError === null) {
		return {
			lastValid: parsed,
			currentError: null,
			stale: false,
		};
	}
	if (prev) {
		return {
			lastValid: prev.lastValid,
			currentError: parsed.parseError,
			stale: prev.lastValid.totalTerms > 0,
		};
	}
	return {
		lastValid: parsed,
		currentError: parsed.parseError,
		stale: false,
	};
}

export function summarizePatchOperations(
	ops: readonly GlossaryPatchOp[] | undefined,
	parsed?: ParsedGlossary | null,
): PatchOpSummary[] {
	if (!ops || ops.length === 0) return [];
	return ops.map((op, index) => {
		const spec = op.term_spec ?? null;
		const existing = parsed?.termsById[op.term_id];
		const kind = spec?.kind ?? existing?.kind ?? null;
		return {
			index,
			op: op.op,
			opLabel: PATCH_OP_LABELS[op.op],
			termId: op.term_id,
			label: spec?.label ?? existing?.label ?? op.term_id,
			definition: spec?.definition ?? existing?.definition ?? null,
			kindLabel:
				kind && CARD_TERM_KINDS.has(kind as GlossaryTermKind)
					? CARD_KIND_LABELS[kind as GlossaryCardKind]
					: kind,
			expectedType: spec?.expected_type ?? existing?.expectedType ?? null,
			piiCategoryHint:
				spec?.pii_category_hint ?? existing?.piiCategoryHint ?? null,
			pattern: spec?.pattern ?? existing?.pattern ?? null,
			aliases: op.aliases ?? spec?.aliases ?? [],
			allowedValues: op.allowed_values ?? spec?.allowed_values ?? [],
			startLine: existing?.startLine ?? null,
		};
	});
}

function itemMatchesQuery(item: GlossaryTermItem, needle: string): boolean {
	if (
		item.label.toLowerCase().includes(needle) ||
		item.termId.toLowerCase().includes(needle) ||
		item.definition.toLowerCase().includes(needle) ||
		(item.expectedType?.toLowerCase().includes(needle) ?? false) ||
		(item.targetEntity?.toLowerCase().includes(needle) ?? false) ||
		(item.playedBy?.toLowerCase().includes(needle) ?? false) ||
		(item.pattern?.toLowerCase().includes(needle) ?? false)
	) {
		return true;
	}
	for (const alias of item.aliases) {
		if (alias.toLowerCase().includes(needle)) return true;
	}
	for (const val of item.allowedValues) {
		if (val.toLowerCase().includes(needle)) return true;
	}
	return false;
}

function cardHeaderMatchesQuery(
	card: GlossaryCardGroup,
	needle: string,
): boolean {
	if (
		card.title.toLowerCase().includes(needle) ||
		card.cardId.toLowerCase().includes(needle) ||
		card.definition.toLowerCase().includes(needle) ||
		(card.parent?.toLowerCase().includes(needle) ?? false) ||
		(card.playedBy?.toLowerCase().includes(needle) ?? false)
	) {
		return true;
	}
	return card.aliases.some((a) => a.toLowerCase().includes(needle));
}

export function filterGlossaryCards(
	cards: readonly GlossaryCardGroup[],
	query: string,
	kindFilter: GlossaryCardKind | "",
): GlossaryCardGroup[] {
	const needle = query.trim().toLowerCase();
	const out: GlossaryCardGroup[] = [];
	for (const card of cards) {
		if (kindFilter && card.cardKind !== kindFilter) continue;
		if (!needle || cardHeaderMatchesQuery(card, needle)) {
			out.push(card);
			continue;
		}
		const identifiers = card.identifiers.filter((it) =>
			itemMatchesQuery(it, needle),
		);
		const attributes = card.attributes.filter((it) =>
			itemMatchesQuery(it, needle),
		);
		const codes = card.codes.filter((it) => itemMatchesQuery(it, needle));
		const relationships = card.relationships.filter((it) =>
			itemMatchesQuery(it, needle),
		);
		if (
			identifiers.length +
				attributes.length +
				codes.length +
				relationships.length >
			0
		) {
			out.push({
				...card,
				identifiers,
				attributes,
				codes,
				relationships,
			});
		}
	}
	return out;
}
