import type React from "react";
import type {
	GuideBlock,
	GuideInlineSpan,
} from "../../../../web/src/build-static";
import { GuideMarkdownView } from "../../../../web/src/components/GuideMarkdownView";
import { withBase } from "../lib/base-path";
import type { BlogBlock } from "../lib/blog-compiler";
import { YoutubeFacade } from "./YoutubeFacade";

function rewriteSpans(
	spans: readonly GuideInlineSpan[],
	basePath?: string | undefined,
): GuideInlineSpan[] {
	return spans.map((span) => {
		if (span.kind !== "link") return { ...span };
		const href = span.href.trim();
		return {
			...span,
			href:
				href.startsWith("/") && !href.startsWith("//")
					? withBase(href, basePath)
					: href,
		};
	});
}

function cloneAndRewriteGuideBlock(
	block: GuideBlock,
	basePath?: string | undefined,
): GuideBlock {
	switch (block.kind) {
		case "paragraph":
			return { kind: "paragraph", spans: rewriteSpans(block.spans, basePath) };
		case "blockquote":
			return { kind: "blockquote", spans: rewriteSpans(block.spans, basePath) };
		case "list":
			return {
				kind: "list",
				ordered: block.ordered,
				items: block.items.map((item) => rewriteSpans(item, basePath)),
			};
		case "table":
			return {
				kind: "table",
				headers: block.headers.map((h) => rewriteSpans(h, basePath)),
				rows: block.rows.map((row) =>
					row.map((cell) => rewriteSpans(cell, basePath)),
				),
			};
		case "heading":
		case "code":
		case "diagram":
			return { ...block };
	}
}

export function BlogMarkdownView({
	blocks,
	basePath,
}: {
	readonly blocks: readonly BlogBlock[];
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	const segments: (
		| {
				readonly kind: "guide";
				readonly key: string;
				readonly blocks: GuideBlock[];
		  }
		| {
				readonly kind: "media";
				readonly key: string;
				readonly block: Exclude<BlogBlock, GuideBlock>;
		  }
	)[] = [];
	let currentGuide: GuideBlock[] = [];
	let seq = 0;

	const flushGuide = (): void => {
		if (currentGuide.length > 0) {
			segments.push({
				kind: "guide",
				key: `guide-run-${++seq}`,
				blocks: currentGuide,
			});
			currentGuide = [];
		}
	};

	for (const block of blocks) {
		if (block.kind === "image" || block.kind === "youtube") {
			flushGuide();
			segments.push({
				kind: "media",
				key:
					block.kind === "image"
						? `img-${block.src}-${++seq}`
						: `yt-${block.ytId}-${++seq}`,
				block,
			});
		} else {
			currentGuide.push(cloneAndRewriteGuideBlock(block, basePath));
		}
	}
	flushGuide();

	return (
		<>
			{segments.map((seg) => {
				if (seg.kind === "guide") {
					return <GuideMarkdownView key={seg.key} blocks={seg.blocks} strict />;
				}
				const b = seg.block;
				if (b.kind === "image") {
					const srcUrl = withBase(b.src, basePath);
					const titleText = b.caption ?? b.alt;
					return (
						<figure key={seg.key} className="blog-figure">
							<button
								type="button"
								className="blog-figure-trigger"
								data-lightbox-image={srcUrl}
								data-lightbox-title={titleText}
								aria-label={`Zoom image: ${titleText}`}
							>
								{b.width !== undefined && b.height !== undefined ? (
									<img
										src={srcUrl}
										alt={b.alt}
										loading="lazy"
										width={b.width}
										height={b.height}
									/>
								) : (
									<img src={srcUrl} alt={b.alt} loading="lazy" />
								)}
							</button>
							{b.caption ? <figcaption>{b.caption}</figcaption> : null}
						</figure>
					);
				}
				return (
					<div key={seg.key} className="blog-video-embed">
						<YoutubeFacade
							ytId={b.ytId}
							title={b.title}
							posterUrl={withBase(b.posterPath, basePath)}
							posterAlt={b.posterAlt}
							triggerLabel="Play Video (privacy-enhanced YouTube)"
						/>
					</div>
				);
			})}
		</>
	);
}
