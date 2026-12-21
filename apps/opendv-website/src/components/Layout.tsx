import type React from "react";
import { PRIMARY_NAV_LINKS, SITE_META, SITE_ROUTES } from "../data/site-data";
import { withBase, withOrigin } from "../lib/base-path";
import { CatPawMark, SiteFooter } from "./SiteFooter";

export type ActiveRoute =
	| "home"
	| "tutorials"
	| "blog"
	| "blog-post"
	| "about"
	| "not-found";

export interface LayoutProps {
	readonly title: string;
	readonly description: string;
	readonly canonicalPath: string;
	readonly activeRoute: ActiveRoute;
	readonly allowYoutubeCsp?: boolean | undefined;
	readonly loadMermaid?: boolean | undefined;
	readonly basePath?: string | undefined;
	readonly siteOrigin?: string | undefined;
	readonly ogType?: "website" | "article" | undefined;
	readonly ogImage?: string | undefined;
	readonly publishedTime?: string | undefined;
	readonly bare?: boolean | undefined;
	readonly children?: React.ReactNode | undefined;
}

export function DocumentShell(props: LayoutProps): React.JSX.Element {
	if (props.bare) {
		return <>{props.children}</>;
	}
	const {
		title,
		description,
		canonicalPath,
		activeRoute,
		allowYoutubeCsp,
		loadMermaid,
		basePath,
		siteOrigin,
		ogType,
		ogImage,
		publishedTime,
		children,
	} = props;

	const quickstartHref =
		canonicalPath !== "/"
			? `${withBase("/", basePath)}#quick-start`
			: "#quick-start";
	const canonicalUrl = withOrigin(canonicalPath, basePath, siteOrigin);
	const posterUrl = withOrigin(
		ogImage ?? "/video/opendv-intro-poster.webp",
		basePath,
		siteOrigin,
	);
	const rssUrl = withOrigin(SITE_ROUTES.rss, basePath, siteOrigin);

	return (
		<html lang="en">
			<head>
				<meta charSet="utf-8" />
				<meta name="viewport" content="width=device-width, initial-scale=1" />
				<meta name="color-scheme" content="light" />
				<meta name="referrer" content="no-referrer" />
				{allowYoutubeCsp ? (
					<meta
						httpEquiv="Content-Security-Policy"
						content="frame-src https://www.youtube-nocookie.com"
					/>
				) : null}
				<title>{title}</title>
				<meta name="description" content={description} />
				<link rel="canonical" href={canonicalUrl} />
				<link
					rel="alternate"
					type="application/rss+xml"
					title="Open-DV Engineering Blog"
					href={rssUrl}
				/>
				<meta property="og:type" content={ogType ?? "website"} />
				<meta property="og:title" content={title} />
				<meta property="og:description" content={description} />
				<meta property="og:url" content={canonicalUrl} />
				<meta property="og:image" content={posterUrl} />
				{publishedTime ? (
					<meta property="article:published_time" content={publishedTime} />
				) : null}
				<meta name="twitter:card" content="summary_large_image" />
				<link
					rel="icon"
					type="image/svg+xml"
					href={withBase("/favicon.svg", basePath)}
				/>
				<link
					rel="preload"
					href={withBase("/fonts/instrument-serif-latin.woff2", basePath)}
					as="font"
					type="font/woff2"
					crossOrigin="anonymous"
				/>
				<link
					rel="preload"
					href={withBase("/fonts/dm-sans-latin.woff2", basePath)}
					as="font"
					type="font/woff2"
					crossOrigin="anonymous"
				/>
				<link rel="stylesheet" href={withBase("/assets/site.css", basePath)} />
			</head>
			<body>
				<a className="skip-link" href="#main-content">
					Skip to main content
				</a>

				<header className="site-header" data-site-header>
					<div className="header-inner">
						<a
							className="site-brand"
							href={withBase(SITE_ROUTES.overview, basePath)}
						>
							<CatPawMark color="#141413" />
							<span className="brand-name">{SITE_META.name}</span>
							<span className="brand-version">{SITE_META.version}</span>
						</a>

						<nav className="site-nav" aria-label="Primary">
							<button
								type="button"
								className="menu-button"
								popoverTarget="site-menu"
								popoverTargetAction="toggle"
								aria-controls="site-menu"
							>
								<svg
									width="16"
									height="16"
									viewBox="0 0 16 16"
									fill="none"
									aria-hidden="true"
								>
									<path
										d="M2.5 4h11M2.5 8h11M2.5 12h11"
										stroke="currentColor"
										strokeWidth="1.5"
										strokeLinecap="round"
									/>
								</svg>
								<span>Menu</span>
							</button>

							<ul id="site-menu" className="site-menu" popover="auto">
								{PRIMARY_NAV_LINKS.map((item) => {
									const isCurrentRoute = item.routeKey === activeRoute;
									const isParentActive =
										item.routeKey === "blog" && activeRoute === "blog-post";
									return (
										<li key={item.target}>
											<a
												href={withBase(item.target, basePath)}
												{...(isCurrentRoute ? { "aria-current": "page" } : {})}
												{...(isParentActive ? { "data-active": "true" } : {})}
											>
												{item.label}
											</a>
										</li>
									);
								})}
							</ul>
						</nav>

						<div className="header-actions">
							<a
								className="header-github"
								href={SITE_META.repoUrl}
								target="_blank"
								rel="noopener noreferrer"
							>
								GitHub
								<span className="visually-hidden"> (opens in new tab)</span>
							</a>
							<a className="header-cta" href={quickstartHref}>
								Quick Start
							</a>
						</div>
					</div>
				</header>

				<main id="main-content" tabIndex={-1}>
					{children}
				</main>

				<SiteFooter
					{...(basePath !== undefined ? { basePath } : {})}
					quickstartHref={quickstartHref}
				/>

				<dialog
					id="media-lightbox"
					className="media-lightbox"
					{...({ closedby: "any" } as Record<string, string>)}
					aria-labelledby="lightbox-title"
				>
					<div className="lightbox-bar">
						<h2
							id="lightbox-title"
							className="lightbox-caption"
							data-lightbox-caption
						>
							Lightbox Preview
						</h2>
						<form method="dialog">
							<button
								type="submit"
								className="lightbox-close"
								data-lightbox-close
							>
								✕ Close
							</button>
						</form>
					</div>
					<div className="lightbox-stage" data-lightbox-stage />
				</dialog>

				{loadMermaid ? (
					<>
						<script defer src={withBase("/assets/mermaid.min.js", basePath)} />
						<script
							type="module"
							src={withBase("/assets/mermaid-init.js", basePath)}
						/>
					</>
				) : null}
				<script type="module" src={withBase("/assets/hydrate.js", basePath)} />
			</body>
		</html>
	);
}
