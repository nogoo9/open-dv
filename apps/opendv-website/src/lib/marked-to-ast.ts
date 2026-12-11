import { type Token, type Tokens, marked } from "marked";
import type { GuideTocItem } from "../../../../web/src/build-static";
import {
	type BlogAlertKind,
	type BlogBlock,
	type BlogInline,
	type BlogListItem,
	type MathElementNode,
	inlinePlainText,
	renderTexToMathTree,
	slugifyHeading,
} from "./blog-ast";

const INLINE_MATH_PREFIX = "@@BLOG_IMATH_";
const INLINE_MATH_RE = /@@BLOG_IMATH_(\d+)@@/g;
const ALERT_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\s+|$)/;
const DIAGRAM_LINE_RE = /^\[diagram:([^\]]+)\]$/i;

export interface InlineMathEntry {
	readonly tex: string;
	readonly tree: MathElementNode;
}

function unescapeHtmlEntities(input: string): string {
	return input
		.replace(/&#x([0-9a-fA-F]+);/g, (_, hex: string) =>
			String.fromCodePoint(Number.parseInt(hex, 16)),
		)
		.replace(/&#([0-9]+);/g, (_, dec: string) =>
			String.fromCodePoint(Number.parseInt(dec, 10)),
		)
		.replaceAll("&lt;", "<")
		.replaceAll("&gt;", ">")
		.replaceAll("&quot;", '"')
		.replaceAll("&#39;", "'")
		.replaceAll("&apos;", "'")
		.replaceAll("&amp;", "&");
}

function findClosingInlineDollar(line: string, start: number): number {
	for (let i = start; i < line.length; i++) {
		const ch = line[i] ?? "";
		if (ch === "\\" && i + 1 < line.length) {
			i++;
			continue;
		}
		if (ch === "`") return -1;
		if (ch === "$" && line[i + 1] !== "$") return i;
	}
	return -1;
}

/**
 * Protect inline `$...$` expressions outside code spans so CommonMark never parses `_` or `*` inside LaTeX.
 */
export function protectInlineMathInLine(
	line: string,
	entries: Map<string, InlineMathEntry>,
	nextId: () => string,
): string {
	let out = "";
	let i = 0;
	while (i < line.length) {
		const ch = line[i] ?? "";
		if (ch === "`") {
			let ticks = 1;
			while (line[i + ticks] === "`") ticks++;
			const closeIdx = line.indexOf("`".repeat(ticks), i + ticks);
			if (closeIdx >= 0) {
				out += line.slice(i, closeIdx + ticks);
				i = closeIdx + ticks;
				continue;
			}
			out += line.slice(i, i + ticks);
			i += ticks;
			continue;
		}
		if (ch === "\\" && line[i + 1] === "$") {
			out += "\\$";
			i += 2;
			continue;
		}
		if (ch === "$" && line[i + 1] !== "$") {
			const prev = i > 0 ? (line[i - 1] ?? "") : "";
			const prevAlnum = /[A-Za-z0-9]/.test(prev);
			if (!prevAlnum) {
				const closeIdx = findClosingInlineDollar(line, i + 1);
				if (closeIdx > i + 1) {
					const inner = line.slice(i + 1, closeIdx);
					const validInner =
						!/^\s/.test(inner) &&
						!/\s$/.test(inner) &&
						!/^\d+(?:[.,]\d+)*(?:[KMBT%])?$/.test(inner);
					if (validInner) {
						const tokenId = `${INLINE_MATH_PREFIX}${nextId()}@@`;
						entries.set(tokenId, {
							tex: inner,
							tree: renderTexToMathTree(inner, false),
						});
						out += tokenId;
						i = closeIdx + 1;
						continue;
					}
				}
			}
		}
		out += ch;
		i++;
	}
	return out;
}

