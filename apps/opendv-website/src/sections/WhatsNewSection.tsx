import type React from "react";
import { WHATS_NEW_CARDS } from "../data/site-data";
import { withBase } from "../lib/base-path";

export function WhatsNewSection({
	basePath,
}: {
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	return (
		<section
			id="whats-new"
			className="band"
			style={{ paddingBlock: "2.25rem" }}
		>
			<div className="wrap">
				<h2
					style={{
						fontSize: "clamp(1.35rem, 2.2vw, 1.75rem)",
						marginBlockEnd: "1.1rem",
					}}
				>
					What&apos;s New &amp; Where to Start
				</h2>
				<div className="grid-3">
					{WHATS_NEW_CARDS.map((card) => (
						<article
							key={card.id}
							className="card-subtle"
							style={{
								display: "flex",
								flexDirection: "column",
								gap: "0.6rem",
							}}
						>
							<div>
								<span className="badge badge-gold">{card.badge}</span>
							</div>
							<h3 style={{ margin: 0, fontSize: "1.05rem" }}>{card.title}</h3>
							<p
								style={{
									margin: 0,
									fontSize: "0.92rem",
									lineHeight: 1.55,
									color: "var(--body)",
								}}
							>
								{card.summary}
							</p>
							<div style={{ marginTop: "auto", paddingTop: "0.4rem" }}>
								<a
									href={withBase(card.href, basePath)}
									style={{ fontWeight: 500, fontSize: "0.9rem" }}
								>
									{card.ctaLabel}
								</a>
							</div>
						</article>
					))}
				</div>
			</div>
		</section>
	);
}
