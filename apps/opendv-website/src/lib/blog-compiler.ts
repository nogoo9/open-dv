import {
	type GuideTocItem,
	KNOWN_GUIDE_DIAGRAM_IDS,
} from "../../../../web/src/build-static";
import { WORKBENCH_TUTORIALS } from "../data/walkthrough-data";
import {
	type BlogBlock,
	type BlogImageBlock,
	type BlogInline,
	type BlogYoutubeBlock,
	type MathElementNode,
	inlinePlainText,
	renderTexToMathTree,
} from "./blog-ast";
import { validateAndMeasurePublicImage } from "./image-meta";
import {
	type InlineMathEntry,
	convertMarkedTokens,
	lexBlogMarkdown,
	protectInlineMathInLine,
} from "./marked-to-ast";
import { rewriteBlockLinksForRepoDoc } from "./repo-doc-helpers";
import { resolveYoutubeMap } from "./youtube";

export type {
	BlogAlertKind,
	BlogBlock,
	BlogImageBlock,
	BlogInline,
	BlogListItem,
	BlogYoutubeBlock,
	MathElementNode,
} from "./blog-ast";

const MEDIA_PREFIX = "__blog_media_";
const MATH_PREFIX = "__blog_math_";
const SENTINEL_TOKEN_RE = /\[diagram:(?:__blog_media_|__blog_math_)\d+\]/i;
const SAFE_YT_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const STANDALONE_IMG_RE = /^!\[([^\]]+)\]\(([^)\s]+)(?:\s+"([^"]+)")?\)$/;
const STANDALONE_YT_RE = /^\[youtube:([A-Za-z0-9_-]+)\]$/;
const INTRO_META = {
	title: "Open-DV V2 Voiced Introduction",
	posterPath: "/video/opendv-intro-poster.webp",
} as const;

export interface BlogChapter {
	readonly id: string;
	readonly title: string;
	readonly blocks: readonly BlogBlock[];
}

export interface BlogDocAst {
	readonly blocks: readonly BlogBlock[];
	readonly heroTitle?: string | undefined;
	readonly heroLead?: string | undefined;
	readonly preamble: readonly BlogBlock[];
	readonly chapters: readonly BlogChapter[];
	readonly toc: readonly GuideTocItem[];
	readonly hasYoutubeEmbeds: boolean;
	readonly hasMermaid: boolean;
	readonly readingTimeMinutes: number;
}

export interface CompileBlogOptions {
	readonly publicDir: string;
	readonly sourceKind: "local" | "repo-doc";
	readonly repoRelPath?: string | undefined;
	readonly youtubeMap?: Readonly<Record<string, string>> | undefined;
}

function getVideoMetaRegistry(): ReadonlyMap<
	string,
	{ readonly title: string; readonly posterPath: string }
> {
	const map = new Map<
		string,
		{ readonly title: string; readonly posterPath: string }
	>([["intro", INTRO_META]]);
	for (const tut of WORKBENCH_TUTORIALS) {
		map.set(tut.id, { title: tut.title, posterPath: tut.posterPath });
	}
	return map;
}

function assertCleanInlines(nodes: readonly BlogInline[]): void {
	for (const n of nodes) {
		if (n.kind === "text" || n.kind === "code") {
			if (n.text.includes(MEDIA_PREFIX) || n.text.includes(MATH_PREFIX)) {
				throw new Error(
					"Unconsumed sentinel token detected inside inline text.",
				);
			}
		} else if (n.kind === "link") {
			assertCleanInlines(n.children);
			const href = n.href.trim();
			const lower = href.toLowerCase();
			if (!href) throw new Error("Empty link target in blog content.");
			if (
				href.startsWith("//") ||
				!(
					lower.startsWith("https://") ||
					lower.startsWith("http://") ||
					href.startsWith("/") ||
					href.startsWith("#")
				)
			) {
				throw new Error(
					`Disallowed relative or non-HTTP link in blog content: ${href}`,
				);
			}
		} else if (n.kind === "strong" || n.kind === "em" || n.kind === "del") {
			assertCleanInlines(n.children);
		}
	}
}

function assertCleanBlocks(blocks: readonly BlogBlock[]): void {
	for (const b of blocks) {
		if (b.kind === "paragraph" || b.kind === "heading") {
			assertCleanInlines(b.children);
		} else if (b.kind === "blockquote") {
			assertCleanBlocks(b.blocks);
		} else if (b.kind === "list") {
			for (const item of b.items) assertCleanBlocks(item.blocks);
		} else if (b.kind === "table") {
			for (const h of b.headers) assertCleanInlines(h);
			for (const row of b.rows) {
				for (const cell of row) assertCleanInlines(cell);
			}
		}
	}
}

