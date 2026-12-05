import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import type React from "react";
import {
	type GuideBlock,
	type GuideInlineSpan,
	compileGuideMarkdown,
} from "../../../../web/src/build-static";
import { GuideMarkdownView } from "../../../../web/src/components/GuideMarkdownView";
import { DocumentShell } from "../components/Layout";
import { withBase } from "../lib/base-path";

interface WhitepaperChapter {
	readonly id: string;
	readonly title: string;
	readonly blocks: GuideBlock[];
}

function loadCompiledWhitepaper() {
	const whitepaperPath = resolve(
		import.meta.dir,
		"../../../..",
		"docs",
		"guide",
		"technical-whitepaper.md",
	);
	const raw = readFileSync(whitepaperPath, "utf-8");
	return compileGuideMarkdown(raw, {
		strictDiagrams: true,
		strictLocalAssets: true,
	});
}

function plainText(spans: readonly GuideInlineSpan[]): string {
	return spans.map((s) => s.text).join("");
}

function partitionWhitepaper(blocks: readonly GuideBlock[]): {
	title: string;
	lead: string;
	chapters: WhitepaperChapter[];
} {
	let title = "Open-DV Technical Whitepaper";
	let lead = "";
	const chapters: WhitepaperChapter[] = [];
	let current: WhitepaperChapter | null = null;

	for (const block of blocks) {
		if (!current && block.kind === "heading" && block.level === 1) {
			title = block.text;
			continue;
		}
		if (!current && !lead && block.kind === "paragraph") {
			lead = plainText(block.spans);
			continue;
		}
		if (block.kind === "heading" && block.level === 2) {
			current = { id: block.id, title: block.text, blocks: [block] };
			chapters.push(current);
			continue;
		}
		if (current) current.blocks.push(block);
	}

	return { title, lead, chapters };
}

export function GuidePage({
	basePath,
}: {
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	const ast = loadCompiledWhitepaper();
	const { title, lead, chapters } = partitionWhitepaper(ast.blocks);
	const chapterToc = ast.toc.filter((item) => item.level === 2);

	return (
		<DocumentShell
			title="Technical Whitepaper — open-dv"
			description="Open-DV V2 Technical Whitepaper: Three-Graph Separation, 5-Layer Downward DAG, KeyTierEnum & BKCC, 3-Loop CEGAR V1-V8 Verification, Day-2 Evolution, and 11 Storage Targets."
			canonicalPath="/guide/"
			activeRoute="guide"
			{...(basePath !== undefined ? { basePath } : {})}
		>
			<header className="band guide-hero-band">
				<div className="wrap guide-hero-grid">
					<div className="guide-hero-main">
						<p className="eyebrow">
							Technical Whitepaper · Architecture Specification
						</p>
						<h1 className="guide-hero-title">{title}</h1>
						{lead ? <p className="guide-hero-lead">{lead}</p> : null}
					</div>

					<dl className="guide-meta-rail" aria-label="Document metadata">
						<div className="guide-meta-row">
							<dt>Version</dt>
							<dd>2.0 · Apache-2.0</dd>
						</div>
						<div className="guide-meta-row">
							<dt>Audience</dt>
							<dd>Data &amp; AI Engineers</dd>
						</div>
						<div className="guide-meta-row">
							<dt>Pipeline</dt>
							<dd>Graph A → B → C → Z0–Z4</dd>
						</div>
						<div className="guide-meta-row">
							<dt>Source</dt>
							<dd>
								<a
									href="https://github.com/nogoo9/open-dv"
									target="_blank"
									rel="noopener noreferrer"
								>
									View on GitHub ↗
								</a>
							</dd>
						</div>
						<div className="guide-meta-row">
							<dt>Overview</dt>
							<dd>
								<a href={withBase("/", basePath)}>Interactive Diagrams →</a>
							</dd>
						</div>
					</dl>
				</div>
			</header>

			<section className="band guide-body-band">
				<div className="wrap">
					<div className="guide-layout">
						<aside aria-label="Whitepaper Table of Contents">
							<details className="guide-toc-mobile">
								<summary>Contents</summary>
								<ul className="guide-toc-list">
									{chapterToc.map((item) => (
										<li key={item.id}>
											<a href={`#${item.id}`}>{item.text}</a>
										</li>
									))}
								</ul>
							</details>

							<nav className="guide-toc-desktop" aria-label="On This Page">
								<p className="guide-toc-label">Contents</p>
								<ul className="guide-toc-list">
									{chapterToc.map((item) => (
										<li key={item.id}>
											<a href={`#${item.id}`}>{item.text}</a>
										</li>
									))}
								</ul>
								<a className="guide-toc-back" href={withBase("/", basePath)}>
									← Back to Visual Overview
								</a>
							</nav>
						</aside>

						<article className="guide-content">
							{chapters.map((chapter) => (
								<section
									key={chapter.id}
									className="guide-chapter"
									aria-labelledby={chapter.id}
								>
									<GuideMarkdownView blocks={chapter.blocks} strict />
								</section>
							))}
						</article>
					</div>
				</div>
			</section>
		</DocumentShell>
	);
}
