import type React from "react";
import { DocumentShell } from "../components/Layout";
import { YoutubeFacade } from "../components/YoutubeFacade";
import { SITE_ROUTES } from "../data/site-data";
import { WORKBENCH_TUTORIALS } from "../data/walkthrough-data";
import { withBase } from "../lib/base-path";
import { resolveYoutubeMap } from "../lib/youtube";

export function TutorialsPage({
	basePath,
	siteOrigin,
	bare,
}: {
	readonly basePath?: string | undefined;
	readonly siteOrigin?: string | undefined;
	readonly bare?: boolean | undefined;
}): React.JSX.Element {
	const ytMap = resolveYoutubeMap();
	const hasYoutube = Object.keys(ytMap).length > 0;
	const total = WORKBENCH_TUTORIALS.length;

	return (
		<DocumentShell
			title="Feature Tutorials — open-dv"
			description="8 live-recorded, voiced Open-DV tutorials covering the 4-Stage Web Workbench (v2.2.0) and Pure-CLI Co-Pilot (Antigravity / Gemini Helium + opendv-copilot, v2.4.0) workflow with zoomed output commentary and closed captions."
			canonicalPath={SITE_ROUTES.tutorials}
			activeRoute="tutorials"
			allowYoutubeCsp={hasYoutube}
			bare={bare}
			{...(basePath !== undefined ? { basePath } : {})}
			{...(siteOrigin !== undefined ? { siteOrigin } : {})}
		>
			<section className="band tour-hero-band" data-video-scope="tutorials">
				<div className="wrap">
					<p className="eyebrow">
						Live App &amp; Pure-CLI Co-Pilot Tutorials · v2.2.0 Workbench &amp;
						v2.4.0 Antigravity CLI
					</p>
					<h1 className="display-title">
						Use Open-DV end to end, <em>feature by feature</em>
					</h1>
					<p className="lede">
						Eight short, voiced tutorials recorded against the live Workbench
						and the Pure-CLI Co-Pilot (<code>Antigravity / agy</code> +{" "}
						<code>Gemini Helium</code> + <code>opendv-copilot</code>)
						workflow—zooming into each stage&apos;s verifiable output with
						English <code>.vtt</code> closed captions.{" "}
						<a
							href="https://www.youtube.com/playlist?list=PLLllCgqXPINo"
							target="_blank"
							rel="noreferrer"
						>
							Watch the Open-DV YouTube playlist
						</a>
						.
					</p>

					<div className="tutorial-toolbar card-subtle">
						<nav className="tutorial-index" aria-label="Tutorial modules">
							{WORKBENCH_TUTORIALS.map((tut) => (
								<a key={tut.id} className="tutorial-chip" href={`#${tut.id}`}>
									<span>{String(tut.number).padStart(2, "0")}</span>
									<span>{tut.stageLabel}</span>
								</a>
							))}
						</nav>
						<div className="row" style={{ flexWrap: "wrap", gap: "0.75rem" }}>
							<input
								type="search"
								className="search-input"
								style={{ flex: "1 1 280px", margin: 0 }}
								aria-label="Filter Workbench tutorials"
								placeholder="Filter tutorials by feature, output, Gate V8, Wave 2..."
								data-transcript-filter="true"
							/>
							<span
								data-transcript-count="true"
								data-filter-unit="tutorials"
								style={{ fontSize: "0.88rem", color: "var(--ink-muted)" }}
							>
								Showing {total} of {total} tutorials
							</span>
						</div>
					</div>

					<div
						className="tutorial-stack"
						style={{ marginBlockStart: "2.5rem" }}
					>
						{WORKBENCH_TUTORIALS.map((tut) => {
							const ytId = ytMap[tut.id];
							const vidId = `${tut.id}-video`;
							const num = String(tut.number).padStart(2, "0");
							const posterUrl = withBase(tut.posterPath, basePath);
							return (
								<article
									key={tut.id}
									id={tut.id}
									className="card tutorial-card"
									data-tutorial-card={tut.id}
									data-video-scope={tut.id}
									tabIndex={-1}
								>
									<div className="tutorial-head">
										<div>
											<p className="eyebrow" style={{ marginBottom: "0.3rem" }}>
												Tutorial {num} · {tut.stageLabel} · {tut.durationLabel}
											</p>
											<h2 style={{ fontSize: "1.45rem", margin: 0 }}>
												{tut.title}
											</h2>
										</div>
										<span className="tutorial-metric">{tut.keyMetric}</span>
									</div>

									<p style={{ margin: 0, color: "var(--body)" }}>
										{tut.summary}
									</p>

									<div className="tutorial-media">
										{ytId ? (
											<YoutubeFacade
												ytId={ytId}
												title={tut.title}
												posterUrl={posterUrl}
												posterAlt={`${tut.title} zoomed output preview`}
												triggerLabel="Play Tutorial Video (privacy-enhanced YouTube)"
											/>
										) : (
											<figure
												className="tutorial-poster-fallback"
												data-local-video-pending={tut.id}
											>
												<img
													src={posterUrl}
													alt={`${tut.title} zoomed output preview`}
													width={1280}
													height={720}
													loading="lazy"
												/>
												<figcaption
													className="text-sm text-muted"
													style={{ padding: "0.75rem 1rem" }}
												>
													Local MP4 rendered via{" "}
													<code>scripts/video/render_tutorials.mjs</code> ·{" "}
													<a href={withBase(tut.vttPath, basePath)}>
														English .vtt captions
													</a>
												</figcaption>
											</figure>
										)}
									</div>

									<div className="dia-ctrl-group">
										{tut.beats.map((b) => (
											<button
												key={b.id}
												type="button"
												className="dia-ctrl-btn chapter-btn"
												data-video-target={vidId}
												data-video-seek={b.startSec}
												data-start-sec={b.startSec}
												data-end-sec={b.endSec}
											>
												<span>{b.timestamp}</span>
												<span>{b.label}</span>
											</button>
										))}
									</div>

									<div className="tutorial-meta-grid">
										<div>
											<h3 className="tutorial-subhead">
												Key Workbench Interactions
											</h3>
											<ol className="tutorial-list">
												{tut.interactions.map((step) => (
													<li key={step}>{step}</li>
												))}
											</ol>
										</div>
										<div>
											<h3 className="tutorial-subhead">
												Output Analysis &amp; Commentary
											</h3>
											<ul className="tutorial-list">
												{tut.outputAnalysis.map((note) => (
													<li key={note}>{note}</li>
												))}
											</ul>
										</div>
									</div>

									<details className="spec-disclosure">
										<summary>
											Synced Voiceover &amp; Closed-Caption Transcript
										</summary>
										<div className="stack-xs" style={{ marginTop: "0.75rem" }}>
											{tut.beats.map((b) => (
												<p
													key={b.id}
													style={{ margin: 0, fontSize: "0.88rem" }}
												>
													<code>{b.timestamp}</code> <strong>{b.label}:</strong>{" "}
													{b.narration}
												</p>
											))}
										</div>
									</details>
								</article>
							);
						})}
					</div>
				</div>
			</section>
		</DocumentShell>
	);
}
