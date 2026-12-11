import type React from "react";
import { DOC_REFS, SITE_META, SITE_ROUTES } from "../data/site-data";
import { withBase } from "../lib/base-path";

export function CatPawMark({
	color,
}: {
	readonly color: string;
}): React.JSX.Element {
	return (
		<svg
			className="brand-mark"
			width="20"
			height="20"
			viewBox="0 0 24 24"
			fill={color}
			aria-hidden="true"
		>
			<ellipse
				cx="4.8"
				cy="10.4"
				rx="2.05"
				ry="2.75"
				transform="rotate(-24 4.8 10.4)"
			/>
			<ellipse
				cx="9.3"
				cy="6.4"
				rx="2.15"
				ry="2.95"
				transform="rotate(-10 9.3 6.4)"
			/>
			<ellipse
				cx="14.7"
				cy="6.4"
				rx="2.15"
				ry="2.95"
				transform="rotate(10 14.7 6.4)"
			/>
			<ellipse
				cx="19.2"
				cy="10.4"
				rx="2.05"
				ry="2.75"
				transform="rotate(24 19.2 10.4)"
			/>
			<path d="M12 11.2c-2.65 0-4.95 1.95-5.75 4.45-.58 1.8.65 3.65 2.55 3.65 1.15 0 2.08-.45 3.2-.45s2.05.45 3.2.45c1.9 0 3.13-1.85 2.55-3.65-.8-2.5-3.1-4.45-5.75-4.45Z" />
		</svg>
	);
}

export function SiteFooter({
	basePath,
	quickstartHref,
}: {
	readonly basePath?: string | undefined;
	readonly quickstartHref: string;
}): React.JSX.Element {
	return (
		<footer className="site-footer">
			<div className="wrap">
				<div className="footer-grid">
					<div className="footer-meta">
						<a
							className="site-brand footer-brand"
							href={withBase(SITE_ROUTES.overview, basePath)}
						>
							<CatPawMark color="#faf9f5" />
							<span className="brand-name">{SITE_META.name}</span>
							<span className="brand-version">{SITE_META.version}</span>
						</a>
						<p className="footer-copy">
							4-Stage Guided ⇄ Observatory Workbench, Project Hub, Run Explorer,
							offline /guide, L1 + V1–V8 CEGAR verification, and 11-target
							5-Zone (Z0–Z4) + <code>information_mart</code> SQL compilation.
						</p>
					</div>

					<div>
						<h2 className="footer-col-title">Platform</h2>
						<ul className="footer-links">
							<li>
								<a href={withBase(SITE_ROUTES.overview, basePath)}>Overview</a>
							</li>
							<li>
								<a href={withBase(SITE_ROUTES.tutorials, basePath)}>
									Tutorials
								</a>
							</li>
							<li>
								<a href={withBase(SITE_ROUTES.blog, basePath)}>Blog</a>
							</li>
							<li>
								<a href={withBase(SITE_ROUTES.whitepaper, basePath)}>
									V2 Technical Whitepaper
								</a>
							</li>
							<li>
								<a href={withBase(SITE_ROUTES.rss, basePath)}>RSS Feed</a>
							</li>
							<li>
								<a href={withBase(SITE_ROUTES.about, basePath)}>
									About &amp; Team
								</a>
							</li>
							<li>
								<a href={quickstartHref}>Quick Start</a>
							</li>
						</ul>
					</div>

					<div>
						<h2 className="footer-col-title">Specifications</h2>
						<ul className="footer-links">
							{DOC_REFS.slice(0, 4).map((doc) => (
								<li key={doc.id}>
									<a
										href={`${SITE_META.docsBaseUrl}/${doc.path}`}
										target="_blank"
										rel="noopener noreferrer"
									>
										{doc.label}
									</a>
								</li>
							))}
						</ul>
					</div>

					<div>
						<h2 className="footer-col-title">Runtime &amp; Parity</h2>
						<ul className="footer-links">
							<li>
								<a
									href={SITE_META.repoUrl}
									target="_blank"
									rel="noopener noreferrer"
								>
									GitHub Repository
								</a>
							</li>
							<li>
								<a
									href={`${SITE_META.docsBaseUrl}/16-cli-reference.md`}
									target="_blank"
									rel="noopener noreferrer"
								>
									Unified opendv CLI &amp; MCP
								</a>
							</li>
							<li>
								<a href={quickstartHref}>Loopback &amp; Remote Guard</a>
							</li>
						</ul>
					</div>
				</div>

				<div className="footer-bottom">
					<span>
						{SITE_META.name} {SITE_META.version} · {SITE_META.license} License
					</span>
					<span>
						Loopback Workbench: <code>http://127.0.0.1:8420</code> ·{" "}
						<code>--allow-remote-unauthenticated</code> guard
					</span>
				</div>
			</div>
		</footer>
	);
}
