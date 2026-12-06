import { type Page, expect } from "@playwright/test";

export interface HealthTracker {
	readonly assertClean: () => void;
	readonly allowYoutubeAfterPassiveLoad: () => Promise<void>;
}

export function trackHealth(page: Page): HealthTracker {
	const errs: string[] = [];
	const allowed = new Set(["127.0.0.1", "localhost"]);
	page.on("console", (m) => {
		if (m.type() === "error") errs.push(`console.error: ${m.text()}`);
	});
	page.on("pageerror", (e) => errs.push(`pageerror: ${e.message}`));
	page.on("request", (req) => {
		const url = new URL(req.url());
		if (
			(url.protocol === "http:" || url.protocol === "https:") &&
			!allowed.has(url.hostname)
		) {
			errs.push(`external request: ${req.url()}`);
		}
	});
	page.on("response", (r) => {
		const { pathname } = new URL(r.url());
		if (pathname.startsWith("/open-dv/") && r.status() >= 400) {
			errs.push(`http ${r.status()}: ${pathname}`);
		}
	});
	return {
		assertClean: () => expect(errs).toEqual([]),
		allowYoutubeAfterPassiveLoad: async () => {
			allowed.add("www.youtube-nocookie.com");
			await page.route("https://www.youtube-nocookie.com/**", (route) =>
				route.fulfill({
					status: 200,
					contentType: "text/html",
					body: "<!doctype html><title>YouTube Embed Stub</title>",
				}),
			);
		},
	};
}
