import type React from "react";
import { DocumentShell } from "../components/Layout";
import { ABOUT_HERO, TEAM_DIVISIONS } from "../data/about-data";
import { SITE_META, SITE_ROUTES } from "../data/site-data";
import { withBase } from "../lib/base-path";

export function AboutPage({
	basePath,
	siteOrigin,
	bare,
}: {
	readonly basePath?: string | undefined;
	readonly siteOrigin?: string | undefined;
	readonly bare?: boolean | undefined;
}): React.JSX.Element {
	return (
		<DocumentShell
			title={`Team & About — ${SITE_META.name} ${SITE_META.version}`}
			description="Meet the collective behind open-dv: 13 cats, 2 humans, and the Claude, Gemini, and Google Antigravity AI agents."
			canonicalPath={SITE_ROUTES.about}
			activeRoute="about"
			bare={bare}
			{...(basePath !== undefined ? { basePath } : {})}
			{...(siteOrigin !== undefined ? { siteOrigin } : {})}
		>
			<section className="band tour-hero-band">
				<div className="wrap">
					<p className="eyebrow">{ABOUT_HERO.eyebrow}</p>
					<h1>{ABOUT_HERO.title}</h1>
					<p className="lede">{ABOUT_HERO.lede}</p>
					<nav className="team-jump-pills" aria-label="Team divisions">
						{TEAM_DIVISIONS.map((div) => (
							<a key={div.id} className="tutorial-chip" href={`#${div.id}`}>
								<span>{div.title}</span>
								<span className="pill">{div.members.length}</span>
							</a>
						))}
					</nav>
				</div>
			</section>

			{TEAM_DIVISIONS.map((division, idx) => (
				<section
					key={division.id}
					id={division.id}
					className={idx % 2 === 0 ? "band band-soft" : "band"}
				>
					<div className="wrap">
						<div className="section-head">
							<div className="section-head-copy">
								<p className="eyebrow">
									Division {idx + 1} · {division.members.length}{" "}
									{division.members.length === 1 ? "Member" : "Members"}
								</p>
								<h2>{division.title}</h2>
								<p className="section-intro">{division.subtitle}</p>
							</div>
						</div>

						<div className="team-grid">
							{division.members.map((member) => (
								<article
									key={member.id}
									className="card-subtle team-card"
									data-team-card={member.id}
								>
									<div
										className={
											member.isOfficialLogo
												? "team-avatar-frame team-avatar-logo"
												: "team-avatar-frame"
										}
									>
										<img
											src={withBase(member.avatarPath, basePath)}
											alt={member.avatarAlt}
											width={member.isOfficialLogo ? 128 : 320}
											height={member.isOfficialLogo ? 128 : 320}
											decoding="async"
										/>
									</div>

									<div className="team-card-body">
										<div className="team-card-head">
											<h3>{member.name}</h3>
											{member.isMemorial ? (
												<span
													className="pill team-memorial-pill"
													title="Remembered with love"
												>
													Rainbow Bridge
												</span>
											) : member.isOfficialLogo ? (
												<span className="pill pill-accent">Official AI</span>
											) : null}
										</div>
										<p className="team-role">{member.role}</p>
										<p className="team-desc">{member.description}</p>
									</div>
								</article>
							))}
						</div>
					</div>
				</section>
			))}

			<section className="band band-soft">
				<div className="wrap">
					<div className="section-head">
						<div className="section-head-copy">
							<p className="eyebrow">Explore Open-DV</p>
							<h2>See what the collective built</h2>
							<p className="section-intro">
								Watch the 8 live Workbench &amp; terminal feature tutorials or
								read the full Data Vault 2.0 formal whitepaper.
							</p>
						</div>
						<div className="btn-row">
							<a
								className="btn btn-primary"
								href={withBase(SITE_ROUTES.tutorials, basePath)}
							>
								Watch Tutorials
							</a>
							<a
								className="btn btn-secondary"
								href={withBase(SITE_ROUTES.blog, basePath)}
							>
								Read Engineering Blog
							</a>
						</div>
					</div>
				</div>
			</section>
		</DocumentShell>
	);
}
