import { SITE_ROUTES } from "../../data/site-data";
import { getBasePath } from "../../lib/base-path";
import { loadPublishedBlogPosts } from "../../lib/blog-loader";
import { buildRssXml } from "../../lib/site-artifacts";

export function GET() {
	const posts = loadPublishedBlogPosts();
	const xml = buildRssXml(posts, {
		basePath: getBasePath(),
		siteOrigin: process.env.OPENDV_SITE_ORIGIN,
		rssPath: SITE_ROUTES.rss,
		blogPath: SITE_ROUTES.blog,
	});
	return new Response(xml, {
		headers: { "Content-Type": "application/xml; charset=utf-8" },
	});
}
