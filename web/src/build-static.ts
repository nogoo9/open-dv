import {
	copyFileSync,
	existsSync,
	mkdirSync,
	readFileSync,
	readdirSync,
	rmSync,
	writeFileSync,
} from "node:fs";
import { resolve } from "node:path";

const FONT_FILES = [
	"dm-sans-latin.woff2",
	"instrument-serif-latin.woff2",
	"instrument-serif-italic-latin.woff2",
	"jetbrains-mono-latin.woff2",
] as const;

export type GuideInlineSpan =
	| { kind: "text"; text: string }
	| { kind: "strong"; text: string }
	| { kind: "em"; text: string }
	| { kind: "code"; text: string }
	| { kind: "link"; text: string; href: string };

export type GuideBlock =
	| { kind: "heading"; level: 1 | 2 | 3 | 4; id: string; text: string }
	| { kind: "paragraph"; spans: GuideInlineSpan[] }
	| { kind: "list"; ordered: boolean; items: GuideInlineSpan[][] }
	| { kind: "code"; language: string; text: string }
	| { kind: "blockquote"; spans: GuideInlineSpan[] }
	| {
			kind: "table";
			headers: GuideInlineSpan[][];
			rows: GuideInlineSpan[][][];
	  }
	| { kind: "diagram"; id: string };

export interface GuideTocItem {
	id: string;
	level: 1 | 2 | 3 | 4;
	text: string;
}

export interface GuideDocAst {
	title: string;
	toc: GuideTocItem[];
	blocks: GuideBlock[];
}

function slugifyHeading(text: string, counts: Map<string, number>): string {
	const base =
		text
			.toLowerCase()
			.replace(/[`*_~[\]()]/g, "")
			.replace(/[^a-z0-9]+/g, "-")
			.replace(/^-+|-+$/g, "") || "section";
	const seen = counts.get(base) ?? 0;
	counts.set(base, seen + 1);
	return seen === 0 ? base : `${base}-${seen + 1}`;
}

export function parseInlineSpans(input: string): GuideInlineSpan[] {
	const out: GuideInlineSpan[] = [];
	const re = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|\[[^\]]+\]\([^)]+\))/g;
	let last = 0;
	for (const m of input.matchAll(re)) {
		const idx = m.index ?? 0;
		if (idx > last) out.push({ kind: "text", text: input.slice(last, idx) });
		const tok = m[0];
		if (tok.startsWith("`") && tok.endsWith("`")) {
			out.push({ kind: "code", text: tok.slice(1, -1) });
		} else if (tok.startsWith("**") && tok.endsWith("**")) {
			out.push({ kind: "strong", text: tok.slice(2, -2) });
		} else if (tok.startsWith("*") && tok.endsWith("*")) {
			out.push({ kind: "em", text: tok.slice(1, -1) });
		} else if (tok.startsWith("[")) {
			const split = tok.indexOf("](");
			if (split > 0) {
				out.push({
					kind: "link",
					text: tok.slice(1, split),
					href: tok.slice(split + 2, -1).trim(),
				});
			} else {
				out.push({ kind: "text", text: tok });
			}
		}
		last = idx + tok.length;
	}
	if (last < input.length) out.push({ kind: "text", text: input.slice(last) });
	return out.length ? out : [{ kind: "text", text: input }];
}

function splitPipeRow(line: string): string[] {
	return line
		.trim()
		.replace(/^\|/, "")
		.replace(/\|$/, "")
		.split("|")
		.map((c) => c.trim());
}

function isTableSep(line: string): boolean {
	return /^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$/.test(line.trim());
}

export function compileGuideMarkdown(markdown: string): GuideDocAst {
	const lines = markdown.replace(/\r\n/g, "\n").split("\n");
	const blocks: GuideBlock[] = [];
	const toc: GuideTocItem[] = [];
	const slugCounts = new Map<string, number>();
	let title = "Open-DV Guide";
	let i = 0;

	while (i < lines.length) {
		const raw = lines[i] ?? "";
		const trimmed = raw.trim();
		if (!trimmed) {
			i++;
			continue;
		}
		const diag = /^\[diagram:([a-z0-9-]+)\]$/i.exec(trimmed);
		if (diag?.[1]) {
			blocks.push({ kind: "diagram", id: diag[1] });
			i++;
			continue;
		}
		if (trimmed.startsWith("```")) {
			const language = trimmed.slice(3).trim() || "text";
			const buf: string[] = [];
			i++;
			while (i < lines.length && !(lines[i] ?? "").trim().startsWith("```")) {
				buf.push(lines[i] ?? "");
				i++;
			}
			i++;
			blocks.push({ kind: "code", language, text: buf.join("\n") });
			continue;
		}
		const hMatch = /^(#{1,4})\s+(.+)$/.exec(trimmed);
		if (hMatch?.[1] && hMatch[2]) {
			const level = hMatch[1].length as 1 | 2 | 3 | 4;
			const text = hMatch[2].trim().replace(/`([^`]+)`/g, "$1");
			const id = slugifyHeading(text, slugCounts);
			if (level === 1 && title === "Open-DV Guide") title = text;
			blocks.push({ kind: "heading", level, id, text });
			if (level >= 2 && level <= 3) toc.push({ id, level, text });
			i++;
			continue;
		}
		if (trimmed.startsWith(">")) {
			const buf: string[] = [];
			while (i < lines.length && (lines[i] ?? "").trim().startsWith(">")) {
				buf.push((lines[i] ?? "").trim().replace(/^>\s?/, ""));
				i++;
			}
			blocks.push({
				kind: "blockquote",
				spans: parseInlineSpans(buf.join(" ")),
			});
			continue;
		}
		if (
			trimmed.includes("|") &&
			i + 1 < lines.length &&
			isTableSep(lines[i + 1] ?? "")
		) {
			const headers = splitPipeRow(trimmed).map(parseInlineSpans);
			i += 2;
			const rows: GuideInlineSpan[][][] = [];
			while (i < lines.length && (lines[i] ?? "").trim().includes("|")) {
				rows.push(splitPipeRow(lines[i] ?? "").map(parseInlineSpans));
				i++;
			}
			blocks.push({ kind: "table", headers, rows });
			continue;
		}
		if (/^[-*]\s+/.test(trimmed) || /^\d+\.\s+/.test(trimmed)) {
			const ordered = /^\d+\.\s+/.test(trimmed);
			const items: GuideInlineSpan[][] = [];
			const itemRe = ordered ? /^\d+\.\s+(.*)$/ : /^[-*]\s+(.*)$/;
			while (i < lines.length) {
				const cur = (lines[i] ?? "").trim();
				const m = itemRe.exec(cur);
				if (!m?.[1]) break;
				items.push(parseInlineSpans(m[1].trim()));
				i++;
			}
			blocks.push({ kind: "list", ordered, items });
			continue;
		}
		const pBuf: string[] = [];
		while (i < lines.length) {
			const cur = (lines[i] ?? "").trim();
			if (
				!cur ||
				cur.startsWith("#") ||
				cur.startsWith("```") ||
				cur.startsWith(">") ||
				/^\[diagram:[a-z0-9-]+\]$/i.test(cur) ||
				/^[-*]\s+/.test(cur) ||
				/^\d+\.\s+/.test(cur)
			) {
				break;
			}
			pBuf.push(cur);
			i++;
		}
		blocks.push({
			kind: "paragraph",
			spans: parseInlineSpans(pBuf.join(" ")),
		});
	}

	return { title, toc, blocks };
}

