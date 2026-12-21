import type React from "react";
import { DocumentShell } from "../components/Layout";
import { BLOG_SERIES_INTROS } from "../data/blog-data";
import { SITE_ROUTES } from "../data/site-data";
import { withBase } from "../lib/base-path";
import { type CompiledBlogPost, comparePep440 } from "../lib/blog-loader";

export function BlogIndexPage({
	posts,
	basePath,
	siteOrigin,
	bare,
}: {
	readonly posts: readonly CompiledBlogPost[];
	readonly basePath?: string | undefined;
	readonly siteOrigin?: string | undefined;
	readonly bare?: boolean | undefined;
}): React.JSX.Element {
	const featured = posts.find((p) => p.entry.featured);
	const remaining = posts.filter((p) => p !== featured);

	const seriesGroups = new Map<string, CompiledBlogPost[]>();
	const standalone: CompiledBlogPost[] = [];
	const resources: CompiledBlogPost[] = [];
	const releases: CompiledBlogPost[] = [];
	for (const post of remaining) {
		if (post.entry.series) {
			const list = seriesGroups.get(post.entry.series.id) ?? [];
			list.push(post);
			seriesGroups.set(post.entry.series.id, list);
		} else if (post.entry.category === "Resources") {
			resources.push(post);
		} else if (post.entry.category === "Releases") {
			releases.push(post);
		} else {
			standalone.push(post);
		}
	}
	for (const list of seriesGroups.values()) {
		list.sort(
			(a, b) => (a.entry.series?.part ?? 0) - (b.entry.series?.part ?? 0),
		);
	}
	releases.sort((a, b) => {
		const byDate = b.entry.publishedAt.localeCompare(a.entry.publishedAt);
		if (byDate !== 0) return byDate;
		if (
			a.entry.lifecycle === "point-in-time" &&
			a.entry.openDvVersion &&
			b.entry.lifecycle === "point-in-time" &&
			b.entry.openDvVersion
		) {
			return comparePep440(b.entry.openDvVersion, a.entry.openDvVersion);
		}
		return b.entry.slug.localeCompare(a.entry.slug);
	});

	return (
		<DocumentShell
			title="Engineering Blog — open-dv"
			description="Open-DV Engineering Blog: V2 Technical Whitepaper, multi-part deep dives on Agentic Data Vault 2.0 Modeling and Ontology Construction, architecture guides, reference specs, and release changelogs."
			canonicalPath={SITE_ROUTES.blog}
			activeRoute="blog"
			bare={bare}
			{...(basePath !== undefined ? { basePath } : {})}
			{...(siteOrigin !== undefined ? { siteOrigin } : {})}
		>
			<section className="band tour-hero-band">
				<div className="wrap">
					<p className="eyebrow">Architecture &amp; Engineering Notes</p>
					<h1 className="display-title">Open-DV Engineering Blog</h1>
					<p className="lede">
						Formal specifications and technical deep-dives on Data Vault 2.0
						compilers, ontology grounding across tables and policy PDFs, and
						deterministic SQL proof pipelines.
					</p>
					<div className="btn-row">
						<a
							className="btn btn-secondary"
							href={withBase(SITE_ROUTES.rss, basePath)}
						>
							Subscribe via RSS 2.0
						</a>
					</div>
				</div>
			</section>

			{featured ? (
				<section className="band band-soft">
					<div className="wrap">
						<p className="eyebrow">Pinned Reference</p>
						<article
							className="card blog-featured-card"
							data-blog-card={featured.entry.slug}
						>
							<div className="blog-card-meta">
								<span className="pill pill-accent">
									Architecture Specification
								</span>
								<span>{featured.entry.publishedAt}</span>
								<span>{featured.ast.readingTimeMinutes} min read</span>
							</div>
							<h2 className="h2-serif" style={{ margin: 0 }}>
								<a href={withBase(featured.urlPath, basePath)}>
									{featured.entry.title}
								</a>
							</h2>
							<p className="blog-card-summary">{featured.entry.summary}</p>
							<div>
								<a
									className="btn btn-primary"
									href={withBase(featured.urlPath, basePath)}
								>
									Read Whitepaper
								</a>
							</div>
						</article>
					</div>
				</section>
			) : null}

			{standalone.length > 0 ? (
				<section className="band">
					<div className="wrap">
						<div className="section-head">
							<div className="section-head-copy">
								<p className="eyebrow">Start Here &amp; Engineering Guides</p>
								<h2>Foundations &amp; Architecture Articles</h2>
							</div>
						</div>
						<div className="blog-card-grid">
							{standalone.map((post) => (
								<article
									key={post.entry.slug}
									className="card-subtle blog-card"
									data-blog-card={post.entry.slug}
								>
									<div className="blog-card-meta">
										<span className="pill">{post.entry.category}</span>
										<span>{post.ast.readingTimeMinutes} min read</span>
									</div>
									<h3>
										<a href={withBase(post.urlPath, basePath)}>
											{post.entry.title}
										</a>
									</h3>
									<p className="blog-card-summary">{post.entry.summary}</p>
									<div className="blog-card-foot">
										<span>{post.entry.publishedAt}</span>
										<a href={withBase(post.urlPath, basePath)}>
											Read article →
										</a>
									</div>
								</article>
							))}
						</div>
					</div>
				</section>
			) : null}

			{[...seriesGroups.entries()].map(([seriesId, groupPosts], idx) => {
				const seriesTitle =
					groupPosts[0]?.entry.series?.title ?? "Technical Series";
				const seriesIntro = BLOG_SERIES_INTROS[seriesId];
				const bandClass = idx % 2 === 0 ? "band band-soft" : "band";
				return (
					<section key={seriesId} className={bandClass}>
						<div className="wrap">
							<div className="section-head">
								<div className="section-head-copy">
									<p className="eyebrow">Multi-Part Series</p>
									<h2>{seriesTitle}</h2>
									{seriesIntro ? (
										<p className="section-intro">{seriesIntro}</p>
									) : null}
								</div>
							</div>
							<div className="blog-card-grid">
								{groupPosts.map((post) => (
									<article
										key={post.entry.slug}
										className="card-subtle blog-card"
										data-blog-card={post.entry.slug}
									>
										<div className="blog-card-meta">
											{post.entry.series ? (
												<span className="pill pill-accent">
													Part {post.entry.series.part} of{" "}
													{post.entry.series.total}
												</span>
											) : null}
											<span>{post.ast.readingTimeMinutes} min read</span>
										</div>
										<h3>
											<a href={withBase(post.urlPath, basePath)}>
												{post.entry.title}
											</a>
										</h3>
										<p className="blog-card-summary">{post.entry.summary}</p>
										<div className="blog-card-foot">
											<span>{post.entry.publishedAt}</span>
											<a href={withBase(post.urlPath, basePath)}>
												Read article →
											</a>
										</div>
									</article>
								))}
							</div>
						</div>
					</section>
				);
			})}

			{resources.length > 0 ? (
				<section
					className={seriesGroups.size % 2 === 0 ? "band band-soft" : "band"}
					data-blog-section="resources"
				>
					<div className="wrap">
						<div className="section-head">
							<div className="section-head-copy">
								<p className="eyebrow">Reference Guides &amp; Resources</p>
								<h2>Technical References &amp; Standards</h2>
							</div>
						</div>
						<div className="blog-card-grid">
							{resources.map((post) => (
								<article
									key={post.entry.slug}
									className="card-subtle blog-card"
									data-blog-card={post.entry.slug}
								>
									<div className="blog-card-meta">
										<span className="pill">{post.entry.category}</span>
										<span>{post.ast.readingTimeMinutes} min read</span>
									</div>
									<h3>
										<a href={withBase(post.urlPath, basePath)}>
											{post.entry.title}
										</a>
									</h3>
									<p className="blog-card-summary">{post.entry.summary}</p>
									<div className="blog-card-foot">
										<span>{post.entry.publishedAt}</span>
										<a href={withBase(post.urlPath, basePath)}>
											Read reference →
										</a>
									</div>
								</article>
							))}
						</div>
					</div>
				</section>
			) : null}

			{releases.length > 0 ? (
				<section
					className={
						(seriesGroups.size + (resources.length > 0 ? 1 : 0)) % 2 === 0
							? "band band-soft"
							: "band"
					}
					data-blog-section="releases"
				>
					<div className="wrap">
						<div className="section-head">
							<div className="section-head-copy">
								<p className="eyebrow">Release Notes &amp; Changelogs</p>
								<h2>Releases</h2>
							</div>
						</div>
						<div className="blog-card-grid">
							{releases.map((post) => (
								<article
									key={post.entry.slug}
									className="card-subtle blog-card"
									data-blog-card={post.entry.slug}
								>
									<div className="blog-card-meta">
										{post.entry.lifecycle === "point-in-time" &&
										post.entry.openDvVersion ? (
											<span className="pill pill-accent">
												{post.entry.openDvVersion}
											</span>
										) : null}
										<span className="pill">{post.entry.category}</span>
										<span>{post.ast.readingTimeMinutes} min read</span>
									</div>
									<h3>
										<a href={withBase(post.urlPath, basePath)}>
											{post.entry.title}
										</a>
									</h3>
									<p className="blog-card-summary">{post.entry.summary}</p>
									<div className="blog-card-foot">
										<span>{post.entry.publishedAt}</span>
										<a href={withBase(post.urlPath, basePath)}>
											Read changelog →
										</a>
									</div>
								</article>
							))}
						</div>
					</div>
				</section>
			) : null}
		</DocumentShell>
	);
}