function expandMathPlaceholders(
	text: string,
	inlineMath: ReadonlyMap<string, InlineMathEntry>,
): BlogInline[] {
	const decoded = unescapeHtmlEntities(text);
	if (!decoded.includes(INLINE_MATH_PREFIX)) {
		return decoded ? [{ kind: "text", text: decoded }] : [];
	}
	const out: BlogInline[] = [];
	let last = 0;
	INLINE_MATH_RE.lastIndex = 0;
	for (const m of decoded.matchAll(INLINE_MATH_RE)) {
		const idx = m.index ?? 0;
		if (idx > last) {
			out.push({ kind: "text", text: decoded.slice(last, idx) });
		}
		const key = m[0];
		const math = inlineMath.get(key);
		if (math) {
			out.push({ kind: "math", tex: math.tex, tree: math.tree });
		} else {
			out.push({ kind: "text", text: key });
		}
		last = idx + key.length;
	}
	if (last < decoded.length) {
		out.push({ kind: "text", text: decoded.slice(last) });
	}
	return out;
}

function convertInlineTokens(
	tokens: readonly Token[] | undefined,
	inlineMath: ReadonlyMap<string, InlineMathEntry>,
): BlogInline[] {
	if (!tokens?.length) return [];
	const out: BlogInline[] = [];
	for (const tok of tokens) {
		switch (tok.type) {
			case "text": {
				const t = tok as Tokens.Text;
				if (t.tokens?.length) {
					out.push(...convertInlineTokens(t.tokens, inlineMath));
				} else {
					out.push(...expandMathPlaceholders(t.text, inlineMath));
				}
				break;
			}
			case "escape":
				out.push(...expandMathPlaceholders(tok.text, inlineMath));
				break;
			case "strong":
				out.push({
					kind: "strong",
					children: convertInlineTokens(
						(tok as Tokens.Strong).tokens,
						inlineMath,
					),
				});
				break;
			case "em":
				out.push({
					kind: "em",
					children: convertInlineTokens((tok as Tokens.Em).tokens, inlineMath),
				});
				break;
			case "del":
				out.push({
					kind: "del",
					children: convertInlineTokens((tok as Tokens.Del).tokens, inlineMath),
				});
				break;
			case "codespan":
				out.push({
					kind: "code",
					text: unescapeHtmlEntities((tok as Tokens.Codespan).text),
				});
				break;
			case "link": {
				const link = tok as Tokens.Link;
				const children = link.tokens?.length
					? convertInlineTokens(link.tokens, inlineMath)
					: expandMathPlaceholders(link.text, inlineMath);
				out.push({ kind: "link", href: link.href.trim(), children });
				break;
			}
			case "br":
				out.push({ kind: "br" });
				break;
			case "html": {
				const rawHtml = (tok as Tokens.Tag).raw.trim();
				if (/^<br\s*\/?>$/i.test(rawHtml)) {
					out.push({ kind: "br" });
				} else if (rawHtml && !/^<!--[\s\S]*-->$/.test(rawHtml)) {
					out.push({ kind: "text", text: rawHtml });
				}
				break;
			}
			case "image": {
				const img = tok as Tokens.Image;
				throw new Error(
					`Non-standalone or malformed Markdown image syntax (must be standalone line): ![${img.text}](${img.href})`,
				);
			}
			default:
				if ("raw" in tok && typeof tok.raw === "string" && tok.raw) {
					out.push(...expandMathPlaceholders(tok.raw, inlineMath));
				}
		}
	}
	return out;
}

function extractAlertFromBlocks(blocks: BlogBlock[]): {
	readonly alertKind?: BlogAlertKind | undefined;
	readonly blocks: BlogBlock[];
} {
	const first = blocks[0];
	if (first?.kind !== "paragraph") return { blocks };
	const firstNode = first.children[0];
	if (firstNode?.kind !== "text") return { blocks };
	const m = ALERT_RE.exec(firstNode.text);
	if (!m?.[1]) return { blocks };

	const alertKind = m[1] as BlogAlertKind;
	const remainder = firstNode.text.slice(m[0].length);
	const nextChildren: BlogInline[] = remainder
		? [{ kind: "text", text: remainder }, ...first.children.slice(1)]
		: first.children.slice(1);
	const nextBlocks =
		nextChildren.length > 0
			? [
					{ kind: "paragraph" as const, children: nextChildren },
					...blocks.slice(1),
				]
			: blocks.slice(1);
	return { alertKind, blocks: nextBlocks };
}