export function cleanStaticDirPreserveGitkeep(staticDir: string): void {
	if (!existsSync(staticDir)) {
		mkdirSync(staticDir, { recursive: true });
		return;
	}
	for (const entry of readdirSync(staticDir, { withFileTypes: true })) {
		if (entry.name === ".gitkeep") {
			continue;
		}
		rmSync(resolve(staticDir, entry.name), { recursive: true, force: true });
	}
}

export function buildStaticAssets(): void {
	const webRoot = resolve(import.meta.dir, "..");
	const repoRoot = resolve(webRoot, "..");
	const staticDir = resolve(repoRoot, "src", "opendv", "api", "static");
	const assetsDir = resolve(staticDir, "assets");
	const fontsDir = resolve(assetsDir, "fonts");
	const guideAssetsDir = resolve(assetsDir, "guide");

	cleanStaticDirPreserveGitkeep(staticDir);
	mkdirSync(fontsDir, { recursive: true });
	mkdirSync(guideAssetsDir, { recursive: true });

	const entrypoint = resolve(webRoot, "src", "main.tsx");
	const proc = Bun.spawnSync(
		[
			process.execPath,
			"build",
			entrypoint,
			"--target=browser",
			"--format=esm",
			"--splitting",
			"--minify",
			"--public-path=/assets/",
			`--outdir=${assetsDir}`,
		],
		{ cwd: webRoot, stdout: "pipe", stderr: "pipe" },
	);

	if (proc.exitCode !== 0) {
		const errText = proc.stderr.toString("utf-8").trim();
		const outText = proc.stdout.toString("utf-8").trim();
		throw new Error(
			`Bun build failed (exit ${proc.exitCode}): ${errText || outText}`,
		);
	}

	copyFileSync(
		resolve(webRoot, "index.html"),
		resolve(staticDir, "index.html"),
	);

	const xyflowCssPath = resolve(
		webRoot,
		"node_modules",
		"@xyflow",
		"react",
		"dist",
		"style.css",
	);
	const tokensCssPath = resolve(webRoot, "src", "styles", "tokens.css");
	const combinedCss = `${readFileSync(xyflowCssPath, "utf-8")}\n${readFileSync(tokensCssPath, "utf-8")}`;
	writeFileSync(resolve(assetsDir, "tokens.css"), combinedCss, "utf-8");

	const elkWorkerPath = resolve(
		webRoot,
		"node_modules",
		"elkjs",
		"lib",
		"elk-worker.min.js",
	);
	copyFileSync(elkWorkerPath, resolve(assetsDir, "elk-worker.js"));

	for (const fontFile of FONT_FILES) {
		const srcFont = resolve(webRoot, "public", "fonts", fontFile);
		if (!existsSync(srcFont)) {
			throw new Error(`Missing bundled font file: ${srcFont}`);
		}
		copyFileSync(srcFont, resolve(fontsDir, fontFile));
	}

	const guidePairs: readonly [string, string][] = [
		["introduction.md", "intro.json"],
		["technical-whitepaper.md", "whitepaper.json"],
	];
	for (const [mdName, jsonName] of guidePairs) {
		const mdPath = resolve(repoRoot, "docs", "guide", mdName);
		if (!existsSync(mdPath)) {
			throw new Error(`Missing canonical guide source: ${mdPath}`);
		}
		const ast = compileGuideMarkdown(readFileSync(mdPath, "utf-8"));
		writeFileSync(
			resolve(guideAssetsDir, jsonName),
			JSON.stringify(ast),
			"utf-8",
		);
	}

	console.log(`Built Open-DV V2 static SPA + /guide JSON -> ${staticDir}`);
}

if (import.meta.main) {
	buildStaticAssets();
}
