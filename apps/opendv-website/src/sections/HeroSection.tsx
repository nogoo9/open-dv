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
						<p className="eyebrow">Local-First · Apache-2.0 · Data Vault 2.0</p>
						<h1 className="display-title">
							AI speed without <em>unverified</em> warehouse SQL
						</h1>
						<p className="lede">
							Profile tables and policy PDFs locally, resolve ambiguous keys
							with human stewards, and prove Data Vault 2.0 SQL across 11
							targets before a single table ships.
						</p>

						<div className="btn-row">
							<a className="btn btn-primary" href="#quick-start">
								Quick Start
							</a>
							<a
								className="btn btn-secondary"
								href={withBase(SITE_ROUTES.whitepaper, basePath)}
							>
								Read Whitepaper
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

						<p
							style={{
								margin: "0.75rem 0 0",
								fontSize: "0.9rem",
								color: "var(--ink-muted)",
							}}
						>
							Or{" "}
							<a
								href={withBase(SITE_ROUTES.tutorials, basePath)}
								style={{ fontWeight: 500 }}
							>
								watch 8 live Workbench &amp; CLI tutorials →
							</a>
						</p>
					</div>

					<div className="card" data-video-scope="intro">
						<h2 style={{ fontSize: "1.35rem", marginBottom: "0.5rem" }}>
							Core 4-Stage Workflow Overview (65s)
						</h2>
						{ytId ? (
							<YoutubeFacade
								ytId={ytId}
								title="Open-DV v2.3.0 Voiced Introduction (65s)"
								posterUrl={posterUrl}
								posterAlt="Open-DV v2.3.0 voiced introduction preview"
								triggerLabel="Play 65s Introduction (YouTube)"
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

				<div className="hero-pillars">
					<div className="hero-pillar">
						<h3>0% Unverified LLM SQL</h3>
						<p>
							AI drafts declarative blueprints locally; deterministic AST
							compilers emit production SQL.
						</p>
					</div>
					<div className="hero-pillar">
						<h3>100% Column Accountability</h3>
						<p>
							Every column is mapped, justified, or isolated into non-waivable
							PII tables before build.
						</p>
					</div>
					<div className="hero-pillar">
						<h3>6-Pillar Score &amp; 13 Lock-In Rules</h3>
						<p>
							Grade model health (A–F), simulate fixes in memory, and block
							re-keying traps before seal.
						</p>
					</div>
					<div className="hero-pillar">
						<h3>11 Export Targets, Zero Rewrites</h3>
						<p>
							Compile once to Snowflake, Databricks, BigQuery, dbt, or Iceberg;
							evolve additively by wave.
						</p>
					</div>
				</div>
			</div>
		</section>
	);
}
