import type React from "react";
import { YoutubeFacade } from "../components/YoutubeFacade";
import { SITE_META, SITE_ROUTES } from "../data/site-data";
import { VIDEO_CHAPTERS } from "../data/walkthrough-data";
import { withBase } from "../lib/base-path";
import { resolveYoutubeMap } from "../lib/youtube";

export function HeroSection({
	basePath,
}: {
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	const chapters = VIDEO_CHAPTERS.intro;
	const ytId = resolveYoutubeMap().intro;
	const posterUrl = withBase("/video/opendv-intro-poster.webp", basePath);
	return (
		<section id="overview" className="band hero-band">
			<div className="wrap">
				<div className="split">
					<div>
						<p className="eyebrow">
							Agentic Data Vault 2.0 Compiler &amp; Lifecycle Manager
						</p>
						<h1 className="display-title">
							Build and evolve a <em>verified</em> Data Vault warehouse
						</h1>
						<p className="lede">
							Across messy tables, policy docs, and time. Open-DV profiles local
							CSVs, Parquet, and custody PDFs, pauses on ambiguous IDs, and
							proves 5-zone SQL and dbt outputs inside in-memory DuckDB.
						</p>

						<div className="btn-row">
							<a
								className="btn btn-primary"
								href={withBase(SITE_ROUTES.tutorials, basePath)}
							>
								Watch Workbench Tutorials
							</a>
							<a className="btn btn-secondary" href="#quick-start">
								Quick Start
							</a>
						</div>

						<div className="cmd-box">
							<code>{SITE_META.heroInstallCmd}</code>
							<button
								type="button"
								className="copy-btn"
								data-copy-text={SITE_META.heroInstallCmd}
							>
								Copy
							</button>
						</div>

						<div className="hero-pillars">
							<div className="hero-pillar">
								<h3>Across Tables</h3>
								<p>
									Disentangle colliding <code>cik</code> keys with explicit BKCC
									collision scopes.
								</p>
							</div>
							<div className="hero-pillar">
								<h3>Agent + Proof</h3>
								<p>
									AI drafts declarative JSON; symbolic gates + DuckDB prove the
									SQL.
								</p>
							</div>
							<div className="hero-pillar">
								<h3>Across Time</h3>
								<p>
									Onboard Wave 2/3 ESG, LEI, and restated NAVs without rewriting
									Wave 1.
								</p>
							</div>
						</div>
					</div>

					<div className="card" data-video-scope="intro">
						<h2 style={{ fontSize: "1.35rem", marginBottom: "0.5rem" }}>
							60–90s Voiced Introduction
						</h2>
						{ytId ? (
							<YoutubeFacade
								ytId={ytId}
								title="Open-DV V2 Voiced Introduction"
								posterUrl={posterUrl}
								posterAlt="Open-DV V2 voiced introduction preview"
								triggerLabel="Play 60–90s Introduction (YouTube)"
								radius="8px"
							/>
						) : (
							<video
								id="intro-video"
								controls
								preload="metadata"
								poster={posterUrl}
								style={{ width: "100%", borderRadius: "8px" }}
							>
								<source
									src={withBase("/video/opendv-intro-1080p30.mp4", basePath)}
									type="video/mp4"
								/>
								<track
									kind="captions"
									srcLang="en"
									label="English"
									src={withBase("/video/opendv-intro-en.vtt", basePath)}
									default
								/>
							</video>
						)}
						<div
							className="dia-ctrl-group"
							style={{ marginBlockStart: "0.75rem" }}
						>
							{chapters.map((ch) => (
								<button
									key={ch.id}
									type="button"
									className="dia-ctrl-btn chapter-btn"
									data-video-target="intro-video"
									data-video-seek={ch.startSec}
									data-start-sec={ch.startSec}
									data-end-sec={ch.endSec}
								>
									<span>{ch.timestamp}</span>
									<span>{ch.title}</span>
								</button>
							))}
						</div>
					</div>
				</div>
			</div>
		</section>
	);
}
