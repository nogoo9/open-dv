import { useEffect, useState } from "react";
import type { GuideBlock, GuideDocAst } from "../build-static";
import { GuideMarkdownView } from "../components/GuideMarkdownView";
import {
	type GuideTab,
	parseAppRoute,
	useProjectStore,
} from "../store/projectStore";

function splitGuideChapters(blocks: readonly GuideBlock[]): {
	preamble: GuideBlock[];
	chapters: { id: string; blocks: GuideBlock[] }[];
} {
	const preamble: GuideBlock[] = [];
	const chapters: { id: string; blocks: GuideBlock[] }[] = [];
	let current: { id: string; blocks: GuideBlock[] } | null = null;

	for (const block of blocks) {
		if (block.kind === "heading" && block.level === 2) {
			current = { id: block.id, blocks: [block] };
			chapters.push(current);
			continue;
		}
		if (current) current.blocks.push(block);
		else preamble.push(block);
	}
	return { preamble, chapters };
}

export function GuidePage() {
	const currentUrl = useProjectStore((s) => s.currentUrl);
	const lastWorkspaceUrl = useProjectStore((s) => s.lastWorkspaceUrl);
	const navigate = useProjectStore((s) => s.navigate);

	const route = parseAppRoute(
		new URL(currentUrl, "http://localhost").pathname,
		new URL(currentUrl, "http://localhost").search,
	);
	const activeTab: GuideTab =
		route.guideTab === "whitepaper" ? "whitepaper" : "intro";

	const [docAst, setDocAst] = useState<GuideDocAst | null>(null);
	const [loading, setLoading] = useState(false);
	const [errText, setErrText] = useState<string | null>(null);

	useEffect(() => {
		const ac = new AbortController();
		setLoading(true);
		setErrText(null);
		const file = activeTab === "whitepaper" ? "whitepaper.json" : "intro.json";
		void fetch(`/assets/guide/${file}`, { signal: ac.signal })
			.then(async (res) => {
				if (!res.ok) throw new Error(`Failed to load guide (${res.status}).`);
				return (await res.json()) as GuideDocAst;
			})
			.then((data) => {
				if (!ac.signal.aborted) setDocAst(data);
			})
			.catch((e) => {
				if (!ac.signal.aborted) {
					setErrText(e instanceof Error ? e.message : String(e));
				}
			})
			.finally(() => {
				if (!ac.signal.aborted) setLoading(false);
			});
		return () => ac.abort();
	}, [activeTab]);

	const switchTab = (tab: GuideTab) => {
		navigate(`/guide?tab=${tab}`, { bypassDirtyGuard: true });
	};

	const backTarget =
		lastWorkspaceUrl && !lastWorkspaceUrl.startsWith("/guide")
			? lastWorkspaceUrl
			: "/";

	const chapterToc = (docAst?.toc ?? []).filter((item) => item.level === 2);
	const sections = docAst ? splitGuideChapters(docAst.blocks) : null;

	return (
		<div className="wb-guide-shell">
			<div
				className="wb-guide-bar row-between"
				style={{ flexWrap: "wrap", gap: 12 }}
			>
				<div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
					<button
						type="button"
						className="btn btn-sm"
						onClick={() => navigate(backTarget, { bypassDirtyGuard: true })}
					>
						← Back to Workspace
					</button>
					<div
						role="tablist"
						aria-label="Guide Sections"
						className="row"
						style={{ gap: 6 }}
					>
						<button
							type="button"
							role="tab"
							aria-selected={activeTab === "intro"}
							className={`btn btn-sm ${activeTab === "intro" ? "btn-primary" : ""}`}
							onClick={() => switchTab("intro")}
						>
							Introduction
						</button>
						<button
							type="button"
							role="tab"
							aria-selected={activeTab === "whitepaper"}
							className={`btn btn-sm ${activeTab === "whitepaper" ? "btn-primary" : ""}`}
							onClick={() => switchTab("whitepaper")}
						>
							Technical Whitepaper
						</button>
					</div>
				</div>
				<span className="pill">Offline Built-In Documentation</span>
			</div>

			{errText && (
				<div className="banner banner-danger" role="alert">
					{errText}
				</div>
			)}

			<div className="guide-grid">
				<aside className="guide-toc" aria-label="Table of Contents">
					<strong
						className="text-xs text-muted"
						style={{ letterSpacing: "0.08em", marginBottom: 6 }}
					>
						CONTENTS
					</strong>
					{chapterToc.map((item) => (
						<a key={item.id} href={`#${item.id}`}>
							{item.text}
						</a>
					))}
				</aside>

				<article className="wb-guide-content" aria-busy={loading}>
					{loading && !sections ? (
						<p className="text-muted">Loading guide content...</p>
					) : sections ? (
						<>
							{sections.preamble.length > 0 && (
								<div className="wb-guide-preamble">
									<GuideMarkdownView blocks={sections.preamble} />
								</div>
							)}
							{sections.chapters.map((ch) => (
								<section key={ch.id} className="wb-guide-chapter">
									<GuideMarkdownView blocks={ch.blocks} />
								</section>
							))}
						</>
					) : null}
				</article>
			</div>
		</div>
	);
}

export default GuidePage;
