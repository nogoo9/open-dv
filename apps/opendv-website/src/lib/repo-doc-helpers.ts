import { posix } from "node:path";
import type { GuideTocItem } from "../../../../web/src/build-static";
import type { BlogBlock, BlogInline } from "./blog-ast";

const GITHUB_BLOB_BASE = "https://github.com/nogoo9/open-dv/blob/main";

function normalizeAnchorKey(raw: string): string {
	return raw.toLowerCase().replace(/[^a-z0-9]/g, "");
}

/**
 * Build a lookup map from exact and normalized GitHub-style heading fragments to compiled TOC IDs.
 */
export function buildGithubAnchorMap(
	toc: readonly GuideTocItem[],
): ReadonlyMap<string, string> {
	const map = new Map<string, string>();
	const numBuckets = new Map<string, string[]>();
	for (const item of toc) {
		map.set(item.id, item.id);
		const norm = normalizeAnchorKey(item.id);
		if (norm && !map.has(norm)) {
			map.set(norm, item.id);
		}
		const secMatch = /^(\d+(?:-\d+)*)-/.exec(item.id);
		if (secMatch?.[1]) {
			const list = numBuckets.get(secMatch[1]) ?? [];
			list.push(item.id);
			numBuckets.set(secMatch[1], list);
		}
	}
	for (const [sec, ids] of numBuckets) {
		if (ids.length === 1 && ids[0]) {
			map.set(`sec:${sec}`, ids[0]);
		}
	}
	return map;
}

/**
 * Rewrite an in-document `#anchor` or repo-relative Markdown href so repo docs compile safely.
 */
export function rewriteRepoDocHref(
	href: string,
	repoRelPath: string,
	anchorMap: ReadonlyMap<string, string>,
	validIds: ReadonlySet<string>,
): string {
	const trimmed = href.trim();
	const lower = trimmed.toLowerCase();
	if (
		!trimmed ||
		trimmed.startsWith("//") ||
		lower.startsWith("javascript:") ||
		lower.startsWith("vbscript:") ||
		lower.startsWith("data:") ||
		lower.startsWith("file:")
	) {
		throw new Error(`Disallowed link target in repo-doc: ${href}`);
	}
	if (
		lower.startsWith("https://") ||
		lower.startsWith("http://") ||
		trimmed.startsWith("/")
	) {
		return trimmed;
	}
	if (trimmed.startsWith("#")) {
		const frag = trimmed.slice(1);
		if (validIds.has(frag)) return trimmed;
		const secKey = /^(\d+)-/.exec(frag)?.[1];
		const resolved =
			anchorMap.get(frag) ??
			anchorMap.get(normalizeAnchorKey(frag)) ??
			(secKey ? anchorMap.get(`sec:${secKey}`) : undefined);
		if (!resolved) {
			throw new Error(
				`Unresolved internal #anchor "${trimmed}" in repo-doc "${repoRelPath}".`,
			);
		}
		return `#${resolved}`;
	}

	const hashIdx = trimmed.indexOf("#");
	const relPart = hashIdx >= 0 ? trimmed.slice(0, hashIdx) : trimmed;
	const hashPart = hashIdx >= 0 ? trimmed.slice(hashIdx) : "";
	const baseDir = posix.dirname(repoRelPath);
	const resolved = posix.normalize(posix.join(baseDir, relPart));
	if (
		resolved === ".." ||
		resolved.startsWith("../") ||
		posix.isAbsolute(resolved)
	) {
		throw new Error(
			`Relative link "${href}" escapes repository root from "${repoRelPath}".`,
		);
	}
	return `${GITHUB_BLOB_BASE}/${resolved}${hashPart}`;
}

function rewriteInlines(
	nodes: readonly BlogInline[],
	repoRelPath: string,
	anchorMap: ReadonlyMap<string, string>,
	validIds: ReadonlySet<string>,
): BlogInline[] {
	return nodes.map((node) => {
		if (node.kind === "link") {
			return {
				...node,
				href: rewriteRepoDocHref(node.href, repoRelPath, anchorMap, validIds),
				children: rewriteInlines(
					node.children,
					repoRelPath,
					anchorMap,
					validIds,
				),
			};
		}
		if (node.kind === "strong" || node.kind === "em" || node.kind === "del") {
			return {
				...node,
				children: rewriteInlines(
					node.children,
					repoRelPath,
					anchorMap,
					validIds,
				),
			};
		}
		return node;
	});
}

function rewriteListBlocks(
	blocks: readonly BlogBlock[],
	repoRelPath: string,
	anchorMap: ReadonlyMap<string, string>,
	validIds: ReadonlySet<string>,
): BlogBlock[] {
	return blocks.map((block) => {
		if (block.kind === "paragraph" || block.kind === "heading") {
			return {
				...block,
				children: rewriteInlines(
					block.children,
					repoRelPath,
					anchorMap,
					validIds,
				),
			};
		}
		if (block.kind === "blockquote") {
			return {
				...block,
				blocks: rewriteListBlocks(
					block.blocks,
					repoRelPath,
					anchorMap,
					validIds,
				),
			};
		}
		if (block.kind === "list") {
			return {
				...block,
				items: block.items.map((item) => ({
					blocks: rewriteListBlocks(
						item.blocks,
						repoRelPath,
						anchorMap,
						validIds,
					),
				})),
			};
		}
		if (block.kind === "table") {
			return {
				...block,
				headers: block.headers.map((h) =>
					rewriteInlines(h, repoRelPath, anchorMap, validIds),
				),
				rows: block.rows.map((row) =>
					row.map((cell) =>
						rewriteInlines(cell, repoRelPath, anchorMap, validIds),
					),
				),
			};
		}
		return block;
	});
}

/**
 * Rewrite all inline link spans across compiled blocks for a `repo-doc` source file.
 */
export function rewriteBlockLinksForRepoDoc(
	blocks: readonly BlogBlock[],
	repoRelPath: string,
	toc: readonly GuideTocItem[],
): BlogBlock[] {
	const validIds = new Set(toc.map((item) => item.id));
	const anchorMap = buildGithubAnchorMap(toc);
	return rewriteListBlocks(blocks, repoRelPath, anchorMap, validIds);
}
