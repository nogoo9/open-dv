import { getBasePath } from "../lib/base-path";
import { buildRobotsTxt } from "../lib/site-artifacts";

export function GET() {
	return new Response(
		buildRobotsTxt({
			basePath: getBasePath(),
			siteOrigin: process.env.OPENDV_SITE_ORIGIN,
		}),
		{ headers: { "Content-Type": "text/plain; charset=utf-8" } },
	);
}
