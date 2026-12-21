import { withBase, withOrigin } from "./base-path";
import type { CompiledBlogPost } from "./blog-loader";

export interface SitemapUrlEntry {
	readonly path: string;
	readonly lastmod?: string | undefined;
	readonly changefreq: "weekly" | "monthly";
	readonly priority: string;
}

function escapeXml(raw: string): string {
	return raw
		.replaceAll("&", "&amp;")
		.replaceAll("<", "&lt;")
		.replaceAll(">", "&gt;")
		.replaceAll('"', "&quot;")
		.replaceAll("'", "&apos;");
}

function escapeHtmlAttr(raw: string): string {
	return escapeXml(raw);
}

/** Build chronological RSS 2.0 XML for all compiled blog posts. */
export function buildRssXml(
	posts: readonly CompiledBlogPost[],
	opts: {
		readonly basePath: string;
		readonly siteOrigin?: string | undefined;
		readonly rssPath?: string | undefined;
		readonly blogPath?: string | undefined;
	},
): string {
	const rssPath = opts.rssPath ?? "/blog/rss.xml";
	const blogPath = opts.blogPath ?? "/blog/";
	const sorted = [...posts].sort((a, b) => {
		const d = b.entry.publishedAt.localeCompare(a.entry.publishedAt);
		if (d !== 0) return d;
		return a.entry.slug.localeCompare(b.entry.slug);
	});

	const selfUrl = escapeXml(
		withOrigin(rssPath, opts.basePath, opts.siteOrigin),
	);
	const channelLink = escapeXml(
		withOrigin(blogPath, opts.basePath, opts.siteOrigin),
	);
	const items = sorted
		.map((post) => {
			const itemUrl = escapeXml(
				withOrigin(post.urlPath, opts.basePath, opts.siteOrigin),
			);
			const pubDate = escapeXml(
				new Date(`${post.entry.publishedAt}T00:00:00Z`).toUTCString(),
			);
			return `    <item>
      <title>${escapeXml(post.entry.title)}</title>
      <link>${itemUrl}</link>
      <guid isPermaLink="true">${itemUrl}</guid>
      <category>${escapeXml(post.entry.category)}</category>
      <pubDate>${pubDate}</pubDate>
      <description>${escapeXml(post.entry.summary)}</description>
    </item>`;
		})
		.join("\n");

	return `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>Open-DV Engineering Blog</title>
    <link>${channelLink}</link>
    <description>Architecture deep-dives, specifications, and release notes for Open-DV (Open Data Vault).</description>
    <language>en-us</language>
    <atom:link href="${selfUrl}" rel="self" type="application/rss+xml"/>
${items}
  </channel>
</rss>
`;
}

/** Build a script-free static HTML redirect stub excluded from sitemap.xml. */
export function buildRedirectHtml(opts: {
	readonly fromPath: string;
	readonly toPath: string;
	readonly title: string;
	readonly basePath: string;
	readonly siteOrigin?: string | undefined;
}): string {
	const refreshHref = escapeHtmlAttr(withBase(opts.toPath, opts.basePath));
	const canonicalHref = escapeHtmlAttr(
		withOrigin(opts.toPath, opts.basePath, opts.siteOrigin),
	);
	const safeTitle = escapeXml(opts.title);
	return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/><meta name="robots" content="noindex, follow"/><meta http-equiv="refresh" content="0; url=${refreshHref}"/><link rel="canonical" href="${canonicalHref}"/><title>${safeTitle}</title></head><body><p>Moved permanently to <a href="${refreshHref}">${refreshHref}</a>.</p></body></html>`;
}

/** Build dynamic sitemap.xml from canonical route entries. */
export function buildSitemapXml(
	entries: readonly SitemapUrlEntry[],
	opts: {
		readonly basePath: string;
		readonly siteOrigin?: string | undefined;
	},
): string {
	const urls = entries
		.map((entry) => {
			const loc = escapeXml(
				withOrigin(entry.path, opts.basePath, opts.siteOrigin),
			);
			const lastmodLine = entry.lastmod
				? `\n    <lastmod>${escapeXml(entry.lastmod)}</lastmod>`
				: "";
			return `  <url>
    <loc>${loc}</loc>${lastmodLine}
    <changefreq>${entry.changefreq}</changefreq>
    <priority>${escapeXml(entry.priority)}</priority>
  </url>`;
		})
		.join("\n");

	return `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${urls}
</urlset>
`;
}

export function buildRobotsTxt(opts: {
	readonly basePath: string;
	readonly siteOrigin?: string | undefined;
}): string {
	const sitemapUrl = withOrigin(
		"/sitemap-index.xml",
		opts.basePath,
		opts.siteOrigin,
	);
	return `User-agent: *
Allow: /

Sitemap: ${sitemapUrl}
`;
}
