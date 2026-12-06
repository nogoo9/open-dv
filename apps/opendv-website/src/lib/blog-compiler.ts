import {
	type GuideBlock,
	type GuideInlineSpan,
	type GuideTocItem,
	KNOWN_GUIDE_DIAGRAM_IDS,
	compileGuideMarkdown,
} from "../../../../web/src/build-static";
import { WORKBENCH_TUTORIALS } from "../data/walkthrough-data";
import { validateAndMeasurePublicImage } from "./image-meta";
import { resolveYoutubeMap } from "./youtube";

const SENTINEL_PREFIX = "__blog_media_";
const SENTINEL_TOKEN_RE = /\[diagram:__blog_media_\d+\]/i;
const SAFE_YT_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const STANDALONE_IMG_RE = /^!\[([^\]]+)\]\(([^)\s]+)(?:\s+"([^"]+)")?\)$/;
const STANDALONE_YT_RE = /^\[youtube:([A-Za-z0-9_-]+)\]$/;
const INTRO_META = {
	title: "Open-DV V2 Voiced Introduction",
	posterPath: "/video/opendv-intro-poster.webp",
} as const;

export interface BlogImageBlock {
	readonly kind: "image";
	readonly src: string;
	readonly alt: string;
	readonly caption?: string | undefined;
	readonly width?: number | undefined;
	readonly height?: number | undefined;
}

export interface BlogYoutubeBlock {
	readonly kind: "youtube";
	readonly ytId: string;
	readonly posterPath: string;
	readonly posterAlt: string;
	readonly title: string;
}

export type BlogBlock = GuideBlock | BlogImageBlock | BlogYoutubeBlock;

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
	readonly readingTimeMinutes: number;
}

export interface CompileBlogOptions {
	readonly publicDir: string;
	readonly sourceKind: "local" | "repo-doc";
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

function spansPlainText(spans: readonly GuideInlineSpan[]): string {
	return spans.map((s) => s.text).join("");
}

function assertCleanSpans(spans: readonly GuideInlineSpan[]): void {
	for (const s of spans) {
		if (s.text.includes(SENTINEL_PREFIX)) {
			throw new Error("Unconsumed media sentinel token detected inside block.");
		}
		if (s.kind !== "link") continue;
		const href = s.href.trim();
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
	}
}

function countWordsInBlock(block: BlogBlock): number {
	const count = (t: string): number =>
		t.trim() ? t.trim().split(/\s+/).length : 0;
	switch (block.kind) {
		case "heading":
			return count(block.text);
		case "paragraph":
		case "blockquote":
			return count(spansPlainText(block.spans));
		case "list":
			return block.items.reduce(
				(acc, item) => acc + count(spansPlainText(item)),
				0,
			);
		case "table":
			return (
				block.headers.reduce((acc, h) => acc + count(spansPlainText(h)), 0) +
				block.rows.reduce(
					(acc, row) =>
						acc +
						row.reduce((rAcc, cell) => rAcc + count(spansPlainText(cell)), 0),
					0,
				)
			);
		case "code":
			return count(block.text);
		case "diagram":
		case "image":
		case "youtube":
			return 0;
	}
}

/**
 * Compile website blog Markdown via a pre/post sentinel adapter around `compileGuideMarkdown`.
 */
export function compileBlogMarkdown(
	raw: string,
	opts: CompileBlogOptions,
): BlogDocAst {
	const ytMap = opts.youtubeMap ?? resolveYoutubeMap();
	const videoMeta = getVideoMetaRegistry();
	const mediaEntries = new Map<string, BlogImageBlock | BlogYoutubeBlock>();
	const lines = raw.replace(/\r\n/g, "\n").split("\n");
	const preprocessed: string[] = [];
	let inFence = false;
	let seq = 0;

	for (const line of lines) {
		const trimmed = line.trim();
		if (trimmed.startsWith("```")) {
			inFence = !inFence;
			preprocessed.push(line);
			continue;
		}
		if (inFence) {
			preprocessed.push(line);
			continue;
		}
		if (SENTINEL_TOKEN_RE.test(trimmed)) {
			throw new Error(
				`Forbidden reserved media sentinel in Markdown: ${trimmed}`,
			);
		}

		const imgMatch = STANDALONE_IMG_RE.exec(trimmed);
		if (imgMatch?.[1] && imgMatch[2]) {
			const alt = imgMatch[1].trim();
			if (!alt) throw new Error(`Image alt text must be non-empty: ${trimmed}`);
			const meta = validateAndMeasurePublicImage(opts.publicDir, imgMatch[2]);
			const id = `${SENTINEL_PREFIX}${seq++}`;
			const caption = imgMatch[3]?.trim();
			mediaEntries.set(id, {
				kind: "image",
				src: meta.webPath,
				alt,
				...(caption ? { caption } : {}),
				...(meta.width !== undefined ? { width: meta.width } : {}),
				...(meta.height !== undefined ? { height: meta.height } : {}),
			});
			preprocessed.push(`[diagram:${id}]`);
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
			const id = `${SENTINEL_PREFIX}${seq++}`;
			mediaEntries.set(id, {
				kind: "youtube",
				ytId,
				posterPath: poster.webPath,
				posterAlt: `${info.title} video poster`,
				title: info.title,
			});
			preprocessed.push(`[diagram:${id}]`);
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
		preprocessed.push(line);
	}

	const guideAst = compileGuideMarkdown(preprocessed.join("\n"), {
		strictDiagrams: false,
		strictLocalAssets: false,
	});

	const consumed = new Set<string>();
	const blocks: BlogBlock[] = guideAst.blocks.map((block) => {
		if (block.kind === "diagram") {
			if (block.id.startsWith(SENTINEL_PREFIX)) {
				const media = mediaEntries.get(block.id);
				if (!media) {
					throw new Error(
						`Unknown media sentinel in compiled output: ${block.id}`,
					);
				}
				consumed.add(block.id);
				return media;
			}
			if (
				!KNOWN_GUIDE_DIAGRAM_IDS.includes(
					block.id as (typeof KNOWN_GUIDE_DIAGRAM_IDS)[number],
				)
			) {
				throw new Error(`Unknown guide diagram token: [diagram:${block.id}]`);
			}
			return block;
		}
		if (block.kind === "paragraph" || block.kind === "blockquote") {
			assertCleanSpans(block.spans);
		} else if (block.kind === "list") {
			for (const item of block.items) assertCleanSpans(item);
		} else if (block.kind === "table") {
			for (const h of block.headers) assertCleanSpans(h);
			for (const row of block.rows) {
				for (const cell of row) assertCleanSpans(cell);
			}
		}
		return block;
	});

	if (consumed.size !== mediaEntries.size) {
		throw new Error(
			"Media sentinel was wrapped inside a blockquote/list instead of a standalone block.",
		);
	}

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
			heroLead = spansPlainText(block.spans);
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
	const hasYoutubeEmbeds = blocks.some((b) => b.kind === "youtube");

	return {
		blocks,
		...(heroTitle !== undefined ? { heroTitle } : {}),
		...(heroLead !== undefined ? { heroLead } : {}),
		preamble,
		chapters,
		toc: guideAst.toc,
		hasYoutubeEmbeds,
		readingTimeMinutes: Math.max(1, Math.ceil(wordCount / 220)),
	};
}