export interface ConvertContext {
	readonly inlineMath: ReadonlyMap<string, InlineMathEntry>;
	readonly resolveSentinel: (id: string) => BlogBlock;
	readonly toc: GuideTocItem[];
	readonly slugCounts: Map<string, number>;
}

/** Convert a `marked` block token array into recursive `BlogBlock[]`. */
export function convertMarkedTokens(
	tokens: readonly Token[],
	ctx: ConvertContext,
	allowDiagram = false,
): BlogBlock[] {
	const blocks: BlogBlock[] = [];
	for (const tok of tokens) {
		switch (tok.type) {
			case "space":
				break;
			case "hr":
				blocks.push({ kind: "hr" });
				break;
			case "heading": {
				const h = tok as Tokens.Heading;
				const level = Math.min(6, Math.max(1, h.depth)) as
					| 1
					| 2
					| 3
					| 4
					| 5
					| 6;
				const children = convertInlineTokens(h.tokens, ctx.inlineMath);
				const text = inlinePlainText(children).trim();
				const id = slugifyHeading(text, ctx.slugCounts);
				blocks.push({ kind: "heading", level, id, text, children });
				if (level === 2 || level === 3) {
					ctx.toc.push({ id, level, text });
				}
				break;
			}
			case "paragraph": {
				const p = tok as Tokens.Paragraph;
				if (allowDiagram) {
					const diag = DIAGRAM_LINE_RE.exec(p.text.trim());
					if (diag?.[1]) {
						blocks.push(ctx.resolveSentinel(diag[1]));
						break;
					}
				}
				const children = convertInlineTokens(p.tokens, ctx.inlineMath);
				if (children.length > 0) blocks.push({ kind: "paragraph", children });
				break;
			}
			case "text": {
				const t = tok as Tokens.Text;
				const children = t.tokens?.length
					? convertInlineTokens(t.tokens, ctx.inlineMath)
					: expandMathPlaceholders(t.text, ctx.inlineMath);
				if (children.length > 0) blocks.push({ kind: "paragraph", children });
				break;
			}
			case "blockquote": {
				const bq = tok as Tokens.Blockquote;
				const inner = convertMarkedTokens(bq.tokens, ctx, false);
				const alert = extractAlertFromBlocks(inner);
				blocks.push({
					kind: "blockquote",
					...(alert.alertKind ? { alertKind: alert.alertKind } : {}),
					blocks: alert.blocks,
				});
				break;
			}
			case "list": {
				const lst = tok as Tokens.List;
				const items: BlogListItem[] = lst.items.map((item) => ({
					blocks: convertMarkedTokens(item.tokens, ctx, false),
				}));
				blocks.push({
					kind: "list",
					ordered: lst.ordered,
					...(lst.ordered && typeof lst.start === "number" && lst.start !== 1
						? { start: lst.start }
						: {}),
					items,
				});
				break;
			}
			case "code": {
				const c = tok as Tokens.Code;
				const language = (c.lang ?? "").trim() || "text";
				if (language.toLowerCase() === "mermaid") {
					const escaped = c.text.replace(
						/<(?!\/?br\b)([A-Za-z_][\w-]*)>/g,
						"&lt;$1&gt;",
					);
					blocks.push({ kind: "mermaid", code: escaped });
				} else {
					blocks.push({ kind: "code", language, text: c.text });
				}
				break;
			}
			case "table": {
				const tbl = tok as Tokens.Table;
				const headers = tbl.header.map((cell) =>
					convertInlineTokens(cell.tokens, ctx.inlineMath),
				);
				const rows = tbl.rows.map((row) =>
					row.map((cell) => convertInlineTokens(cell.tokens, ctx.inlineMath)),
				);
				blocks.push({ kind: "table", headers, rows });
				break;
			}
			case "html": {
				const raw = (tok as Tokens.Tag).raw.trim();
				if (raw && !/^<!--[\s\S]*-->$/.test(raw)) {
					blocks.push({
						kind: "paragraph",
						children: [{ kind: "text", text: raw }],
					});
				}
				break;
			}
			default:
				break;
		}
	}
	return blocks;
}

export function lexBlogMarkdown(source: string): readonly Token[] {
	return marked.lexer(source, { gfm: true, breaks: false });
}