function countWordsInBlock(block: BlogBlock): number {
	const count = (t: string): number =>
		t.trim() ? t.trim().split(/\s+/).length : 0;
	switch (block.kind) {
		case "heading":
			return count(block.text);
		case "paragraph":
			return count(inlinePlainText(block.children));
		case "blockquote":
			return block.blocks.reduce((sum, b) => sum + countWordsInBlock(b), 0);
		case "list":
			return block.items.reduce(
				(acc, item) =>
					acc + item.blocks.reduce((s, b) => s + countWordsInBlock(b), 0),
				0,
			);
		case "table":
			return (
				block.headers.reduce((acc, h) => acc + count(inlinePlainText(h)), 0) +
				block.rows.reduce(
					(acc, row) =>
						acc +
						row.reduce((rAcc, cell) => rAcc + count(inlinePlainText(cell)), 0),
					0,
				)
			);
		case "code":
			return count(block.text);
		case "hr":
		case "diagram":
		case "mermaid":
		case "image":
		case "youtube":
		case "math_block":
			return 0;
	}
}

/**
 * Compile website blog Markdown via `marked` GFM lexer, build-time Mermaid/MathML, and fail-closed checks.
 */
export function compileBlogMarkdown(
	raw: string,
	opts: CompileBlogOptions,
): BlogDocAst {
	const ytMap = opts.youtubeMap ?? resolveYoutubeMap();
	const videoMeta = getVideoMetaRegistry();
	const mediaEntries = new Map<string, BlogBlock>();
	const inlineMath = new Map<string, InlineMathEntry>();
	const lines = raw.replace(/\r\n/g, "\n").split("\n");
	const preprocessed: string[] = [];
	let fenceTicks = 0;
	let mathLines: string[] | null = null;
	let seq = 0;
	let mathSeq = 0;

	const pushSentinel = (prefix: string, block: BlogBlock): void => {
		const id = `${prefix}${seq++}`;
		mediaEntries.set(id, block);
		preprocessed.push("", `[diagram:${id}]`, "");
	};

	for (const line of lines) {
		const trimmed = line.trim();
		if (mathLines !== null) {
			if (trimmed === "$$") {
				const tex = mathLines.join("\n").trim();
				pushSentinel(MATH_PREFIX, {
					kind: "math_block",
					tex,
					tree: renderTexToMathTree(tex, true),
				});
				mathLines = null;
			} else {
				mathLines.push(line);
			}
			continue;
		}

		const fenceMatch = /^(`{3,})/.exec(trimmed);
		if (fenceMatch?.[1]) {
			const ticks = fenceMatch[1].length;
			if (fenceTicks === 0) {
				fenceTicks = ticks;
			} else if (ticks >= fenceTicks && /^`+$/.test(trimmed)) {
				fenceTicks = 0;
			}
			preprocessed.push(line);
			continue;
		}
		if (fenceTicks > 0) {
			preprocessed.push(line);
			continue;
		}
		if (SENTINEL_TOKEN_RE.test(trimmed)) {
			throw new Error(`Forbidden reserved sentinel in Markdown: ${trimmed}`);
		}
		if (trimmed === "$$") {
			mathLines = [];
			continue;
		}
		if (
			trimmed.startsWith("$$") &&
			trimmed.endsWith("$$") &&
			trimmed.length > 4
		) {
			const tex = trimmed.slice(2, -2).trim();
			pushSentinel(MATH_PREFIX, {
				kind: "math_block",
				tex,
				tree: renderTexToMathTree(tex, true),
			});
			continue;
		}

		const imgMatch = STANDALONE_IMG_RE.exec(trimmed);
		if (imgMatch?.[1] && imgMatch[2]) {
			const alt = imgMatch[1].trim();
			if (!alt) throw new Error(`Image alt text must be non-empty: ${trimmed}`);
			const meta = validateAndMeasurePublicImage(opts.publicDir, imgMatch[2]);
			const caption = imgMatch[3]?.trim();
			pushSentinel(MEDIA_PREFIX, {
				kind: "image",
				src: meta.webPath,
				alt,
				...(caption ? { caption } : {}),
				...(meta.width !== undefined ? { width: meta.width } : {}),
				...(meta.height !== undefined ? { height: meta.height } : {}),
			});
			continue;
		}

		const ytMatch = STANDALONE_YT_RE.exec(trimmed);
		if (ytMatch?.[1]) {
			const key = ytMatch[1];
			const ytId = ytMap[key] ?? "";
			if (!SAFE_YT_ID_RE.test(ytId)) {
				throw new Error(`Missing or invalid YouTube ID for key "${key}".`);
			}
			const info = videoMeta.get(key);
			if (!info) {
				throw new Error(
					`Missing video metadata registry entry for "[youtube:${key}]".`,
				);
			}
			const poster = validateAndMeasurePublicImage(
				opts.publicDir,
				info.posterPath,
				{ allowSvg: false },
			);
			pushSentinel(MEDIA_PREFIX, {
				kind: "youtube",
				ytId,
				posterPath: poster.webPath,
				posterAlt: `${info.title} video poster`,
				title: info.title,
			});
			continue;
		}

		const nonCode = trimmed.replace(/`[^`]*`/g, "");
		if (/!\[[^\]]*\]\(/.test(nonCode)) {
			throw new Error(
				`Non-standalone or malformed Markdown image syntax (must be standalone line with non-empty alt): ${trimmed}`,
			);
		}
		if (/\[youtube:/i.test(nonCode)) {
			throw new Error(`Malformed [youtube:<key>] directive: ${trimmed}`);
		}
		preprocessed.push(
			protectInlineMathInLine(line, inlineMath, () => String(mathSeq++)),
		);
	}

	const tokens = lexBlogMarkdown(preprocessed.join("\n"));
	const toc: GuideTocItem[] = [];
	const slugCounts = new Map<string, number>();
	const consumed = new Set<string>();
	const resolveSentinel = (id: string): BlogBlock => {
		if (id.startsWith(MEDIA_PREFIX) || id.startsWith(MATH_PREFIX)) {
			const resolved = mediaEntries.get(id);
			if (!resolved) {
				throw new Error(
					`Unknown media/math sentinel in compiled output: ${id}`,
				);
			}
			consumed.add(id);
			return resolved;
		}
		if (
			!KNOWN_GUIDE_DIAGRAM_IDS.includes(
				id as (typeof KNOWN_GUIDE_DIAGRAM_IDS)[number],
			)
		) {
			throw new Error(`Unknown guide diagram token: [diagram:${id}]`);
		}
		return { kind: "diagram", id };
	};

	const rawBlocks = convertMarkedTokens(
		tokens,
		{ inlineMath, resolveSentinel, toc, slugCounts },
		true,
	);
	if (consumed.size !== mediaEntries.size) {
		throw new Error(
			"Media/math sentinel was wrapped inside a blockquote/list instead of a standalone block.",
		);
	}

	const blocks =
		opts.sourceKind === "repo-doc" && opts.repoRelPath
			? rewriteBlockLinksForRepoDoc(rawBlocks, opts.repoRelPath, toc)
			: rawBlocks;
	assertCleanBlocks(blocks);

	let heroTitle: string | undefined;
	let heroLead: string | undefined;
	const preamble: BlogBlock[] = [];
	const chapters: BlogChapter[] = [];
	let current: {
		readonly id: string;
		readonly title: string;
		blocks: BlogBlock[];
	} | null = null;

	for (const block of blocks) {
		if (
			!current &&
			block.kind === "heading" &&
			block.level === 1 &&
			!heroTitle
		) {
			heroTitle = block.text;
			continue;
		}
		if (
			opts.sourceKind === "repo-doc" &&
			!current &&
			!heroLead &&
			block.kind === "paragraph"
		) {
			heroLead = inlinePlainText(block.children);
			continue;
		}
		if (block.kind === "heading" && block.level === 2) {
			current = { id: block.id, title: block.text, blocks: [block] };
			chapters.push(current);
			continue;
		}
		if (current) {
			current.blocks.push(block);
		} else {
			preamble.push(block);
		}
	}

	const wordCount = blocks.reduce((sum, b) => sum + countWordsInBlock(b), 0);
	return {
		blocks,
		...(heroTitle !== undefined ? { heroTitle } : {}),
		...(heroLead !== undefined ? { heroLead } : {}),
		preamble,
		chapters,
		toc,
		hasYoutubeEmbeds: blocks.some((b) => b.kind === "youtube"),
		hasMermaid: blocks.some((b) => b.kind === "mermaid"),
		readingTimeMinutes: Math.max(1, Math.ceil(wordCount / 220)),
	};
}
