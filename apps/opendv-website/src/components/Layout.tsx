import type React from "react";
import {
	DOC_REFS,
	type NavLinkSpec,
	PRIMARY_NAV_LINKS,
	SITE_META,
} from "../data/site-data";
import { withBase, withOrigin } from "../lib/base-path";

export interface LayoutProps {
	readonly title: string;
	readonly description: string;
	readonly canonicalPath: string;
	readonly activeRoute: "home" | "walkthrough" | "guide" | "about";
	readonly allowYoutubeCsp?: boolean | undefined;
	readonly basePath?: string | undefined;
	readonly children?: React.ReactNode | undefined;
}

function CatPawMark({ color }: { readonly color: string }): React.JSX.Element {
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

export function DocumentShell(props: LayoutProps): React.JSX.Element {
	const {
		title,
		description,
		canonicalPath,
		activeRoute,
		allowYoutubeCsp,
		basePath,
		children,
	} = props;

	const resolveNavHref = (item: NavLinkSpec): string => {
		if (item.isRoute) return withBase(item.target, basePath);
		return canonicalPath !== "/"
			? `${withBase("/", basePath)}${item.target}`
			: item.target;
	};

	const quickstartHref =
		canonicalPath !== "/"
			? `${withBase("/", basePath)}#quick-start`
			: "#quick-start";
	const canonicalUrl = withOrigin(canonicalPath, basePath);
	const posterUrl = withOrigin("/video/opendv-intro-poster.webp", basePath);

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
				<meta property="og:type" content="website" />
				<meta property="og:title" content={title} />
				<meta property="og:description" content={description} />
				<meta property="og:url" content={canonicalUrl} />
				<meta property="og:image" content={posterUrl} />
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
						<a className="site-brand" href={withBase("/", basePath)}>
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
									const isCurrentRoute =
										(item.target === "/walkthrough/" &&
											activeRoute === "walkthrough") ||
										(item.target === "/guide/" && activeRoute === "guide") ||
										(item.target === "/about/" && activeRoute === "about");
									return (
										<li key={item.target}>
											<a
												href={resolveNavHref(item)}
												{...(isCurrentRoute ? { "aria-current": "page" } : {})}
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

				<footer className="site-footer">
					<div className="wrap">
						<div className="footer-grid">
							<div className="footer-meta">
								<a
									className="site-brand footer-brand"
									href={withBase("/", basePath)}
								>
									<CatPawMark color="#faf9f5" />
									<span className="brand-name">{SITE_META.name}</span>
									<span className="brand-version">{SITE_META.version}</span>
								</a>
								<p className="footer-copy">
									7-Step Guided ⇄ Observatory Workbench, 4-View DV Schema
									Explorer, Run Explorer, L1 + V1–V8 CEGAR verification, and
									11-target 5-Zone (Z0–Z4) + <code>information_mart</code> SQL
									compilation.
								</p>
							</div>

							<div>
								<h2 className="footer-col-title">Platform</h2>
								<ul className="footer-links">
									<li>
										<a href={withBase("/", basePath)}>Home</a>
									</li>
									<li>
										<a
											href={resolveNavHref({
												label: "Ontology",
												target: "#how-it-works",
											})}
										>
											Ontology Studio
										</a>
									</li>
									<li>
										<a href={withBase("/walkthrough/", basePath)}>
											Workbench Walkthrough
										</a>
									</li>
									<li>
										<a href={withBase("/guide/", basePath)}>
											Technical Whitepaper
										</a>
									</li>
									<li>
										<a href={withBase("/about/", basePath)}>About &amp; Team</a>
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
												{doc.id}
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
										<a
											href={resolveNavHref({
												label: "Quick Start",
												target: "#quick-start",
											})}
										>
											Loopback &amp; Remote Guard
										</a>
									</li>
								</ul>
							</div>
						</div>

						<div className="footer-bottom">
							<span>
								{SITE_META.name} {SITE_META.version} · {SITE_META.license}{" "}
								License
							</span>
							<span>
								Loopback Workbench: <code>http://127.0.0.1:8420</code> ·{" "}
								<code>--allow-remote-unauthenticated</code> guard
							</span>
						</div>
					</div>
				</footer>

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

				<script type="module" src={withBase("/assets/hydrate.js", basePath)} />
			</body>
		</html>
	);
}
