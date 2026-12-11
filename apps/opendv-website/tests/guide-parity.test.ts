import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import {
	type GuideBlock,
	type GuideInlineSpan,
	compileGuideMarkdown,
} from "../../../web/src/build-static";
import { compileBlogMarkdown } from "../src/lib/blog-compiler";

const APP_ROOT = resolve(import.meta.dir, "..");
const REPO_ROOT = resolve(APP_ROOT, "../..");
const PUBLIC_DIR = join(APP_ROOT, "public");

const GUIDE_DOCS = [
	{
		repoRelPath: "docs/guide/introduction.md",
		expectBlockquotePreamble: false,
	},
	{
		repoRelPath: "docs/guide/technical-whitepaper.md",
		expectBlockquotePreamble: true,
	},
	{
		repoRelPath: "docs/guide/ontology-lifecycle-glossary.md",
		expectBlockquotePreamble: false,
	},
] as const;

function collectGuideInlineTexts(spans: readonly GuideInlineSpan[]): string[] {
	const out: string[] = [];
	for (const s of spans) {
		if (s.kind === "text" || s.kind === "strong" || s.kind === "code") {
			out.push(s.text);
		} else if (s.kind === "link") {
			out.push(s.text);
		}
	}
	return out;
}

function collectGuideTableShapes(blocks: readonly GuideBlock[]) {
	return blocks
		.filter(
			(b): b is Extract<GuideBlock, { kind: "table" }> => b.kind === "table",
		)
		.map((b) => ({
			cols: b.headers.length,
			rows: b.rows.length,
		}));
}

describe("Dual-compiler parity across docs/guide/*.md", () => {
	for (const { repoRelPath, expectBlockquotePreamble } of GUIDE_DOCS) {
		test(`${repoRelPath} compiles identically in Workbench & Website compilers`, () => {
			const raw = readFileSync(join(REPO_ROOT, repoRelPath), "utf-8");
			const upstream = compileGuideMarkdown(raw, {
				strictDiagrams: true,
				strictLocalAssets: true,
			});
			const blog = compileBlogMarkdown(raw, {
				publicDir: PUBLIC_DIR,
				sourceKind: "repo-doc",
				repoRelPath,
			});

			expect(blog.toc).toEqual(upstream.toc);
			expect(blog.heroTitle).toBe(upstream.title);
			expect(blog.heroLead).toBeTruthy();

			const upTables = collectGuideTableShapes(upstream.blocks);
			const blogTables = blog.blocks
				.filter((b) => b.kind === "table")
				.map((b) => ({ cols: b.headers.length, rows: b.rows.length }));
			expect(blogTables).toEqual(upTables);

			if (expectBlockquotePreamble) {
				expect(blog.preamble.some((b) => b.kind === "blockquote")).toBe(true);
				expect(blog.preamble.some((b) => b.kind === "paragraph")).toBe(false);
			}

			expect(blog.blocks.some((b) => b.kind === "hr")).toBe(false);
			expect(
				blog.blocks.some(
					(b) => b.kind === "blockquote" && Boolean(b.alertKind),
				),
			).toBe(false);
			expect(
				blog.blocks.some(
					(b) =>
						b.kind === "list" &&
						b.items.some((it) => it.blocks.some((cb) => cb.kind === "list")),
				),
			).toBe(false);

			for (const b of upstream.blocks) {
				const texts: string[] = [];
				if (b.kind === "heading")
					texts.push(
						...collectGuideInlineTexts([{ kind: "text", text: b.text }]),
					);
				else if (b.kind === "paragraph" || b.kind === "blockquote")
					texts.push(...collectGuideInlineTexts(b.spans));
				else if (b.kind === "list")
					for (const it of b.items) texts.push(...collectGuideInlineTexts(it));
				else if (b.kind === "table") {
					for (const h of b.headers) texts.push(...collectGuideInlineTexts(h));
					for (const r of b.rows)
						for (const c of r) texts.push(...collectGuideInlineTexts(c));
				}
				for (const t of texts) {
					expect(t.trim()).not.toBe("---");
					expect(t).not.toContain("`");
					expect(t).not.toContain("**");
				}
			}
		});
	}

	test("compileGuideMarkdown fails closed on unsafe routes, relative links, remote images, and unknown diagrams", () => {
		const badDocs = [
			"# T\n\nLead.\n\n[diagram:unknown_id]\n",
			"# T\n\nLead.\n\n![remote](https://example.com/a.png)\n",
			"# T\n\nLead.\n\nSee [rel](../other.md).\n",
			"# T\n\nLead.\n\nSee [blog](/blog/technical-whitepaper/).\n",
			"# T\n\nLead.\n\nSee [guide](/guide?tab=intro).\n",
		];
		for (const md of badDocs) {
			expect(() =>
				compileGuideMarkdown(md, {
					strictDiagrams: true,
					strictLocalAssets: true,
				}),
			).toThrow();
		}
	});
});
