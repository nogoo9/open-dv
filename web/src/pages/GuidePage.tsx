import { useEffect, useState } from "react";
import type { GuideDocAst } from "../build-static";
import { GuideMarkdownView } from "../components/GuideMarkdownView";
import {
	type GuideTab,
	parseAppRoute,
	useProjectStore,
} from "../store/projectStore";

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

	return (
		<div className="stack-lg" style={{ maxWidth: 1120, margin: "0 auto" }}>
			<div
				className="card-subtle row-between"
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
				<aside
					className="card-subtle stack-xs guide-toc"
					aria-label="Table of Contents"
				>
					<strong className="text-xs text-muted">CONTENTS</strong>
					{(docAst?.toc ?? []).map((item) => (
						<a
							key={item.id}
							href={`#${item.id}`}
							className="text-sm"
							style={{
								paddingLeft: item.level === 3 ? 12 : 0,
								color: "var(--body-strong)",
								textDecoration: "none",
							}}
						>
							{item.text}
						</a>
					))}
				</aside>

				<article className="panel" aria-busy={loading}>
					{loading && !docAst ? (
						<p className="text-muted">Loading guide content...</p>
					) : docAst ? (
						<GuideMarkdownView blocks={docAst.blocks} />
					) : null}
				</article>
			</div>
		</div>
	);
}

export default GuidePage;
