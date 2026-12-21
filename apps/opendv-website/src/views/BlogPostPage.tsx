import type React from "react";
import { BlogMarkdownView } from "../components/BlogMarkdownView";
import { DocumentShell } from "../components/Layout";
import { StageReasoningExplorer } from "../components/StageReasoningExplorer";
import { SITE_META, SITE_ROUTES } from "../data/site-data";
import { withBase } from "../lib/base-path";
import type { CompiledBlogPost } from "../lib/blog-loader";

export function BlogPostPage({
	post,
	allPosts,
	basePath,
	siteOrigin,
	bare,
}: {
	readonly post: CompiledBlogPost;
	readonly allPosts: readonly CompiledBlogPost[];
	readonly basePath?: string | undefined;
	readonly siteOrigin?: string | undefined;
	readonly bare?: boolean | undefined;
}): React.JSX.Element {
	const { entry, ast } = post;
	const chapterToc = ast.toc.filter((item) => item.level === 2);
	const hasToc = chapterToc.length >= 2;
	const heroLead =
		entry.source.kind === "repo-doc"
			? (ast.heroLead ?? entry.summary)
			: entry.summary;

	const seriesPosts = entry.series
		? allPosts
				.filter((p) => p.entry.series?.id === entry.series?.id)
				.sort(
					(a, b) => (a.entry.series?.part ?? 0) - (b.entry.series?.part ?? 0),
				)
		: [];
	const currentIdx = seriesPosts.findIndex((p) => p.entry.slug === entry.slug);
	const prevPost = currentIdx > 0 ? seriesPosts[currentIdx - 1] : undefined;
	const nextPost =
		currentIdx >= 0 && currentIdx + 1 < seriesPosts.length
			? seriesPosts[currentIdx + 1]
			: undefined;

	const snapshotLabel =
		entry.lifecycle === "point-in-time"
			? (entry.openDvVersion ?? entry.commitHash?.slice(0, 7) ?? "Snapshot")
			: undefined;
	const snapshotHref =
		entry.lifecycle === "point-in-time"
			? entry.openDvVersion
				? `${SITE_META.repoUrl}/releases/tag/${entry.openDvVersion}`
				: `${SITE_META.repoUrl}/commit/${entry.commitHash ?? ""}`
			: undefined;
	const sourceUrl = `${SITE_META.repoUrl}/blob/main/${post.sourceRepoPath}`;

	return (
		<DocumentShell
			title={`${entry.title} — ${SITE_META.name}`}
			description={entry.summary}
			canonicalPath={post.urlPath}
			activeRoute="blog-post"
			allowYoutubeCsp={ast.hasYoutubeEmbeds}
			loadMermaid={ast.hasMermaid}
			ogType="article"
			ogImage={entry.ogImage ?? "/video/opendv-intro-poster.webp"}
			publishedTime={entry.publishedAt}
			bare={bare}
			{...(basePath !== undefined ? { basePath } : {})}
			{...(siteOrigin !== undefined ? { siteOrigin } : {})}
		>
			<header className="band guide-hero-band">
				<div className="wrap guide-hero-grid">
					<div className="guide-hero-main">
						<p className="eyebrow">
							{entry.category}
							{entry.series
								? ` · Part ${entry.series.part} of ${entry.series.total}`
								: ""}
						</p>
						<h1 className="guide-hero-title">{entry.title}</h1>
						<p className="guide-hero-lead">{heroLead}</p>
					</div>

					<dl className="guide-meta-rail" aria-label="Article metadata">
						<div className="guide-meta-row">
							<dt>Published</dt>
							<dd>{entry.publishedAt}</dd>
						</div>
						<div className="guide-meta-row">
							<dt>Category</dt>
							<dd>{entry.category}</dd>
						</div>
						<div className="guide-meta-row">
							<dt>Reading Time</dt>
							<dd>{ast.readingTimeMinutes} min read</dd>
						</div>
						{entry.series ? (
							<div className="guide-meta-row">
								<dt>Series</dt>
								<dd>
									{entry.series.title} ({entry.series.part}/{entry.series.total}
									)
								</dd>
							</div>
						) : null}
						{snapshotLabel && snapshotHref ? (
							<div className="guide-meta-row">
								<dt>Snapshot</dt>
								<dd>
									<a
										href={snapshotHref}
										target="_blank"
										rel="noopener noreferrer"
									>
										Open-DV {snapshotLabel} ↗
									</a>
								</dd>
							</div>
						) : null}
						<div className="guide-meta-row">
							<dt>Source</dt>
							<dd>
								<a href={sourceUrl} target="_blank" rel="noopener noreferrer">
									Markdown on GitHub ↗
								</a>
							</dd>
						</div>
					</dl>
				</div>
			</header>

			<section className="band guide-body-band">
				<div className="wrap">
					<div
						className={
							hasToc ? "guide-layout" : "guide-layout guide-layout--single"
						}
					>
						{hasToc ? (
							<aside aria-label="Article Table of Contents">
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
									<a
										className="guide-toc-back"
										href={withBase(SITE_ROUTES.blog, basePath)}
									>
										← Back to Engineering Blog
									</a>
								</nav>
							</aside>
						) : null}

						<div className="guide-main">
							{snapshotLabel && snapshotHref ? (
								<aside
									className="blog-snapshot-banner"
									aria-label="Historical Snapshot Notice"
								>
									Published {entry.publishedAt} · Snapshot for{" "}
									<a
										href={snapshotHref}
										target="_blank"
										rel="noopener noreferrer"
									>
										Open-DV {snapshotLabel}
									</a>
								</aside>
							) : null}

							{entry.slug === "end-to-end-reasoning-across-stages" ? (
								<StageReasoningExplorer />
							) : null}

							<article className="guide-content">
								{ast.preamble.length > 0 ? (
									<section
										className="guide-chapter"
										aria-label="Article introduction"
									>
										<BlogMarkdownView
											blocks={ast.preamble}
											{...(basePath !== undefined ? { basePath } : {})}
										/>
									</section>
								) : null}

								{ast.chapters.map((chapter) => (
									<section
										key={chapter.id}
										className="guide-chapter"
										aria-labelledby={chapter.id}
									>
										<BlogMarkdownView
											blocks={chapter.blocks}
											{...(basePath !== undefined ? { basePath } : {})}
										/>
									</section>
								))}
							</article>

							{seriesPosts.length > 1 ? (
								<aside
									className="blog-series-box"
									aria-label="Series Navigation"
								>
									<p className="eyebrow" style={{ marginBottom: "0.4rem" }}>
										{entry.series?.title}
									</p>
									<ol className="blog-series-list">
										{seriesPosts.map((sp) => {
											const isCurrent = sp.entry.slug === entry.slug;
											return (
												<li key={sp.entry.slug}>
													<a
														href={withBase(sp.urlPath, basePath)}
														{...(isCurrent ? { "aria-current": "page" } : {})}
													>
														Part {sp.entry.series?.part} of{" "}
														{sp.entry.series?.total}: {sp.entry.title}
													</a>
												</li>
											);
										})}
									</ol>
								</aside>
							) : null}

							<nav className="blog-series-nav" aria-label="Post navigation">
								<div>
									{prevPost ? (
										<a href={withBase(prevPost.urlPath, basePath)}>
											← Previous: {prevPost.entry.title}
										</a>
									) : (
										<a href={withBase(SITE_ROUTES.blog, basePath)}>
											← Back to Engineering Blog
										</a>
									)}
								</div>
								<div>
									{nextPost ? (
										<a href={withBase(nextPost.urlPath, basePath)}>
											Next: {nextPost.entry.title} →
										</a>
									) : null}
								</div>
							</nav>
						</div>
					</div>
				</div>
			</section>
		</DocumentShell>
	);
}
